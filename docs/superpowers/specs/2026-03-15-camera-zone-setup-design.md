# Camera Zone Setup & Profile System — Design Spec

**Date:** 2026-03-15
**Status:** Approved
**Version:** 1.1.0 (feature increment)

## Problem

Business owners cannot visually configure detection zones. The current system stores zones as normalized polygon coordinates with no frontend UI for creating or editing them. Non-technical users need a visual, touch-friendly way to draw detection zones on live camera feeds, and the ability to switch between different detection configurations (profiles) per camera.

## Solution Overview

A visual zone drawing system using Konva.js canvas overlaid on live camera feeds, with a profile system that groups zones under named configurations. Template presets guide non-technical users through setup while remaining fully customizable.

---

## Data Model

### New Model: CameraProfile

```python
class CameraProfile(Base):
    __tablename__ = "camera_profiles"

    id: Mapped[int] = mapped_column(primary_key=True)
    camera_id: Mapped[int] = mapped_column(ForeignKey("cameras.id", ondelete="CASCADE"))
    name: Mapped[str]                          # User-facing (e.g., "Foot Traffic")
    template: Mapped[str]                      # Preset that created it
    is_active: Mapped[bool] = mapped_column(default=False)
    config: Mapped[dict | None] = mapped_column(JSON, default=None)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC))
```

Note: `created_at`/`updated_at` use explicit `default=lambda` pattern — the project's `Base` (in `sentinel/models/base.py`) is a bare `DeclarativeBase` with no timestamp mixin.

**Active profile constraint:** Enforced at application level via transaction (deactivate current, activate new). Additionally, a partial unique index provides a database-level safety net:

```sql
CREATE UNIQUE INDEX uq_one_active_profile_per_camera
ON camera_profiles (camera_id)
WHERE is_active = 1;
```

This prevents crashes from leaving two profiles active simultaneously on the same camera. If the process crashes between deactivation and activation (leaving zero active), the application layer detects this on next access and re-activates the most recently updated profile.

**Profile limits:** Maximum 10 profiles per camera (enforced at API level). Sufficient for all practical use cases, bounded for edge device storage.

### Zone Model Changes

The `Zone` model gains a `profile_id` column. The existing `camera_id` column is **kept as a denormalized field** for backward compatibility with the inference pipeline and privacy endpoints, but is populated automatically from `profile.camera_id` on zone creation.

```python
# New column added to Zone:
profile_id: Mapped[int | None] = mapped_column(ForeignKey("camera_profiles.id", ondelete="CASCADE"), default=None)

# Existing column kept (denormalized, auto-populated):
camera_id: Mapped[int] = mapped_column(ForeignKey("cameras.id"))
```

**`profile_id` nullability:** Declared as `Mapped[int | None]` in the ORM to match the SQLite column (nullable for backfill compatibility). Application-level validation in `ZoneCreate` ensures all new zones require a non-null `profile_id`. Pre-migration zones with `profile_id = NULL` cannot exist after backfill runs (all get linked to their camera's default profile).

**Why keep `camera_id`:** Avoids breaking `run_pipeline.py`, `privacy.py`, and the `Alert.zone_id` → zone → camera lookup path. The pipeline still queries `Zone.camera_id == camera_id` but also filters `Zone.profile_id` to the active profile. Migration is non-breaking.

**New valid zone types** added to `VALID_ZONE_TYPES` in `sentinel/api/zones.py` (line 18): `exit_zone`, `weapons_scan`

Full list: `restricted`, `parking_spot`, `entry_line`, `merchandise`, `checkout`, `property`, `exit_zone`, `weapons_scan`

**Recommendation:** Move `VALID_ZONE_TYPES` from `sentinel/api/zones.py` to a shared constant at `sentinel/constants.py` since both zone and profile creation need to validate against the same set.

**Alert.zone_id cascade behavior:** The existing `Alert.zone_id` FK is nullable (`nullable=True`). When a profile is deleted and its zones cascade-delete, the `ON DELETE SET NULL` behavior ensures historical alerts retain all other data but lose the zone reference. This is acceptable — the alert still has `camera_id`, `alert_type`, `severity`, `confidence`, `bbox`, and `metadata`, with related clips accessible via `AlertClip`. Add `ondelete="SET NULL"` to the `Alert.zone_id` FK:

```python
# In sentinel/models/alert.py:
camera_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("cameras.id", ondelete="SET NULL"), nullable=True)
zone_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("zones.id", ondelete="SET NULL"), nullable=True, default=None)
```

Note: `camera_id` changes from `Mapped[int]` (non-nullable) to `Mapped[int | None]` (nullable) to support `ON DELETE SET NULL` when a camera is deleted.

### Config Precedence: Profile vs Zone

`CameraProfile.config` stores **profile-level** settings: alert routing preferences, notification urgency, schedule (e.g., "only alert after hours"). `Zone.config` stores **zone-specific** settings: sensitivity threshold, reset hour, dwell time. They are separate concerns with no overlap. The profile config applies to all zones in that profile. Zone config overrides nothing in profile config and vice versa.

### Database Migration Strategy

This project has no Alembic setup. Migrations are done via raw SQL executed at startup. Add a migration script at `sentinel/migrations/002_camera_profiles.sql`:

```sql
-- Create camera_profiles table
CREATE TABLE IF NOT EXISTS camera_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id INTEGER NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    template TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 0,
    config TEXT,  -- JSON
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_one_active_profile_per_camera
ON camera_profiles (camera_id) WHERE is_active = 1;

-- Add profile_id to zones (nullable initially for backfill)
ALTER TABLE zones ADD COLUMN profile_id INTEGER REFERENCES camera_profiles(id) ON DELETE CASCADE;

-- Backfill: create a "Default" profile for each camera that has zones
INSERT INTO camera_profiles (camera_id, name, template, is_active)
SELECT DISTINCT camera_id, 'Default', 'custom', 1
FROM zones;

-- Link existing zones to their camera's default profile
UPDATE zones SET profile_id = (
    SELECT cp.id FROM camera_profiles cp
    WHERE cp.camera_id = zones.camera_id AND cp.is_active = 1
);

-- Rebuild alerts table to add ON DELETE SET NULL to camera_id and zone_id FKs
-- SQLite does not support ALTER FOREIGN KEY — table rebuild required
-- Schema matches sentinel/models/alert.py exactly
CREATE TABLE IF NOT EXISTS alerts_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    camera_id INTEGER REFERENCES cameras(id) ON DELETE SET NULL,
    zone_id INTEGER REFERENCES zones(id) ON DELETE SET NULL,
    alert_type TEXT NOT NULL,
    severity TEXT NOT NULL,
    confidence REAL NOT NULL,
    bbox TEXT,              -- JSON
    metadata TEXT,          -- JSON (mapped as metadata_ in ORM)
    status TEXT DEFAULT 'new',
    reviewed_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Use explicit column list to prevent column order/count mismatches
INSERT INTO alerts_new (id, tenant_id, camera_id, zone_id, alert_type, severity, confidence, bbox, metadata, status, reviewed_by, created_at)
SELECT id, tenant_id, camera_id, zone_id, alert_type, severity, confidence, bbox, metadata, status, reviewed_by, created_at FROM alerts;
DROP TABLE alerts;
ALTER TABLE alerts_new RENAME TO alerts;
CREATE INDEX IF NOT EXISTS ix_alerts_created_at ON alerts(created_at);

-- Rebuild zones table to add ON DELETE CASCADE to camera_id FK
-- Prevents FK conflict when camera deletion cascades through profiles
CREATE TABLE IF NOT EXISTS zones_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id INTEGER NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    zone_type TEXT NOT NULL,
    polygon TEXT NOT NULL,
    config TEXT,
    is_enabled INTEGER NOT NULL DEFAULT 1,
    profile_id INTEGER REFERENCES camera_profiles(id) ON DELETE CASCADE
);

INSERT INTO zones_new (id, camera_id, name, zone_type, polygon, config, is_enabled, profile_id)
SELECT id, camera_id, name, zone_type, polygon, config, is_enabled, profile_id FROM zones;
DROP TABLE zones;
ALTER TABLE zones_new RENAME TO zones;

-- Re-run backfill for zones that have no profile_id yet
UPDATE zones SET profile_id = (
    SELECT cp.id FROM camera_profiles cp
    WHERE cp.camera_id = zones.camera_id AND cp.is_active = 1
) WHERE profile_id IS NULL;
```

**Important:** The table rebuilds must run inside a transaction. The migration runner wraps the entire script in `BEGIN`/`COMMIT`. `PRAGMA foreign_keys` is set to `OFF` during migration to prevent FK checks on intermediate states, then re-enabled after.

**Rollback plan:** Drop `camera_profiles` table and rebuild `zones`/`alerts` without the new FKs. Since `camera_id` is preserved on zones, the original behavior is fully intact.

---

## API Endpoints

### New Profile Endpoints

**POST `/api/cameras/{camera_id}/profiles`**

Creates a profile from a template. Auth: `require_write_access`, tenant-scoped via camera ownership.

```python
# Request
class ProfileCreate(BaseModel):
    template: str           # Template name (must be in PROFILE_TEMPLATES)
    name: str | None = None # Optional override; defaults to template name

# Response
class ProfileResponse(BaseModel):
    id: int
    camera_id: int
    name: str
    template: str
    is_active: bool
    config: dict | None
    zone_count: int
    created_at: str
    updated_at: str
```

**GET `/api/cameras/{camera_id}/profiles`**

Lists all profiles for a camera. Auth: `get_current_user`, tenant-scoped.

Returns: `list[ProfileResponse]`

**PATCH `/api/profiles/{profile_id}`**

Updates profile name or config. Auth: `require_write_access`. Tenant ownership verified by joining `CameraProfile → Camera → tenant_id == user.tenant_id`.

```python
class ProfileUpdate(BaseModel):
    name: str | None = None
    config: dict | None = None
```

**POST `/api/profiles/{profile_id}/activate`**

Switches active profile. Uses POST (not PUT) to avoid CORS issues — the existing `allow_methods` in `sentinel/main.py` does not include PUT. Deactivates current active profile for the same camera, activates this one — in a single transaction with the partial unique index as safety net. Auth: `require_write_access`, tenant-scoped.

Returns: `ProfileResponse`

**DELETE `/api/profiles/{profile_id}`**

Deletes profile and all its zones (CASCADE). Cannot delete the last profile for a camera — returns 409 Conflict. Auth: `require_write_access`, tenant-scoped. Historical alerts with `zone_id` pointing to deleted zones get `zone_id = NULL` via `ON DELETE SET NULL`.

### Zone Endpoint Updates

**`ZoneCreate` schema change:** Add `profile_id: int` as required field. Keep `camera_id` as optional — if omitted, auto-populated from `profile.camera_id`. If provided, must match profile's camera.

**`ZoneResponse` schema:** Add `profile_id: int` to response. Keep `camera_id` in response for backward compatibility.

**`GET /api/zones?camera_id={id}` filter:** Still works via the denormalized `camera_id` column. Add optional `profile_id` query param for filtering by profile.

### Privacy Endpoint Updates

Update `sentinel/api/privacy.py`:
- Data export: Include profiles in the export alongside zones. Query zones via `Zone.camera_id` (still works — denormalized).
- Delete-all: Delete profiles for tenant cameras (zones cascade-delete). The existing `Zone.camera_id` query path still works as a fallback.

---

## Profile Templates

Seven built-in templates defined as a Python dict in `sentinel/profiles/templates.py` (new file). These are separate from the existing deployment templates in `config/templates/` which define per-site zone presets — profile templates define per-camera detection modes.

```python
PROFILE_TEMPLATES: dict[str, ProfileTemplate] = { ... }
```

| Template | Drawing Tool | Zone Types | Expected Zones | Default Alerts |
|----------|-------------|------------|----------------|----------------|
| Foot Traffic | Line (2-point) | `entry_line` | 1–4 lines | Count in/out, hourly summary |
| Restricted Area | Rectangle/polygon | `restricted` | 1–3 areas | Immediate alert on entry |
| Merchandise Watch | Rectangle/polygon | `merchandise` | 1–5 areas | Alert on loitering > 30s (configurable) |
| Parking | Rectangle/polygon | `parking_spot` | 1–50 spots | Spot status changes |
| Property Boundary | Rectangle/polygon | `property` | 1–2 areas | After-hours motion alert |
| Anti-Theft | Rectangle/polygon | `checkout`, `exit_zone` | 2–4 areas (checkout + exits) | Alert on unpaid exit, lingering near exits |
| Weapons Scan | Rectangle/polygon | `weapons_scan` | 1–3 areas | **Critical** immediate alert (see below) |

**Zone count enforcement:** Templates specify `min_zones` and `max_zones`. Frontend shows a "minimum zones required" warning. Backend validates on profile activation — a profile cannot be activated without at least `min_zones` drawn.

**Weapons Scan alert routing:** Uses the existing Celery notification dispatcher. The template's default config sets `severity: "critical"` which the dispatcher already routes to immediate channels (SMS, email, Telegram). Additionally, the template config includes a hardcoded `extra_recipients` field:

```python
"weapons_scan": {
    ...
    "config": {
        "severity": "critical",
        "extra_recipients": [{"channel": "email", "address": "support@horizonsvc.com"}],
        "immediate_dispatch": True
    }
}
```

**Alert pipeline plumbing for extra_recipients:**

The detection pipeline (`run_pipeline.py`) already has access to zone data (loaded at init / reloaded via Redis). When an alert is generated, the pipeline includes the active profile's `config` in the alert payload published to Redis `sentinel:alerts`. Specifically:

1. Pipeline loads zones along with the parent profile's `config` (one extra JOIN in `load_zones()`)
2. When publishing an alert to Redis, the `alert_data` dict includes a `profile_config` key
3. `alert_worker.py`'s `_process_alert()` reads `alert_data["profile_config"]` and passes it to the notification dispatcher
4. The dispatcher checks `profile_config.get("extra_recipients", [])` and dispatches to those recipients in addition to tenant users, using the existing `send_notification` Celery task (max 3 retries, 30s delay) and existing email channel handler

This avoids the alert worker needing to query the database for profile data — it's already in the Redis payload.

---

## UI Flow

### Camera Addition Flow

1. **Add Camera** — Existing Settings page form (name, source type, URI). Camera created, streaming starts immediately.
2. **Setup Prompt** — Modal: "Camera is live! Set up detection zones to start getting alerts." Buttons: "Set Up Now" / "Later".
3. **Template Selection** — Full page at `/cameras/{id}/setup`. Seven template cards with icons and descriptions.
4. **Zone Drawing** — Full-screen live feed with Konva canvas overlay. Tool determined by template:
   - Line templates → "Tap two points across the doorway"
   - Area templates → "Drag a rectangle over the area" + "Advanced: Draw polygon" toggle
5. **Review & Activate** — Summary of all zones overlaid on feed. Zone names, types, alert rules listed. "Activate Profile" button.
6. **Done** — Redirect to live view. Zone overlays visible, banner gone.

### Returning to Setup

Settings → camera row → "Manage Profiles" button → profile management page.

---

## Zone Drawing Canvas — Technical Design

### Architecture

- `<img>` streams MJPEG feed from camera
- Konva `<Stage>` overlays at identical dimensions
- Drawing `<Layer>` for shapes
- UI `<Layer>` for drag handles (always on top)

### Drawing Library

**Konva.js** via `react-konva` (~55KB gzipped: konva ~45KB + react-konva ~8KB). Lazy-loaded only on setup/edit routes via React `lazy()` + `Suspense` — not included in the main dashboard bundle.

Chosen for:
- Built-in touch/mobile support (pinch, pan, multi-touch)
- Shape primitives, drag handles, hit detection out of the box
- Handles high-DPI/retina displays
- Negligible bundle cost for locally-hosted Jetson app

### Coordinate System

- Drawing in pixel space on canvas
- Save: normalize to 0.0–1.0 (divide by canvas dimensions) — matches existing `Zone.polygon` format
- Load: denormalize back to pixel space
- Resize: canvas rescales, shapes reposition proportionally

### Rectangle Tool (Default for Area Templates)

1. Mousedown/touchstart → record start point
2. Drag → live rectangle preview
3. Mouseup/touchend → commit rectangle
4. Four corner handles appear — draggable to warp into quadrilateral
5. Edge midpoint handles for resizing

### Polygon Tool (Advanced Toggle)

1. Click/tap → place vertex
2. Line preview follows cursor
3. Click near first point or double-click → close polygon
4. All vertices draggable after closing
5. **Validation:** Non-self-intersecting polygons only. On close, check all edges for intersection. If self-intersecting, highlight the crossing edges in red and show "Edges cannot cross — adjust the points." The `point_in_polygon` ray-casting algorithm in `sentinel/inference/zones.py` produces undefined results for self-intersecting polygons.

### Line Tool (For Entry Line Templates)

1. Click/tap → place first point
2. Line follows cursor
3. Second click/tap → complete line
4. Both endpoints draggable
5. Arrow indicator shows in/out direction (draggable to flip)

### Touch Support (Konva Built-in)

- Single finger drag = draw/move
- Pinch = zoom
- Two-finger drag = pan
- Long press on shape = select for edit/delete

### Visual Feedback

- Active zone: 30% opacity colored fill + solid border
- Distinct color per zone type (red=restricted, green=entry, blue=parking, orange=weapons_scan, etc.)
- Drag handles: white circles with drop shadow
- Drawing in progress: dashed outline

---

## Profile Switching & Management

### Active Profile Behavior

- One active profile per camera at any time
- Switching flips `is_active` flags in a single transaction (protected by partial unique index)
- Inference pipeline detects profile switches via Redis pub/sub (see Pipeline Integration below)
- Inactive profiles and zones persist in database untouched

### Concurrent Profile Switch

If two users hit `POST /api/profiles/{id}/activate` simultaneously for different profiles on the same camera, the partial unique index (`uq_one_active_profile_per_camera`) prevents both from being active. The second transaction will fail with an IntegrityError, caught and returned as 409 Conflict: "Another profile switch is in progress, please retry."

### Pipeline Integration

The current pipeline (`scripts/run_pipeline.py`) loads zones once at init via `load_zones()` querying `Zone.camera_id`. **Per-frame DB queries are not acceptable** on an edge device at 30fps.

New approach:
1. Pipeline loads zones at startup (existing behavior)
2. On profile switch, the `activate` endpoint publishes to Redis channel `sentinel:zone-reload:{camera_id}`
3. Pipeline subscribes to this channel in a background thread
4. On message, pipeline re-queries zones for the camera (filtering `Zone.profile_id` = active profile's ID AND `Zone.is_enabled = True`)
5. Swaps the zone list atomically (replace `self.zones` reference)

This means profile switches take effect within ~1 second (next Redis message delivery) with zero per-frame query overhead.

### Profile Management UI

Accessible from Settings → camera → "Manage Profiles":

- Profile list with active one highlighted
- Each shows: name, template origin, zone count, last activated date
- Actions: Switch (with confirmation), Edit (opens drawing canvas), Duplicate, Delete (cannot delete last profile)

### Live View Integration

- Active profile name badge on camera tile
- Zone overlays visible on live feed (semi-transparent, non-interactive view-only)
- Quick-switch dropdown in expanded camera view

### Unconfigured Camera Banner

- Persistent amber banner on cameras with zero profiles: "No detection zones configured — alerts are inactive. Set up now →"
- Links to `/cameras/{id}/setup`
- Disappears when at least one active profile with zones exists

---

## Camera Deletion Cascade

When a camera is deleted:
1. All `CameraProfile` records for that camera cascade-delete (FK `ON DELETE CASCADE`)
2. All `Zone` records cascade-delete via two paths: profile FK CASCADE and camera FK CASCADE (both added in migration)
3. `Alert.zone_id` for affected zones is set to NULL (FK `ON DELETE SET NULL`)
4. `Alert.camera_id` is set to NULL (FK `ON DELETE SET NULL` — added in migration rebuild). The existing `Alert.camera_id` FK has no `ondelete` parameter; the migration rebuilds the `alerts` table to add `ON DELETE SET NULL`. Historical alerts lose the camera/zone references but retain all other data (alert_type, severity, confidence, bbox, metadata, status), with related clips still accessible via `AlertClip`.

---

## Frontend Routes (New)

| Path | Component | Description |
|------|-----------|-------------|
| `/cameras/:id/setup` | CameraSetup | Template selection + zone drawing wizard |
| `/cameras/:id/profiles` | ProfileManager | Profile list, switch, edit, delete |
| `/cameras/:id/profiles/:profileId/edit` | ZoneEditor | Edit zones on existing profile |

All three routes lazy-load the Konva.js bundle via `React.lazy()`.

---

## Frontend API Client Additions

Add to `frontend/src/lib/api.ts`:

```typescript
export interface CameraProfile {
  id: number;
  camera_id: number;
  name: string;
  template: string;
  is_active: boolean;
  config: Record<string, unknown> | null;
  zone_count: number;
  created_at: string;
  updated_at: string;
}

export interface Zone {
  id: number;
  profile_id: number;
  camera_id: number;
  name: string;
  zone_type: string;
  polygon: [number, number][];
  config: Record<string, unknown> | null;
  is_enabled: boolean;
}

export const profiles = {
  list: (cameraId: number) => api.get<CameraProfile[]>(`/cameras/${cameraId}/profiles`),
  create: (cameraId: number, data: { template: string; name?: string }) =>
    api.post<CameraProfile>(`/cameras/${cameraId}/profiles`, data),
  update: (profileId: number, data: { name?: string; config?: Record<string, unknown> }) =>
    api.patch<CameraProfile>(`/profiles/${profileId}`, data),
  activate: (profileId: number) => api.post<CameraProfile>(`/profiles/${profileId}/activate`, {}),
  delete: (profileId: number) => api.delete(`/profiles/${profileId}`),
};

export const zones = {
  list: (params?: { camera_id?: number; profile_id?: number }) =>
    api.get<Zone[]>('/zones', { params }),
  create: (data: { profile_id: number; name: string; zone_type: string; polygon: [number, number][] }) =>
    api.post<Zone>('/zones', data),
  update: (zoneId: number, data: Partial<Zone>) => api.patch<Zone>(`/zones/${zoneId}`, data),
  delete: (zoneId: number) => api.delete(`/zones/${zoneId}`),
};
```

---

## Files Modified (Complete List)

### Backend — New Files
- `sentinel/models/camera_profile.py` — CameraProfile model
- `sentinel/api/profiles.py` — Profile CRUD + activate endpoints
- `sentinel/profiles/templates.py` — PROFILE_TEMPLATES dict
- `sentinel/migrations/002_camera_profiles.sql` — Migration script
- `sentinel/constants.py` — Shared `VALID_ZONE_TYPES` set

### Backend — Modified Files
- `sentinel/models/__init__.py` — Export CameraProfile
- `sentinel/models/zone.py` — Add `profile_id` FK, add `ondelete="CASCADE"` to `camera_id` FK
- `sentinel/models/alert.py` — Add `ondelete="SET NULL"` to both `zone_id` and `camera_id` FKs
- `sentinel/api/zones.py` — Update schemas (`profile_id`), import from constants
- `sentinel/api/privacy.py` — Include profiles in export, update delete-all
- `sentinel/api/__init__.py` — Register profiles router
- `sentinel/main.py` — Version bump to 1.1.0, run migration on startup
- `sentinel/notifications/dispatcher.py` — Support `extra_recipients` from profile config
- `scripts/run_pipeline.py` — Add Redis pub/sub for zone reload

### Frontend — New Files
- `frontend/src/pages/CameraSetup.tsx` — Template selection + zone drawing wizard
- `frontend/src/pages/ProfileManager.tsx` — Profile list/switch/edit/delete
- `frontend/src/pages/ZoneEditor.tsx` — Zone drawing canvas (Konva)
- `frontend/src/components/ZoneCanvas.tsx` — Reusable Konva canvas component
- `frontend/src/components/ZoneOverlay.tsx` — Read-only zone overlay for live view

### Frontend — Modified Files
- `frontend/src/lib/api.ts` — Add profile/zone interfaces and API methods
- `frontend/src/App.tsx` — Add new routes (lazy-loaded)
- `frontend/src/pages/Settings.tsx` — Add "Manage Profiles" button, setup prompt modal
- `frontend/src/pages/LiveView.tsx` — Add zone overlay, profile badge, quick-switch, unconfigured banner
- `frontend/package.json` — Add `konva` + `react-konva` deps, version bump to 1.1.0

### Docs
- `CHANGELOG.md` — 1.1.0 entry
- `docs/knowledge-base/` — Customer-facing zone setup guide
- `docs/internal/` — Support manual for profile system

## Error Handling

- Camera offline during setup → "Camera is offline. Zone setup requires a live feed." with retry button
- Drawing validation → minimum 3 points for polygon (non-self-intersecting), 2 points for line, non-zero area for rectangle
- Profile switch failure → rollback transaction, return 409, keep previous profile active
- Zone save failure → keep drawing state, show retry, never lose user's work
- Concurrent profile switch → partial unique index prevents dual-active, 409 returned to second request
- Camera deletion → cascade deletes profiles and zones, alerts preserve with null zone_id
- Profile deletion → cannot delete last profile (409), zones cascade-delete, alert zone_ids nullified

## Testing Strategy

- Backend: model tests for CameraProfile CRUD, API tests for all new endpoints, zone-profile relationship tests, migration backfill test, cascade delete tests, concurrent activation test
- Frontend: component tests for canvas interactions, integration tests for the full setup flow
- E2E: camera add → template select → draw zone → activate → verify on live view

## Versioning

Update version to **1.1.0** in:
- `sentinel/main.py` (FastAPI app + health endpoint)
- `frontend/package.json`
- `CHANGELOG.md`
