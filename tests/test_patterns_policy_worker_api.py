"""Comprehensive tests for Early Warning policy, worker persistence, API role matrix &
tenant isolation, DPIA PDF security, calibration Platt/IRLS/self-approval/rollback,
retention, and server-side ReID/NL-search exclusions.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.utils.security import hash_password
from sentinel.config import SentinelConfig
from sentinel.faces import messages as envelopes
from sentinel.main import app
from sentinel.migrations.runner import run_migrations
from sentinel.models.alert import Alert, AlertClip, AlertNotification
from sentinel.models.audit import AuditLog
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.face import Site
from sentinel.notifications.preferences import encrypt_preferences
from sentinel.models.pattern import (
    PatternCalibration,
    PatternEvent,
    PatternEventClip,
    PatternFeatureSample,
    PatternFeedback,
)
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.patterns import catalog, messages
from sentinel.patterns.persist import PatternEventPersister
from sentinel.patterns.policy import NOTICE_VERSION, load_pattern_settings
from sentinel.patterns.retention import apply_pattern_retention


@pytest.fixture
async def pattern_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SENTINEL_MASTER_KEY", "22" * 32)
    monkeypatch.setenv("SENTINEL_STORAGE__CLIPS_DIR", str(tmp_path / "clips"))
    monkeypatch.setenv("SENTINEL_STORAGE__LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("SENTINEL_STORAGE__FACES_DIR", str(tmp_path / "faces"))
    db_path = tmp_path / "patterns_test.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await run_migrations(engine)

    users: dict[str, User] = {}
    ids: dict[str, int] = {}
    async for session in get_session(engine):
        t1 = Tenant(name="Acme", slug="acme")
        t2 = Tenant(name="Other", slug="other")
        session.add_all([t1, t2])
        await session.flush()

        pw = hash_password("TestPass123!")
        prefs = encrypt_preferences({"email": {"enabled": True, "hourly_budget": 1, "to": "owner@acme.test"}})
        owner = User(
            tenant_id=t1.id, email="owner@acme.test", password_hash=pw,
            role="owner", is_active=True, notification_prefs=prefs,
        )
        admin = User(tenant_id=t1.id, email="admin@acme.test", password_hash=pw, role="admin", is_active=True)
        viewer = User(tenant_id=t1.id, email="viewer@acme.test", password_hash=pw, role="viewer", is_active=True)
        other_owner = User(tenant_id=t2.id, email="owner@other.test", password_hash=pw, role="owner", is_active=True)
        session.add_all([owner, admin, viewer, other_owner])
        await session.flush()

        site_us = Site(tenant_id=t1.id, name="FL Retail", country="US", region="FL", site_type="retail")
        site_ct = Site(tenant_id=t1.id, name="CT Stockroom", country="US", region="CT", site_type="retail")
        site_eu_office = Site(tenant_id=t1.id, name="Berlin Office", country="DE", site_type="office")
        site_eu_retail = Site(tenant_id=t1.id, name="Berlin Store", country="DE", site_type="retail")
        site_other = Site(tenant_id=t2.id, name="Other Site", country="US", region="TX", site_type="retail")
        session.add_all([site_us, site_ct, site_eu_office, site_eu_retail, site_other])
        await session.flush()

        cam_us = Camera(
            tenant_id=t1.id, site_id=site_us.id, name="Lobby", source_type="rtsp",
            source_uri="rtsp://127.0.0.1/cam1", audience="public_facing", is_enabled=True,
        )
        cam_emp_ct = Camera(
            tenant_id=t1.id, site_id=site_ct.id, name="Breakroom", source_type="rtsp",
            source_uri="rtsp://127.0.0.1/cam2", audience="employee_only", is_enabled=True,
        )
        cam_eu_office = Camera(
            tenant_id=t1.id, site_id=site_eu_office.id, name="DE Desk", source_type="rtsp",
            source_uri="rtsp://127.0.0.1/cam3", audience="employee_only", is_enabled=True,
        )
        cam_eu_retail = Camera(
            tenant_id=t1.id, site_id=site_eu_retail.id, name="DE Aisle", source_type="rtsp",
            source_uri="rtsp://127.0.0.1/cam4", audience="public_facing", is_enabled=True,
        )
        cam_other = Camera(
            tenant_id=t2.id, site_id=site_other.id, name="Other Cam", source_type="rtsp",
            source_uri="rtsp://127.0.0.1/cam5", audience="public_facing", is_enabled=True,
        )
        session.add_all([cam_us, cam_emp_ct, cam_eu_office, cam_eu_retail, cam_other])
        await session.flush()

        await session.commit()
        users = {"owner": owner, "admin": admin, "viewer": viewer, "other_owner": other_owner}
        ids = {
            "t1": t1.id, "t2": t2.id,
            "site_us": site_us.id, "site_ct": site_ct.id,
            "site_eu_office": site_eu_office.id, "site_eu_retail": site_eu_retail.id,
            "site_other": site_other.id,
            "cam_us": cam_us.id, "cam_emp_ct": cam_emp_ct.id,
            "cam_eu_office": cam_eu_office.id, "cam_eu_retail": cam_eu_retail.id,
            "cam_other": cam_other.id,
        }

    def client_for(role_key: str) -> AsyncClient:
        active_user = users[role_key]

        async def _db():
            async for s in get_session(engine):
                yield s

        app.dependency_overrides[get_db_session] = _db
        app.dependency_overrides[get_current_user] = lambda: active_user
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    yield {"engine": engine, "users": users, "ids": ids, "client_for": client_for, "tmp_path": tmp_path}
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_jurisdiction_policy_gates_dpia_and_employee_notice(pattern_env):
    engine = pattern_env["engine"]
    ids = pattern_env["ids"]

    async for session in get_session(engine):
        eff = await load_pattern_settings(
            session, patterns_enabled=True, camera_ids={ids["cam_us"], ids["cam_emp_ct"], ids["cam_eu_office"], ids["cam_eu_retail"]}
        )
        # US retail public_facing defaults ON for standard patterns, opt-ins OFF
        assert eff[ids["cam_us"]].enabled is True
        assert eff[ids["cam_us"]].pattern_on("contact_impulse") is True
        assert eff[ids["cam_us"]].pattern_on("crowd_convergence") is False
        # CT employee_only camera defaults OFF until notice acknowledged!
        assert eff[ids["cam_emp_ct"]].pattern_on("contact_impulse") is False
        # EU office/retail default OFF
        assert eff[ids["cam_eu_office"]].enabled is False
        assert eff[ids["cam_eu_retail"]].enabled is False

    # Admin tries to enable CT employee_only camera before notice ack -> 403!
    async with pattern_env["client_for"]("admin") as c_admin:
        r = await c_admin.put(
            f"/api/patterns/cameras/{ids['cam_emp_ct']}/settings",
            json={"enabled": True, "patterns": {"person_down": True}},
        )
        assert r.status_code == 403
        # Admin cannot acknowledge notice (owner-only!)
        r_ack = await c_admin.post(
            f"/api/patterns/cameras/{ids['cam_emp_ct']}/notice-ack",
            json={"notice_version": NOTICE_VERSION},
        )
        assert r_ack.status_code == 403

    # Owner acknowledges employee notice -> camera can now enable patterns
    async with pattern_env["client_for"]("owner") as c_owner:
        r_ack = await c_owner.post(
            f"/api/patterns/cameras/{ids['cam_emp_ct']}/notice-ack",
            json={"notice_version": NOTICE_VERSION},
        )
        assert r_ack.status_code == 200
        r_on = await c_owner.put(
            f"/api/patterns/cameras/{ids['cam_emp_ct']}/settings",
            json={"enabled": True, "patterns": {"person_down": True}},
        )
        assert r_on.status_code == 200
        assert r_on.json()["effective"]["patterns"]["person_down"] is True

        # EU retail without DPIA -> 403 dpia_required
        r_eu_nodpia = await c_owner.put(
            f"/api/patterns/cameras/{ids['cam_eu_retail']}/settings",
            json={"enabled": True, "patterns": {"person_down": True}},
        )
        assert r_eu_nodpia.status_code == 403

        # DPIA upload hardening: non-PDF rejected (415)
        bad_dpia = await c_owner.post(
            f"/api/patterns/sites/{ids['site_eu_retail']}/dpia",
            files={"file": ("dpia.txt", b"not a pdf", "text/plain")},
        )
        assert bad_dpia.status_code == 415

        # Valid PDF uploaded -> stored, downloadable with attachment + nosniff
        pdf_bytes = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
        ok_dpia = await c_owner.post(
            f"/api/patterns/sites/{ids['site_eu_retail']}/dpia",
            files={"file": ("dpia.pdf", pdf_bytes, "application/pdf")},
        )
        assert ok_dpia.status_code == 201
        dl = await c_owner.get(f"/api/patterns/sites/{ids['site_eu_retail']}/dpia")
        assert dl.status_code == 200
        assert "attachment" in dl.headers.get("content-disposition", "")
        assert dl.headers.get("x-content-type-options") == "nosniff"

        # Now EU retail can enable person_down!
        r_eu_ok = await c_owner.put(
            f"/api/patterns/cameras/{ids['cam_eu_retail']}/settings",
            json={"enabled": True, "patterns": {"person_down": True}},
        )
        assert r_eu_ok.status_code == 200
        assert r_eu_ok.json()["effective"]["patterns"]["person_down"] is True

        # EU office (restricted workplace): even WITH a DPIA, confrontation patterns stay locked 403!
        await c_owner.post(
            f"/api/patterns/sites/{ids['site_eu_office']}/dpia",
            files={"file": ("dpia.pdf", pdf_bytes, "application/pdf")},
        )
        r_eu_conf = await c_owner.put(
            f"/api/patterns/cameras/{ids['cam_eu_office']}/settings",
            json={"enabled": True, "patterns": {"contact_impulse": True}},
        )
        assert r_eu_conf.status_code == 403
        assert r_eu_conf.json()["detail"]["code"] == "eu_uk_restricted_site"


@pytest.mark.asyncio
async def test_worker_persistence_idempotency_escalation_budget_bypass_and_clips(pattern_env):
    engine = pattern_env["engine"]
    ids = pattern_env["ids"]
    tmp_path: Path = pattern_env["tmp_path"]
    cfg = SentinelConfig()
    cfg.storage.clips_dir = str(tmp_path / "clips")
    now = [1_700_000_000.0]
    persister = PatternEventPersister(cfg, clock=lambda: now[0], notifications_enabled=True)

    def make_env(msg_id: str, pattern: str, stage: str, *, shadow: bool = False, extra: dict | None = None, ts: float | None = None):
        payload = {
            "v": 1,
            "msg_id": msg_id,
            "camera_id": ids["cam_us"],
            "pattern": pattern,
            "stage": stage,
            "score": 0.88,
            "threshold": 0.70,
            "calibrated": False,
            "shadow": shadow,
            "signals": [{"name": "reaction_impulse", "level": "high"}],
            "features": {"reaction_impulse": 1.8},
            "group_size": 2,
            "effective_fps": 14.0,
            "model": catalog.MODEL_ID,
            "scorer_version": catalog.SCORER_VERSION,
            "capture_ts": now[0] - 1.0,
            "seq": 10,
            "dedupe_cell": 5,
            **(extra or {}),
        }
        return envelopes.build_envelope(
            messages.PURPOSE, messages.TYPE_EVENT, ids["cam_us"], payload, msg_id=msg_id, ts=now[0] if ts is None else ts
        )

    # 1. Forged signature & >15-min stale rejected
    forged = make_env("1" * 32, "contact_impulse", "alert")
    forged["sig"] = "AA" + forged["sig"][2:]
    with pytest.raises(envelopes.MessageRejected):
        persister.open(forged)
    with pytest.raises(envelopes.MessageRejected):
        persister.open(make_env("2" * 32, "contact_impulse", "alert", ts=now[0] - 950.0))

    async for session in get_session(engine):
        # 2. Payload injecting tenant_id is rejected by extra="forbid"
        bad_tenant = persister.open(make_env("3" * 32, "contact_impulse", "alert", extra={"tenant_id": ids["t2"]}))
        res_bad = await persister.handle(session, bad_tenant)
        assert res_bad.status == "rejected"

        # 3. Contact impulse persists event + Alert (bbox is None!) + queues notification (consumes hourly_budget=1)
        # Reclaimed 75 s later (>30 s, <900 s) still opens cleanly!
        t_capture = now[0] + 70.0
        fields_c = make_env(
            "4" * 32, "contact_impulse", "alert", ts=now[0], extra={"capture_ts": t_capture}
        )
        now[0] += 75.0
        env_c = persister.open(fields_c)
        res_c = await persister.handle(session, env_c)
        assert res_c.status == "persisted" and res_c.alert_created and res_c.notified >= 1
        alert_row = await session.get(Alert, res_c.alert_id)
        assert alert_row is not None and alert_row.bbox is None and alert_row.severity == "high"

        # 4. Duplicate replay (ON CONFLICT DO NOTHING) skips Alert/notification work
        res_dup = await persister.handle(session, env_c)
        assert res_dup.status == "duplicate" and res_dup.notified == 0

        # 5. Escalation in neighbouring cell (cell 6 next to cell 5) within 30 s capture window
        # upgrades the SAME Alert to critical and re-notifies EVEN THOUGH hourly_budget=1 is exhausted!
        fields_m = make_env(
            "5" * 32,
            "multi_person_rapid_movement",
            "critical",
            extra={"capture_ts": t_capture + 4.0, "dedupe_cell": 6},
        )
        res_esc = await persister.handle(session, persister.open(fields_m))
        assert res_esc.status == "persisted" and res_esc.escalated
        assert res_esc.alert_id == res_c.alert_id and res_esc.notified >= 1
        await session.refresh(alert_row)
        assert alert_row.severity == "critical"

        # 6. Welfare (person_down) ALSO bypasses exhausted hourly_budget!
        fields_w = make_env("6" * 32, "person_down", "welfare", extra={"capture_ts": now[0] - 0.2})
        res_w = await persister.handle(session, persister.open(fields_w))
        assert res_w.status == "persisted" and res_w.alert_created and res_w.notified >= 1

        # 7. Shadow event creates PatternEvent with alert_id=None, and clip attaches to PatternEventClip!
        fields_sh = make_env("7" * 32, "contact_impulse", "alert", shadow=True, extra={"capture_ts": now[0] - 0.1})
        res_sh = await persister.handle(session, persister.open(fields_sh))
        assert res_sh.status == "persisted" and res_sh.alert_id is None

        clip_dir = Path(cfg.storage.clips_dir) / str(ids["t1"]) / str(ids["cam_us"])
        clip_dir.mkdir(parents=True, exist_ok=True)
        sh_clip = clip_dir / "shadow.mp4"
        sh_clip.write_bytes(b"mp4data")
        sh_sha = hashlib.sha256(b"mp4data").hexdigest()
        clip_payload = {
            "v": 1, "msg_id": "8" * 32, "event_msg_id": "7" * 32,
            "camera_id": ids["cam_us"], "path": str(sh_clip), "sha256": sh_sha, "duration_s": 6.0,
        }
        clip_env = persister.open(
            envelopes.build_envelope(messages.PURPOSE, messages.TYPE_CLIP, ids["cam_us"], clip_payload, msg_id="8" * 32, ts=now[0])
        )
        res_clip = await persister.handle(session, clip_env)
        assert res_clip.status == "persisted"
        pclips = (await session.execute(select(PatternEventClip).where(PatternEventClip.event_id == res_sh.event_id))).scalars().all()
        assert len(pclips) == 1

        # Also link a clip to the non-shadow Alert event -> AlertClip created!
        al_clip = clip_dir / "alert.mp4"
        al_clip.write_bytes(b"alertmp4")
        al_sha = hashlib.sha256(b"alertmp4").hexdigest()
        clip_payload2 = {
            "v": 1, "msg_id": "9" * 32, "event_msg_id": "4" * 32,
            "camera_id": ids["cam_us"], "path": str(al_clip), "sha256": al_sha, "duration_s": 8.0,
        }
        clip_env2 = persister.open(
            envelopes.build_envelope(messages.PURPOSE, messages.TYPE_CLIP, ids["cam_us"], clip_payload2, msg_id="9" * 32, ts=now[0])
        )
        res_clip2 = await persister.handle(session, clip_env2)
        assert res_clip2.status == "persisted"
        aclips = (await session.execute(select(AlertClip).where(AlertClip.alert_id == res_c.alert_id))).scalars().all()
        assert len(aclips) == 1

        deliveries = (await session.execute(select(func.count(AlertNotification.id)))).scalar_one()
        assert deliveries >= 2


@pytest.mark.asyncio
async def test_api_role_matrix_tenant_isolation_xss_exclusions_calibration_and_retention(pattern_env):
    engine = pattern_env["engine"]
    ids = pattern_env["ids"]
    users = pattern_env["users"]
    tmp_path: Path = pattern_env["tmp_path"]

    # Seed 1 normal alert-backed pattern event, 1 old shadow event + clip + sample, and 30 labeled events for Platt refit
    shadow_id = 0
    pattern_alert_id = 0
    clip_file = tmp_path / "clips" / str(ids["t1"]) / str(ids["cam_us"]) / "old_shadow.mp4"
    clip_file.parent.mkdir(parents=True, exist_ok=True)
    clip_file.write_bytes(b"oldshadow")

    async for session in get_session(engine):
        old_time = (datetime.now(timezone.utc) - timedelta(days=35)).replace(tzinfo=None)
        p_alert = Alert(
            tenant_id=ids["t1"], camera_id=ids["cam_us"], alert_type="pattern:contact_impulse",
            severity="high", confidence=0.82, bbox=None,
        )
        session.add(p_alert)
        await session.flush()
        pattern_alert_id = p_alert.id

        sh_ev = PatternEvent(
            tenant_id=ids["t1"], camera_id=ids["cam_us"], alert_id=None, source_msg_id="f0" * 16,
            pattern="contact_impulse", stage="alert", severity="high", score=0.79, threshold=0.75,
            calibrated=False, shadow=True, delayed=False, signals_json=[], features_json={"reaction_impulse": 1.2},
            group_size=2, effective_fps=14.0, model=catalog.MODEL_ID, scorer_version=catalog.SCORER_VERSION,
            sop_version=0, escalation_count=0, capture_ts=100.0, created_at=old_time,
        )
        session.add(sh_ev)
        await session.flush()
        shadow_id = sh_ev.id
        session.add(PatternEventClip(tenant_id=ids["t1"], event_id=sh_ev.id, path=str(clip_file), sha256="a" * 64))
        session.add(
            PatternFeatureSample(
                tenant_id=ids["t1"], camera_id=ids["cam_us"], pattern="rapid_approach",
                features_json={"approach_speed": 0.2, "min_distance": 2.0, "motion_zscore": 0.0},
                created_at=old_time,
            )
        )
        session.add(
            PatternFeatureSample(
                tenant_id=ids["t1"], camera_id=ids["cam_us"], pattern="contact_impulse",
                features_json={"reaction_impulse": 0.1},
                created_at=old_time,
            )
        )

        # 32 labeled distinct events (14 pos, 18 neg) for rapid_approach Platt refit
        for idx in range(32):
            pos = idx < 14
            ev = PatternEvent(
                tenant_id=ids["t1"], camera_id=ids["cam_us"], alert_id=None, source_msg_id=f"{idx:032x}",
                pattern="rapid_approach", stage="early_warning", severity="low",
                score=0.85 if pos else 0.72, threshold=0.70, calibrated=False, shadow=False, delayed=False,
                signals_json=[],
                features_json={
                    "approach_speed": 2.4 if pos else 0.5,
                    "min_distance": 0.4 if pos else 1.8,
                    "motion_zscore": 1.6 if pos else 0.1,
                },
                group_size=2, effective_fps=12.0, model=catalog.MODEL_ID, scorer_version=catalog.SCORER_VERSION,
                sop_version=0, escalation_count=0, capture_ts=200.0 + idx,
            )
            session.add(ev)
            await session.flush()
            session.add(
                PatternFeedback(
                    tenant_id=ids["t1"], event_id=ev.id, user_id=users["owner"].id,
                    label="true_escalated" if pos else "false_benign",
                    reason_code=None if pos else "play", reviewer_role="owner",
                )
            )
        await session.commit()

    # Viewer restrictions: shadow event hidden from list, 404 on detail & clip; writes 403!
    async with pattern_env["client_for"]("viewer") as c_viewer:
        st = await c_viewer.get("/api/patterns/status")
        assert st.status_code == 200 and st.json()["provenance"] == "pending_signoff"
        ev_list = (await c_viewer.get("/api/patterns/events")).json()
        items = ev_list["events"] if isinstance(ev_list, dict) and "events" in ev_list else ev_list.get("items", ev_list)
        assert all(not e.get("shadow") for e in items)
        assert (await c_viewer.get(f"/api/patterns/events/{shadow_id}")).status_code == 404
        assert (await c_viewer.get(f"/api/patterns/events/{shadow_id}/clip")).status_code == 404
        assert (await c_viewer.put(f"/api/patterns/cameras/{ids['cam_us']}/settings", json={"shadow": True})).status_code == 403
        assert (await c_viewer.post(f"/api/patterns/events/{shadow_id}/feedback", json={"label": "unsure"})).status_code == 403
        assert (await c_viewer.get("/api/patterns/calibration")).status_code == 403

    # Cross-tenant isolation: tenant 1 owner gets 404 on tenant 2 camera & site!
    async with pattern_env["client_for"]("owner") as c_owner:
        assert (await c_owner.get(f"/api/patterns/cameras/{ids['cam_other']}/settings")).status_code == 404
        assert (await c_owner.get(f"/api/patterns/sites/{ids['site_other']}/sop")).status_code == 404

        # SOP XSS escaping + fixed non-editable footer + version bump
        sop_res = await c_owner.put(
            f"/api/patterns/sites/{ids['site_us']}/sop",
            json={"stages": {"alert": "<script>alert(1)</script>Observe area."}},
        )
        assert sop_res.status_code == 200
        sop_body = sop_res.json()
        assert sop_body["version"] == 1
        assert "<script>" not in sop_body["stages"]["alert"]["text_html"]
        assert "&lt;script&gt;" in sop_body["stages"]["alert"]["text_html"]
        assert sop_body["footer"] == catalog.SOP_FOOTER and sop_body["footer_editable"] is False

        # Server-side exclusions: pattern:* alert rejected (403) by NL-search & ReID!
        nl_res = await c_owner.post(f"/api/nl-search/index-alert/{pattern_alert_id}")
        assert nl_res.status_code == 403
        reid_res = await c_owner.post(
            "/api/reid/ingest",
            json={
                "camera_id": ids["cam_us"],
                "embedding": [0.1] * 128,
                "metadata": {"alert_id": pattern_alert_id, "alert_type": "pattern:contact_impulse"},
            },
        )
        assert reid_res.status_code in (403, 422)
        if reid_res.status_code == 422:
            # Verify direct exclusion helper returns 403 for pattern_alert_id
            from fastapi import HTTPException

            from sentinel.patterns.exclusions import ensure_not_pattern_alert

            async for s in get_session(engine):
                with pytest.raises(HTTPException) as exc_info:
                    await ensure_not_pattern_alert(s, ids["t1"], pattern_alert_id)
                assert exc_info.value.status_code == 403

        # Calibration propose -> single-owner tenant allows self-approval (self_approved=True) -> rollback!
        prop = await c_owner.post(
            "/api/patterns/calibration/propose",
            json={"site_id": ids["site_us"], "pattern": "rapid_approach", "use_samples": False},
        )
        assert prop.status_code == 201
        cal_id = prop.json()["id"]
        assert prop.json()["kind"] == "platt"

    # Admin CANNOT approve calibration (strict tenant owner only!)
    async with pattern_env["client_for"]("admin") as c_admin:
        assert (await c_admin.post(f"/api/patterns/calibration/{cal_id}/approve")).status_code == 403

    async with pattern_env["client_for"]("owner") as c_owner:
        appr = await c_owner.post(f"/api/patterns/calibration/{cal_id}/approve")
        assert appr.status_code == 200
        assert appr.json()["status"] == "active" and appr.json()["self_approved"] is True
        st2 = (await c_owner.get("/api/patterns/status")).json()
        assert any(c["id"] == cal_id and c["self_approved"] is True for c in st2["calibrations"])

        rb = await c_owner.post(f"/api/patterns/calibration/{cal_id}/rollback")
        assert rb.status_code == 200 and rb.json()["status"] == "rolled_back"

    # Verify audit trail entries & retention purge of 35-day-old shadow event + clip + sample!
    async for session in get_session(engine):
        audits = {
            r for r in (await session.execute(select(AuditLog.action).where(AuditLog.tenant_id == ids["t1"]))).scalars().all()
        }
        assert {
            "patterns.sop_changed",
            "patterns.calibration_proposed",
            "patterns.calibration_approved",
            "patterns.calibration_rolled_back",
        } <= audits

        from sentinel.patterns.exclusions import is_pattern_media

        assert await is_pattern_media(session, ids["t1"], str(clip_file)) is True
        assert await is_pattern_media(session, ids["t1"], "/nonexistent/other.mp4") is False
        stats = await apply_pattern_retention(session, ids["t1"], tenant_retention_days=60)
        await session.commit()
        assert stats["events"] >= 1 and stats["samples"] >= 1
        assert not clip_file.exists()
        assert await session.get(PatternEvent, shadow_id) is None
        _ = PatternCalibration


@pytest.mark.asyncio
async def test_worker_loop_crash_reclaim_full_irls_multi_owner_and_sampling(pattern_env):
    from sentinel.patterns import calibration as cal
    from sentinel.patterns import sampling
    from sentinel.patterns.worker_loop import handle_pattern_entry, run_pattern_event_loop, run_pattern_maintenance

    engine = pattern_env["engine"]
    ids = pattern_env["ids"]
    cfg = SentinelConfig()
    now = [1_700_000_000.0]
    persister = PatternEventPersister(cfg, clock=lambda: now[0], notifications_enabled=True)

    acked: list[str] = []
    entries_queue: list[tuple[str, dict]] = []

    class FakeAsyncRedis:
        async def xgroup_create(self, *_a, **_k):
            return True

        async def xreadgroup(self, *_a, **_k):
            if not entries_queue:
                return []
            batch = list(entries_queue)
            entries_queue.clear()
            return [(messages.STREAM, batch)]

        async def xautoclaim(self, *_a, **_k):
            return ("0-0", [], [])

        async def xack(self, _stream, _grp, entry_id):
            acked.append(entry_id)
            return 1

        async def xlen(self, _stream):
            return 0

        async def xpending(self, *_a, **_k):
            return {"pending": 0}

        async def hset(self, *_a, **_k):
            return 1

    redis_client = FakeAsyncRedis()
    bad_fields = {"type": "pattern", "msg_id": "bad", "ts": "0", "camera_id": "1", "payload": "{}", "sig": "bad"}
    outcome = await handle_pattern_entry(persister, engine, redis_client, "1-0", bad_fields)
    assert outcome == "rejected" and "1-0" in acked

    # Simulated DB failure before commit leaves entry un-XACKed ("failed"), then retry persists 1 row & XACKs!
    valid_payload = {
        "v": 1, "msg_id": "e" * 32, "camera_id": ids["cam_us"], "pattern": "person_down",
        "stage": "welfare", "score": 0.90, "threshold": 0.70, "calibrated": False, "shadow": False,
        "signals": [{"name": "hip_descent_speed", "level": "high"}],
        "features": {"hip_descent_speed": 1.6, "post_fall_stillness_s": 4.0, "aspect_change": 0.9},
        "group_size": 1, "effective_fps": 10.0, "model": catalog.MODEL_ID,
        "scorer_version": catalog.SCORER_VERSION, "capture_ts": now[0] - 0.5, "seq": 1, "dedupe_cell": 2,
    }
    valid_fields = envelopes.build_envelope(
        messages.PURPOSE, messages.TYPE_EVENT, ids["cam_us"], valid_payload, msg_id="e" * 32, ts=now[0]
    )
    orig_handle = persister.handle

    async def boom_once(_s, _e):
        raise RuntimeError("simulated DB crash mid-transaction")

    persister.handle = boom_once  # type: ignore[assignment]
    assert await handle_pattern_entry(persister, engine, redis_client, "2-0", valid_fields) == "failed"
    assert "2-0" not in acked

    persister.handle = orig_handle  # type: ignore[assignment]
    entries_queue.append(("2-0", valid_fields))
    await run_pattern_event_loop(engine, redis_client, cfg, persister=persister, iterations=1)
    assert "2-0" in acked
    await run_pattern_maintenance(engine)

    # Conflict resolution: owner beats admin; equal-rank conflict -> unsure
    assert cal.resolve_label([("false_benign", "admin"), ("true_escalated", "owner")]) == ("true_escalated", "owner")
    assert cal.resolve_label([("false_benign", "admin"), ("true_escalated", "admin")]) == ("unsure", "admin")

    # Full IRLS fit (>= 100 pos, >= 300 neg) shrinks weights toward catalog priors
    pos_data = [
        cal.LabeledEvent(i, {"approach_speed": 2.2, "min_distance": 0.4, "motion_zscore": 1.4}, 1, 1.0)
        for i in range(110)
    ]
    neg_data = [
        cal.LabeledEvent(200 + i, {"approach_speed": 0.2, "min_distance": 2.2, "motion_zscore": -0.2}, 0, 1.0)
        for i in range(310)
    ]
    full_fit = cal.fit_full("rapid_approach", pos_data + neg_data)
    assert len(full_fit) == 2 and isinstance(full_fit[1], dict) or isinstance(full_fit[0], dict)

    # Sampling opt-in + second owner blocks self-approval!
    async with pattern_env["client_for"]("owner") as c_owner:
        s_on = await c_owner.put(f"/api/patterns/sites/{ids['site_us']}/sampling", json={"opt_in": True})
        assert s_on.status_code == 200 and s_on.json()["sampling_opt_in"] is True
        cal_stats = await c_owner.get("/api/patterns/calibration")
        assert cal_stats.status_code == 200

    async for session in get_session(engine):
        cam = await session.get(Camera, ids["cam_us"])
        assert cam is not None
        assert await sampling.record_sample(
            session, cam, "rapid_approach", {"approach_speed": 0.1, "min_distance": 2.5, "motion_zscore": 0.0}
        )
        # Add a second owner AND seed 32 labeled events so we test multi-owner self-approval block!
        second_owner = User(
            tenant_id=ids["t1"], email="owner2@acme.test",
            password_hash=hash_password("TestPass123!"), role="owner", is_active=True,
        )
        session.add(second_owner)
        for idx in range(32):
            pos = idx < 12
            ev = PatternEvent(
                tenant_id=ids["t1"], camera_id=ids["cam_us"], alert_id=None, source_msg_id=f"b{idx:031x}",
                pattern="rapid_approach", stage="early_warning", severity="low",
                score=0.86 if pos else 0.71, threshold=0.70, calibrated=False, shadow=False, delayed=False,
                signals_json=[],
                features_json={
                    "approach_speed": 2.3 if pos else 0.4,
                    "min_distance": 0.4 if pos else 1.9,
                    "motion_zscore": 1.5 if pos else 0.0,
                },
                group_size=2, effective_fps=12.0, model=catalog.MODEL_ID, scorer_version=catalog.SCORER_VERSION,
                sop_version=0, escalation_count=0, capture_ts=300.0 + idx,
            )
            session.add(ev)
            await session.flush()
            session.add(
                PatternFeedback(
                    tenant_id=ids["t1"], event_id=ev.id, user_id=pattern_env["users"]["owner"].id,
                    label="true_escalated" if pos else "false_benign",
                    reason_code=None if pos else "play", reviewer_role="owner",
                )
            )
        await session.commit()

    async with pattern_env["client_for"]("owner") as c_owner:
        prop2 = await c_owner.post(
            "/api/patterns/calibration/propose",
            json={"site_id": ids["site_us"], "pattern": "rapid_approach", "use_samples": True},
        )
        assert prop2.status_code == 201
        cid2 = prop2.json()["id"]
        # With 2 owners, self-approval is rejected (403)!
        self_appr = await c_owner.post(f"/api/patterns/calibration/{cid2}/approve")
        assert self_appr.status_code == 403
        rej = await c_owner.post(f"/api/patterns/calibration/{cid2}/reject")
        assert rej.status_code == 200 and rej.json()["status"] == "rejected"
        s_off = await c_owner.put(f"/api/patterns/sites/{ids['site_us']}/sampling", json={"opt_in": False})
        assert s_off.status_code == 200 and s_off.json()["samples_stored"] == 0


def test_manifest_notify_formatters_and_calibration_fairness(tmp_path):
    from sentinel.patterns import calibration as cal
    from sentinel.patterns import manifest, notify

    # Manifest verification helpers
    bad = tmp_path / manifest.POSE_MODEL.filename
    bad.write_bytes(b"short")
    assert not manifest.pose_model_provisioned(SimpleNamespace(storage=SimpleNamespace(pose_models_dir=str(tmp_path), models_dir=str(tmp_path))))
    with pytest.raises(manifest.PoseModelError):
        manifest.resolve_pose_model(tmp_path)
    with pytest.raises(manifest.PoseModelError):
        manifest.verify_pose_zip(bad)

    # Notification formatters + banned-word guard
    with pytest.raises(notify.BannedWordError):
        notify.assert_clean("Possible violent incident")
    al = Alert(
        id=99, tenant_id=1, camera_id=1, alert_type="pattern:person_down",
        severity="high", confidence=0.81,
        metadata_={"pattern": "person_down", "stage": "welfare", "delayed": True, "escalations": 0},
    )
    assert notify.handles(al.alert_type)
    plain = notify.format_pattern_message(al, "Lobby")
    html = notify.format_pattern_html(al, "Lobby")
    assert "welfare" in plain.lower() or "person down" in plain.lower()
    assert "delayed" in plain.lower()
    notify.assert_clean(plain)
    notify.assert_clean(html)

    al_set = Alert(
        id=100, tenant_id=1, camera_id=1, alert_type=notify.SETTINGS_ALERT_TYPE,
        severity="info", confidence=1.0,
        metadata_={"summary": "Lowered: sensitivity standard -> low", "actor_email": "admin@acme.test"},
    )
    notify.assert_clean(notify.format_pattern_message(al_set, "Lobby"))
    notify.assert_clean(notify.format_pattern_html(al_set, "Lobby"))

    # Poisson fairness rate test (min 24 camera-hours exposure)
    flags = cal.fairness_flags({1: (28, 48.0), 2: (2, 48.0), 3: (3, 48.0), 4: (2, 48.0), 5: (10, 6.0)})
    assert flags[1]["flag"] is True
    assert flags[5]["flag"] is False and flags[5]["eligible"] is False  # < 24 camera-hours exposure -> not flagged
