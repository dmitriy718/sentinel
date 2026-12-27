"""E2E Test Backend Server Setup & Runner.

Initializes an isolated SQLite database, seeds realistic test data across all domains,
and runs the FastAPI server with embedded frontend static files.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

# Ensure repo root is on python path
sys.path.insert(0, str(Path(__file__).parent.parent))

import uvicorn

from sentinel.migrations import run_migrations
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.alert import Alert
from sentinel.models.incident import Incident
from sentinel.models.hotkey import HotkeyBinding
from sentinel.models.schedule import ProfileSchedule
from sentinel.models.plate_read import VehicleOfInterest
from sentinel.utils.security import hash_password
import sentinel.models  # noqa: F401


DB_PATH = Path("/tmp/sentinel_e2e.db")
DB_URL = f"sqlite+aiosqlite:///{DB_PATH}"
KEY_VAULT_DIR = Path("/tmp/sentinel_e2e_key_vault")


async def seed_database() -> None:
    if DB_PATH.exists():
        try:
            DB_PATH.unlink()
        except Exception:
            pass
    if KEY_VAULT_DIR.exists():
        shutil.rmtree(KEY_VAULT_DIR, ignore_errors=True)
    KEY_VAULT_DIR.mkdir(parents=True, exist_ok=True)

    os.environ["SENTINEL_DATABASE_URL"] = DB_URL
    os.environ["SENTINEL_ENVIRONMENT"] = "test"
    os.environ["SENTINEL_ENV"] = "test"
    os.environ["SENTINEL_KEY_VAULT_DIR"] = str(KEY_VAULT_DIR)
    os.environ["TESTING"] = "1"

    engine = get_engine(DB_URL)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await run_migrations(engine)

        async for session in get_session(engine):
            async with session.begin():
                # 1. Tenant
                tenant = Tenant(
                    id=1,
                    name="Sentinel Enterprise HQ",
                    slug="sentinel-hq",
                    subscription_tier="premium",
                )
                session.add(tenant)
                await session.flush()

                # 2. Users
                # Main operator user (no password change required)
                operator_user = User(
                    tenant_id=tenant.id,
                    email="operator@sentinel.com",
                    password_hash=hash_password("SentinelTest123!"),
                    role="admin",
                    is_platform_admin=True,
                    password_change_required=False,
                )
                session.add(operator_user)

                # Forced password change user
                forced_user = User(
                    tenant_id=tenant.id,
                    email="forced@sentinel.com",
                    password_hash=hash_password("SentinelTest123!"),
                    role="viewer",
                    is_platform_admin=False,
                    password_change_required=True,
                )
                session.add(forced_user)
                await session.flush()

                # 3. Cameras
                cam1 = Camera(
                    tenant_id=tenant.id,
                    name="Main Lobby Entrance",
                    source_type="rtsp",
                    source_uri="rtsp://127.0.0.1:8554/lobby",
                    is_online=True,
                    is_enabled=True,
                    resolution="1920x1080",
                    fps=30,
                )
                cam2 = Camera(
                    tenant_id=tenant.id,
                    name="North Parking Lot",
                    source_type="rtsp",
                    source_uri="rtsp://127.0.0.1:8554/parking",
                    is_online=True,
                    is_enabled=True,
                    resolution="1920x1080",
                    fps=30,
                )
                session.add_all([cam1, cam2])
                await session.flush()

                # 4. Camera Profile
                profile = CameraProfile(
                    camera_id=cam1.id,
                    name="Standard Day Security",
                    template="retail_loss_prevention",
                    is_active=True,
                    config={"confidence_threshold": 0.5},
                )
                session.add(profile)
                await session.flush()

                # 5. Alerts
                alert1 = Alert(
                    tenant_id=tenant.id,
                    camera_id=cam1.id,
                    alert_type="person_detected",
                    severity="high",
                    confidence=0.94,
                    status="new",
                    created_at=datetime.now(timezone.utc),
                )
                alert2 = Alert(
                    tenant_id=tenant.id,
                    camera_id=cam2.id,
                    alert_type="vehicle_loitering",
                    severity="medium",
                    confidence=0.88,
                    status="reviewed",
                    created_at=datetime.now(timezone.utc),
                )
                session.add_all([alert1, alert2])

                # 6. Incidents
                inc = Incident(
                    tenant_id=tenant.id,
                    title="Unauthorized Entry Investigation",
                    description="Triggered by high-confidence detection after hours.",
                    status="open",
                    severity="high",
                    alert_ids=[alert1.id],
                    camera_ids=[cam1.id],
                )
                session.add(inc)

                # 7. Schedules
                sch = ProfileSchedule(
                    profile_id=profile.id,
                    camera_id=cam1.id,
                    tenant_id=tenant.id,
                    days_of_week="0,6",
                    start_time="00:00",
                    end_time="23:59",
                    is_enabled=True,
                )
                session.add(sch)

                # 8. Vehicle of Interest
                voi = VehicleOfInterest(
                    tenant_id=tenant.id,
                    plate_text="7XYZ890",
                    label="Flagged delivery van",
                    alert_on_sight=True,
                    notes="Suspicious vehicle reported in parking area",
                )
                session.add(voi)

                # 9. Hotkey Bindings
                hotkey = HotkeyBinding(
                    tenant_id=tenant.id,
                    name="Switch to Main Lobby",
                    key_combo="ctrl+1",
                    camera_id=cam1.id,
                    profile_id=profile.id,
                    is_enabled=True,
                )
                session.add(hotkey)

            break
    finally:
        await engine.dispose()


def main():
    asyncio.run(seed_database())
    from sentinel.main import app
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")


if __name__ == "__main__":
    main()
