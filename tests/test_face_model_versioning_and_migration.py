"""Tests for Rank 13: Face embedding model/dim/encryption versioning (Migration 025) & reversible gallery migration."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import cv2
import fakeredis
import numpy as np
import pytest
from sqlalchemy import inspect, select, text

from sentinel.compliance.gate import (
    AUDIENCE_CONSENTED_POPULATION,
    CameraGateInput,
    evaluate_camera_gate,
)
from sentinel.compliance.policy import current_policy_hash
from sentinel.faces import crypto as face_crypto
from sentinel.faces import engine as fe
from sentinel.faces import messages
from sentinel.faces.gallery import (
    EMBEDDING_MODEL,
    decrypt_embedding,
    decrypt_suppression,
    embedding_from_bytes,
    embedding_to_bytes,
    encrypt_embedding,
    encrypt_suppression,
    load_gallery,
)
from sentinel.faces.gates import AUTO_ENROLL_ATTESTATION_VERSION, CameraFaceContext
from sentinel.faces.matching import l2n
from sentinel.faces.migration import (
    GalleryMigrationError,
    GalleryModelMigration,
)
from sentinel.faces.model_manifest import (
    EMBEDDING_MODELS,
    FACE_MODELS,
    EmbeddingModelSpec,
    FaceModelError,
    UnknownEmbeddingModelError,
    get_embedding_model_spec,
    register_embedding_model_spec,
    unregister_embedding_model_spec,
)
from sentinel.faces.persist import FaceEventPersister, utcnow
from sentinel.faces.service import EVENTS_STREAM, FacesService
from sentinel.inference.trace import InferenceTrace
from sentinel.migrations.runner import MIGRATION_VERSIONS, run_migrations
from sentinel.models.base import get_engine, get_session
from sentinel.models.face import (
    FaceSettings,
    FaceSuppressionTemplate,
    KnownFace,
    KnownFaceSample,
    Site,
)
from tests.conftest import _make_client, _seed_base, _setup_db

TEST_512_MODEL = "test-arcface-512d"
TEST_512_SPEC = EmbeddingModelSpec(
    model_id=TEST_512_MODEL,
    dim=512,
    input_size=(112, 112),
    encryption_version="v2",
    norm="l2",
    sha256="a" * 64,
    size_bytes=123_456,
    commercial_clean=True,
)


@pytest.fixture
def registered_512d_model():
    register_embedding_model_spec(TEST_512_SPEC, overwrite=True)
    try:
        yield TEST_512_SPEC
    finally:
        unregister_embedding_model_spec(TEST_512_MODEL)


def _unit_vec(dim: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return l2n(rng.normal(size=dim).astype(np.float32))


def _near_vec(base: np.ndarray, sim: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    noise = l2n(rng.normal(size=base.shape[0]).astype(np.float32))
    noise = l2n(noise - float(np.dot(noise, base)) * base)
    return l2n(sim * base + float(np.sqrt(max(0.0, 1.0 - sim * sim))) * noise)


# ── 1. Model/Dimension/Encryption Registry ───────────────────────────────


def test_registry_preserves_face_models_and_validates_specs(registered_512d_model):
    assert set(FACE_MODELS) == {"yunet-2026may", "yunet-2023mar", "sface-2021dec"}
    sface = get_embedding_model_spec("sface-2021dec")
    assert sface.dim == 128
    assert sface.input_size == (112, 112)
    assert sface.encryption_version == "v1"
    assert sface.commercial_clean is True

    spec512 = get_embedding_model_spec(TEST_512_MODEL)
    assert spec512 == registered_512d_model
    assert TEST_512_MODEL in EMBEDDING_MODELS

    with pytest.raises(UnknownEmbeddingModelError):
        get_embedding_model_spec("unregistered-model-xyz")
    with pytest.raises(FaceModelError):
        get_embedding_model_spec("")

    # Conflicting re-registration without overwrite fails closed
    with pytest.raises(ValueError, match="already registered"):
        register_embedding_model_spec(
            EmbeddingModelSpec(model_id=TEST_512_MODEL, dim=256, encryption_version="v2")
        )

    # Invalid dimensions / encryption versions rejected
    with pytest.raises(ValueError, match="Invalid embedding dim"):
        register_embedding_model_spec(EmbeddingModelSpec(model_id="bad-dim", dim=0))
    with pytest.raises(ValueError, match="Unsupported encryption_version"):
        register_embedding_model_spec(
            EmbeddingModelSpec(model_id="bad-ver", dim=128, encryption_version="v99")
        )


# ── 2. Migration 025 (idempotent upgrade + backfill) ─────────────────────


@pytest.mark.asyncio
async def test_migration_025_adds_embedding_metadata_and_backfills_idempotently(tmp_path):
    assert "025" in MIGRATION_VERSIONS
    db_path = tmp_path / "pre_025.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                "CREATE TABLE schema_migrations (version VARCHAR(20) PRIMARY KEY, applied_at VARCHAR(40) NOT NULL)"
            )
            await conn.exec_driver_sql(
                "CREATE TABLE tenants (id INTEGER PRIMARY KEY, name VARCHAR(255), slug VARCHAR(63) NOT NULL)"
            )
            await conn.exec_driver_sql(
                "CREATE TABLE known_faces (id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, name VARCHAR(100) NOT NULL)"
            )
            await conn.exec_driver_sql(
                "CREATE TABLE face_releases (id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL)"
            )
            # Legacy pre-025 tables without embedding_dim / encryption_version / active_embedding_model
            await conn.exec_driver_sql(
                """
                CREATE TABLE known_face_samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    known_face_id INTEGER NOT NULL,
                    tenant_id INTEGER NOT NULL,
                    status VARCHAR(16) DEFAULT 'ready',
                    encrypted_embedding BLOB,
                    embedding_model VARCHAR(32)
                )
                """
            )
            await conn.exec_driver_sql(
                """
                CREATE TABLE face_suppression_templates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL,
                    release_id INTEGER NOT NULL,
                    encrypted_embedding BLOB NOT NULL,
                    embedding_model VARCHAR(32) NOT NULL,
                    retain_until DATETIME NOT NULL
                )
                """
            )
            await conn.exec_driver_sql(
                """
                CREATE TABLE face_settings (
                    tenant_id INTEGER PRIMARY KEY,
                    onboarding_state VARCHAR(24) DEFAULT 'not_started',
                    gallery_version INTEGER DEFAULT 1
                )
                """
            )
            await conn.exec_driver_sql("INSERT INTO tenants (id, name, slug) VALUES (1, 'Acme', 'acme')")
            await conn.exec_driver_sql("INSERT INTO known_faces (id, tenant_id, name) VALUES (10, 1, 'Alice')")
            await conn.exec_driver_sql("INSERT INTO face_releases (id, tenant_id) VALUES (20, 1)")
            await conn.exec_driver_sql(
                "INSERT INTO known_face_samples (id, known_face_id, tenant_id, status, embedding_model) "
                "VALUES (100, 10, 1, 'ready', 'sface-2021dec')"
            )
            await conn.exec_driver_sql(
                "INSERT INTO face_suppression_templates "
                "(id, tenant_id, release_id, encrypted_embedding, embedding_model, retain_until) "
                "VALUES (200, 1, 20, x'0102', 'sface-2021dec', '2028-01-01 00:00:00')"
            )
            await conn.exec_driver_sql(
                "INSERT INTO face_settings (tenant_id, onboarding_state, gallery_version) VALUES (1, 'active', 3)"
            )
            await conn.execute(
                text("INSERT INTO schema_migrations(version, applied_at) VALUES (:v, '2026-12-19T00:00:00Z')"),
                [{"v": f"{v:03d}"} for v in range(2, 25)],
            )

        applied = await run_migrations(engine)
        assert applied == list(MIGRATION_VERSIONS[MIGRATION_VERSIONS.index("025"):])
        assert await run_migrations(engine) == []

        async with engine.connect() as conn:
            sample_cols = {
                c["name"]
                for c in await conn.run_sync(lambda sync: inspect(sync).get_columns("known_face_samples"))
            }
            assert {"embedding_dim", "encryption_version"} <= sample_cols
            supp_cols = {
                c["name"]
                for c in await conn.run_sync(
                    lambda sync: inspect(sync).get_columns("face_suppression_templates")
                )
            }
            assert {"embedding_dim", "encryption_version"} <= supp_cols
            settings_cols = {
                c["name"]
                for c in await conn.run_sync(lambda sync: inspect(sync).get_columns("face_settings"))
            }
            assert {"active_embedding_model", "migration_state"} <= settings_cols

            s_row = (
                await conn.exec_driver_sql(
                    "SELECT embedding_dim, encryption_version FROM known_face_samples WHERE id = 100"
                )
            ).one()
            assert s_row == (128, "v1")
            t_row = (
                await conn.exec_driver_sql(
                    "SELECT embedding_dim, encryption_version FROM face_suppression_templates WHERE id = 200"
                )
            ).one()
            assert t_row == (128, "v1")
            fs_row = (
                await conn.exec_driver_sql(
                    "SELECT active_embedding_model FROM face_settings WHERE tenant_id = 1"
                )
            ).one()
            assert fs_row == ("sface-2021dec",)
    finally:
        await engine.dispose()


# ── 3. Crypto, Wire Codec, FaceEmbedder & Rejection Tests ────────────────


def test_encrypt_decrypt_roundtrip_v1_v2_and_tamper_rejection(registered_512d_model):
    v128 = _unit_vec(128, 1)
    v512 = _unit_vec(512, 2)

    # 128-D v1 and v2 roundtrip
    blob_128_v1 = encrypt_embedding(1, 10, 100, v128, model="sface-2021dec", encryption_version="v1")
    out_128_v1 = decrypt_embedding(
        1, 10, 100, blob_128_v1, "sface-2021dec", expected_dim=128, encryption_version="v1"
    )
    np.testing.assert_allclose(out_128_v1, v128, atol=1e-6)

    blob_128_v2 = encrypt_embedding(1, 10, 100, v128, model="sface-2021dec", encryption_version="v2")
    out_128_v2 = decrypt_embedding(
        1, 10, 100, blob_128_v2, "sface-2021dec", expected_dim=128, encryption_version="v2"
    )
    np.testing.assert_allclose(out_128_v2, v128, atol=1e-6)

    # 512-D v1 and v2 roundtrip
    blob_512_v2 = encrypt_embedding(1, 10, 101, v512, model=TEST_512_MODEL, encryption_version="v2")
    out_512_v2 = decrypt_embedding(
        1, 10, 101, blob_512_v2, TEST_512_MODEL, expected_dim=512, encryption_version="v2"
    )
    np.testing.assert_allclose(out_512_v2, v512, atol=1e-6)

    # Wire codec roundtrip & mismatch rejection
    raw_512 = embedding_to_bytes(v512, model=TEST_512_MODEL)
    assert len(raw_512) == 512 * 4
    np.testing.assert_allclose(embedding_from_bytes(raw_512, model=TEST_512_MODEL), v512, atol=1e-6)
    with pytest.raises(ValueError, match="unexpected embedding size"):
        embedding_from_bytes(raw_512, model="sface-2021dec")
    with pytest.raises(ValueError, match="unexpected embedding shape"):
        embedding_to_bytes(v512, model="sface-2021dec")

    # Reject unregistered model
    with pytest.raises(UnknownEmbeddingModelError):
        encrypt_embedding(1, 10, 102, v128, model="unknown-999")
    with pytest.raises(UnknownEmbeddingModelError):
        decrypt_embedding(1, 10, 102, blob_128_v1, "unknown-999")
    with pytest.raises(UnknownEmbeddingModelError):
        embedding_from_bytes(raw_512, model="unknown-999")

    # Reject AAD tampers: wrong tenant, face, sample, model, dim, encryption_version
    with pytest.raises(face_crypto.FaceCryptoError):
        decrypt_embedding(2, 10, 100, blob_128_v2, "sface-2021dec", expected_dim=128, encryption_version="v2")
    with pytest.raises(face_crypto.FaceCryptoError):
        decrypt_embedding(1, 11, 100, blob_128_v2, "sface-2021dec", expected_dim=128, encryption_version="v2")
    with pytest.raises(face_crypto.FaceCryptoError):
        decrypt_embedding(1, 10, 999, blob_128_v2, "sface-2021dec", expected_dim=128, encryption_version="v2")
    with pytest.raises(face_crypto.FaceCryptoError):
        decrypt_embedding(1, 10, 100, blob_128_v2, "sface-2021dec", expected_dim=128, encryption_version="v1")
    with pytest.raises(face_crypto.FaceCryptoError):
        decrypt_embedding(1, 10, 100, blob_128_v1, "sface-2021dec", expected_dim=128, encryption_version="v2")
    with pytest.raises(face_crypto.FaceCryptoError, match="dimension mismatch"):
        decrypt_embedding(1, 10, 100, blob_128_v2, "sface-2021dec", expected_dim=512, encryption_version="v2")
    with pytest.raises(face_crypto.FaceCryptoError):
        decrypt_embedding(1, 10, 101, blob_512_v2, "sface-2021dec", expected_dim=128, encryption_version="v2")

    # Suppression v2 roundtrip & tamper rejection
    s_blob = encrypt_suppression(1, 77, v512, model=TEST_512_MODEL, encryption_version="v2")
    np.testing.assert_allclose(
        decrypt_suppression(1, 77, s_blob, TEST_512_MODEL, expected_dim=512, encryption_version="v2"),
        v512,
        atol=1e-6,
    )
    with pytest.raises(face_crypto.FaceCryptoError):
        decrypt_suppression(1, 77, s_blob, TEST_512_MODEL, expected_dim=512, encryption_version="v1")
    with pytest.raises(face_crypto.FaceCryptoError):
        decrypt_suppression(2, 77, s_blob, TEST_512_MODEL, expected_dim=512, encryption_version="v2")


def test_face_embedder_enforces_registered_dim_strictly(registered_512d_model):
    class _FakeSession:
        def __init__(self, out_dim: int):
            self._out_dim = out_dim

        def get_providers(self):
            return [fe.CUDA_PROVIDER]

        def get_inputs(self):
            return [SimpleNamespace(name="input", shape=[1, 3, 112, 112])]

        def get_outputs(self):
            return [SimpleNamespace(name="output")]

        def run(self, _outputs, _inputs):
            return [np.ones((1, self._out_dim), dtype=np.float32)]

    crop = np.zeros((112, 112, 3), dtype=np.uint8)

    # Configured for 128-D sface: accepts 128-D, rejects 512-D output
    emb_128 = fe.FaceEmbedder("sface.onnx", session_factory=lambda _p: _FakeSession(128))
    assert emb_128.model_id == "sface-2021dec"
    assert emb_128.embedding_dim == 128
    assert emb_128.embed(crop).shape == (128,)

    bad_128 = fe.FaceEmbedder("sface.onnx", session_factory=lambda _p: _FakeSession(512))
    with pytest.raises(ValueError, match="128-d"):
        bad_128.embed(crop)

    # Configured for registered 512-D model: accepts 512-D, rejects 128-D output
    emb_512 = fe.FaceEmbedder(
        "arcface.onnx", model_id=TEST_512_MODEL, session_factory=lambda _p: _FakeSession(512)
    )
    assert emb_512.model_id == TEST_512_MODEL
    assert emb_512.embedding_dim == 512
    assert emb_512.embed(crop).shape == (512,)

    bad_512 = fe.FaceEmbedder(
        "arcface.onnx", model_id=TEST_512_MODEL, session_factory=lambda _p: _FakeSession(128)
    )
    with pytest.raises(ValueError, match="512-d"):
        bad_512.embed(crop)

    # Unregistered model refused at construction
    with pytest.raises(UnknownEmbeddingModelError):
        fe.FaceEmbedder("x.onnx", model_id="unregistered", session_factory=lambda _p: _FakeSession(128))


# ── 4. End-to-End 128-D & 512-D DB Persistence, Restart & Matching ───────


@pytest.mark.asyncio
async def test_128d_and_512d_persist_restart_load_gallery_and_partition_matching(
    registered_512d_model,
):
    engine = await _setup_db()
    try:
        tenant, _user, _camera = await _seed_base(engine)
        v128_a = _unit_vec(128, 11)
        v128_b = _unit_vec(128, 12)
        v512_a = _unit_vec(512, 21)
        v512_b = _unit_vec(512, 22)

        # Persist 128-D (v1) and 512-D (v2) samples for two identities
        async for session in get_session(engine):
            f_a = KnownFace(
                tenant_id=tenant.id,
                name="Alice",
                label="employee",
                enrollment_status="ready",
                is_active=True,
                embedding_model=EMBEDDING_MODEL,
            )
            f_b = KnownFace(
                tenant_id=tenant.id,
                name="Bob",
                label="employee",
                enrollment_status="ready",
                is_active=True,
                embedding_model=EMBEDDING_MODEL,
            )
            session.add_all([f_a, f_b])
            await session.flush()

            for face, vec, model, ver in (
                (f_a, v128_a, "sface-2021dec", "v1"),
                (f_b, v128_b, "sface-2021dec", "v1"),
                (f_a, v512_a, TEST_512_MODEL, "v2"),
                (f_b, v512_b, TEST_512_MODEL, "v2"),
            ):
                spec = get_embedding_model_spec(model)
                s = KnownFaceSample(
                    known_face_id=face.id,
                    tenant_id=tenant.id,
                    status="ready",
                    embedding_model=model,
                    embedding_dim=spec.dim,
                    encryption_version=ver,
                )
                session.add(s)
                await session.flush()
                s.encrypted_embedding = encrypt_embedding(
                    tenant.id, face.id, s.id, vec, model=model, encryption_version=ver
                )
            face_a_id, face_b_id = f_a.id, f_b.id
            await session.commit()

        # Simulate restart with a fresh DB session and verify partitioned gallery matching
        async for session in get_session(engine):
            gallery = await load_gallery(session, tenant.id)
            assert set(gallery.identities_by_model.keys()) == {"sface-2021dec", TEST_512_MODEL}
            assert len(gallery.identities_by_model["sface-2021dec"]) == 2
            assert len(gallery.identities_by_model[TEST_512_MODEL]) == 2

            res_128 = gallery.match(_near_vec(v128_a, 0.85, 101), model_name="sface-2021dec")
            assert res_128.kind == "candidate" and res_128.identity_id == face_a_id

            res_512 = gallery.match(_near_vec(v512_b, 0.85, 102), model_name=TEST_512_MODEL)
            assert res_512.kind == "candidate" and res_512.identity_id == face_b_id

            # Cross-model query (512-D query against 128-D partition) must NEVER match
            cross = gallery.match(_near_vec(v512_a, 0.99, 103), model_name="sface-2021dec")
            assert cross.kind == "novel" and cross.identity_id is None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_service_messages_persist_roundtrip_for_512d_model(tmp_path, registered_512d_model):
    """End-to-end thread: FacesService (512-D embedder) -> signed envelope -> FaceEventPersister -> DB."""
    engine = await _setup_db()
    try:
        tenant, _owner, camera = await _seed_base(engine)
        async for session in get_session(engine):
            site = Site(tenant_id=tenant.id, name="Lab", country="US", region="FL", site_type="residential")
            session.add(site)
            await session.flush()
            cam = await session.get(type(camera), camera.id)
            cam.site_id = site.id
            cam.audience = AUDIENCE_CONSENTED_POPULATION
            cam.face_recognition_enabled = True
            session.add(
                FaceSettings(
                    tenant_id=tenant.id,
                    onboarding_state="active",
                    acknowledged_policy_hash=current_policy_hash(),
                    auto_enroll_consented=True,
                    auto_enroll_attestation_version=AUTO_ENROLL_ATTESTATION_VERSION,
                    active_embedding_model=TEST_512_MODEL,
                )
            )
            await session.commit()

        class _Embedder512:
            model_id = TEST_512_MODEL
            embedding_dim = 512
            encryption_version = "v2"

            def __init__(self, vecs):
                self._vecs = iter(vecs)

            def embed(self, _aligned):
                return next(self._vecs)

        v512 = _unit_vec(512, 77)
        embedder = _Embedder512([v512, _near_vec(v512, 0.95, 78)])
        main_redis = fakeredis.FakeRedis()
        transient_redis = fakeredis.FakeRedis()
        gate = evaluate_camera_gate(
            CameraGateInput(
                face_recognition_enabled=True,
                faces_enabled=True,
                onboarding_state="active",
                acknowledged_policy_hash=current_policy_hash(),
                current_policy_hash=current_policy_hash(),
                country="US",
                region="FL",
                city=None,
                site_type="residential",
                audience=AUDIENCE_CONSENTED_POPULATION,
            )
        )
        ctx = CameraFaceContext(
            camera_id=camera.id,
            tenant_id=tenant.id,
            gate=gate,
            auto_enroll=True,
            auto_enroll_reason="consented",
        )
        now_mono = [1000.0]
        base_wall = time.time()
        now_wall = [base_wall - 1.2]
        empty_gallery = None

        async for session in get_session(engine):
            empty_gallery = await load_gallery(session, tenant.id)

        svc = FacesService(
            embedder=embedder,
            transient=transient_redis,
            main=main_redis,
            load_context=lambda _cid: ctx,
            load_gallery=lambda _tid: empty_gallery,
            load_version=lambda _tid: 1,
            trace_factory=lambda cid: InferenceTrace(main_redis, cid),
            clock=lambda: now_mono[0],
            wall=lambda: now_wall[0],
        )

        # Feed 2 high-quality Tier A crops spaced >0.8s apart to trigger enroll_new
        ok, aligned_png = cv2.imencode(".png", np.full((112, 112, 3), 120, dtype=np.uint8))
        assert ok
        ok2, thumb_jpg = cv2.imencode(".jpg", np.full((64, 64, 3), 120, dtype=np.uint8))
        assert ok2
        tier_a_q = {"score": 0.95, "iod_px": 50.0, "sharpness": 80.0, "yaw": 2.0, "roll": 1.0, "pitch": 0.50}

        for i in range(2):
            now_mono[0] = 1000.0 + i * 1.5
            now_wall[0] = base_wall - 1.2 + i * 1.2
            mid = messages.new_msg_id()
            body = {
                "seq": i + 1,
                "fb": [0, 0, 50, 50],
                "quality": tier_a_q,
                "aligned": base64.b64encode(aligned_png.tobytes()).decode("ascii"),
                "thumb": base64.b64encode(thumb_jpg.tobytes()).decode("ascii"),
            }
            sealed = messages.seal_crop(camera.id, 1, now_wall[0], mid, json.dumps(body).encode())
            svc.handle_crop(
                {
                    "msg_id": mid,
                    "camera_id": str(camera.id),
                    "track": "1",
                    "ts": str(now_wall[0]),
                    "blob": sealed,
                }
            )

        events = main_redis.xrange(EVENTS_STREAM)
        assert len(events) == 1
        _eid, raw_fields = events[0]
        persister = FaceEventPersister(faces_dir=str(tmp_path / "faces"), faces_enabled=True)
        env = await persister.open(raw_fields)
        assert env.type == "enroll_new"
        assert env.payload["embedding_model"] == TEST_512_MODEL
        assert env.payload["embedding_dim"] == 512
        assert env.payload["encryption_version"] == "v2"

        async for session in get_session(engine):
            outcome = await persister.persist(session, env)
            assert outcome.status == "persisted", outcome
            await session.commit()

            samples = (
                await session.execute(
                    select(KnownFaceSample).where(KnownFaceSample.known_face_id == outcome.enrolled_identity_id)
                )
            ).scalars().all()
            assert len(samples) == 2
            assert all(s.embedding_model == TEST_512_MODEL for s in samples)
            assert all(s.embedding_dim == 512 for s in samples)
            assert all(s.encryption_version == "v2" for s in samples)

            reloaded = await load_gallery(session, tenant.id)
            assert reloaded.model_name == TEST_512_MODEL
            m = reloaded.match(_near_vec(v512, 0.9, 99), model_name=TEST_512_MODEL)
            assert m.kind == "candidate" and m.identity_id == outcome.enrolled_identity_id

            # Persister MUST reject grow_sample with unregistered model or mismatched dim
            bad_mid, bad_ts = messages.new_msg_id(), time.time()
            bad_fields = messages.build_envelope(
                messages.EVENT_PURPOSE,
                "grow_sample",
                camera.id,
                {
                    "identity_id": outcome.enrolled_identity_id,
                    "embedding_model": "unregistered-model",
                    "embedding_dim": 512,
                    "embedding": messages.seal_blob(
                        camera.id, bad_mid, bad_ts, "grow_sample", embedding_to_bytes(v512, model=TEST_512_MODEL)
                    ),
                },
                msg_id=bad_mid,
                ts=bad_ts,
            )
            bad_env = await persister.open(bad_fields)
            bad_out = await persister.persist(session, bad_env)
            assert bad_out.status == "rejected" and "unregistered" in bad_out.detail.lower()

            dim_mid, dim_ts = messages.new_msg_id(), time.time()
            dim_fields = messages.build_envelope(
                messages.EVENT_PURPOSE,
                "grow_sample",
                camera.id,
                {
                    "identity_id": outcome.enrolled_identity_id,
                    "embedding_model": "sface-2021dec",
                    "embedding_dim": 128,
                    "embedding": messages.seal_blob(
                        camera.id, dim_mid, dim_ts, "grow_sample", embedding_to_bytes(v512, model=TEST_512_MODEL)
                    ),
                },
                msg_id=dim_mid,
                ts=dim_ts,
            )
            dim_env = await persister.open(dim_fields)
            dim_out = await persister.persist(session, dim_env)
            assert dim_out.status == "rejected" and "unexpected embedding size" in dim_out.detail.lower()
    finally:
        await engine.dispose()


# ── 5. Mixed-Model Suppression Template Grouping in api/faces.py ─────────


@pytest.mark.asyncio
async def test_mixed_model_erasure_creates_partitioned_suppression_templates(
    tmp_path, monkeypatch, registered_512d_model
):
    import sentinel.api.faces as faces_api
    from sentinel.config import load_config

    config = load_config()
    config.storage.faces_dir = str(tmp_path / "faces")
    monkeypatch.setattr(faces_api, "load_config", lambda: config)

    engine = await _setup_db()
    clients = {}
    try:
        tenant, _owner, _camera = await _seed_base(engine)
        clients["owner"] = await _make_client(engine, "test@test.com")

        v128_1 = _unit_vec(128, 31)
        v128_2 = _near_vec(v128_1, 0.92, 32)
        v512_1 = _unit_vec(512, 41)
        v512_2 = _near_vec(v512_1, 0.92, 42)

        async for session in get_session(engine):
            face = KnownFace(
                tenant_id=tenant.id,
                name="Dual Model Person",
                label="visitor",
                provisional=False,
                enrollment_status="ready",
                is_active=True,
                first_enrolled_at=utcnow(),
                last_seen_at=utcnow(),
            )
            session.add(face)
            await session.flush()
            for vec, model, dim, ver in (
                (v128_1, "sface-2021dec", 128, "v1"),
                (v128_2, "sface-2021dec", 128, "v1"),
                (v512_1, TEST_512_MODEL, 512, "v2"),
                (v512_2, TEST_512_MODEL, 512, "v2"),
            ):
                s = KnownFaceSample(
                    known_face_id=face.id,
                    tenant_id=tenant.id,
                    status="ready",
                    embedding_model=model,
                    embedding_dim=dim,
                    encryption_version=ver,
                )
                session.add(s)
                await session.flush()
                s.encrypted_embedding = encrypt_embedding(
                    tenant.id, face.id, s.id, vec, model=model, encryption_version=ver
                )
            face_id = face.id
            await session.commit()

        now = datetime.now(timezone.utc)
        rel_r = await clients["owner"].post(
            "/api/faces/releases",
            json={
                "signer_name": "Dual Model Person",
                "signed_at": (now - timedelta(days=1)).isoformat(),
                "term_end": (now + timedelta(days=365)).isoformat(),
                "release_doc_sha256": hashlib.sha256(b"suppression-release").hexdigest(),
                "covers_suppression": True,
            },
        )
        assert rel_r.status_code == 201, rel_r.text
        release_id = rel_r.json()["id"]

        erase_r = await clients["owner"].delete(
            f"/api/faces/identities/{face_id}",
            params={"suppress_release_id": release_id},
        )
        assert erase_r.status_code == 200, erase_r.text
        body = erase_r.json()
        assert body == {"erased": True, "suppression_template": True}

        async for session in get_session(engine):
            tmpls = (
                await session.execute(
                    select(FaceSuppressionTemplate).where(FaceSuppressionTemplate.tenant_id == tenant.id)
                )
            ).scalars().all()
            assert len(tmpls) == 2
            by_model = {t.embedding_model: t for t in tmpls}
            assert set(by_model.keys()) == {"sface-2021dec", TEST_512_MODEL}
            assert (by_model["sface-2021dec"].embedding_dim, by_model["sface-2021dec"].encryption_version) == (128, "v1")
            assert (by_model[TEST_512_MODEL].embedding_dim, by_model[TEST_512_MODEL].encryption_version) == (512, "v2")

            gallery = await load_gallery(session, tenant.id)
            assert gallery.is_suppressed(v128_1, model_name="sface-2021dec") is True
            assert gallery.is_suppressed(v512_1, model_name=TEST_512_MODEL) is True
            assert gallery.is_suppressed(_unit_vec(128, 999), model_name="sface-2021dec") is False
            assert gallery.is_suppressed(_unit_vec(512, 998), model_name=TEST_512_MODEL) is False
    finally:
        for c in clients.values():
            await c.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()
        await engine.dispose()


# ── 6. Reversible Gallery Model Migration State Machine & API ────────────


@pytest.mark.asyncio
async def test_gallery_model_migration_cutover_rollback_and_explicit_purge(
    tmp_path, monkeypatch, registered_512d_model
):
    import sentinel.api.faces as faces_api
    from sentinel.config import load_config
    from sentinel.models.user import User
    from sentinel.utils.security import hash_password

    config = load_config()
    config.storage.faces_dir = str(tmp_path / "faces")
    monkeypatch.setattr(faces_api, "load_config", lambda: config)

    engine = await _setup_db()
    clients = {}
    try:
        tenant, _owner, _camera = await _seed_base(engine)
        async for session in get_session(engine):
            session.add(
                User(
                    tenant_id=tenant.id,
                    email="viewer@test.com",
                    password_hash=hash_password("password123"),
                    role="viewer",
                )
            )
            await session.commit()

        clients["owner"] = await _make_client(engine, "test@test.com")
        clients["viewer"] = await _make_client(engine, "viewer@test.com")

        v128_1, v128_2 = _unit_vec(128, 51), _unit_vec(128, 52)
        v512_1, v512_2 = _unit_vec(512, 61), _unit_vec(512, 62)

        async for session in get_session(engine):
            f1 = KnownFace(
                tenant_id=tenant.id,
                name="Person One",
                label="employee",
                enrollment_status="ready",
                is_active=True,
                embedding_model="sface-2021dec",
            )
            f2 = KnownFace(
                tenant_id=tenant.id,
                name="Person Two",
                label="employee",
                enrollment_status="ready",
                is_active=True,
                embedding_model="sface-2021dec",
            )
            session.add_all([f1, f2])
            await session.flush()
            for face, vec in ((f1, v128_1), (f2, v128_2)):
                s = KnownFaceSample(
                    known_face_id=face.id,
                    tenant_id=tenant.id,
                    status="ready",
                    embedding_model="sface-2021dec",
                    embedding_dim=128,
                    encryption_version="v1",
                )
                session.add(s)
                await session.flush()
                s.encrypted_embedding = encrypt_embedding(
                    tenant.id, face.id, s.id, vec, model="sface-2021dec", encryption_version="v1"
                )
            f1_id, f2_id = f1.id, f2.id
            await session.commit()

        # Unregistered target model fails closed
        async for session in get_session(engine):
            with pytest.raises(GalleryMigrationError, match="Unregistered"):
                await GalleryModelMigration.plan_migration(
                    session, tenant.id, "sface-2021dec", "nonexistent-512"
                )

            # Start shadow enrollment & shadow-enroll ONLY f1 (50% coverage)
            st = await GalleryModelMigration.start_shadow_enrollment(
                session, tenant.id, "sface-2021dec", TEST_512_MODEL
            )
            assert st.state == "shadow_enrolling"
            assert st.total_identities == 2
            assert st.covered_in_target == 0
            assert st.can_cutover is False

            await GalleryModelMigration.shadow_enroll_sample(
                session, tenant.id, f1_id, v512_1, target_model=TEST_512_MODEL
            )
            plan_partial = await GalleryModelMigration.plan_migration(
                session, tenant.id, "sface-2021dec", TEST_512_MODEL
            )
            assert plan_partial.total_identities == 2
            assert plan_partial.covered_in_target == 1
            assert plan_partial.missing_identity_ids == [f2_id]
            assert plan_partial.coverage_ratio == pytest.approx(0.5)
            assert plan_partial.can_cutover is False

            # Cutover MUST fail closed at partial coverage
            with pytest.raises(GalleryMigrationError, match="Cutover refused"):
                await GalleryModelMigration.verify_cutover_ready(
                    session, tenant.id, "sface-2021dec", TEST_512_MODEL
                )
            with pytest.raises(GalleryMigrationError, match="Cutover refused"):
                await GalleryModelMigration.execute_cutover(
                    session, tenant.id, "sface-2021dec", TEST_512_MODEL
                )
            await session.commit()

        # API checks during shadow enrollment
        assert (await clients["viewer"].get("/api/faces/model-migration/status")).status_code == 403
        mig_r = await clients["owner"].get("/api/faces/model-migration/status")
        assert mig_r.status_code == 200, mig_r.text
        mig_body = mig_r.json()
        assert mig_body["state"] == "shadow_enrolling"
        assert mig_body["active_model"] == "sface-2021dec"
        assert mig_body["missing_identity_ids"] == [f2_id]
        assert mig_body["can_cutover"] is False

        status_r = await clients["viewer"].get("/api/faces/status")
        assert status_r.status_code == 200
        status_body = status_r.json()
        assert status_body["embedding_model"] == "sface-2021dec"
        assert status_body["embedding_dim"] == 128
        assert status_body["model_migration"]["state"] == "shadow_enrolling"
        assert "missing_identity_ids" not in status_body["model_migration"]

        # Shadow-enroll f2 -> 100% coverage -> execute cutover
        async for session in get_session(engine):
            await GalleryModelMigration.shadow_enroll_sample(
                session, tenant.id, f2_id, v512_2, target_model=TEST_512_MODEL
            )
            ready_plan = await GalleryModelMigration.verify_cutover_ready(
                session, tenant.id, "sface-2021dec", TEST_512_MODEL
            )
            assert ready_plan.can_cutover is True
            assert ready_plan.coverage_ratio == 1.0
            assert ready_plan.missing_identity_ids == []

            cut = await GalleryModelMigration.execute_cutover(
                session, tenant.id, "sface-2021dec", TEST_512_MODEL
            )
            assert cut.state == "cutover_complete"
            assert cut.active_model == TEST_512_MODEL
            assert cut.active_dim == 512
            assert cut.source_samples_retained is True
            assert cut.samples_by_model["sface-2021dec"] == 2
            assert cut.samples_by_model[TEST_512_MODEL] == 2
            await session.commit()

        # Verify gallery now defaults to 512-D target model and matches accurately
        async for session in get_session(engine):
            gal_after = await load_gallery(session, tenant.id)
            assert gal_after.model_name == TEST_512_MODEL
            m512 = gal_after.match(_near_vec(v512_1, 0.9, 81))
            assert m512.kind == "candidate" and m512.identity_id == f1_id

            # Purge MUST fail without explicit confirm_purge=True
            with pytest.raises(GalleryMigrationError, match="confirm_purge=True"):
                await GalleryModelMigration.purge_source_samples(
                    session, tenant.id, "sface-2021dec", confirm_purge=False
                )

            # Lossless reversible rollback back to source_model
            rb = await GalleryModelMigration.rollback_migration(session, tenant.id)
            assert rb.state == "rolled_back"
            assert rb.active_model == "sface-2021dec"
            assert rb.active_dim == 128
            assert rb.samples_by_model["sface-2021dec"] == 2
            assert rb.samples_by_model[TEST_512_MODEL] == 2
            await session.commit()

        # Verify source_model matching works seamlessly after rollback
        async for session in get_session(engine):
            gal_rb = await load_gallery(session, tenant.id)
            assert gal_rb.model_name == "sface-2021dec"
            m128 = gal_rb.match(_near_vec(v128_2, 0.9, 82))
            assert m128.kind == "candidate" and m128.identity_id == f2_id

            # Cannot purge active model after rollback
            with pytest.raises(GalleryMigrationError, match="currently the active"):
                await GalleryModelMigration.purge_source_samples(
                    session, tenant.id, "sface-2021dec", confirm_purge=True
                )

            # Re-cutover and explicitly purge source samples
            await GalleryModelMigration.execute_cutover(
                session, tenant.id, "sface-2021dec", TEST_512_MODEL
            )
            purged = await GalleryModelMigration.purge_source_samples(
                session, tenant.id, "sface-2021dec", confirm_purge=True
            )
            assert purged["samples_deleted"] == 2
            await session.commit()

            # Target model still matches; rollback now refuses because source samples were purged
            gal_final = await load_gallery(session, tenant.id)
            assert gal_final.model_name == TEST_512_MODEL
            m512_2 = gal_final.match(_near_vec(v512_2, 0.9, 83))
            assert m512_2.kind == "candidate" and m512_2.identity_id == f2_id
            with pytest.raises(GalleryMigrationError, match="already purged"):
                await GalleryModelMigration.rollback_migration(session, tenant.id)
    finally:
        for c in clients.values():
            await c.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()
        await engine.dispose()
