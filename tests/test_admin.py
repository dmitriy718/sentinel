"""Tests for admin API — tenant and user management."""

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password


@pytest.fixture
async def admin_client():
    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async for session in get_session(engine):
        tenant = Tenant(name="System", slug="system", subscription_tier="admin")
        session.add(tenant)
        await session.flush()
        admin = User(
            tenant_id=tenant.id,
            email="admin@sentinel.com",
            password_hash=hash_password("admin123"),
            role="admin",
            is_platform_admin=True,
        )
        session.add(admin)
        await session.commit()

    async def override():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "admin@sentinel.com", "password": "admin123",
        })
        token = login.json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        yield client

    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.fixture
async def viewer_client():
    """Non-admin client for testing RBAC."""
    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async for session in get_session(engine):
        tenant = Tenant(name="Cust", slug="cust")
        session.add(tenant)
        await session.flush()
        viewer = User(
            tenant_id=tenant.id,
            email="viewer@test.com",
            password_hash=hash_password("viewer123"),
            role="viewer",
        )
        session.add(viewer)
        await session.commit()

    async def override():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "viewer@test.com", "password": "viewer123",
        })
        token = login.json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        yield client

    app.dependency_overrides.clear()
    await engine.dispose()


async def test_create_tenant(admin_client):
    resp = await admin_client.post("/api/admin/tenants", json={
        "name": "Acme Corp", "slug": "acme", "subscription_tier": "standard",
    })
    assert resp.status_code == 201
    assert resp.json()["name"] == "Acme Corp"


async def test_list_tenants(admin_client):
    resp = await admin_client.get("/api/admin/tenants")
    assert resp.status_code == 200
    assert len(resp.json()) >= 1


async def test_create_user(admin_client):
    resp = await admin_client.post("/api/admin/users", json={
        "tenant_id": 1, "email": "new@test.com", "password": "ValidPass123!", "role": "owner",
    })
    assert resp.status_code == 201
    assert resp.json()["email"] == "new@test.com"


async def test_list_users(admin_client):
    resp = await admin_client.get("/api/admin/users")
    assert resp.status_code == 200
    assert len(resp.json()) >= 1


async def test_viewer_cannot_access_admin(viewer_client):
    resp = await viewer_client.get("/api/admin/tenants")
    assert resp.status_code == 403


async def test_viewer_cannot_create_tenant(viewer_client):
    resp = await viewer_client.post("/api/admin/tenants", json={
        "name": "Hack", "slug": "hack",
    })
    assert resp.status_code == 403


async def test_tenant_admin_is_not_platform_admin():
    """The tenant role does not grant installation-wide fleet access."""
    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async for session in get_session(engine):
        tenant = Tenant(name="Customer", slug="customer")
        session.add(tenant)
        await session.flush()
        session.add(User(
            tenant_id=tenant.id,
            email="admin@customer.com",
            password_hash=hash_password("admin123"),
            role="admin",
            is_platform_admin=False,
        ))
        await session.commit()

    async def override():
        async for db_session in get_session(engine):
            yield db_session

    app.dependency_overrides[get_db_session] = override
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "admin@customer.com", "password": "admin123",
        })
        response = await client.get(
            "/api/admin/tenants",
            headers={"Authorization": f"Bearer {login.json()['access_token']}"},
        )
    app.dependency_overrides.clear()
    await engine.dispose()
    assert response.status_code == 403


# --- Audit Log ---

async def test_audit_log_created_on_user_create(admin_client):
    """Creating a user should produce an audit log entry."""
    # Create a user first (generates audit entry)
    resp = await admin_client.post("/api/admin/users", json={
        "tenant_id": 1, "email": "audited@test.com", "password": "ValidPass123!", "role": "owner",
    })
    assert resp.status_code == 201

    # Query audit logs
    resp = await admin_client.get("/api/admin/audit", params={"action": "user.create"})
    assert resp.status_code == 200
    logs = resp.json()
    assert len(logs) >= 1
    assert logs[0]["action"] == "user.create"
    assert logs[0]["resource_type"] == "user"


async def test_audit_log_list_empty(admin_client):
    """Audit log endpoint returns empty list when no matching entries."""
    resp = await admin_client.get("/api/admin/audit", params={"action": "nonexistent.action"})
    assert resp.status_code == 200
    assert resp.json() == []


async def test_audit_log_filters(admin_client):
    """Audit log endpoint respects filtering parameters."""
    # Login already created audit entries, check resource_type filter
    resp = await admin_client.get("/api/admin/audit", params={"resource_type": "auth"})
    assert resp.status_code == 200
    logs = resp.json()
    # Login success entries should exist (from the admin_client fixture login)
    assert all(log["resource_type"] == "auth" for log in logs)


async def test_audit_log_viewer_forbidden(viewer_client):
    """Non-admin users cannot access audit logs."""
    resp = await viewer_client.get("/api/admin/audit")
    assert resp.status_code == 403


async def test_audit_log_on_user_deactivate(admin_client):
    """Removing a user should retain and audit the deactivated identity."""
    # Create then deactivate a user.
    create_resp = await admin_client.post("/api/admin/users", json={
        "tenant_id": 1, "email": "todelete@test.com", "password": "ValidPass123!", "role": "viewer",
    })
    assert create_resp.status_code == 201
    user_id = create_resp.json()["id"]

    delete_resp = await admin_client.delete(f"/api/admin/users/{user_id}")
    assert delete_resp.status_code == 204

    resp = await admin_client.get(
        "/api/admin/audit", params={"action": "user.deactivate"}
    )
    assert resp.status_code == 200
    logs = resp.json()
    assert len(logs) >= 1
    assert any(log["resource_id"] == str(user_id) for log in logs)


async def test_platform_admin_cannot_add_second_owner(admin_client):
    first = await admin_client.post("/api/admin/users", json={
        "tenant_id": 1, "email": "owner1@test.com", "password": "ValidPass123!", "role": "owner",
    })
    assert first.status_code == 201
    second = await admin_client.post("/api/admin/users", json={
        "tenant_id": 1, "email": "owner2@test.com", "password": "ValidPass123!", "role": "owner",
    })
    assert second.status_code == 403
    viewer = await admin_client.post("/api/admin/users", json={
        "tenant_id": 1, "email": "viewer2@test.com", "password": "ValidPass123!", "role": "viewer",
    })
    assert viewer.status_code == 201


async def test_platform_admin_cannot_collapse_dual_owner_control(admin_client):
    from sentinel.api.deps import get_db_session
    from sentinel.main import app

    override = app.dependency_overrides[get_db_session]
    async for session in override():
        owners = [
            User(tenant_id=1, email=f"own{i}@test.com", password_hash="x", role="owner")
            for i in range(2)
        ]
        session.add_all(owners)
        await session.commit()
        owner_ids = [o.id for o in owners]
    resp = await admin_client.delete(f"/api/admin/users/{owner_ids[0]}")
    assert resp.status_code == 403


async def test_platform_admin_cannot_deactivate_the_only_owner(admin_client):
    from sentinel.api.deps import get_db_session
    from sentinel.main import app

    override = app.dependency_overrides[get_db_session]
    async for session in override():
        owner = User(tenant_id=1, email="solo@test.com", password_hash="x", role="owner")
        session.add(owner)
        await session.commit()
        owner_id = owner.id
    resp = await admin_client.delete(f"/api/admin/users/{owner_id}")
    assert resp.status_code == 403


# --- Rank 38: Dry-run, Idempotency-Key, Postconditions & Audit-Linked Outcomes ---


async def test_config_push_dry_run_apply_postcondition_and_idempotency(
    admin_client, tmp_path, monkeypatch
):
    from unittest.mock import patch

    import yaml

    cfg_path = tmp_path / "sentinel.yaml"
    initial_yaml = (
        "environment: test\n"
        "inference:\n"
        "  confidence_threshold: 0.45\n"
        "  hardware_acceleration: auto\n"
        "storage:\n"
        "  retention_days: 30\n"
    )
    cfg_path.write_text(initial_yaml, encoding="utf-8")
    monkeypatch.setenv("SENTINEL_CONFIG_PATH", str(cfg_path))
    monkeypatch.setenv("SENTINEL_SECRET_DIR", str(tmp_path / "secrets"))

    # 1. Dry-run makes ZERO disk edits and returns preview diff + validation
    dry_resp = await admin_client.post(
        "/api/admin/config/push",
        json={
            "confidence_threshold": 0.65,
            "retention_days": 60,
            "dry_run": True,
            "execution_id": "cfg-push-exec-1",
        },
    )
    assert dry_resp.status_code == 200
    dry_data = dry_resp.json()
    assert dry_data["status"] == "dry_run"
    assert dry_data["dry_run"] is True
    assert dry_data["execution_id"] == "cfg-push-exec-1"
    assert dry_data["validation_ok"] is True
    assert dry_data["postcondition_ok"] is True
    assert dry_data["audit_log_id"] is None
    assert dry_data["diff"]["confidence_threshold"] == {
        "before": 0.45,
        "after": 0.65,
        "changed": True,
    }
    assert dry_data["diff"]["retention_days"] == {
        "before": 30,
        "after": 60,
        "changed": True,
    }
    assert cfg_path.read_text(encoding="utf-8") == initial_yaml

    # Dry-run must NOT have created an admin.config_push audit log
    audit_before = await admin_client.get(
        "/api/admin/audit", params={"action": "admin.config_push"}
    )
    assert audit_before.status_code == 200
    assert audit_before.json() == []

    # 2. Live apply writes atomically, passes reload postcondition, creates AuditLog
    live_resp = await admin_client.post(
        "/api/admin/config/push",
        headers={"Idempotency-Key": "cfg-push-exec-1"},
        json={"confidence_threshold": 0.65, "retention_days": 60},
    )
    assert live_resp.status_code == 200
    live_data = live_resp.json()
    assert live_data["status"] == "applied"
    assert live_data["dry_run"] is False
    assert live_data["execution_id"] == "cfg-push-exec-1"
    assert live_data["postcondition_ok"] is True
    assert isinstance(live_data["audit_log_id"], int)
    assert live_data["changes"] == {"confidence_threshold": 0.65, "retention_days": 60}

    written = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert written["inference"]["confidence_threshold"] == 0.65
    assert written["storage"]["retention_days"] == 60

    audit_after = await admin_client.get(
        "/api/admin/audit", params={"action": "admin.config_push"}
    )
    assert audit_after.status_code == 200
    logs = audit_after.json()
    assert len(logs) == 1
    assert logs[0]["id"] == live_data["audit_log_id"]
    assert logs[0]["details"]["execution_id"] == "cfg-push-exec-1"
    assert logs[0]["details"]["postcondition_ok"] is True

    # 3. Replaying the exact same Idempotency-Key returns cached outcome without re-writing disk
    with patch("sentinel.api.admin.update_config_file") as mock_write:
        replay_resp = await admin_client.post(
            "/api/admin/config/push",
            headers={"Idempotency-Key": "cfg-push-exec-1"},
            json={"confidence_threshold": 0.90, "retention_days": 90},
        )
        assert replay_resp.status_code == 200
        assert replay_resp.headers.get("X-Idempotent-Replay") == "true"
        assert replay_resp.json() == live_data
        mock_write.assert_not_called()

    # Still exactly one audit log entry and disk still holds the original applied values
    audit_replay = await admin_client.get(
        "/api/admin/audit", params={"action": "admin.config_push"}
    )
    assert len(audit_replay.json()) == 1
    written_after_replay = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert written_after_replay["inference"]["confidence_threshold"] == 0.65


async def test_config_push_rejects_invalid_startup_config_without_writing(
    admin_client, tmp_path, monkeypatch
):
    cfg_path = tmp_path / "invalid_sentinel.yaml"
    original = (
        "environment: test\n"
        "inference:\n"
        "  hardware_acceleration: cpu\n"
        "  confidence_threshold: 0.45\n"
    )
    cfg_path.write_text(original, encoding="utf-8")
    monkeypatch.setenv("SENTINEL_CONFIG_PATH", str(cfg_path))
    monkeypatch.setenv("SENTINEL_SECRET_DIR", str(tmp_path / "secrets"))

    # Dry-run surfaces validation error cleanly
    dry = await admin_client.post(
        "/api/admin/config/push",
        json={"confidence_threshold": 0.55, "dry_run": True},
    )
    assert dry.status_code == 200
    assert dry.json()["validation_ok"] is False
    assert dry.json()["postcondition_ok"] is False
    assert any(e["code"] == "CPU_INFERENCE_FORBIDDEN" for e in dry.json()["validation_errors"])

    # Live push rejects with 422 and never writes to disk
    live = await admin_client.post(
        "/api/admin/config/push",
        json={"confidence_threshold": 0.55},
    )
    assert live.status_code == 422
    assert cfg_path.read_text(encoding="utf-8") == original


async def test_delete_user_dry_run_postcondition_and_idempotent_replay(admin_client):
    from datetime import datetime, timedelta, timezone
    from unittest.mock import AsyncMock, patch

    from sentinel.api.deps import get_db_session
    from sentinel.main import app
    from sentinel.models.auth_session import AuthSession

    # Create a viewer user and a solo owner user
    create_resp = await admin_client.post(
        "/api/admin/users",
        json={
            "tenant_id": 1,
            "email": "idempotent-viewer@test.com",
            "password": "ValidPass123!",
            "role": "viewer",
        },
    )
    assert create_resp.status_code == 201
    viewer_id = create_resp.json()["id"]

    override = app.dependency_overrides[get_db_session]
    async for session in override():
        session.add(
            AuthSession(
                user_id=viewer_id,
                refresh_token_hash="a" * 64,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        )
        owner = User(tenant_id=1, email="solo-dry@test.com", password_hash="x", role="owner")
        session.add(owner)
        await session.commit()
        owner_id = owner.id

    # 1. Dry-run on solo owner shows blocked_by_quorum=True without deleting
    dry_owner = await admin_client.delete(f"/api/admin/users/{owner_id}?dry_run=true")
    assert dry_owner.status_code == 200
    owner_preview = dry_owner.json()
    assert owner_preview["dry_run"] is True
    assert owner_preview["blocked_by_quorum"] is True
    assert owner_preview["would_deactivate"] is False
    assert owner_preview["target_user"]["email"] == "solo-dry@test.com"

    # 2. Dry-run on viewer previews active sessions without mutating DB
    dry_viewer = await admin_client.delete(
        f"/api/admin/users/{viewer_id}?dry_run=true",
        headers={"Idempotency-Key": "del-viewer-exec-1"},
    )
    assert dry_viewer.status_code == 200
    viewer_preview = dry_viewer.json()
    assert viewer_preview["dry_run"] is True
    assert viewer_preview["blocked_by_quorum"] is False
    assert viewer_preview["would_deactivate"] is True
    assert viewer_preview["active_sessions"] == 1
    assert viewer_preview["audit_log_id"] is None

    # Confirm user is still active after dry-run
    users_before = await admin_client.get("/api/admin/users")
    viewer_before = next(u for u in users_before.json() if u["id"] == viewer_id)
    assert viewer_before["is_active"] is True

    # 3. Live delete with Idempotency-Key executes, verifies postcondition, and writes AuditLog
    with patch(
        "sentinel.api.admin.notify_user_sessions_changed", new=AsyncMock()
    ) as mock_notify:
        live_resp = await admin_client.delete(
            f"/api/admin/users/{viewer_id}",
            headers={"Idempotency-Key": "del-viewer-exec-1"},
        )
        assert live_resp.status_code == 200
        live_data = live_resp.json()
        assert live_data["status"] == "deactivated"
        assert live_data["user_id"] == viewer_id
        assert live_data["execution_id"] == "del-viewer-exec-1"
        assert live_data["postcondition_ok"] is True
        assert live_data["revoked_sessions"] == 1
        assert isinstance(live_data["audit_log_id"], int)
        mock_notify.assert_awaited_once_with(viewer_id)

        # 4. Replaying with the same Idempotency-Key returns exact cached response without re-applying
        replay_resp = await admin_client.delete(
            f"/api/admin/users/{viewer_id}",
            headers={"Idempotency-Key": "del-viewer-exec-1"},
        )
        assert replay_resp.status_code == 200
        assert replay_resp.headers.get("X-Idempotent-Replay") == "true"
        assert replay_resp.json() == live_data
        # Must NOT fire a second revocation broadcast
        mock_notify.assert_awaited_once_with(viewer_id)

    # Confirm exactly one user.deactivate audit entry exists for this execution_id
    audit_resp = await admin_client.get(
        "/api/admin/audit", params={"action": "user.deactivate"}
    )
    matching = [
        row
        for row in audit_resp.json()
        if (row.get("details") or {}).get("execution_id") == "del-viewer-exec-1"
    ]
    assert len(matching) == 1
    assert matching[0]["id"] == live_data["audit_log_id"]
    assert matching[0]["details"]["postcondition_ok"] is True
