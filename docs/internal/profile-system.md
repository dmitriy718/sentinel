# Camera Profile System — Internal Support Manual (Sentinel 3.0)

## 1. Architecture & data flow

Camera profiles group detection zones and mode parameters under named per-camera configurations. Each camera supports up to **10** profiles (`MAX_PROFILES_PER_CAMERA = 10`), with at most **one** active profile at any time enforced by a partial unique index.

**Data flow:** `Camera` → `CameraProfile` (`is_active=True`) → `Zone` → `ByteTrack` / `AlertEngine` (plus `LiveFaceStage` / `PatternStage` where enabled).

## 2. Database schema

- `camera_profiles`: `id`, `camera_id` (`FK CASCADE`), `name`, `template`, `is_active`, `config` (validated JSON), `created_at`, `updated_at`
- `zones.profile_id` (`FK CASCADE`): binds polygons/lines (`restricted`, `entry_line`, `parking_spot`, `pattern_exclusion`, `pattern_dwell`, `face_zone`, etc.) to a specific profile
- Partial unique index guarantees at most one `is_active = 1` row per `camera_id`

## 3. Built-in templates (11 total)

`GET /api/profile-templates` returns all **11** templates (`sentinel/profiles/templates.py`) paired with live hardware/capability readiness (`sentinel/capabilities.py`) so the UI never enables an unsupported mode silently:

| Template key | Display name | Drawing tool | Zone types (`min..max`) | Notes / Capability requirements |
|---|---|---|---|---|
| `foot_traffic` | Foot Traffic | `line` | `entry_line` (`1..4`) | Bidirectional doorway people counting |
| `restricted_area` | Restricted Area | `rectangle_polygon` | `restricted` (`1..3`) | High-severity intrusion alerting |
| `merchandise_watch` | Merchandise Watch | `rectangle_polygon` | `merchandise` (`1..5`) | Configurable `loiter_threshold_s` (default `30 s`) |
| `parking` | Parking | `rectangle_polygon` | `parking_spot` (`1..50`) | Real-time spot occupancy tracking |
| `property_boundary` | Property Boundary | `rectangle_polygon` | `property` (`1..2`) | Perimeter person/vehicle monitoring |
| `anti_theft` | Anti-Theft | `rectangle_polygon` | `checkout`, `exit_zone` (`2..4`) | Alerts on exit without checkout pass |
| `weapons_scan` | Weapons Scan | `rectangle_polygon` | `weapons_scan` (`1..3`) | Critical immediate dispatch; requires compatible weapon-capable model |
| `queue_monitor` | Queue Monitor | `rectangle_polygon` | `queue_zone` (`1..6`) | Tracks `max_people` (`3`) and `max_wait_seconds` (`120`) |
| `smoke_fire` | Smoke & Fire | `rectangle_polygon` | `smoke_fire_zone` (`1..4`) | Critical immediate dispatch; requires compatible smoke/fire capability |
| `license_plate` | License Plate Reader | `rectangle_polygon` | `alpr_zone` (`1..4`) | Requires ALPR OCR capability |
| `face_recognition` | Face Recognition | `rectangle_polygon` | `face_zone` (`1..4`) | Requires GPU `faces` service, verified `FACE_MODELS`, and open camera biometric compliance gate |

## 4. API endpoints & two-owner dual-control gating

| Endpoint | Method | Dual-Control Action (`>= 2` owners) | Purpose |
|---|---|---|---|
| `/api/profile-templates` | `GET` | None (read-only) | List all 11 templates with truthful capability/hardware readiness |
| `/api/cameras/{camera_id}/profiles` | `GET` | None (read-only) | List profiles and `zone_count` for a camera |
| `/api/cameras/{camera_id}/profiles` | `POST` | None (creates inactive profile) | Create a new inactive profile from a supported template |
| `/api/cameras/{camera_id}/profiles/apply` | `POST` | `profile.apply` (`202` if 2+ owners) | Create/update profile with zones and activate in one workflow |
| `/api/profiles/{profile_id}` | `PATCH` | `profile.update` (`202` if 2+ owners) | Rename profile or update `config` JSON |
| `/api/profiles/{profile_id}/activate` | `POST` | `profile.activate` (`202` if 2+ owners) | Deactivate current profile and activate target profile |
| `/api/profiles/{profile_id}/zones` | `PUT` | `profile.replace_zones` (`202` if 2+ owners) | Atomically replace all zones belonging to a profile |
| `/api/profiles/{profile_id}` | `DELETE` | `profile.delete` (`202` if 2+ owners) | Delete profile (refuses if it is the camera's last remaining profile) |

> **Dual-Owner Coverage Gate (`sentinel/footage/coverage.py`):** Because switching, editing, or deleting profiles, zones, schedules (`schedule.*`), or hotkeys (`hotkey.trigger`) can narrow what a camera records, those endpoints invoke `gate_coverage_change()`. On single-owner tenants, the change executes inline immediately. On tenants with **2+ active owners**, the API returns **`HTTP 202 Accepted`** (`status: "pending_approval"`) and replays the endpoint automatically via `APPLYING_APPROVED_CHANGE` once a second active `owner` approves at `POST /api/footage/changes/{request_id}/approve`.

## 5. Profile switch & Redis hot-reload flow

1. Once approved (immediately for 1-owner tenants, or on second-owner approval for 2+ owners), the API updates `is_active` in a single SQLite transaction.
2. The API connects to authenticated main `redis` (`backend` network, password from `SENTINEL_REDIS__PASSWORD_FILE`) and publishes `"reload"` to `sentinel:zone-reload:{camera_id}`.
3. The `inference` container's background subscriber receives the notification, re-queries active profile zones from SQLite, and hot-swaps the camera's zone list in memory within ~1 second without restarting the capture thread or dropping `/ws/live/{camera_id}` viewers.

## 6. Common support scenarios

- **Profile switch or zone edit "didn't apply" (`HTTP 202` returned)**: Check `GET /api/footage/changes`. If the tenant has 2+ `owner` accounts, the change is awaiting second-owner sign-off. Non-owner users (`admin`, `viewer`) receive `HTTP 403` when attempting gated coverage changes.
- **Template disabled in UI (`status_detail` shows unavailable)**: Query `GET /api/profile-templates` and `GET /api/system/info`. Capabilities such as `face_recognition`, `license_plate`, `weapons_scan`, or `smoke_fire` stay disabled unless their required GPU models/dependencies and license/compliance gates are active.
- **Profile activated in DB, but detections still use old zones**: Verify main `redis` (`docker compose ps redis`) and `inference` (`docker compose logs inference`) are healthy on the `backend` network so `sentinel:zone-reload:{camera_id}` pub/sub messages are delivered.
- **Zones invisible on AI Vision Live View**: Confirm the intended profile has `is_active=True`, the viewer's HUD overlay mode allows zone display, and `redis-transient` is healthy.
- **Max profiles reached (`HTTP 400/409`)**: Each camera is capped at 10 profiles; an `owner` must delete unused inactive profiles (subject to dual-owner approval if 2+ owners exist).

## 7. Data privacy & retention

- **Owner-only** privacy export (`GET /api/privacy/export`) includes camera profiles and zone definitions (redacting credentials and never exporting raw footage).
- Tenant wipe (`tenant.wipe_footage`, dual-owner gated) removes profiles cleanly ahead of cascading zone rows while recording the execution block in the tenant's Merkle audit chain.
