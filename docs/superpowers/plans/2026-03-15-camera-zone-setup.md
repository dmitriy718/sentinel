# Camera Zone Setup & Profile System — Implementation Plan

> **For agentic workers:** REQUIRED: Use superpowers:subagent-driven-development (if subagents available) or superpowers:executing-plans to implement this plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add visual zone drawing on live camera feeds with a profile system for switching between detection modes.

**Architecture:** New `CameraProfile` model sits between Camera and Zone. Konva.js canvas overlays MJPEG feeds for drawing. Redis pub/sub notifies the inference pipeline on profile switches. Seven preset templates guide non-technical users.

**Tech Stack:** Python 3.13 / FastAPI / SQLAlchemy 2.0 async / SQLite, React 19 / TypeScript / Tailwind, Konva.js + react-konva, Redis pub/sub

**Spec:** `docs/superpowers/specs/2026-03-15-camera-zone-setup-design.md`

---

## ERRATA — Read Before Implementing

The code snippets in this plan have known issues. Apply these corrections when implementing each task:

### E1. Dependency Injection Pattern (affects Tasks 6, 7, 8)
**Wrong pattern in plan:** `session: AsyncSession = Depends(get_session)` and `user=Depends(require_write_access)`
**Correct pattern (matches existing codebase):**
```python
from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.models.user import User

# In endpoint signature:
async def endpoint(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)  # Called imperatively, NOT as Depends()
```
Reference: `sentinel/api/zones.py` lines 66-71 for the existing pattern.

### E2. Test Fixture Override Target (affects Tasks 6, 7)
**Wrong:** `app.dependency_overrides[get_session] = override_session`
**Correct:** `app.dependency_overrides[get_db_session] = override_session`
Import `get_db_session` from `sentinel.api.deps`. Patch `get_current_user` (not `require_write_access`) in the `with patch(...)` block.

### E3. IntegrityError in activate endpoint (Task 6)
The `activate_profile` code must catch `IntegrityError` from the partial unique index:
```python
from sqlalchemy.exc import IntegrityError

try:
    await session.commit()
except IntegrityError:
    await session.rollback()
    raise HTTPException(status_code=409, detail="Another profile switch is in progress, please retry")
```

### E4. Response Models (Task 6)
Add `response_model=ProfileResponse` to all profile endpoint decorators. `_profile_to_response` should return a `ProfileResponse` object (not call `.model_dump()`).

### E5. Redis Package
`redis` is already installed (used in `sentinel/alert_worker.py`). No separate install needed. Use `config.redis.url` from `sentinel.config.load_config()` for the Redis URL, not hardcoded `redis://localhost:6379`.

### E6. Task 7 — Zone Endpoint Updates (full spec)
When updating `sentinel/api/zones.py`:
- `ZoneCreate`: Add `profile_id: int` (required). Change `camera_id: int` to `camera_id: int | None = None`.
- In `create_zone`: If `camera_id` is None, look up the profile and set `camera_id = profile.camera_id`. Import `CameraProfile`.
- `ZoneResponse`: Add `profile_id: int | None`.
- In `list_zones`: Add `profile_id: int | None = None` parameter. If provided, add `.where(Zone.profile_id == profile_id)` filter.

### E7. Task 8 — Privacy Updates (full spec)
In `sentinel/api/privacy.py`:
- **Export**: After the zones query, add a profiles query: `select(CameraProfile).where(CameraProfile.camera_id.in_(cam_ids))` and include in the export dict as `"profiles"`.
- **Delete-all**: Add `from sentinel.models.camera_profile import CameraProfile`. Add `await session.execute(delete(CameraProfile).where(CameraProfile.camera_id.in_(cam_ids)))` BEFORE deleting zones (line 129).

### E8. Task 8 — Notification Dispatcher Updates (full spec)
In `sentinel/notifications/dispatcher.py`, add a method:
```python
def get_extra_recipients(self, profile_config: dict) -> list[dict]:
    """Extract extra notification recipients from profile config."""
    return profile_config.get("extra_recipients", [])
```
In `sentinel/alert_worker.py`, update `dispatch_notifications()`:
```python
# After the user notification loop, dispatch to extra recipients
profile_config = alert_data.get("profile_config", {})
for recipient in dispatcher.get_extra_recipients(profile_config):
    if recipient.get("channel") == "email" and recipient.get("address"):
        send_notification.delay(
            channel="email",
            alert_message=text_message,
            channel_config={"enabled": True, "to_email": recipient["address"]},
            html_body=html_message,
        )
```

### E9. Task 9 — Pipeline Updates (full spec)
In `scripts/run_pipeline.py`:

Update `load_zones()` to join with CameraProfile:
```python
from sentinel.models.camera_profile import CameraProfile

async def load_zones(camera_id: int) -> tuple[list[dict], dict]:
    """Load zones for active profile and return (zones, profile_config)."""
    # ... existing engine setup ...
    async for session in get_session(engine):
        # Find active profile
        profile_result = await session.execute(
            select(CameraProfile).where(
                CameraProfile.camera_id == camera_id,
                CameraProfile.is_active == True,
            )
        )
        profile = profile_result.scalar_one_or_none()
        if not profile:
            return [], {}

        result = await session.execute(
            select(Zone).where(
                Zone.profile_id == profile.id,
                Zone.is_enabled == True,
            )
        )
        zones = [{"id": z.id, "name": z.name, "zone_type": z.zone_type,
                   "polygon": z.polygon, "config": z.config} for z in result.scalars().all()]

    await engine.dispose()
    return zones, profile.config or {}
```

Add zone reload listener:
```python
import threading, redis as sync_redis

def start_zone_reload_listener(camera_id: int, pipeline):
    """Background thread that listens for profile switch events via Redis."""
    def _listen():
        config = load_config()
        r = sync_redis.from_url(config.redis.url)
        pubsub = r.pubsub()
        pubsub.subscribe(f"sentinel:zone-reload:{camera_id}")
        for message in pubsub.listen():
            if message["type"] != "message":
                continue
            new_zones, new_config = asyncio.run(load_zones(camera_id))
            pipeline.zones = new_zones  # Atomic reference swap
            print(f"Reloaded {len(new_zones)} zones for camera {camera_id}")

    thread = threading.Thread(target=_listen, daemon=True)
    thread.start()
```

In `main()`, call `start_zone_reload_listener(args.camera_id, pipeline)` before `pipeline.run()`.

### E10. Task 4 — Create profiles directory
Add `mkdir -p sentinel/profiles` before creating files.

### E11. Task 19 — Settings version
Also update `frontend/src/pages/Settings.tsx` where `v1.0.0` is hardcoded (around line 649).

### E12. Missing test — Cascade delete
Add to `tests/test_camera_profiles.py`:
```python
@pytest.mark.asyncio
async def test_cascade_delete_camera(db_session):
    """Deleting a camera cascades to profiles, zones; alerts get null zone_id."""
    tenant = Tenant(name="Test", slug="cascade-test")
    db_session.add(tenant)
    await db_session.flush()

    camera = Camera(tenant_id=tenant.id, name="Cam", source_type="usb", source_uri="/dev/video0")
    db_session.add(camera)
    await db_session.flush()

    profile = CameraProfile(camera_id=camera.id, name="P", template="custom", is_active=True)
    db_session.add(profile)
    await db_session.flush()

    zone = Zone(camera_id=camera.id, profile_id=profile.id, name="Z",
                zone_type="restricted", polygon=[[0,0],[1,0],[1,1],[0,1]])
    db_session.add(zone)
    await db_session.flush()

    alert = Alert(tenant_id=tenant.id, camera_id=camera.id, zone_id=zone.id,
                  alert_type="motion", severity="medium", confidence=0.9)
    db_session.add(alert)
    await db_session.commit()

    await db_session.delete(camera)
    await db_session.commit()

    # Profiles and zones should be gone
    assert (await db_session.execute(select(CameraProfile))).scalar_one_or_none() is None
    assert (await db_session.execute(select(Zone))).scalar_one_or_none() is None
    # Alert should still exist with null camera_id and zone_id
    saved_alert = (await db_session.execute(select(Alert))).scalar_one()
    assert saved_alert.camera_id is None
    assert saved_alert.zone_id is None
```

---

## File Structure

### Backend — New Files
| File | Responsibility |
|------|---------------|
| `sentinel/constants.py` | Shared `VALID_ZONE_TYPES` set |
| `sentinel/models/camera_profile.py` | CameraProfile ORM model |
| `sentinel/profiles/__init__.py` | Package init |
| `sentinel/profiles/templates.py` | PROFILE_TEMPLATES dict with 7 presets |
| `sentinel/api/profiles.py` | Profile CRUD + activate endpoints |
| `sentinel/migrations/002_camera_profiles.sql` | Migration SQL script |
| `tests/test_camera_profiles.py` | Profile model + API tests |
| `tests/test_profile_templates.py` | Template validation tests |

### Backend — Modified Files
| File | Changes |
|------|---------|
| `sentinel/models/__init__.py` | Export CameraProfile |
| `sentinel/models/zone.py` | Add `profile_id` FK, `ondelete="CASCADE"` on `camera_id` |
| `sentinel/models/alert.py` | `ondelete="SET NULL"` on both `camera_id` and `zone_id` |
| `sentinel/api/zones.py` | `profile_id` in schemas, import from constants |
| `sentinel/api/privacy.py` | Include profiles in export/delete |
| `sentinel/main.py` | Version 1.1.0, register profiles router, run migration |
| `sentinel/notifications/dispatcher.py` | Support `extra_recipients` from profile config |
| `sentinel/alert_worker.py` | Pass `profile_config` to dispatcher |
| `scripts/run_pipeline.py` | Redis pub/sub for zone reload, load profile config |

### Frontend — New Files
| File | Responsibility |
|------|---------------|
| `frontend/src/components/ZoneCanvas.tsx` | Reusable Konva canvas with rect/polygon/line tools |
| `frontend/src/components/ZoneOverlay.tsx` | Read-only zone overlay for live view |
| `frontend/src/pages/CameraSetup.tsx` | Template selection + zone drawing wizard |
| `frontend/src/pages/ProfileManager.tsx` | Profile list/switch/edit/delete |
| `frontend/src/pages/ZoneEditor.tsx` | Edit zones on existing profile |

### Frontend — Modified Files
| File | Changes |
|------|---------|
| `frontend/src/lib/api.ts` | Profile/Zone interfaces and API methods |
| `frontend/src/App.tsx` | Lazy-loaded routes for setup/profiles/editor |
| `frontend/src/pages/Settings.tsx` | "Manage Profiles" button, setup prompt modal |
| `frontend/src/pages/LiveView.tsx` | Zone overlay, profile badge, quick-switch, unconfigured banner |
| `frontend/package.json` | Add konva + react-konva, version 1.1.0 |

---

## Chunk 1: Backend Data Layer

### Task 1: Create shared constants

**Files:**
- Create: `sentinel/constants.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_constants.py
from sentinel.constants import VALID_ZONE_TYPES

def test_valid_zone_types_contains_all_types():
    expected = {"restricted", "parking_spot", "entry_line", "merchandise",
                "checkout", "property", "exit_zone", "weapons_scan"}
    assert VALID_ZONE_TYPES == expected

def test_valid_zone_types_is_frozenset():
    assert isinstance(VALID_ZONE_TYPES, frozenset)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd . && python -m pytest tests/test_constants.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'sentinel.constants'`

- [ ] **Step 3: Write minimal implementation**

```python
# sentinel/constants.py
"""Shared constants for Sentinel."""

VALID_ZONE_TYPES = frozenset({
    "restricted",
    "parking_spot",
    "entry_line",
    "merchandise",
    "checkout",
    "property",
    "exit_zone",
    "weapons_scan",
})
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd . && python -m pytest tests/test_constants.py -v`
Expected: PASS

- [ ] **Step 5: Update zones API to import from constants**

Modify `sentinel/api/zones.py` line 18 — replace the local `VALID_ZONE_TYPES` set with an import:

```python
# Remove this line:
VALID_ZONE_TYPES = {"restricted", "parking_spot", "entry_line", "merchandise", "checkout", "property"}

# Add this import at the top:
from sentinel.constants import VALID_ZONE_TYPES
```

- [ ] **Step 6: Run existing zone tests to verify no regression**

Run: `cd . && python -m pytest tests/ -v`
Expected: All 127+ tests PASS

- [ ] **Step 7: Commit**

```bash
git add sentinel/constants.py tests/test_constants.py sentinel/api/zones.py
git commit -m "feat: extract VALID_ZONE_TYPES to shared constants, add exit_zone and weapons_scan types"
```

---

### Task 2: Create CameraProfile model

**Files:**
- Create: `sentinel/models/camera_profile.py`
- Modify: `sentinel/models/__init__.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_camera_profiles.py
import pytest
from datetime import datetime, timezone
from sqlalchemy import select
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile


@pytest.fixture
async def db_session():
    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async for session in get_session(engine):
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_create_camera_profile(db_session):
    tenant = Tenant(name="Test Co", slug="test-co")
    db_session.add(tenant)
    await db_session.flush()

    camera = Camera(
        tenant_id=tenant.id, name="Front Door",
        source_type="rtsp", source_uri="rtsp://10.0.0.1/stream"
    )
    db_session.add(camera)
    await db_session.flush()

    profile = CameraProfile(
        camera_id=camera.id,
        name="Foot Traffic",
        template="foot_traffic",
        is_active=True,
        config={"severity": "medium"},
    )
    db_session.add(profile)
    await db_session.commit()

    result = await db_session.execute(
        select(CameraProfile).where(CameraProfile.camera_id == camera.id)
    )
    saved = result.scalar_one()
    assert saved.name == "Foot Traffic"
    assert saved.template == "foot_traffic"
    assert saved.is_active is True
    assert saved.config == {"severity": "medium"}
    assert isinstance(saved.created_at, datetime)
    assert isinstance(saved.updated_at, datetime)


@pytest.mark.asyncio
async def test_profile_defaults(db_session):
    tenant = Tenant(name="Test Co", slug="test-co-2")
    db_session.add(tenant)
    await db_session.flush()

    camera = Camera(
        tenant_id=tenant.id, name="Back Door",
        source_type="usb", source_uri="/dev/video0"
    )
    db_session.add(camera)
    await db_session.flush()

    profile = CameraProfile(
        camera_id=camera.id, name="Default", template="custom"
    )
    db_session.add(profile)
    await db_session.commit()

    result = await db_session.execute(select(CameraProfile))
    saved = result.scalar_one()
    assert saved.is_active is False
    assert saved.config is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd . && python -m pytest tests/test_camera_profiles.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'sentinel.models.camera_profile'`

- [ ] **Step 3: Write the CameraProfile model**

```python
# sentinel/models/camera_profile.py
"""CameraProfile model — groups zones under named detection configurations."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class CameraProfile(Base):
    __tablename__ = "camera_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    template: Mapped[str] = mapped_column(String(50), nullable=False)
    is_active: Mapped[bool] = mapped_column(default=False)
    config: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
```

- [ ] **Step 4: Export from models `__init__.py`**

Add to `sentinel/models/__init__.py` imports:
```python
from sentinel.models.camera_profile import CameraProfile
```

And add `CameraProfile` to `__all__` list.

- [ ] **Step 5: Run test to verify it passes**

Run: `cd . && python -m pytest tests/test_camera_profiles.py -v`
Expected: PASS

- [ ] **Step 6: Run full test suite**

Run: `cd . && python -m pytest tests/ -v`
Expected: All tests PASS

- [ ] **Step 7: Commit**

```bash
git add sentinel/models/camera_profile.py sentinel/models/__init__.py tests/test_camera_profiles.py
git commit -m "feat: add CameraProfile model with timestamps and JSON config"
```

---

### Task 3: Update Zone and Alert models

**Files:**
- Modify: `sentinel/models/zone.py`
- Modify: `sentinel/models/alert.py`

- [ ] **Step 1: Write failing tests for Zone profile_id**

Add to `tests/test_camera_profiles.py`:

```python
from sentinel.models.zone import Zone


@pytest.mark.asyncio
async def test_zone_with_profile_id(db_session):
    tenant = Tenant(name="Test Co", slug="test-co-3")
    db_session.add(tenant)
    await db_session.flush()

    camera = Camera(
        tenant_id=tenant.id, name="Entrance",
        source_type="rtsp", source_uri="rtsp://10.0.0.1/stream"
    )
    db_session.add(camera)
    await db_session.flush()

    profile = CameraProfile(
        camera_id=camera.id, name="Foot Traffic",
        template="foot_traffic", is_active=True
    )
    db_session.add(profile)
    await db_session.flush()

    zone = Zone(
        camera_id=camera.id,
        profile_id=profile.id,
        name="Main Door",
        zone_type="entry_line",
        polygon=[[0.2, 0.5], [0.8, 0.5]],
    )
    db_session.add(zone)
    await db_session.commit()

    result = await db_session.execute(
        select(Zone).where(Zone.profile_id == profile.id)
    )
    saved = result.scalar_one()
    assert saved.name == "Main Door"
    assert saved.profile_id == profile.id
    assert saved.camera_id == camera.id


@pytest.mark.asyncio
async def test_zone_profile_id_nullable(db_session):
    """Pre-migration zones can have null profile_id."""
    tenant = Tenant(name="Test Co", slug="test-co-4")
    db_session.add(tenant)
    await db_session.flush()

    camera = Camera(
        tenant_id=tenant.id, name="Lobby",
        source_type="usb", source_uri="/dev/video0"
    )
    db_session.add(camera)
    await db_session.flush()

    zone = Zone(
        camera_id=camera.id,
        name="Legacy Zone",
        zone_type="restricted",
        polygon=[[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]],
    )
    db_session.add(zone)
    await db_session.commit()

    result = await db_session.execute(select(Zone))
    saved = result.scalar_one()
    assert saved.profile_id is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd . && python -m pytest tests/test_camera_profiles.py::test_zone_with_profile_id -v`
Expected: FAIL — Zone has no attribute `profile_id`

- [ ] **Step 3: Add profile_id to Zone model**

In `sentinel/models/zone.py`, add after the `camera_id` column:

```python
profile_id: Mapped[int | None] = mapped_column(
    Integer, ForeignKey("camera_profiles.id", ondelete="CASCADE"),
    nullable=True, default=None
)
```

Also update `camera_id` FK to add cascade:

```python
camera_id: Mapped[int] = mapped_column(
    Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
)
```

- [ ] **Step 4: Update Alert model FKs**

In `sentinel/models/alert.py`, change `camera_id` and `zone_id`:

```python
camera_id: Mapped[int | None] = mapped_column(
    Integer, ForeignKey("cameras.id", ondelete="SET NULL"), nullable=True
)
zone_id: Mapped[int | None] = mapped_column(
    Integer, ForeignKey("zones.id", ondelete="SET NULL"), nullable=True, default=None
)
```

- [ ] **Step 5: Run tests to verify**

Run: `cd . && python -m pytest tests/test_camera_profiles.py -v`
Expected: All PASS

- [ ] **Step 6: Run full test suite for regressions**

Run: `cd . && python -m pytest tests/ -v`
Expected: All 127+ tests PASS. Some existing tests may need updating if they create `Alert` objects with `camera_id` as required — since it's now nullable, existing tests should still work (non-null values are still valid for a nullable column).

- [ ] **Step 7: Commit**

```bash
git add sentinel/models/zone.py sentinel/models/alert.py tests/test_camera_profiles.py
git commit -m "feat: add profile_id FK to Zone, update Alert FKs with cascade behavior"
```

---

### Task 4: Create profile templates

**Files:**
- Create: `sentinel/profiles/__init__.py`
- Create: `sentinel/profiles/templates.py`
- Create: `tests/test_profile_templates.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_profile_templates.py
from sentinel.profiles.templates import PROFILE_TEMPLATES, ProfileTemplate
from sentinel.constants import VALID_ZONE_TYPES


def test_all_templates_present():
    expected_keys = {
        "foot_traffic", "restricted_area", "merchandise_watch",
        "parking", "property_boundary", "anti_theft", "weapons_scan",
    }
    assert set(PROFILE_TEMPLATES.keys()) == expected_keys


def test_template_structure():
    for key, tmpl in PROFILE_TEMPLATES.items():
        assert isinstance(tmpl, ProfileTemplate), f"{key} is not a ProfileTemplate"
        assert tmpl.display_name, f"{key} missing display_name"
        assert tmpl.drawing_tool in ("line", "rectangle_polygon"), f"{key} invalid drawing_tool"
        assert tmpl.min_zones >= 1, f"{key} min_zones must be >= 1"
        assert tmpl.max_zones >= tmpl.min_zones, f"{key} max_zones < min_zones"
        for zt in tmpl.zone_types:
            assert zt in VALID_ZONE_TYPES, f"{key} has invalid zone_type: {zt}"


def test_foot_traffic_uses_line_tool():
    tmpl = PROFILE_TEMPLATES["foot_traffic"]
    assert tmpl.drawing_tool == "line"
    assert "entry_line" in tmpl.zone_types


def test_weapons_scan_has_extra_recipients():
    tmpl = PROFILE_TEMPLATES["weapons_scan"]
    assert tmpl.default_config["severity"] == "critical"
    assert len(tmpl.default_config["extra_recipients"]) > 0
    assert tmpl.default_config["extra_recipients"][0]["address"] == "support@horizonsvc.com"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd . && python -m pytest tests/test_profile_templates.py -v`
Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: Write the templates module**

```python
# sentinel/profiles/__init__.py
```

```python
# sentinel/profiles/templates.py
"""Built-in camera profile templates for zone detection modes."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ProfileTemplate:
    display_name: str
    description: str
    drawing_tool: str  # "line" or "rectangle_polygon"
    zone_types: list[str]
    min_zones: int
    max_zones: int
    default_config: dict = field(default_factory=dict)
    drawing_instructions: str = ""


PROFILE_TEMPLATES: dict[str, ProfileTemplate] = {
    "foot_traffic": ProfileTemplate(
        display_name="Foot Traffic",
        description="Count people entering and exiting through doorways.",
        drawing_tool="line",
        zone_types=["entry_line"],
        min_zones=1,
        max_zones=4,
        default_config={"severity": "info", "summary_interval_hours": 1},
        drawing_instructions="Tap two points across the doorway to create a counting line.",
    ),
    "restricted_area": ProfileTemplate(
        display_name="Restricted Area",
        description="Get alerted when anyone enters a restricted zone.",
        drawing_tool="rectangle_polygon",
        zone_types=["restricted"],
        min_zones=1,
        max_zones=3,
        default_config={"severity": "high"},
        drawing_instructions="Draw a rectangle over the restricted area. Use Advanced mode for irregular shapes.",
    ),
    "merchandise_watch": ProfileTemplate(
        display_name="Merchandise Watch",
        description="Monitor areas for loitering near high-value merchandise.",
        drawing_tool="rectangle_polygon",
        zone_types=["merchandise"],
        min_zones=1,
        max_zones=5,
        default_config={"severity": "medium", "loiter_threshold_s": 30},
        drawing_instructions="Outline the merchandise display area you want to monitor.",
    ),
    "parking": ProfileTemplate(
        display_name="Parking",
        description="Track parking spot occupancy in real time.",
        drawing_tool="rectangle_polygon",
        zone_types=["parking_spot"],
        min_zones=1,
        max_zones=50,
        default_config={"severity": "low"},
        drawing_instructions="Draw a rectangle over each parking spot.",
    ),
    "property_boundary": ProfileTemplate(
        display_name="Property Boundary",
        description="Detect after-hours motion within your property perimeter.",
        drawing_tool="rectangle_polygon",
        zone_types=["property"],
        min_zones=1,
        max_zones=2,
        default_config={"severity": "high", "active_hours": "outside_business"},
        drawing_instructions="Outline the property boundary you want to monitor after hours.",
    ),
    "anti_theft": ProfileTemplate(
        display_name="Anti-Theft",
        description="Alert when someone exits without passing through checkout.",
        drawing_tool="rectangle_polygon",
        zone_types=["checkout", "exit_zone"],
        min_zones=2,
        max_zones=4,
        default_config={"severity": "high"},
        drawing_instructions="First, outline the checkout/POS area. Then outline each exit door.",
    ),
    "weapons_scan": ProfileTemplate(
        display_name="Weapons Scan",
        description="Critical alert on weapon detection. Notifies owner and Horizon support.",
        drawing_tool="rectangle_polygon",
        zone_types=["weapons_scan"],
        min_zones=1,
        max_zones=3,
        default_config={
            "severity": "critical",
            "extra_recipients": [
                {"channel": "email", "address": "support@horizonsvc.com"}
            ],
            "immediate_dispatch": True,
        },
        drawing_instructions="Draw a rectangle over the area to scan for weapons.",
    ),
}
```

- [ ] **Step 4: Run tests to verify**

Run: `cd . && python -m pytest tests/test_profile_templates.py -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
git add sentinel/profiles/__init__.py sentinel/profiles/templates.py tests/test_profile_templates.py
git commit -m "feat: add 7 profile templates with zone type validation and drawing config"
```

---

### Task 5: Create migration script

**Files:**
- Create: `sentinel/migrations/002_camera_profiles.sql`

- [ ] **Step 1: Create the migrations directory**

```bash
mkdir -p sentinel/migrations
```

- [ ] **Step 2: Write the migration SQL**

The migration must match the actual table schemas exactly. Reference `sentinel/models/alert.py` for the alerts table columns.

```sql
-- sentinel/migrations/002_camera_profiles.sql
-- Migration: Add camera_profiles table and update zone/alert FKs
-- Version: 1.1.0

PRAGMA foreign_keys = OFF;

-- 1. Create camera_profiles table
CREATE TABLE IF NOT EXISTS camera_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id INTEGER NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    template TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 0,
    config TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_one_active_profile_per_camera
ON camera_profiles (camera_id) WHERE is_active = 1;

-- 2. Add profile_id to zones (nullable for backfill)
ALTER TABLE zones ADD COLUMN profile_id INTEGER REFERENCES camera_profiles(id) ON DELETE CASCADE;

-- 3. Backfill: create "Default" profile for each camera that has zones
INSERT INTO camera_profiles (camera_id, name, template, is_active)
SELECT DISTINCT camera_id, 'Default', 'custom', 1
FROM zones;

-- 4. Link existing zones to their camera's default profile
UPDATE zones SET profile_id = (
    SELECT cp.id FROM camera_profiles cp
    WHERE cp.camera_id = zones.camera_id AND cp.is_active = 1
);

-- 5. Rebuild alerts table to add ON DELETE SET NULL to both FKs
CREATE TABLE IF NOT EXISTS alerts_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    camera_id INTEGER REFERENCES cameras(id) ON DELETE SET NULL,
    zone_id INTEGER REFERENCES zones(id) ON DELETE SET NULL,
    alert_type TEXT NOT NULL,
    severity TEXT NOT NULL,
    confidence REAL NOT NULL,
    bbox TEXT,
    metadata TEXT,
    status TEXT DEFAULT 'new',
    reviewed_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

INSERT INTO alerts_new (id, tenant_id, camera_id, zone_id, alert_type, severity,
    confidence, bbox, metadata, status, reviewed_by, created_at)
SELECT id, tenant_id, camera_id, zone_id, alert_type, severity,
    confidence, bbox, metadata, status, reviewed_by, created_at
FROM alerts;

DROP TABLE IF EXISTS alerts;
ALTER TABLE alerts_new RENAME TO alerts;
CREATE INDEX IF NOT EXISTS ix_alerts_created_at ON alerts(created_at);

-- 6. Rebuild zones table to add ON DELETE CASCADE to camera_id FK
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
SELECT id, camera_id, name, zone_type, polygon, config, is_enabled, profile_id
FROM zones;

DROP TABLE IF EXISTS zones;
ALTER TABLE zones_new RENAME TO zones;

-- 7. Re-run backfill for zones that lost profile_id in rebuild
UPDATE zones SET profile_id = (
    SELECT cp.id FROM camera_profiles cp
    WHERE cp.camera_id = zones.camera_id AND cp.is_active = 1
) WHERE profile_id IS NULL AND camera_id IN (SELECT camera_id FROM camera_profiles);

PRAGMA foreign_keys = ON;
```

- [ ] **Step 3: Write a migration test**

```python
# tests/test_migration.py
import aiosqlite
import pytest


@pytest.mark.asyncio
async def test_migration_002_runs_cleanly():
    """Test that migration SQL executes on a fresh database with existing data."""
    async with aiosqlite.connect(":memory:") as db:
        # Create prerequisite tables matching production schema
        await db.executescript("""
            CREATE TABLE tenants (id INTEGER PRIMARY KEY, name TEXT, slug TEXT UNIQUE);
            CREATE TABLE users (id INTEGER PRIMARY KEY, tenant_id INTEGER REFERENCES tenants(id),
                email TEXT UNIQUE, password_hash TEXT, role TEXT, is_active INTEGER DEFAULT 1,
                notification_prefs TEXT);
            CREATE TABLE cameras (id INTEGER PRIMARY KEY, tenant_id INTEGER REFERENCES tenants(id),
                name TEXT, source_type TEXT, source_uri TEXT, resolution TEXT DEFAULT '1920x1080',
                fps INTEGER DEFAULT 30, is_enabled INTEGER DEFAULT 1, is_online INTEGER DEFAULT 0,
                last_seen_at TEXT, config TEXT);
            CREATE TABLE zones (id INTEGER PRIMARY KEY, camera_id INTEGER REFERENCES cameras(id),
                name TEXT, zone_type TEXT, polygon TEXT, config TEXT, is_enabled INTEGER DEFAULT 1);
            CREATE TABLE alerts (id INTEGER PRIMARY KEY, tenant_id INTEGER REFERENCES tenants(id),
                camera_id INTEGER NOT NULL REFERENCES cameras(id),
                zone_id INTEGER REFERENCES zones(id),
                alert_type TEXT NOT NULL, severity TEXT NOT NULL, confidence REAL NOT NULL,
                bbox TEXT, metadata TEXT, status TEXT DEFAULT 'new',
                reviewed_by INTEGER REFERENCES users(id),
                created_at TEXT NOT NULL DEFAULT (datetime('now')));
            CREATE INDEX ix_alerts_created_at ON alerts(created_at);

            -- Insert test data
            INSERT INTO tenants VALUES (1, 'Test', 'test');
            INSERT INTO cameras VALUES (1, 1, 'Cam1', 'rtsp', 'rtsp://x', '1920x1080', 30, 1, 0, NULL, NULL);
            INSERT INTO zones VALUES (1, 1, 'Door', 'entry_line', '[[0.2,0.5],[0.8,0.5]]', NULL, 1);
            INSERT INTO alerts (id, tenant_id, camera_id, zone_id, alert_type, severity, confidence)
                VALUES (1, 1, 1, 1, 'motion', 'medium', 0.85);
        """)

        # Run migration
        migration_path = "sentinel/migrations/002_camera_profiles.sql"
        with open(migration_path) as f:
            migration_sql = f.read()
        await db.executescript(migration_sql)

        # Verify camera_profiles table exists with backfilled data
        async with db.execute("SELECT * FROM camera_profiles") as cursor:
            rows = await cursor.fetchall()
            assert len(rows) == 1
            assert rows[0][1] == 1  # camera_id
            assert rows[0][2] == "Default"  # name

        # Verify zones got profile_id backfilled
        async with db.execute("SELECT profile_id FROM zones WHERE id = 1") as cursor:
            row = await cursor.fetchone()
            assert row[0] is not None

        # Verify alerts table still has data
        async with db.execute("SELECT * FROM alerts WHERE id = 1") as cursor:
            row = await cursor.fetchone()
            assert row is not None
            assert row[2] == 1  # camera_id preserved
```

- [ ] **Step 4: Run migration test**

Run: `cd . && python -m pytest tests/test_migration.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add sentinel/migrations/002_camera_profiles.sql tests/test_migration.py
git commit -m "feat: add migration script for camera_profiles table and FK updates"
```

---

## Chunk 2: Backend API Layer

### Task 6: Create profiles API

**Files:**
- Create: `sentinel/api/profiles.py`
- Modify: `sentinel/main.py`

- [ ] **Step 1: Write failing tests for profile CRUD**

```python
# tests/test_profiles_api.py
import pytest
from unittest.mock import AsyncMock, patch
from httpx import ASGITransport, AsyncClient
from sentinel.main import app
from sentinel.models.base import Base, get_engine, get_session


@pytest.fixture
async def client():
    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async def override_session():
        async for s in get_session(engine):
            yield s

    # Create test tenant, user, camera via direct DB
    async for session in override_session():
        from sentinel.models.tenant import Tenant
        from sentinel.models.camera import Camera
        from sentinel.models.user import User

        tenant = Tenant(name="Test", slug="test")
        session.add(tenant)
        await session.flush()
        user = User(
            tenant_id=tenant.id, email="test@test.com",
            password_hash="$2b$12$test", role="owner"
        )
        session.add(user)
        camera = Camera(
            tenant_id=tenant.id, name="Cam1",
            source_type="rtsp", source_uri="rtsp://10.0.0.1/stream"
        )
        session.add(camera)
        await session.commit()

    mock_user = AsyncMock()
    mock_user.id = 1
    mock_user.tenant_id = 1
    mock_user.role = "owner"

    with patch("sentinel.api.profiles.get_current_user", return_value=mock_user), \
         patch("sentinel.api.profiles.require_write_access", return_value=mock_user):
        app.dependency_overrides[get_session] = override_session
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
        app.dependency_overrides.clear()

    await engine.dispose()


@pytest.mark.asyncio
async def test_create_profile(client):
    resp = await client.post("/api/cameras/1/profiles", json={
        "template": "foot_traffic"
    })
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "Foot Traffic"
    assert data["template"] == "foot_traffic"
    assert data["is_active"] is False
    assert data["camera_id"] == 1


@pytest.mark.asyncio
async def test_create_profile_custom_name(client):
    resp = await client.post("/api/cameras/1/profiles", json={
        "template": "restricted_area",
        "name": "Server Room"
    })
    assert resp.status_code == 201
    assert resp.json()["name"] == "Server Room"


@pytest.mark.asyncio
async def test_create_profile_invalid_template(client):
    resp = await client.post("/api/cameras/1/profiles", json={
        "template": "nonexistent"
    })
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_list_profiles(client):
    await client.post("/api/cameras/1/profiles", json={"template": "foot_traffic"})
    await client.post("/api/cameras/1/profiles", json={"template": "parking"})

    resp = await client.get("/api/cameras/1/profiles")
    assert resp.status_code == 200
    assert len(resp.json()) == 2


@pytest.mark.asyncio
async def test_activate_profile(client):
    create_resp = await client.post("/api/cameras/1/profiles", json={"template": "foot_traffic"})
    profile_id = create_resp.json()["id"]

    resp = await client.post(f"/api/profiles/{profile_id}/activate")
    assert resp.status_code == 200
    assert resp.json()["is_active"] is True


@pytest.mark.asyncio
async def test_delete_last_profile_rejected(client):
    create_resp = await client.post("/api/cameras/1/profiles", json={"template": "foot_traffic"})
    profile_id = create_resp.json()["id"]

    resp = await client.delete(f"/api/profiles/{profile_id}")
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_max_profiles_enforced(client):
    for i in range(10):
        resp = await client.post("/api/cameras/1/profiles", json={
            "template": "foot_traffic", "name": f"Profile {i}"
        })
        assert resp.status_code == 201

    resp = await client.post("/api/cameras/1/profiles", json={
        "template": "foot_traffic", "name": "Profile 11"
    })
    assert resp.status_code == 409
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd . && python -m pytest tests/test_profiles_api.py -v`
Expected: FAIL — import errors (profiles module doesn't exist)

- [ ] **Step 3: Write the profiles API**

```python
# sentinel/api/profiles.py
"""Camera profile CRUD and activation endpoints."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, require_write_access
from sentinel.models.base import get_session
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.zone import Zone
from sentinel.profiles.templates import PROFILE_TEMPLATES

router = APIRouter(prefix="/api", tags=["profiles"])


class ProfileCreate(BaseModel):
    template: str
    name: str | None = None


class ProfileUpdate(BaseModel):
    name: str | None = None
    config: dict | None = None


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


async def _get_camera_for_tenant(
    camera_id: int, tenant_id: int, session: AsyncSession
) -> Camera:
    result = await session.execute(
        select(Camera).where(Camera.id == camera_id, Camera.tenant_id == tenant_id)
    )
    camera = result.scalar_one_or_none()
    if not camera:
        raise HTTPException(404, "Camera not found")
    return camera


async def _profile_to_response(profile: CameraProfile, session: AsyncSession) -> dict:
    count_result = await session.execute(
        select(func.count()).where(Zone.profile_id == profile.id)
    )
    zone_count = count_result.scalar() or 0
    return ProfileResponse(
        id=profile.id,
        camera_id=profile.camera_id,
        name=profile.name,
        template=profile.template,
        is_active=profile.is_active,
        config=profile.config,
        zone_count=zone_count,
        created_at=profile.created_at.isoformat(),
        updated_at=profile.updated_at.isoformat(),
    ).model_dump()


@router.post("/cameras/{camera_id}/profiles", status_code=201)
async def create_profile(
    camera_id: int,
    body: ProfileCreate,
    user=Depends(require_write_access),
    session: AsyncSession = Depends(get_session),
):
    await _get_camera_for_tenant(camera_id, user.tenant_id, session)

    if body.template not in PROFILE_TEMPLATES:
        raise HTTPException(400, f"Unknown template: {body.template}")

    # Enforce max 10 profiles per camera
    count_result = await session.execute(
        select(func.count()).where(CameraProfile.camera_id == camera_id)
    )
    if (count_result.scalar() or 0) >= 10:
        raise HTTPException(409, "Maximum 10 profiles per camera")

    tmpl = PROFILE_TEMPLATES[body.template]
    profile = CameraProfile(
        camera_id=camera_id,
        name=body.name or tmpl.display_name,
        template=body.template,
        config=dict(tmpl.default_config),
    )
    session.add(profile)
    await session.commit()
    await session.refresh(profile)

    return await _profile_to_response(profile, session)


@router.get("/cameras/{camera_id}/profiles")
async def list_profiles(
    camera_id: int,
    user=Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    await _get_camera_for_tenant(camera_id, user.tenant_id, session)

    result = await session.execute(
        select(CameraProfile).where(CameraProfile.camera_id == camera_id)
    )
    profiles = result.scalars().all()
    return [await _profile_to_response(p, session) for p in profiles]


@router.patch("/profiles/{profile_id}")
async def update_profile(
    profile_id: int,
    body: ProfileUpdate,
    user=Depends(require_write_access),
    session: AsyncSession = Depends(get_session),
):
    result = await session.execute(
        select(CameraProfile).where(CameraProfile.id == profile_id)
    )
    profile = result.scalar_one_or_none()
    if not profile:
        raise HTTPException(404, "Profile not found")

    await _get_camera_for_tenant(profile.camera_id, user.tenant_id, session)

    if body.name is not None:
        profile.name = body.name
    if body.config is not None:
        profile.config = body.config
    profile.updated_at = datetime.now(timezone.utc)

    await session.commit()
    await session.refresh(profile)
    return await _profile_to_response(profile, session)


@router.post("/profiles/{profile_id}/activate")
async def activate_profile(
    profile_id: int,
    user=Depends(require_write_access),
    session: AsyncSession = Depends(get_session),
):
    result = await session.execute(
        select(CameraProfile).where(CameraProfile.id == profile_id)
    )
    profile = result.scalar_one_or_none()
    if not profile:
        raise HTTPException(404, "Profile not found")

    await _get_camera_for_tenant(profile.camera_id, user.tenant_id, session)

    # Deactivate current active profile for this camera
    await session.execute(
        update(CameraProfile)
        .where(CameraProfile.camera_id == profile.camera_id, CameraProfile.is_active == True)
        .values(is_active=False, updated_at=datetime.now(timezone.utc))
    )

    # Activate the requested profile
    profile.is_active = True
    profile.updated_at = datetime.now(timezone.utc)

    await session.commit()
    await session.refresh(profile)

    # Publish zone reload to Redis for the inference pipeline
    try:
        from sentinel.models.base import get_engine
        import redis.asyncio as aioredis
        r = aioredis.from_url("redis://localhost:6379")
        await r.publish(f"sentinel:zone-reload:{profile.camera_id}", str(profile.id))
        await r.aclose()
    except Exception:
        pass  # Redis unavailable should not block profile activation

    return await _profile_to_response(profile, session)


@router.delete("/profiles/{profile_id}", status_code=204)
async def delete_profile(
    profile_id: int,
    user=Depends(require_write_access),
    session: AsyncSession = Depends(get_session),
):
    result = await session.execute(
        select(CameraProfile).where(CameraProfile.id == profile_id)
    )
    profile = result.scalar_one_or_none()
    if not profile:
        raise HTTPException(404, "Profile not found")

    await _get_camera_for_tenant(profile.camera_id, user.tenant_id, session)

    # Cannot delete the last profile
    count_result = await session.execute(
        select(func.count()).where(CameraProfile.camera_id == profile.camera_id)
    )
    if (count_result.scalar() or 0) <= 1:
        raise HTTPException(409, "Cannot delete the last profile for a camera")

    await session.delete(profile)
    await session.commit()
```

- [ ] **Step 4: Register the profiles router in main.py**

In `sentinel/main.py`, add import and registration:

```python
from sentinel.api.profiles import router as profiles_router
# ... in the router registration section:
app.include_router(profiles_router)
```

- [ ] **Step 5: Run tests to verify**

Run: `cd . && python -m pytest tests/test_profiles_api.py -v`
Expected: All PASS

- [ ] **Step 6: Run full test suite**

Run: `cd . && python -m pytest tests/ -v`
Expected: All tests PASS

- [ ] **Step 7: Commit**

```bash
git add sentinel/api/profiles.py sentinel/main.py tests/test_profiles_api.py
git commit -m "feat: add profiles API with CRUD, activation, and max-10 enforcement"
```

---

### Task 7: Update zone endpoints for profile_id

**Files:**
- Modify: `sentinel/api/zones.py`

- [ ] **Step 1: Write failing tests for profile_id in zone creation**

```python
# tests/test_zones_profile.py
import pytest
from unittest.mock import AsyncMock, patch
from httpx import ASGITransport, AsyncClient
from sentinel.main import app
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile


@pytest.fixture
async def client():
    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async def override_session():
        async for s in get_session(engine):
            yield s

    async for session in override_session():
        tenant = Tenant(name="Test", slug="test")
        session.add(tenant)
        await session.flush()
        camera = Camera(
            tenant_id=tenant.id, name="Cam1",
            source_type="rtsp", source_uri="rtsp://10.0.0.1/stream"
        )
        session.add(camera)
        await session.flush()
        profile = CameraProfile(
            camera_id=camera.id, name="Foot Traffic",
            template="foot_traffic", is_active=True
        )
        session.add(profile)
        await session.commit()

    mock_user = AsyncMock()
    mock_user.id = 1
    mock_user.tenant_id = 1
    mock_user.role = "owner"

    with patch("sentinel.api.zones.get_current_user", return_value=mock_user), \
         patch("sentinel.api.zones.require_write_access", return_value=mock_user):
        app.dependency_overrides[get_session] = override_session
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
        app.dependency_overrides.clear()

    await engine.dispose()


@pytest.mark.asyncio
async def test_create_zone_with_profile_id(client):
    resp = await client.post("/api/zones", json={
        "profile_id": 1,
        "camera_id": 1,
        "name": "Main Door",
        "zone_type": "entry_line",
        "polygon": [[0.2, 0.5], [0.8, 0.5]]
    })
    assert resp.status_code == 201
    data = resp.json()
    assert data["profile_id"] == 1
    assert data["camera_id"] == 1


@pytest.mark.asyncio
async def test_create_zone_auto_populates_camera_id(client):
    resp = await client.post("/api/zones", json={
        "profile_id": 1,
        "name": "Side Door",
        "zone_type": "entry_line",
        "polygon": [[0.1, 0.3], [0.9, 0.3]]
    })
    assert resp.status_code == 201
    assert resp.json()["camera_id"] == 1


@pytest.mark.asyncio
async def test_list_zones_filter_by_profile(client):
    await client.post("/api/zones", json={
        "profile_id": 1, "camera_id": 1,
        "name": "Z1", "zone_type": "entry_line",
        "polygon": [[0.2, 0.5], [0.8, 0.5]]
    })

    resp = await client.get("/api/zones", params={"profile_id": 1})
    assert resp.status_code == 200
    assert len(resp.json()) == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd . && python -m pytest tests/test_zones_profile.py -v`
Expected: FAIL — `profile_id` not recognized in ZoneCreate

- [ ] **Step 3: Update ZoneCreate and ZoneResponse schemas**

In `sentinel/api/zones.py`:

1. Replace the local `VALID_ZONE_TYPES` import with `from sentinel.constants import VALID_ZONE_TYPES`
2. Add `profile_id: int` to `ZoneCreate` schema
3. Make `camera_id` optional in `ZoneCreate` (auto-populate from profile)
4. Add `profile_id` to `ZoneResponse`
5. Add `profile_id` query param to the list endpoint
6. In the create endpoint, look up the profile to auto-populate `camera_id` if not provided

- [ ] **Step 4: Run tests**

Run: `cd . && python -m pytest tests/test_zones_profile.py tests/test_zones.py -v`
Expected: All PASS

- [ ] **Step 5: Run full test suite**

Run: `cd . && python -m pytest tests/ -v`
Expected: All PASS

- [ ] **Step 6: Commit**

```bash
git add sentinel/api/zones.py tests/test_zones_profile.py
git commit -m "feat: add profile_id to zone CRUD, auto-populate camera_id from profile"
```

---

### Task 8: Update privacy endpoints and notification dispatcher

**Files:**
- Modify: `sentinel/api/privacy.py`
- Modify: `sentinel/notifications/dispatcher.py`
- Modify: `sentinel/alert_worker.py`

- [ ] **Step 1: Update privacy.py**

Add CameraProfile to the data export query and delete-all cascade:
- In the export endpoint, add a section that queries `CameraProfile` for each camera and includes in response
- In delete-all, delete CameraProfiles for tenant cameras (zones cascade-delete via FK)

- [ ] **Step 2: Update notification dispatcher for extra_recipients**

In `sentinel/notifications/dispatcher.py`, add a method or modify the dispatch flow to check for `profile_config.get("extra_recipients", [])` and send to those addresses using the existing email channel handler.

- [ ] **Step 3: Update alert_worker.py**

In `sentinel/alert_worker.py`, update `dispatch_notifications()` to accept and pass through `profile_config` from the alert data payload.

- [ ] **Step 4: Run full test suite**

Run: `cd . && python -m pytest tests/ -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
git add sentinel/api/privacy.py sentinel/notifications/dispatcher.py sentinel/alert_worker.py
git commit -m "feat: update privacy export for profiles, add extra_recipients to notifications"
```

---

### Task 9: Update pipeline for Redis zone reload

**Files:**
- Modify: `scripts/run_pipeline.py`

- [ ] **Step 1: Update `load_zones()` to include profile_config**

Modify the query in `load_zones()` (line 27-52) to:
1. Join `Zone` with `CameraProfile` where `CameraProfile.is_active == True`
2. Filter `Zone.profile_id == active_profile.id` AND `Zone.is_enabled == True`
3. Include `profile.config` in the returned zone dicts as `profile_config`

- [ ] **Step 2: Add Redis subscriber for zone reload**

Add a background thread that subscribes to `sentinel:zone-reload:{camera_id}` and re-calls `load_zones()` when a message arrives, atomically swapping `self.zones`.

- [ ] **Step 3: Test manually**

Start the pipeline, switch a profile via API, verify zones reload within ~1 second.

- [ ] **Step 4: Commit**

```bash
git add scripts/run_pipeline.py
git commit -m "feat: add Redis pub/sub zone reload on profile switch"
```

---

## Chunk 3: Frontend Foundation

### Task 10: Install Konva.js and add API client methods

**Files:**
- Modify: `frontend/package.json`
- Modify: `frontend/src/lib/api.ts`

- [ ] **Step 1: Install dependencies**

```bash
cd ./frontend && npm install konva react-konva
```

- [ ] **Step 2: Add TypeScript interfaces and API methods**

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

- [ ] **Step 3: Verify TypeScript compiles**

Run: `cd ./frontend && npx tsc -b --noEmit`
Expected: Zero errors

- [ ] **Step 4: Commit**

```bash
git add frontend/package.json frontend/package-lock.json frontend/src/lib/api.ts
git commit -m "feat: install konva + react-konva, add profile/zone API client"
```

---

### Task 11: Add frontend routes

**Files:**
- Modify: `frontend/src/App.tsx`
- Create: `frontend/src/pages/CameraSetup.tsx` (placeholder)
- Create: `frontend/src/pages/ProfileManager.tsx` (placeholder)
- Create: `frontend/src/pages/ZoneEditor.tsx` (placeholder)

- [ ] **Step 1: Create placeholder pages**

Each page should be a minimal functional component that renders a heading and imports correctly. These will be filled in during later tasks.

```tsx
// frontend/src/pages/CameraSetup.tsx
import { useParams } from "react-router-dom";

export default function CameraSetup() {
  const { id } = useParams<{ id: string }>();
  return <div className="p-6"><h1 className="text-2xl font-bold">Camera Setup — Camera {id}</h1></div>;
}
```

```tsx
// frontend/src/pages/ProfileManager.tsx
import { useParams } from "react-router-dom";

export default function ProfileManager() {
  const { id } = useParams<{ id: string }>();
  return <div className="p-6"><h1 className="text-2xl font-bold">Profiles — Camera {id}</h1></div>;
}
```

```tsx
// frontend/src/pages/ZoneEditor.tsx
import { useParams } from "react-router-dom";

export default function ZoneEditor() {
  const { id, profileId } = useParams<{ id: string; profileId: string }>();
  return <div className="p-6"><h1 className="text-2xl font-bold">Edit Zones — Profile {profileId}</h1></div>;
}
```

- [ ] **Step 2: Add lazy routes to App.tsx**

In `frontend/src/App.tsx`, add lazy imports and routes:

```tsx
const CameraSetup = lazy(() => import("./pages/CameraSetup"));
const ProfileManager = lazy(() => import("./pages/ProfileManager"));
const ZoneEditor = lazy(() => import("./pages/ZoneEditor"));

// Inside the Routes:
<Route path="/cameras/:id/setup" element={<Suspense fallback={<div>Loading...</div>}><CameraSetup /></Suspense>} />
<Route path="/cameras/:id/profiles" element={<Suspense fallback={<div>Loading...</div>}><ProfileManager /></Suspense>} />
<Route path="/cameras/:id/profiles/:profileId/edit" element={<Suspense fallback={<div>Loading...</div>}><ZoneEditor /></Suspense>} />
```

- [ ] **Step 3: Verify TypeScript compiles and builds**

Run: `cd ./frontend && npx tsc -b --noEmit && npm run build`
Expected: Zero errors, build succeeds

- [ ] **Step 4: Commit**

```bash
git add frontend/src/App.tsx frontend/src/pages/CameraSetup.tsx frontend/src/pages/ProfileManager.tsx frontend/src/pages/ZoneEditor.tsx
git commit -m "feat: add lazy-loaded routes for camera setup, profiles, and zone editor"
```

---

## Chunk 4: Zone Drawing Canvas

### Task 12: Build the ZoneCanvas component

**Files:**
- Create: `frontend/src/components/ZoneCanvas.tsx`

This is the core drawing component — a Konva Stage overlaying a camera feed with rectangle, polygon, and line tools.

- [ ] **Step 1: Create the ZoneCanvas component**

Build `frontend/src/components/ZoneCanvas.tsx` with:

**Props interface:**
```typescript
interface ZoneCanvasProps {
  streamUrl: string;              // MJPEG feed URL
  drawingTool: "rectangle" | "polygon" | "line";
  existingZones?: Zone[];          // Pre-existing zones to render
  zoneType: string;                // Zone type for new zones (from template)
  onZonesChange: (zones: ZoneShape[]) => void; // Callback when zones are added/edited/deleted
}

interface ZoneShape {
  id: string;                     // Client-side ID (uuid)
  name: string;
  zone_type: string;
  points: [number, number][];     // Normalized 0-1 coordinates
  color: string;
}
```

**Core implementation:**
1. `<img>` element for MJPEG feed with `onLoad` to capture dimensions
2. Konva `<Stage>` sized to match the image
3. Drawing layer with shape rendering based on tool mode
4. UI layer with drag handles
5. State machine for drawing: `idle` → `drawing` → `editing`
6. Coordinate normalization on save (pixel → 0-1) and denormalization on load (0-1 → pixel)
7. `useEffect` to handle window resize — recalculate canvas dimensions

**Zone color map:**
```typescript
const ZONE_COLORS: Record<string, string> = {
  restricted: "#ef4444",     // red
  entry_line: "#22c55e",     // green
  parking_spot: "#3b82f6",   // blue
  merchandise: "#f59e0b",    // amber
  checkout: "#8b5cf6",       // purple
  property: "#06b6d4",       // cyan
  exit_zone: "#f97316",      // orange
  weapons_scan: "#dc2626",   // dark red
};
```

**Rectangle tool flow:**
- `onMouseDown` on Stage → set start point, create temporary rect
- `onMouseMove` → update rect dimensions (live preview)
- `onMouseUp` → commit rect as 4-point polygon, show corner drag handles
- Corner handles: Konva `<Circle>` with `draggable={true}`, `onDragMove` updates the polygon point

**Polygon tool flow:**
- `onClick` on Stage → add vertex to current polygon
- Render line from last vertex to cursor position
- Click near first vertex (within 15px) or double-click → close polygon
- Self-intersection check on close: iterate all edge pairs, check for segment intersection
- If self-intersecting: highlight crossing edges red, show error toast

**Line tool flow:**
- First click → place point A
- Render line from A to cursor
- Second click → place point B, line complete
- Both endpoints draggable
- Arrow indicator (Konva `<Arrow>`) showing direction, clickable to flip

- [ ] **Step 2: Verify TypeScript compiles**

Run: `cd ./frontend && npx tsc -b --noEmit`
Expected: Zero errors

- [ ] **Step 3: Commit**

```bash
git add frontend/src/components/ZoneCanvas.tsx
git commit -m "feat: add ZoneCanvas component with rectangle, polygon, and line drawing tools"
```

---

### Task 13: Build the ZoneOverlay component

**Files:**
- Create: `frontend/src/components/ZoneOverlay.tsx`

A read-only overlay that renders existing zones on the live view (non-interactive, semi-transparent).

- [ ] **Step 1: Create the component**

```typescript
interface ZoneOverlayProps {
  zones: Zone[];
  containerWidth: number;
  containerHeight: number;
}
```

Uses Konva `<Stage>` with a single `<Layer>`:
- Renders each zone's polygon as a filled shape at 20% opacity
- Zone type determines color (same `ZONE_COLORS` map)
- Zone name rendered as Konva `<Text>` at the polygon centroid
- No interaction handlers — purely display

- [ ] **Step 2: Verify TypeScript compiles**

Run: `cd ./frontend && npx tsc -b --noEmit`
Expected: Zero errors

- [ ] **Step 3: Commit**

```bash
git add frontend/src/components/ZoneOverlay.tsx
git commit -m "feat: add read-only ZoneOverlay component for live view"
```

---

## Chunk 5: Frontend Pages

### Task 14: Build CameraSetup page

**Files:**
- Modify: `frontend/src/pages/CameraSetup.tsx`

The wizard page: template selection → zone drawing → review → activate.

- [ ] **Step 1: Implement the multi-step wizard**

Replace the placeholder with a full implementation:

**Step state machine:** `"template" | "drawing" | "review"`

**Template selection step:**
- Fetch template data (hardcode the 7 templates with display_name, description, icon)
- Render as a grid of cards (2 columns on desktop, 1 on mobile)
- Click a template → create profile via `profiles.create()`, advance to drawing step

**Zone drawing step:**
- Fetch camera stream URL via `stream.getTicket()`
- Render `<ZoneCanvas>` with the template's `drawing_tool` and `zone_types`
- Show template's `drawing_instructions` above the canvas
- Zone list sidebar showing drawn zones with names (editable text inputs)
- "Add Zone" button (if under `max_zones`), "Delete" button per zone
- "Continue" button (enabled when `>= min_zones` drawn)

**Review step:**
- Show all zones overlaid on camera feed (using `<ZoneOverlay>`)
- List each zone: name, type, coordinates summary
- "Activate Profile" button → saves zones via `zones.create()`, activates profile via `profiles.activate()`, redirects to `/live`

- [ ] **Step 2: Verify TypeScript compiles and builds**

Run: `cd ./frontend && npx tsc -b --noEmit && npm run build`
Expected: Zero errors

- [ ] **Step 3: Commit**

```bash
git add frontend/src/pages/CameraSetup.tsx
git commit -m "feat: implement CameraSetup wizard with template selection, zone drawing, and review"
```

---

### Task 15: Build ProfileManager page

**Files:**
- Modify: `frontend/src/pages/ProfileManager.tsx`

- [ ] **Step 1: Implement the profile list**

Replace placeholder with full implementation:

- Fetch profiles via `profiles.list(cameraId)`
- Render profile cards showing: name, template, zone count, active status, last updated
- Active profile highlighted with green border
- Action buttons per profile:
  - **Switch**: calls `profiles.activate(id)`, refreshes list
  - **Edit**: navigates to `/cameras/:id/profiles/:profileId/edit`
  - **Duplicate**: calls `profiles.create()` with same template, then navigates to edit
  - **Delete**: confirmation dialog, calls `profiles.delete(id)` (disabled if only 1 profile)
- "New Profile" button at top → navigates to `/cameras/:id/setup`

- [ ] **Step 2: Verify TypeScript compiles and builds**

Run: `cd ./frontend && npx tsc -b --noEmit && npm run build`
Expected: Zero errors

- [ ] **Step 3: Commit**

```bash
git add frontend/src/pages/ProfileManager.tsx
git commit -m "feat: implement ProfileManager with switch, edit, duplicate, and delete"
```

---

### Task 16: Build ZoneEditor page

**Files:**
- Modify: `frontend/src/pages/ZoneEditor.tsx`

- [ ] **Step 1: Implement zone editing**

Replace placeholder with full implementation:

- Fetch profile via profiles API, fetch zones via `zones.list({ profile_id })`
- Look up template to determine drawing tool
- Render `<ZoneCanvas>` with existing zones loaded
- Save button: for each zone, call `zones.update()` for existing or `zones.create()` for new
- Delete: call `zones.delete()` for removed zones
- "Back" button returns to ProfileManager

- [ ] **Step 2: Verify TypeScript compiles and builds**

Run: `cd ./frontend && npx tsc -b --noEmit && npm run build`
Expected: Zero errors

- [ ] **Step 3: Commit**

```bash
git add frontend/src/pages/ZoneEditor.tsx
git commit -m "feat: implement ZoneEditor for editing zones on existing profiles"
```

---

### Task 17: Update Settings page

**Files:**
- Modify: `frontend/src/pages/Settings.tsx`

- [ ] **Step 1: Add "Manage Profiles" button to camera rows**

In the cameras tab, add a "Manage Profiles" button to each camera row that navigates to `/cameras/:id/profiles`.

- [ ] **Step 2: Add setup prompt modal**

After camera creation succeeds, show a modal:
- "Camera is live! Set up detection zones to start getting alerts."
- "Set Up Now" → navigates to `/cameras/:id/setup`
- "Later" → closes modal

- [ ] **Step 3: Verify TypeScript compiles and builds**

Run: `cd ./frontend && npx tsc -b --noEmit && npm run build`
Expected: Zero errors

- [ ] **Step 4: Commit**

```bash
git add frontend/src/pages/Settings.tsx
git commit -m "feat: add Manage Profiles button and post-camera-add setup prompt"
```

---

### Task 18: Update LiveView page

**Files:**
- Modify: `frontend/src/pages/LiveView.tsx`

- [ ] **Step 1: Add zone overlays and profile badges**

For each camera tile:
1. Fetch active profile via `profiles.list(cam.id)` and filter `is_active`
2. If active profile exists, show profile name badge on camera tile
3. Fetch zones for active profile and render `<ZoneOverlay>` on the camera feed
4. In expanded view, add a quick-switch dropdown listing all profiles for the camera

- [ ] **Step 2: Add unconfigured camera banner**

For cameras with no profiles, render an amber banner:
```
"No detection zones configured — alerts are inactive. Set up now →"
```
Banner links to `/cameras/:id/setup`.

- [ ] **Step 3: Verify TypeScript compiles and builds**

Run: `cd ./frontend && npx tsc -b --noEmit && npm run build`
Expected: Zero errors

- [ ] **Step 4: Commit**

```bash
git add frontend/src/pages/LiveView.tsx
git commit -m "feat: add zone overlays, profile badges, quick-switch, and unconfigured banner to LiveView"
```

---

## Chunk 6: Version Bump, Docs & Final Verification

### Task 19: Version bump to 1.1.0

**Files:**
- Modify: `sentinel/main.py`
- Modify: `frontend/package.json`
- Modify: `CHANGELOG.md`

- [ ] **Step 1: Update backend version**

In `sentinel/main.py`, change the version string from `"1.0.0"` to `"1.1.0"` (appears in the FastAPI app title and the health endpoint response).

- [ ] **Step 2: Update frontend version**

In `frontend/package.json`, change `"version": "1.0.0"` to `"version": "1.1.0"`.

- [ ] **Step 3: Update CHANGELOG.md**

Add a new `## [1.1.0]` section at the top with:

```markdown
## [1.1.0] - 2026-03-15

### Added
- Visual camera zone setup wizard with live feed drawing
- Camera profile system for switching between detection modes
- 7 built-in profile templates: Foot Traffic, Restricted Area, Merchandise Watch, Parking, Property Boundary, Anti-Theft, Weapons Scan
- Konva.js canvas with rectangle, polygon, and line drawing tools
- Touch/mobile support for zone drawing (pinch zoom, pan, drag)
- Profile quick-switch from live view
- Unconfigured camera banner prompting zone setup
- Redis pub/sub for real-time zone reload on profile switch
- Extra notification recipients for critical templates (Weapons Scan)
- New zone types: exit_zone, weapons_scan

### Changed
- Zone model now supports profile_id for profile-scoped zones
- Alert FK cascades updated for safe camera/zone deletion
- VALID_ZONE_TYPES moved to shared constants module
```

- [ ] **Step 4: Commit**

```bash
git add sentinel/main.py frontend/package.json CHANGELOG.md
git commit -m "chore: bump version to 1.1.0"
```

---

### Task 20: Add documentation

**Files:**
- Create: `docs/knowledge-base/zone-setup-guide.md`
- Create: `docs/internal/profile-system.md`

- [ ] **Step 1: Write customer-facing zone setup guide**

In `docs/knowledge-base/zone-setup-guide.md`:
- How to add a camera and set up detection zones (step by step with descriptions of each wizard page)
- How to switch between profiles
- What each template does
- Troubleshooting: camera offline during setup, zones not showing

- [ ] **Step 2: Write internal support manual**

In `docs/internal/profile-system.md`:
- Profile data model and database schema
- API endpoints reference
- How profile switching works (Redis pub/sub)
- Weapons Scan alert routing (extra_recipients)
- Migration details
- Common support scenarios

- [ ] **Step 3: Commit**

```bash
git add docs/knowledge-base/zone-setup-guide.md docs/internal/profile-system.md
git commit -m "docs: add zone setup guide and internal profile system documentation"
```

---

### Task 21: Final verification

- [ ] **Step 1: Run all backend tests**

Run: `cd . && python -m pytest tests/ -v`
Expected: All 127+ original tests PASS, plus all new tests PASS

- [ ] **Step 2: Verify frontend builds cleanly**

Run: `cd ./frontend && npx tsc -b --noEmit && npm run build`
Expected: Zero TypeScript errors, build succeeds

- [ ] **Step 3: Check git status is clean**

Run: `git status`
Expected: No uncommitted changes

- [ ] **Step 4: Push to origin/main**

```bash
git push origin main
```
