"""Rank 3 tests: Container/network isolation surface audit & secret/volume rotation."""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import sys

from cryptography.fernet import Fernet, InvalidToken
import numpy as np
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import audit_deployment_surface as surface_audit  # noqa: E402
from scripts import rotate_secrets as rotation  # noqa: E402
from sentinel.config import DatabaseConfig, SentinelConfig  # noqa: E402
from sentinel.faces import crypto as face_crypto  # noqa: E402
from sentinel.faces.gallery import (  # noqa: E402
    decrypt_embedding,
    decrypt_suppression,
    encrypt_embedding,
    encrypt_suppression,
)
from sentinel.models import (  # noqa: E402
    Base,
    Camera,
    FaceRelease,
    FaceSuppressionTemplate,
    HABridgeConfig,
    KnownFace,
    KnownFaceSample,
    S3ArchiveConfig,
    SSOProvider,
    Tenant,
    User,
    Webhook,
)
from sentinel.notifications.preferences import (  # noqa: E402
    decrypt_preferences,
    encrypt_preferences,
)
from sentinel.utils.camera_source import protect_camera_uri, reveal_camera_uri  # noqa: E402
from sentinel.utils.envelope import clear_device_key_cache  # noqa: E402
from sentinel.utils.security import (  # noqa: E402
    decrypt_value,
    decrypt_with_device_keys,
    encrypt_value,
    get_device_key,
)


# ── 1. Deployment surface auditor (all 4 real overlays) ───────────────────────


def test_audit_all_four_real_compose_targets_yaml_fallback():
    report = surface_audit.audit_all_targets(ROOT, use_docker=False)
    assert report["ok"] is True, json.dumps(report, indent=2)
    assert report["summary"]["total_targets"] == 4
    assert report["summary"]["passed_targets"] == 4
    assert report["summary"]["error_count"] == 0
    assert report["targets_checked"] == ["default", "camera", "jetson", "postgres"]

    for target_name in ("default", "camera", "jetson", "postgres"):
        target = report["targets"][target_name]
        assert target["ok"] is True
        assert target["findings"] == []
        assert "mediamtx" in target["services"]
        assert "api" in target["services"]
        assert "redis" in target["services"]
        assert "redis-transient" in target["services"]

    assert "postgres" in report["targets"]["postgres"]["services"]
    assert "postgres-init" in report["targets"]["postgres"]["services"]


@pytest.mark.skipif(
    not surface_audit.docker_compose_available(),
    reason="docker compose CLI is not available on this host",
)
def test_audit_all_four_real_compose_targets_with_docker_compose():
    report = surface_audit.audit_all_targets(ROOT, use_docker=True)
    assert report["ok"] is True, json.dumps(report, indent=2)
    assert report["renderers"] == ["docker-compose"]
    assert report["summary"]["passed_targets"] == 4
    assert report["summary"]["error_count"] == 0


def test_audit_cli_json_exits_zero_on_repo_targets(capsys):
    rc = surface_audit.main(["--compose-dir", str(ROOT), "--no-docker", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["summary"]["passed_targets"] == 4


def test_postgres_overlay_uses_password_files_and_pinned_digests():
    pg_cfg, _ = surface_audit.load_compose_target(
        ROOT,
        surface_audit.SUPPORTED_TARGETS["postgres"],
        use_docker=False,
    )
    pg_svc = pg_cfg["services"]["postgres"]
    assert "@sha256:" in pg_svc["image"]
    assert "POSTGRES_PASSWORD" not in (pg_svc.get("environment") or {})
    assert pg_svc["environment"]["POSTGRES_PASSWORD_FILE"].endswith("postgres.password")

    for client_svc in ("api", "worker", "watchdog", "inference", "faces"):
        env = pg_cfg["services"][client_svc]["environment"]
        assert env["SENTINEL_DATABASE__URL"] == "postgresql+asyncpg://sentinel@postgres:5432/sentinel"
        assert env["SENTINEL_DATABASE__PASSWORD_FILE"].endswith("postgres.password")

    mediamtx_img = pg_cfg["services"]["mediamtx"]["image"]
    assert mediamtx_img.startswith("bluenviron/mediamtx:1.9.3@sha256:")


# ── 2. Synthetic insecure overlays (every violation must be caught) ───────────


def _base_config() -> dict:
    cfg, _ = surface_audit.load_compose_target(
        ROOT, surface_audit.SUPPORTED_TARGETS["postgres"], use_docker=False
    )
    return copy.deepcopy(cfg)


def test_audit_catches_exposed_redis_and_postgres_ports():
    cfg = _base_config()
    cfg["services"]["redis"]["ports"] = ["0.0.0.0:6379:6379"]
    cfg["services"]["postgres"]["ports"] = ["5432:5432"]
    cfg["services"]["api"]["ports"] = ["0.0.0.0:8000:8000"]

    findings = surface_audit.audit_compose_config("synthetic", cfg)
    by_service = {(f.service, f.rule) for f in findings if f.severity == "error"}
    assert ("redis", "published_ports") in by_service
    assert ("postgres", "published_ports") in by_service
    assert ("api", "published_ports") in by_service


def test_audit_catches_missing_read_only_cap_drop_and_no_new_privileges():
    cfg = _base_config()
    cfg["services"]["api"]["read_only"] = False
    cfg["services"]["worker"]["cap_drop"] = []
    cfg["services"]["watchdog"]["security_opt"] = []
    cfg["services"]["inference"]["cap_add"] = ["SYS_ADMIN"]

    findings = surface_audit.audit_compose_config("synthetic", cfg)
    messages = {f.service: [x.message for x in findings if x.service == f.service] for f in findings}
    assert any("read_only" in m for m in messages["api"])
    assert any("cap_drop" in m for m in messages["worker"])
    assert any("no-new-privileges" in m for m in messages["watchdog"])
    assert any("SYS_ADMIN" in m for m in messages["inference"])


def test_audit_catches_writable_api_evidence_mounts_and_network_isolation_breaks():
    cfg = _base_config()
    # Make clips writable on api and drop timelapses read-only mount
    new_vols = []
    for vol in cfg["services"]["api"]["volumes"]:
        if isinstance(vol, dict) and vol.get("target") == "/mnt/sentinel-data/clips":
            vol = dict(vol)
            vol["read_only"] = False
            new_vols.append(vol)
        elif isinstance(vol, dict) and vol.get("target") == "/mnt/sentinel-data/timelapses":
            continue
        else:
            new_vols.append(vol)
    cfg["services"]["api"]["volumes"] = new_vols
    cfg["networks"]["transient"]["internal"] = False
    cfg["services"]["nginx"]["networks"]["backend"] = {}

    findings = surface_audit.audit_compose_config("synthetic", cfg)
    rules = {(f.service, f.rule) for f in findings}
    assert ("api", "api_readonly_evidence") in rules
    assert ("networks.transient", "network_isolation") in rules
    assert ("nginx", "network_isolation") in rules


def test_audit_catches_unpinned_images_and_placeholder_passwords(tmp_path: Path, capsys):
    # Copy base files and write an insecure postgres overlay into tmp_path
    for fname in ("docker-compose.yml", "docker-compose.camera.yml", "docker-compose.jetson.yml"):
        (tmp_path / fname).write_text((ROOT / fname).read_text(encoding="utf-8"), encoding="utf-8")

    insecure_pg = {
        "services": {
            "postgres": {
                "image": "postgres:17.2-alpine",  # unpinned
                "read_only": True,
                "security_opt": ["no-new-privileges:true"],
                "cap_drop": ["ALL"],
                "networks": ["backend"],
                "environment": {
                    "POSTGRES_DB": "sentinel",
                    "POSTGRES_USER": "sentinel",
                    "POSTGRES_PASSWORD": "${SENTINEL_PG_PASSWORD:-sentinel_pg_change_me}",
                },
            },
            "api": {
                "environment": {
                    "SENTINEL_DATABASE__URL": "postgresql+asyncpg://sentinel:password123@postgres:5432/sentinel",
                }
            },
        }
    }
    (tmp_path / "docker-compose.postgres.yml").write_text(
        yaml.safe_dump(insecure_pg), encoding="utf-8"
    )

    rc = surface_audit.main(["--compose-dir", str(tmp_path), "--targets", "postgres", "--no-docker", "--json"])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    pg_findings = out["targets"]["postgres"]["findings"]
    rules = {(f["service"], f["rule"]) for f in pg_findings}
    assert ("postgres", "image_digest_pinning") in rules
    assert ("postgres", "no_weak_or_plaintext_secrets") in rules
    assert ("api", "no_weak_or_plaintext_secrets") in rules


# ── 3. DatabaseConfig password_file & production placeholder refusal ──────────


def test_database_config_password_file_injection_and_production_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.setenv("SENTINEL_ENVIRONMENT", "production")

    pw_file = tmp_path / "postgres.password"
    pw_file.write_text("Str0ng+Rand/Secret@2026!\n", encoding="utf-8")

    db_cfg = DatabaseConfig(
        url="postgresql+asyncpg://sentinel@postgres:5432/sentinel",
        password_file=str(pw_file),
    )
    assert db_cfg.url == "postgresql+asyncpg://sentinel:Str0ng%2BRand%2FSecret%402026%21@postgres:5432/sentinel"
    assert "Str0ng" not in repr(db_cfg)
    # Idempotent round-trip
    assert DatabaseConfig(**db_cfg.model_dump()).url == db_cfg.url

    # Strong password via password_file succeeds in production
    prod_cfg = SentinelConfig(
        environment="production",
        database={
            "url": "postgresql+asyncpg://sentinel@postgres:5432/sentinel",
            "password_file": str(pw_file),
        },
    )
    assert prod_cfg.environment == "production"
    assert "Str0ng%2B" in prod_cfg.database.url

    # Known placeholder passwords MUST fail in production (inline or via file)
    for bad_pw in ("sentinel_pg_change_me", "change_me", "changeme", "password123"):
        with pytest.raises(ValueError, match="placeholder|weak"):
            SentinelConfig(
                environment="production",
                database={"url": f"postgresql+asyncpg://sentinel:{bad_pw}@postgres:5432/sentinel"},
            )

    bad_file = tmp_path / "bad.password"
    bad_file.write_text("sentinel_pg_change_me\n", encoding="utf-8")
    with pytest.raises(ValueError, match="placeholder|weak"):
        SentinelConfig(
            environment="production",
            database={
                "url": "postgresql+asyncpg://sentinel@postgres:5432/sentinel",
                "password_file": str(bad_file),
            },
        )

    # Missing password_file in production fails closed
    with pytest.raises(ValueError, match="missing or unreadable"):
        SentinelConfig(
            environment="production",
            database={
                "url": "postgresql+asyncpg://sentinel@postgres:5432/sentinel",
                "password_file": str(tmp_path / "does-not-exist.password"),
            },
        )

    # SQLite default in production continues to work
    sqlite_prod = SentinelConfig(environment="production")
    assert sqlite_prod.database.url.startswith("sqlite")

    # Non-production allows test/dev URLs cleanly
    monkeypatch.setenv("SENTINEL_ENVIRONMENT", "test")
    dev_cfg = SentinelConfig(
        database={"url": "postgresql+asyncpg://sentinel:sentinel_pg_change_me@postgres:5432/sentinel"}
    )
    assert dev_cfg.environment == "test"


# ── 4. Secret rotation: Redis, JWT, Device Key (+ DB re-encrypt & rollback) ───


def test_rotate_redis_passwords_atomic_permissions_and_dry_run(tmp_path: Path):
    redis_dir = tmp_path / "redis-secrets"

    dry = rotation.rotate_redis_passwords(redis_dir, dry_run=True)
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert not redis_dir.exists()

    first = rotation.rotate_redis_passwords(redis_dir)
    assert first["ok"] is True
    main_pw_path = redis_dir / "redis.password"
    trans_pw_path = redis_dir / "redis-transient.password"
    pw1_main = main_pw_path.read_text(encoding="utf-8").strip()
    pw1_trans = trans_pw_path.read_text(encoding="utf-8").strip()
    assert len(pw1_main) >= 32
    assert len(pw1_trans) >= 32
    assert pw1_main != pw1_trans
    assert (stat.S_IMODE(main_pw_path.stat().st_mode)) == 0o440
    assert (stat.S_IMODE(trans_pw_path.stat().st_mode)) == 0o440
    # Plaintext secrets never appear in audit report JSON
    dumped = json.dumps(first)
    assert pw1_main not in dumped
    assert pw1_trans not in dumped

    # Idempotent repeat rotation replaces 0440 files atomically with brand-new tokens
    second = rotation.rotate_redis_passwords(redis_dir)
    assert second["ok"] is True
    pw2_main = main_pw_path.read_text(encoding="utf-8").strip()
    pw2_trans = trans_pw_path.read_text(encoding="utf-8").strip()
    assert pw2_main != pw1_main
    assert pw2_trans != pw1_trans
    assert (stat.S_IMODE(main_pw_path.stat().st_mode)) == 0o440


def test_rotate_jwt_secret_atomic_permissions_and_cache_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    secrets_dir = tmp_path / "secrets"
    monkeypatch.setenv("SENTINEL_SECURITY__SECRET_DIR", str(secrets_dir))
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(secrets_dir))

    from sentinel.api import deps

    deps.reset_jwt_cache()
    initial = deps._get_jwt_secret()

    dry = rotation.rotate_jwt_secret(secrets_dir, dry_run=True)
    assert dry["dry_run"] is True
    assert (secrets_dir / "jwt-signing.key").read_text(encoding="utf-8").strip() == initial

    res = rotation.rotate_jwt_secret(secrets_dir)
    assert res["ok"] is True
    assert res["rotated"] is True
    assert res["verified"] is True
    jwt_path = secrets_dir / "jwt-signing.key"
    assert stat.S_IMODE(jwt_path.stat().st_mode) == 0o600
    rotated = deps._get_jwt_secret()
    assert rotated != initial
    assert len(rotated) >= 32
    assert rotated not in json.dumps(res)


def _seed_encrypted_db(db_url: str, secrets_dir: Path) -> dict[str, object]:
    """Create a real SQLite Sentinel DB populated with device-key-encrypted records."""
    engine = create_engine(db_url)
    Base.metadata.create_all(engine)

    with rotation._scoped_secret_dir(secrets_dir):
        key = get_device_key()
        rtsp_plain = "rtsp://camuser:s3cretPass@10.20.30.40:554/stream1"
        webhook_plain = "whsec_live_9876543210abcdef"
        s3_plain = "AKIA_S3_SECRET_KEY_VALUE_42"
        sso_plain = "oidc_client_secret_xyz"
        ha_plain = "mqtt_broker_secret_pw"
        smtp_plain = "smtp_app_password_999"
        face_vec = np.linspace(0.01, 1.28, 128, dtype=np.float32)
        face_vec = face_vec / np.linalg.norm(face_vec)
        supp_vec = np.linspace(1.28, 0.01, 128, dtype=np.float32)
        supp_vec = supp_vec / np.linalg.norm(supp_vec)

        with Session(engine) as session:
            tenant = Tenant(name="Site A", slug="site-a")
            session.add(tenant)
            session.flush()

            user = User(
                tenant_id=tenant.id,
                email="owner@site-a.test",
                password_hash="$2b$12$dummyhash",
                role="owner",
                notification_prefs=encrypt_preferences(
                    {"email": {"enabled": True, "smtp_password": smtp_plain}}
                ),
            )
            session.add(user)

            rtsp_cam = Camera(
                tenant_id=tenant.id,
                name="Gate RTSP",
                source_type="rtsp",
                source_uri=protect_camera_uri(rtsp_plain, "rtsp"),
            )
            usb_cam = Camera(
                tenant_id=tenant.id,
                name="Desk USB",
                source_type="usb",
                source_uri="/dev/video0",
            )
            session.add_all([rtsp_cam, usb_cam])

            webhook = Webhook(
                tenant_id=tenant.id,
                url="https://hooks.example.com/alerts",
                events=["alert.created"],
                secret=encrypt_value(webhook_plain, key),
            )
            s3_cfg = S3ArchiveConfig(
                tenant_id=tenant.id,
                secret_access_key_enc=encrypt_value(s3_plain, key),
            )
            sso = SSOProvider(
                tenant_id=tenant.id,
                provider_type="oidc",
                name="Okta",
                client_secret=encrypt_value(sso_plain, key),
            )
            ha = HABridgeConfig(
                tenant_id=tenant.id,
                mqtt_password_enc=encrypt_value(ha_plain, key),
            )
            session.add_all([webhook, s3_cfg, sso, ha])

            known_face = KnownFace(
                tenant_id=tenant.id,
                name="Alice",
                label="employee",
                embedding=b"",
                enrollment_status="ready",
            )
            session.add(known_face)
            session.flush()

            sample = KnownFaceSample(
                known_face_id=known_face.id,
                tenant_id=tenant.id,
                status="ready",
                embedding_model="sface-2021dec",
            )
            session.add(sample)
            session.flush()
            sample.encrypted_embedding = encrypt_embedding(
                tenant.id, known_face.id, sample.id, face_vec
            )

            now = datetime.now(timezone.utc)
            release = FaceRelease(
                tenant_id=tenant.id,
                signer_name="Bob",
                signed_at=now,
                term_end=now + timedelta(days=365),
                release_doc_sha256="a" * 64,
                covers_suppression=True,
            )
            session.add(release)
            session.flush()

            tmpl = FaceSuppressionTemplate(
                tenant_id=tenant.id,
                release_id=release.id,
                encrypted_embedding=b"placeholder",
                embedding_model="sface-2021dec",
                retain_until=now + timedelta(days=365),
            )
            session.add(tmpl)
            session.flush()
            tmpl.encrypted_embedding = encrypt_suppression(tenant.id, tmpl.id, supp_vec)

            session.commit()
            old_rtsp_cipher = rtsp_cam.source_uri
            ids = {
                "tenant_id": tenant.id,
                "user_id": user.id,
                "rtsp_cam_id": rtsp_cam.id,
                "usb_cam_id": usb_cam.id,
                "webhook_id": webhook.id,
                "s3_id": s3_cfg.id,
                "sso_id": sso.id,
                "ha_id": ha.id,
                "face_id": known_face.id,
                "sample_id": sample.id,
                "tmpl_id": tmpl.id,
                "old_key": key,
                "old_rtsp_cipher": old_rtsp_cipher,
                "rtsp_plain": rtsp_plain,
                "webhook_plain": webhook_plain,
                "s3_plain": s3_plain,
                "sso_plain": sso_plain,
                "ha_plain": ha_plain,
                "smtp_plain": smtp_plain,
                "face_vec": face_vec,
                "supp_vec": supp_vec,
            }

    engine.dispose()
    return ids


def test_rotate_device_encryption_key_reencrypts_db_with_zero_data_loss(tmp_path: Path):
    secrets_dir = tmp_path / "secrets"
    db_path = tmp_path / "sentinel.db"
    db_url = f"sqlite:///{db_path}"
    seeded = _seed_encrypted_db(db_url, secrets_dir)
    old_key: bytes = seeded["old_key"]  # type: ignore[assignment]

    # Dry-run inspects counts without changing key or DB
    dry = rotation.rotate_device_encryption_key(secrets_dir, db_url, dry_run=True)
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert dry["reencrypted_counts"]["cameras"] == 1
    assert dry["reencrypted_counts"]["webhooks"] == 1
    assert dry["reencrypted_counts"]["s3_archive_configs"] == 1
    assert dry["reencrypted_counts"]["known_face_samples"] == 1
    assert dry["reencrypted_counts"]["face_suppression_templates"] == 1
    assert (secrets_dir / "encryption.key").read_bytes().strip() == old_key
    assert not (secrets_dir / "encryption.key.previous").exists()

    # Live rotation
    res = rotation.rotate_device_encryption_key(secrets_dir, db_url)
    assert res["ok"] is True
    assert res["rotated"] is True
    assert res["verified"] is True
    assert res["reencrypted_counts"]["cameras"] == 1
    assert res["reencrypted_counts"]["webhooks"] == 1
    assert res["reencrypted_counts"]["s3_archive_configs"] == 1
    assert res["reencrypted_counts"]["known_face_samples"] == 1
    assert res["reencrypted_counts"]["face_suppression_templates"] == 1
    assert res["reencrypted_counts"]["sso_providers"] == 1
    assert res["reencrypted_counts"]["ha_bridge_configs"] == 1
    assert res["reencrypted_counts"]["user_notification_prefs"] == 1

    key_path = secrets_dir / "encryption.key"
    prev_path = secrets_dir / "encryption.key.previous"
    new_key = key_path.read_bytes().strip()
    assert new_key != old_key
    assert prev_path.read_bytes().strip() == old_key
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(prev_path.stat().st_mode) == 0o600

    # Continuity check: pre-rotation ciphertext STILL decrypts via encryption.key.previous
    with rotation._scoped_secret_dir(secrets_dir):
        assert reveal_camera_uri(str(seeded["old_rtsp_cipher"])) == seeded["rtsp_plain"]

        # All DB rows now decrypt strictly with new_key and NOT old_key
        engine = create_engine(db_url)
        try:
            with Session(engine) as session:
                cam = session.get(Camera, seeded["rtsp_cam_id"])
                usb = session.get(Camera, seeded["usb_cam_id"])
                wh = session.get(Webhook, seeded["webhook_id"])
                s3 = session.get(S3ArchiveConfig, seeded["s3_id"])
                sample = session.get(KnownFaceSample, seeded["sample_id"])
                tmpl = session.get(FaceSuppressionTemplate, seeded["tmpl_id"])
                user = session.get(User, seeded["user_id"])

                assert usb.source_uri == "/dev/video0"
                assert reveal_camera_uri(cam.source_uri) == seeded["rtsp_plain"]
                assert decrypt_value(cam.source_uri.removeprefix("enc:v1:"), new_key) == seeded["rtsp_plain"]
                with pytest.raises(InvalidToken):
                    decrypt_value(cam.source_uri.removeprefix("enc:v1:"), old_key)

                assert decrypt_value(wh.secret, new_key) == seeded["webhook_plain"]
                assert decrypt_with_device_keys(wh.secret) == seeded["webhook_plain"]
                with pytest.raises(InvalidToken):
                    decrypt_value(wh.secret, old_key)

                assert decrypt_value(s3.secret_access_key_enc, new_key) == seeded["s3_plain"]
                with pytest.raises(InvalidToken):
                    decrypt_value(s3.secret_access_key_enc, old_key)

                assert not face_crypto.needs_rekey(sample.encrypted_embedding, "face-embedding-v1")
                got_vec = decrypt_embedding(
                    seeded["tenant_id"],
                    seeded["face_id"],
                    seeded["sample_id"],
                    sample.encrypted_embedding,
                    "sface-2021dec",
                )
                np.testing.assert_allclose(got_vec, seeded["face_vec"], atol=1e-6)

                assert not face_crypto.needs_rekey(tmpl.encrypted_embedding, "face-embedding-v1")
                got_supp = decrypt_suppression(
                    seeded["tenant_id"],
                    seeded["tmpl_id"],
                    tmpl.encrypted_embedding,
                    "sface-2021dec",
                )
                np.testing.assert_allclose(got_supp, seeded["supp_vec"], atol=1e-6)

                dec_prefs = decrypt_preferences(user.notification_prefs)
                assert dec_prefs["email"]["smtp_password"] == seeded["smtp_plain"]
        finally:
            engine.dispose()


def test_rotate_device_encryption_key_rolls_back_safely_on_failure(tmp_path: Path):
    secrets_dir = tmp_path / "secrets"
    db_path = tmp_path / "sentinel_rollback.db"
    db_url = f"sqlite:///{db_path}"
    seeded = _seed_encrypted_db(db_url, secrets_dir)
    old_key: bytes = seeded["old_key"]  # type: ignore[assignment]

    with pytest.raises(rotation.SecretRotationError, match="rolled back"):
        rotation.rotate_device_encryption_key(
            secrets_dir,
            db_url,
            _inject_failure_after_key_swap=True,
        )

    # Keys restored to exact pre-rotation state
    assert (secrets_dir / "encryption.key").read_bytes().strip() == old_key
    assert not (secrets_dir / "encryption.key.previous").exists()
    clear_device_key_cache()

    # DB rows remain completely intact and decryptable with original key
    with rotation._scoped_secret_dir(secrets_dir):
        engine = create_engine(db_url)
        try:
            with Session(engine) as session:
                cam = session.execute(
                    select(Camera).where(Camera.id == seeded["rtsp_cam_id"])
                ).scalar_one()
                wh = session.get(Webhook, seeded["webhook_id"])
                assert reveal_camera_uri(cam.source_uri) == seeded["rtsp_plain"]
                assert decrypt_value(wh.secret, old_key) == seeded["webhook_plain"]
        finally:
            engine.dispose()


# ── 5. Evidence volume rotation, checksum verification, tamper & rollback ─────


def test_rotate_volume_sha256_verified_swap_and_rollback(tmp_path: Path):
    old_vol = tmp_path / "clips_live"
    (old_vol / "tenant_1").mkdir(parents=True)
    (old_vol / "tenant_1" / "clip_old.mp4").write_bytes(b"OLD_EVIDENCE_BYTES_001")

    new_vol = tmp_path / "clips_new_source"
    (new_vol / "tenant_1").mkdir(parents=True)
    (new_vol / "tenant_1" / "clip_001.mp4").write_bytes(b"ENCRYPTED_CLIP_PAYLOAD_A")
    (new_vol / "tenant_1" / "clip_002.mp4").write_bytes(b"ENCRYPTED_CLIP_PAYLOAD_B")

    # Dry-run leaves live volume untouched
    dry = rotation.rotate_volume(new_vol, old_vol, dry_run=True)
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert dry["file_count"] == 2
    assert (old_vol / "tenant_1" / "clip_old.mp4").exists()

    # Verified swap stages old_vol -> clips_live.prev and replaces clips_live atomically
    res = rotation.rotate_volume(new_vol, old_vol, verify_checksums=True)
    assert res["ok"] is True
    assert res["verified"] is True
    assert res["file_count"] == 2
    assert (old_vol / "tenant_1" / "clip_001.mp4").read_bytes() == b"ENCRYPTED_CLIP_PAYLOAD_A"
    assert (old_vol / "tenant_1" / "clip_002.mp4").read_bytes() == b"ENCRYPTED_CLIP_PAYLOAD_B"
    prev_vol = tmp_path / "clips_live.prev"
    assert (prev_vol / "tenant_1" / "clip_old.mp4").read_bytes() == b"OLD_EVIDENCE_BYTES_001"

    # Explicit rollback restores .prev back to clips_live
    rb = rotation.rollback_volume(old_vol)
    assert rb["ok"] is True
    assert (old_vol / "tenant_1" / "clip_old.mp4").read_bytes() == b"OLD_EVIDENCE_BYTES_001"
    assert not (old_vol / "tenant_1" / "clip_001.mp4").exists()


def test_rotate_volume_tamper_detection_and_auto_rollback(tmp_path: Path):
    target_vol = tmp_path / "clips_active"
    target_vol.mkdir()
    (target_vol / "original.mp4").write_bytes(b"ORIGINAL_INTACT_DATA")

    source_vol = tmp_path / "clips_replacement"
    source_vol.mkdir()
    (source_vol / "clip.mp4").write_bytes(b"REPLACEMENT_DATA_12345")

    # 1. Pre-copy expected manifest mismatch aborts before touching target_vol
    with pytest.raises(rotation.VolumeIntegrityError, match="pre-copy"):
        rotation.rotate_volume(
            source_vol,
            target_vol,
            expected_manifest={"clip.mp4": "0" * 64},
        )
    assert (target_vol / "original.mp4").read_bytes() == b"ORIGINAL_INTACT_DATA"

    # 2. In-flight staging tamper aborts before swap and leaves target_vol untouched
    def _tamper_staging(staging_dir: Path) -> None:
        (staging_dir / "clip.mp4").write_bytes(b"TAMPERED_IN_STAGING!!")

    with pytest.raises(rotation.VolumeIntegrityError, match="staging"):
        rotation.rotate_volume(source_vol, target_vol, _post_copy_hook=_tamper_staging)
    assert (target_vol / "original.mp4").read_bytes() == b"ORIGINAL_INTACT_DATA"
    assert not (tmp_path / "clips_active.prev").exists()

    # 3. Post-swap tamper triggers automatic rollback to original target_vol
    def _tamper_after_swap(swapped_dir: Path) -> None:
        (swapped_dir / "clip.mp4").write_bytes(b"CORRUPTED_POST_SWAP!!")

    with pytest.raises(rotation.VolumeIntegrityError, match="rolled back"):
        rotation.rotate_volume(source_vol, target_vol, _post_swap_hook=_tamper_after_swap)
    assert (target_vol / "original.mp4").read_bytes() == b"ORIGINAL_INTACT_DATA"
    assert not (target_vol / "clip.mp4").exists()

    # 4. Symlinks inside evidence volume are rejected
    symlink_src = tmp_path / "clips_with_symlink"
    symlink_src.mkdir()
    os.symlink("/etc/passwd", symlink_src / "escape.mp4")
    with pytest.raises(rotation.VolumeIntegrityError, match="Symlink"):
        rotation.rotate_volume(symlink_src, target_vol)


def test_rotate_secrets_cli_dry_run_and_json_output(tmp_path: Path, capsys):
    secrets_dir = tmp_path / "secrets"
    redis_dir = tmp_path / "redis-secrets"
    secrets_dir.mkdir()
    (secrets_dir / "encryption.key").write_bytes(Fernet.generate_key())
    src_vol = tmp_path / "vol_src"
    src_vol.mkdir()
    (src_vol / "a.bin").write_bytes(b"abc")
    dst_vol = tmp_path / "vol_dst"

    rc = rotation.main(
        [
            "--secrets-dir",
            str(secrets_dir),
            "--redis-secrets-dir",
            str(redis_dir),
            "--redis",
            "--jwt",
            "--device-key",
            "--volume",
            "--source-dir",
            str(src_vol),
            "--target-dir",
            str(dst_vol),
            "--dry-run",
            "--json",
        ]
    )
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True
    assert report["dry_run"] is True
    assert len(report["operations"]) == 4
