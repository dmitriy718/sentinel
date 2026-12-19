"""Sentinel 4.5 Rank 33 tests (F4.15): DP-FedAvg clipping, Ed25519 site auth,
transactional DB privacy accountant, Migration 028 backfill, restart & concurrency tests.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key as rsa_keygen
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from httpx import ASGITransport, AsyncClient
import numpy as np
import pytest
from sqlalchemy import select, text, update

import sentinel.api.deps as deps
import sentinel.api.federated as federated_api
from sentinel.federated.dp_fedavg import (
    DPFedAvgCoordinator,
    NonceMismatchError,
    SiteAuthenticationError,
    SiteGradientUpdate,
    clip_l2_vector,
    sign_site_update,
    site_update_signing_payload,
    trimmed_mean_aggregate,
    verify_site_update_signature,
)
from sentinel.migrations.runner import MIGRATION_VERSIONS, run_migrations
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.fleet import (
    DPFederatedRound,
    DPFederatedRoundParticipant,
    DPPrivacyAccountant,
)
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.patterns import catalog
from sentinel.utils.security import hash_password


def _gen_site_keypair() -> tuple[Ed25519PrivateKey, str]:
    priv = Ed25519PrivateKey.generate()
    pub_pem = (
        priv.public_key()
        .public_bytes(encoding=Encoding.PEM, format=PublicFormat.SubjectPublicKeyInfo)
        .decode("ascii")
    )
    return priv, pub_pem


async def _enroll_sites(
    client: AsyncClient, site_ids: list[str]
) -> dict[str, tuple[Ed25519PrivateKey, str]]:
    keys: dict[str, tuple[Ed25519PrivateKey, str]] = {}
    for sid in site_ids:
        priv, pub_pem = _gen_site_keypair()
        resp = await client.post(
            "/api/federated/sites",
            json={"site_id": sid, "public_key_pem": pub_pem},
        )
        assert resp.status_code == 201, resp.text
        keys[sid] = (priv, pub_pem)
    return keys


def _build_signed_round_payload(
    *,
    tenant_id: int,
    round_nonce: str,
    site_keys: dict[str, tuple[Ed25519PrivateKey, str]],
    deltas: dict[str, dict[str, float]],
    pattern: str = "rapid_approach",
    model_id: str = catalog.MODEL_ID,
    scorer_version: str = catalog.SCORER_VERSION,
) -> dict:
    updates = []
    for sid, delta in deltas.items():
        priv, _ = site_keys[sid]
        sig = sign_site_update(
            priv,
            tenant_id=tenant_id,
            round_nonce=round_nonce,
            pattern=pattern,
            model_id=model_id,
            scorer_version=scorer_version,
            site_id=sid,
            delta=delta,
        )
        updates.append(
            {
                "site_id": sid,
                "delta": delta,
                "round_nonce": round_nonce,
                "signature_b64": sig,
            }
        )
    return {
        "pattern": pattern,
        "model_id": model_id,
        "scorer_version": scorer_version,
        "round_nonce": round_nonce,
        "updates": updates,
    }


def test_dp_fedavg_privacy_isolation_clipping_and_budget_exhaustion():
    src = (
        Path(__file__).resolve().parent.parent / "sentinel" / "federated" / "dp_fedavg.py"
    ).read_text()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("sentinel.faces")
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("sentinel.faces")

    # Ensure process-local budget dictionary has been eliminated from API module
    assert not hasattr(federated_api, "_tenant_coordinators")

    # Non-allowlisted features must be rejected cleanly
    with pytest.raises(ValueError, match="allowlisted"):
        clip_l2_vector({"face_embedding": 0.5, "approach_speed": 1.0}, max_norm=1.0)

    # Massive adversarial magnitude clipped strictly <= max_norm
    clipped = clip_l2_vector({"approach_speed": 100.0, "min_distance": 100.0}, max_norm=2.0)
    norm = float(np.linalg.norm(clipped))
    assert norm == pytest.approx(2.0, abs=1e-5)

    # Byzantine outlier trimmed cleanly by trimmed mean
    vecs = [
        np.array([1.0, 0.0]),
        np.array([1.1, 0.0]),
        np.array([0.9, 0.0]),
        np.array([500.0, 500.0]),
    ]
    tmean = trimmed_mean_aggregate(vecs, trim_fraction=0.25)
    assert float(tmean[0]) < 2.0 and float(tmean[1]) < 1.0

    # Strict epsilon budget enforcement + minimum quorum + duplicate site_id rejection
    coord = DPFedAvgCoordinator(
        clip_norm=1.0,
        noise_multiplier=1.2,
        delta_target=1e-5,
        max_epsilon_budget=10.0,
        min_quorum=3,
    )
    updates = [
        SiteGradientUpdate(
            site_id=f"site-{i}",
            delta={"approach_speed": 0.2 * (i + 1), "min_distance": -0.1},
        )
        for i in range(3)
    ]

    # Duplicate site_id rejected BEFORE quorum count
    dup_updates = [updates[0], updates[0], updates[1]]
    with pytest.raises(ValueError, match="Duplicate site_id"):
        coord.aggregate_round(
            pattern="rapid_approach",
            model_id=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            updates=dup_updates,
        )

    r1 = coord.aggregate_round(
        pattern="rapid_approach",
        model_id=catalog.MODEL_ID,
        scorer_version=catalog.SCORER_VERSION,
        updates=updates,
    )
    assert r1.quorum_count == 3 and r1.epsilon_spent > 0.0
    assert r1.accounting["mechanism"] == "gaussian_basic_composition"
    assert r1.accounting["adjacency_definition"] == "site_level_single_update_add_remove"
    assert coord.remaining_epsilon < 10.0

    # Refuses quorum < 3
    with pytest.raises(ValueError, match="quorum"):
        coord.aggregate_round(
            pattern="rapid_approach",
            model_id=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            updates=updates[:2],
        )

    # Spend remaining budget until fail-closed exhaustion
    with pytest.raises(RuntimeError, match="Privacy budget"):
        for _ in range(25):
            coord.aggregate_round(
                pattern="rapid_approach",
                model_id=catalog.MODEL_ID,
                scorer_version=catalog.SCORER_VERSION,
                updates=updates,
            )


def test_dp_fedavg_ed25519_site_signing_and_verification():
    keys = {f"site-{i}": _gen_site_keypair() for i in range(3)}
    enrolled = {sid: pub for sid, (_, pub) in keys.items()}
    nonce = "nonce-round-1"

    preimage_a = site_update_signing_payload(
        tenant_id=7,
        round_nonce=nonce,
        pattern="rapid_approach",
        model_id=catalog.MODEL_ID,
        scorer_version=catalog.SCORER_VERSION,
        site_id="site-0",
        delta={"min_distance": -0.1, "approach_speed": 0.2},
    )
    preimage_b = site_update_signing_payload(
        tenant_id=7,
        round_nonce=nonce,
        pattern="rapid_approach",
        model_id=catalog.MODEL_ID,
        scorer_version=catalog.SCORER_VERSION,
        site_id="site-0",
        delta={"approach_speed": 0.2, "min_distance": -0.1},
    )
    assert preimage_a == preimage_b

    signed_updates = []
    for i in range(3):
        sid = f"site-{i}"
        delta = {"approach_speed": 0.1 * (i + 1)}
        sig = sign_site_update(
            keys[sid][0],
            tenant_id=7,
            round_nonce=nonce,
            pattern="rapid_approach",
            model_id=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            site_id=sid,
            delta=delta,
        )
        assert verify_site_update_signature(
            keys[sid][1],
            signature_b64=sig,
            tenant_id=7,
            round_nonce=nonce,
            pattern="rapid_approach",
            model_id=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            site_id=sid,
            delta=delta,
        )
        # Tampering tenant_id invalidates signature
        assert not verify_site_update_signature(
            keys[sid][1],
            signature_b64=sig,
            tenant_id=8,
            round_nonce=nonce,
            pattern="rapid_approach",
            model_id=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            site_id=sid,
            delta=delta,
        )
        signed_updates.append(
            SiteGradientUpdate(
                site_id=sid,
                delta=delta,
                signature_b64=sig,
                round_nonce=nonce,
                model_id=catalog.MODEL_ID,
                scorer_version=catalog.SCORER_VERSION,
            )
        )

    coord = DPFedAvgCoordinator(max_epsilon_budget=10.0, min_quorum=3)
    res = coord.aggregate_round(
        pattern="rapid_approach",
        model_id=catalog.MODEL_ID,
        scorer_version=catalog.SCORER_VERSION,
        updates=signed_updates,
        tenant_id=7,
        expected_round_nonce=nonce,
        enrolled_site_keys=enrolled,
    )
    assert res.quorum_count == 3

    # Wrong nonce fails closed
    with pytest.raises(NonceMismatchError):
        coord.aggregate_round(
            pattern="rapid_approach",
            model_id=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            updates=signed_updates,
            tenant_id=7,
            expected_round_nonce="different-nonce",
            enrolled_site_keys=enrolled,
        )

    # Forged signature fails closed
    forged = list(signed_updates)
    forged[0] = SiteGradientUpdate(
        site_id="site-0",
        delta={"approach_speed": 0.99},  # tampered delta
        signature_b64=signed_updates[0].signature_b64,
        round_nonce=nonce,
    )
    with pytest.raises(SiteAuthenticationError):
        coord.aggregate_round(
            pattern="rapid_approach",
            model_id=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            updates=forged,
            tenant_id=7,
            expected_round_nonce=nonce,
            enrolled_site_keys=enrolled,
        )


@pytest.mark.asyncio
async def test_federated_dp_round_api_persistence(authed_client, viewer_client):
    viewer, _ = viewer_client
    denied = await viewer.post(
        "/api/federated/rounds",
        json={
            "pattern": "rapid_approach",
            "updates": [
                {"site_id": "s1", "delta": {"approach_speed": 0.2}},
                {"site_id": "s2", "delta": {"approach_speed": 0.3}},
                {"site_id": "s3", "delta": {"approach_speed": 0.1}},
            ],
        },
    )
    assert denied.status_code == 403

    _, sample_pub = _gen_site_keypair()
    assert (
        await viewer.post(
            "/api/federated/sites",
            json={"site_id": "s1", "public_key_pem": sample_pub},
        )
    ).status_code == 403
    assert (await viewer.post("/api/federated/rounds/challenge")).status_code == 403

    # Reject non-Ed25519 (RSA) key during enrollment
    rsa_pub_pem = (
        rsa_keygen(public_exponent=65537, key_size=2048)
        .public_key()
        .public_bytes(encoding=Encoding.PEM, format=PublicFormat.SubjectPublicKeyInfo)
        .decode("ascii")
    )
    bad_key = await authed_client.post(
        "/api/federated/sites",
        json={"site_id": "rsa-site", "public_key_pem": rsa_pub_pem},
    )
    assert bad_key.status_code == 422

    # Owner enrolls 3 Ed25519 site keys
    site_keys = await _enroll_sites(authed_client, ["s1", "s2", "s3"])
    sites_resp = await authed_client.get("/api/federated/sites")
    assert sites_resp.status_code == 200
    assert {s["site_id"] for s in sites_resp.json()["sites"]} == {"s1", "s2", "s3"}

    challenge = await authed_client.post("/api/federated/rounds/challenge")
    assert challenge.status_code == 200
    ch_body = challenge.json()
    tenant_id = ch_body["tenant_id"]
    nonce = ch_body["active_round_nonce"]
    assert nonce and ch_body["remaining_epsilon"] == pytest.approx(10.0)

    payload = _build_signed_round_payload(
        tenant_id=tenant_id,
        round_nonce=nonce,
        site_keys=site_keys,
        deltas={
            "s1": {"approach_speed": 0.2},
            "s2": {"approach_speed": 0.3},
            "s3": {"approach_speed": 0.1},
        },
    )
    ok = await authed_client.post("/api/federated/rounds", json=payload)
    assert ok.status_code == 201, ok.text
    body = ok.json()
    assert body["quorum_count"] == 3
    assert body["epsilon_spent"] > 0.0
    assert body["cumulative_epsilon"] == pytest.approx(body["epsilon_spent"])
    assert body["remaining_epsilon"] == pytest.approx(10.0 - body["epsilon_spent"], abs=1e-5)
    assert body["next_round_nonce"] != nonce
    assert body["participants"] == ["s1", "s2", "s3"]

    status_resp = await authed_client.get("/api/federated/status")
    assert status_resp.status_code == 200
    st = status_resp.json()
    assert st["cumulative_epsilon"] == pytest.approx(body["cumulative_epsilon"])
    assert st["remaining_epsilon"] == pytest.approx(body["remaining_epsilon"])
    assert st["enrolled_sites_count"] == 3
    assert st["active_round_nonce"] == body["next_round_nonce"]

    listed = await authed_client.get("/api/federated/rounds")
    assert listed.status_code == 200 and len(listed.json()["rounds"]) == 1
    assert listed.json()["remaining_epsilon"] == pytest.approx(body["remaining_epsilon"])


@pytest.mark.asyncio
async def test_federated_dp_restart_persistence(tmp_path):
    """Completed round budget must survive full engine/app teardown & restart."""
    from sentinel.main import app

    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'federated_restart.db').as_posix()}"

    # Boot 1: migrate, seed, enroll sites, execute round 1
    engine1 = get_engine(db_url)
    try:
        async with engine1.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async for session in get_session(engine1):
            tenant = Tenant(name="RestartTenant", slug="restart-tenant")
            session.add(tenant)
            await session.flush()
            owner = User(
                tenant_id=tenant.id,
                email="restart-owner@test.com",
                password_hash=hash_password("password123"),
                role="owner",
            )
            session.add(owner)
            await session.commit()
            tenant_id = tenant.id

        async def override1():
            async for s in get_session(engine1):
                yield s

        app.dependency_overrides[deps.get_db_session] = override1
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client1:
            login1 = await client1.post(
                "/api/auth/login",
                json={"email": "restart-owner@test.com", "password": "password123"},
            )
            client1.headers["Authorization"] = f"Bearer {login1.json()['access_token']}"

            site_keys = await _enroll_sites(client1, ["s1", "s2", "s3"])
            nonce = (await client1.post("/api/federated/rounds/challenge")).json()[
                "active_round_nonce"
            ]
            payload = _build_signed_round_payload(
                tenant_id=tenant_id,
                round_nonce=nonce,
                site_keys=site_keys,
                deltas={
                    "s1": {"approach_speed": 0.25},
                    "s2": {"approach_speed": 0.15},
                    "s3": {"approach_speed": 0.35},
                },
            )
            r1 = await client1.post("/api/federated/rounds", json=payload)
            assert r1.status_code == 201, r1.text
            r1_body = r1.json()
            expected_cum = r1_body["cumulative_epsilon"]
            expected_rem = r1_body["remaining_epsilon"]
            expected_nonce = r1_body["next_round_nonce"]
            assert expected_cum > 0.0
    finally:
        app.dependency_overrides.clear()
        deps._engine = None
        await engine1.dispose()

    # Simulate process restart: clear in-memory caches and open brand-new engine
    federated_api._sqlite_engine_locks.clear()
    engine2 = get_engine(db_url)
    try:
        async def override2():
            async for s in get_session(engine2):
                yield s

        app.dependency_overrides[deps.get_db_session] = override2
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client2:
            login2 = await client2.post(
                "/api/auth/login",
                json={"email": "restart-owner@test.com", "password": "password123"},
            )
            client2.headers["Authorization"] = f"Bearer {login2.json()['access_token']}"

            st = (await client2.get("/api/federated/status")).json()
            assert st["cumulative_epsilon"] == pytest.approx(expected_cum)
            assert st["cumulative_epsilon"] > 0.0
            assert st["remaining_epsilon"] == pytest.approx(expected_rem)
            assert st["round_counter"] == 1
            assert st["active_round_nonce"] == expected_nonce
            assert st["enrolled_sites_count"] == 3
    finally:
        app.dependency_overrides.clear()
        await engine2.dispose()


@pytest.mark.asyncio
async def test_federated_dp_concurrent_budget_exhaustion(tmp_path):
    """Two concurrent POST /api/federated/rounds competing for final epsilon slice cannot double-spend."""
    from sentinel.main import app

    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'federated_concurrent.db').as_posix()}"
    engine = get_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async for session in get_session(engine):
            tenant = Tenant(name="ConcurrentTenant", slug="concurrent-tenant")
            session.add(tenant)
            await session.flush()
            owner = User(
                tenant_id=tenant.id,
                email="concurrent-owner@test.com",
                password_hash=hash_password("password123"),
                role="owner",
            )
            session.add(owner)
            await session.commit()
            tenant_id = tenant.id

        async def override():
            async for s in get_session(engine):
                yield s

        app.dependency_overrides[deps.get_db_session] = override
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client_a,
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client_b,
        ):
            login = await client_a.post(
                "/api/auth/login",
                json={"email": "concurrent-owner@test.com", "password": "password123"},
            )
            token = login.json()["access_token"]
            client_a.headers["Authorization"] = f"Bearer {token}"
            client_b.headers["Authorization"] = f"Bearer {token}"

            site_keys = await _enroll_sites(client_a, ["s1", "s2", "s3"])
            ch = (await client_a.post("/api/federated/rounds/challenge")).json()
            nonce = ch["active_round_nonce"]

            # Restrict max_epsilon_budget so ONLY ONE round can fit (round_eps ~ 4.037, 2 rounds ~ 8.075)
            async for session in get_session(engine):
                await session.execute(
                    update(DPPrivacyAccountant)
                    .where(DPPrivacyAccountant.tenant_id == tenant_id)
                    .values(max_epsilon_budget=5.0)
                )
                await session.commit()

            payload = _build_signed_round_payload(
                tenant_id=tenant_id,
                round_nonce=nonce,
                site_keys=site_keys,
                deltas={
                    "s1": {"approach_speed": 0.2},
                    "s2": {"approach_speed": 0.3},
                    "s3": {"approach_speed": 0.4},
                },
            )

            resp_a, resp_b = await asyncio.gather(
                client_a.post("/api/federated/rounds", json=payload),
                client_b.post("/api/federated/rounds", json=payload),
            )
            statuses = sorted([resp_a.status_code, resp_b.status_code])
            assert statuses[0] == 201, f"Expected 1 success, got {statuses}: {resp_a.text} | {resp_b.text}"
            assert statuses[1] in (409, 429), f"Expected 429/409 for loser, got {statuses}"

            async for session in get_session(engine):
                acct = (
                    await session.execute(
                        select(DPPrivacyAccountant).where(
                            DPPrivacyAccountant.tenant_id == tenant_id
                        )
                    )
                ).scalar_one()
                assert acct.round_counter == 1
                assert acct.cumulative_epsilon <= acct.max_epsilon_budget
                rounds = (
                    await session.execute(
                        select(DPFederatedRound).where(DPFederatedRound.tenant_id == tenant_id)
                    )
                ).scalars().all()
                assert len(rounds) == 1
                participants = (
                    await session.execute(
                        select(DPFederatedRoundParticipant).where(
                            DPFederatedRoundParticipant.round_id == rounds[0].id
                        )
                    )
                ).scalars().all()
                assert len(participants) == 3
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_federated_dp_cross_engine_concurrent_budget_exhaustion(tmp_path):
    """Two independent DB engines (no shared Python lock) racing on final epsilon slice cannot double-spend."""
    from fastapi import FastAPI
    from sentinel.api.auth import router as auth_router

    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'federated_cross_engine.db').as_posix()}"
    engine_a = get_engine(db_url)
    engine_b = get_engine(db_url)
    try:
        async with engine_a.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async for session in get_session(engine_a):
            tenant = Tenant(name="CrossEngineTenant", slug="cross-engine-tenant")
            session.add(tenant)
            await session.flush()
            owner = User(
                tenant_id=tenant.id,
                email="cross-owner@test.com",
                password_hash=hash_password("password123"),
                role="owner",
            )
            session.add(owner)
            await session.commit()
            tenant_id = tenant.id

        def _make_mini_app(eng):
            mini = FastAPI()
            mini.include_router(auth_router)
            mini.include_router(federated_api.router)

            async def _override():
                async for s in get_session(eng):
                    yield s

            mini.dependency_overrides[deps.get_db_session] = _override
            return mini

        app_a = _make_mini_app(engine_a)
        app_b = _make_mini_app(engine_b)

        async with (
            AsyncClient(transport=ASGITransport(app=app_a), base_url="http://test") as client_a,
            AsyncClient(transport=ASGITransport(app=app_b), base_url="http://test") as client_b,
        ):
            token = (
                await client_a.post(
                    "/api/auth/login",
                    json={"email": "cross-owner@test.com", "password": "password123"},
                )
            ).json()["access_token"]
            client_a.headers["Authorization"] = f"Bearer {token}"
            client_b.headers["Authorization"] = f"Bearer {token}"

            site_keys = await _enroll_sites(client_a, ["s1", "s2", "s3"])
            nonce = (await client_a.post("/api/federated/rounds/challenge")).json()[
                "active_round_nonce"
            ]

            async for session in get_session(engine_a):
                await session.execute(
                    update(DPPrivacyAccountant)
                    .where(DPPrivacyAccountant.tenant_id == tenant_id)
                    .values(max_epsilon_budget=5.0)
                )
                await session.commit()

            payload = _build_signed_round_payload(
                tenant_id=tenant_id,
                round_nonce=nonce,
                site_keys=site_keys,
                deltas={
                    "s1": {"approach_speed": 0.2},
                    "s2": {"approach_speed": 0.3},
                    "s3": {"approach_speed": 0.4},
                },
            )

            resp_a, resp_b = await asyncio.gather(
                client_a.post("/api/federated/rounds", json=payload),
                client_b.post("/api/federated/rounds", json=payload),
            )
            statuses = sorted([resp_a.status_code, resp_b.status_code])
            assert statuses[0] == 201, f"Expected 1 success, got {statuses}: {resp_a.text} | {resp_b.text}"
            assert statuses[1] in (409, 429), f"Expected 429/409 for loser, got {statuses}"

            async for session in get_session(engine_a):
                acct = (
                    await session.execute(
                        select(DPPrivacyAccountant).where(
                            DPPrivacyAccountant.tenant_id == tenant_id
                        )
                    )
                ).scalar_one()
                assert acct.round_counter == 1
                assert acct.cumulative_epsilon <= acct.max_epsilon_budget
    finally:
        await engine_a.dispose()
        await engine_b.dispose()


@pytest.mark.asyncio
async def test_federated_dp_duplicate_site_id_rejected(authed_client):
    site_keys = await _enroll_sites(authed_client, ["s1", "s2", "s3"])
    ch = (await authed_client.post("/api/federated/rounds/challenge")).json()
    tenant_id = ch["tenant_id"]
    nonce = ch["active_round_nonce"]

    sig_s1 = sign_site_update(
        site_keys["s1"][0],
        tenant_id=tenant_id,
        round_nonce=nonce,
        pattern="rapid_approach",
        model_id=catalog.MODEL_ID,
        scorer_version=catalog.SCORER_VERSION,
        site_id="s1",
        delta={"approach_speed": 0.2},
    )
    sig_s2 = sign_site_update(
        site_keys["s2"][0],
        tenant_id=tenant_id,
        round_nonce=nonce,
        pattern="rapid_approach",
        model_id=catalog.MODEL_ID,
        scorer_version=catalog.SCORER_VERSION,
        site_id="s2",
        delta={"approach_speed": 0.3},
    )

    resp = await authed_client.post(
        "/api/federated/rounds",
        json={
            "pattern": "rapid_approach",
            "round_nonce": nonce,
            "updates": [
                {"site_id": "s1", "delta": {"approach_speed": 0.2}, "round_nonce": nonce, "signature_b64": sig_s1},
                {"site_id": "s1", "delta": {"approach_speed": 0.2}, "round_nonce": nonce, "signature_b64": sig_s1},
                {"site_id": "s2", "delta": {"approach_speed": 0.3}, "round_nonce": nonce, "signature_b64": sig_s2},
            ],
        },
    )
    assert resp.status_code == 422
    assert "duplicate" in resp.json()["detail"].lower()

    st = (await authed_client.get("/api/federated/status")).json()
    assert st["cumulative_epsilon"] == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_federated_dp_forged_unsigned_revoked_and_replayed_rejected(authed_client):
    site_keys = await _enroll_sites(authed_client, ["s1", "s2", "s3"])
    ch = (await authed_client.post("/api/federated/rounds/challenge")).json()
    tenant_id = ch["tenant_id"]
    nonce = ch["active_round_nonce"]

    valid_payload = _build_signed_round_payload(
        tenant_id=tenant_id,
        round_nonce=nonce,
        site_keys=site_keys,
        deltas={
            "s1": {"approach_speed": 0.2},
            "s2": {"approach_speed": 0.3},
            "s3": {"approach_speed": 0.1},
        },
    )

    # 1. Unsigned update rejected (401) with zero debit
    unsigned = {
        **valid_payload,
        "updates": [
            {**valid_payload["updates"][0], "signature_b64": None},
            valid_payload["updates"][1],
            valid_payload["updates"][2],
        ],
    }
    r_unsigned = await authed_client.post("/api/federated/rounds", json=unsigned)
    assert r_unsigned.status_code in (401, 422)
    assert (await authed_client.get("/api/federated/status")).json()["cumulative_epsilon"] == 0.0

    # 2. Forged signature (wrong key / tampered delta) rejected (401) with zero debit
    attacker_priv, _ = _gen_site_keypair()
    forged_sig = sign_site_update(
        attacker_priv,
        tenant_id=tenant_id,
        round_nonce=nonce,
        pattern="rapid_approach",
        model_id=catalog.MODEL_ID,
        scorer_version=catalog.SCORER_VERSION,
        site_id="s1",
        delta={"approach_speed": 0.2},
    )
    forged = {
        **valid_payload,
        "updates": [
            {**valid_payload["updates"][0], "signature_b64": forged_sig},
            valid_payload["updates"][1],
            valid_payload["updates"][2],
        ],
    }
    r_forged = await authed_client.post("/api/federated/rounds", json=forged)
    assert r_forged.status_code == 401
    assert (await authed_client.get("/api/federated/status")).json()["cumulative_epsilon"] == 0.0

    # 3. Revoked site rejected (401) with zero debit
    rev = await authed_client.delete("/api/federated/sites/s3")
    assert rev.status_code == 200 and rev.json()["is_active"] is False
    r_revoked = await authed_client.post("/api/federated/rounds", json=valid_payload)
    assert r_revoked.status_code == 401
    assert (await authed_client.get("/api/federated/status")).json()["cumulative_epsilon"] == 0.0

    # Re-enroll s3 with same public key -> valid round succeeds
    re_enroll = await authed_client.post(
        "/api/federated/sites",
        json={"site_id": "s3", "public_key_pem": site_keys["s3"][1]},
    )
    assert re_enroll.status_code == 201

    r_ok = await authed_client.post("/api/federated/rounds", json=valid_payload)
    assert r_ok.status_code == 201
    spent_after_r1 = r_ok.json()["cumulative_epsilon"]
    assert spent_after_r1 > 0.0

    # 4. Exact replay of already-used nonce rejected (409) with zero additional debit
    r_replay = await authed_client.post("/api/federated/rounds", json=valid_payload)
    assert r_replay.status_code in (409, 422)
    st_after_replay = (await authed_client.get("/api/federated/status")).json()
    assert st_after_replay["cumulative_epsilon"] == pytest.approx(spent_after_r1)
    assert st_after_replay["round_counter"] == 1

    # 5. Wrong/stale nonce signed validly rejected (409) with zero additional debit
    wrong_nonce_payload = _build_signed_round_payload(
        tenant_id=tenant_id,
        round_nonce="stale-or-fabricated-nonce",
        site_keys=site_keys,
        deltas={
            "s1": {"approach_speed": 0.2},
            "s2": {"approach_speed": 0.3},
            "s3": {"approach_speed": 0.1},
        },
    )
    r_wrong_nonce = await authed_client.post("/api/federated/rounds", json=wrong_nonce_payload)
    assert r_wrong_nonce.status_code in (409, 422)
    assert (await authed_client.get("/api/federated/status")).json()[
        "cumulative_epsilon"
    ] == pytest.approx(spent_after_r1)


@pytest.mark.asyncio
async def test_federated_dp_cross_tenant_isolation(tmp_path):
    """Tenant B cannot use Tenant A's enrolled site keys or view/debit Tenant A's accountant."""
    from sentinel.main import app

    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'federated_tenants.db').as_posix()}"
    engine = get_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async for session in get_session(engine):
            ta = Tenant(name="TenantA", slug="tenant-a")
            tb = Tenant(name="TenantB", slug="tenant-b")
            session.add_all([ta, tb])
            await session.flush()
            ua = User(
                tenant_id=ta.id,
                email="owner-a@test.com",
                password_hash=hash_password("password123"),
                role="owner",
            )
            ub = User(
                tenant_id=tb.id,
                email="owner-b@test.com",
                password_hash=hash_password("password123"),
                role="owner",
            )
            session.add_all([ua, ub])
            await session.commit()
            tenant_a_id, tenant_b_id = ta.id, tb.id

        async def override():
            async for s in get_session(engine):
                yield s

        app.dependency_overrides[deps.get_db_session] = override
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client_a,
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client_b,
        ):
            tok_a = (
                await client_a.post(
                    "/api/auth/login",
                    json={"email": "owner-a@test.com", "password": "password123"},
                )
            ).json()["access_token"]
            tok_b = (
                await client_b.post(
                    "/api/auth/login",
                    json={"email": "owner-b@test.com", "password": "password123"},
                )
            ).json()["access_token"]
            client_a.headers["Authorization"] = f"Bearer {tok_a}"
            client_b.headers["Authorization"] = f"Bearer {tok_b}"

            # Tenant A enrolls sites and completes a round
            keys_a = await _enroll_sites(client_a, ["s1", "s2", "s3"])
            nonce_a = (await client_a.post("/api/federated/rounds/challenge")).json()[
                "active_round_nonce"
            ]
            payload_a = _build_signed_round_payload(
                tenant_id=tenant_a_id,
                round_nonce=nonce_a,
                site_keys=keys_a,
                deltas={
                    "s1": {"approach_speed": 0.2},
                    "s2": {"approach_speed": 0.3},
                    "s3": {"approach_speed": 0.1},
                },
            )
            r_a = await client_a.post("/api/federated/rounds", json=payload_a)
            assert r_a.status_code == 201
            spent_a = r_a.json()["cumulative_epsilon"]

            # Tenant B sees completely isolated zero budget, zero sites, zero rounds
            st_b = (await client_b.get("/api/federated/status")).json()
            assert st_b["tenant_id"] == tenant_b_id
            assert st_b["cumulative_epsilon"] == pytest.approx(0.0)
            assert st_b["enrolled_sites_count"] == 0
            assert (await client_b.get("/api/federated/sites")).json()["sites"] == []
            assert (await client_b.get("/api/federated/rounds")).json()["rounds"] == []

            # Tenant B cannot revoke Tenant A's site
            assert (await client_b.delete("/api/federated/sites/s1")).status_code == 404

            # Tenant B cannot use Tenant A's keys to submit a round
            nonce_b = st_b["active_round_nonce"]
            cross_payload = _build_signed_round_payload(
                tenant_id=tenant_b_id,
                round_nonce=nonce_b,
                site_keys=keys_a,
                deltas={
                    "s1": {"approach_speed": 0.2},
                    "s2": {"approach_speed": 0.3},
                    "s3": {"approach_speed": 0.1},
                },
            )
            r_cross = await client_b.post("/api/federated/rounds", json=cross_payload)
            assert r_cross.status_code == 401

            # Verify neither tenant's accountant was modified by cross-tenant attempt
            assert (await client_a.get("/api/federated/status")).json()[
                "cumulative_epsilon"
            ] == pytest.approx(spent_a)
            assert (await client_b.get("/api/federated/status")).json()[
                "cumulative_epsilon"
            ] == pytest.approx(0.0)
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_migration_028_backfills_historical_epsilon(tmp_path):
    """Migration 028 creates accountant/site-key/participant tables and backfills historical epsilon."""
    db_path = tmp_path / "mig028.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                "CREATE TABLE schema_migrations (version VARCHAR(20) PRIMARY KEY, applied_at DATETIME NOT NULL)"
            )
            await conn.exec_driver_sql(
                "CREATE TABLE tenants (id INTEGER PRIMARY KEY, name VARCHAR(255), slug VARCHAR(63) NOT NULL)"
            )
            await conn.exec_driver_sql(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, email VARCHAR(255) NOT NULL)"
            )
            await conn.exec_driver_sql(
                """
                CREATE TABLE dp_federated_rounds (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL,
                    model_id VARCHAR(64) NOT NULL,
                    scorer_version VARCHAR(64) NOT NULL,
                    pattern VARCHAR(64) NOT NULL,
                    quorum_count INTEGER NOT NULL,
                    epsilon_spent FLOAT NOT NULL,
                    delta_target FLOAT NOT NULL,
                    aggregated_payload_json JSON NOT NULL,
                    created_at DATETIME NOT NULL
                )
                """
            )
            await conn.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:v, '2026-12-19T00:00:00+00:00')"
                ),
                [{"v": v} for v in MIGRATION_VERSIONS if v != "028"],
            )
            await conn.exec_driver_sql("INSERT INTO tenants(id, name, slug) VALUES (1, 'T1', 't1')")
            await conn.exec_driver_sql(
                """
                INSERT INTO dp_federated_rounds
                    (tenant_id, model_id, scorer_version, pattern, quorum_count, epsilon_spent, delta_target, aggregated_payload_json, created_at)
                VALUES
                    (1, 'm1', 'v1', 'rapid_approach', 3, 2.5, 0.00001, '{}', '2026-12-18T00:00:00+00:00'),
                    (1, 'm1', 'v1', 'rapid_approach', 3, 1.5, 0.00001, '{}', '2026-12-19T00:00:00+00:00')
                """
            )

        assert await run_migrations(engine) == ["028"]
        assert await run_migrations(engine) == []

        async with engine.connect() as conn:
            tables = {
                r[0]
                for r in (
                    await conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'")
                )
            }
            assert {
                "dp_privacy_accountants",
                "federated_site_keys",
                "dp_federated_round_participants",
            } <= tables

            row = (
                await conn.exec_driver_sql(
                    "SELECT tenant_id, cumulative_epsilon, round_counter, max_epsilon_budget, active_round_nonce "
                    "FROM dp_privacy_accountants WHERE tenant_id = 1"
                )
            ).one()
            assert row[0] == 1
            assert row[1] == pytest.approx(4.0)
            assert row[2] == 2
            assert row[3] == pytest.approx(10.0)
            assert isinstance(row[4], str) and len(row[4]) >= 16
    finally:
        await engine.dispose()
