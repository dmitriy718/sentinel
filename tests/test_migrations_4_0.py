"""Sentinel 4.0 Task 2 tests: PRAGMA secure_delete, PQ Text columns, PG triggers, and migrations 017-022."""

from __future__ import annotations

from sqlalchemy import text

from sentinel.migrations.runner import MIGRATION_VERSIONS, run_migrations
from sentinel.models.base import get_engine
from sentinel.models.audit_chain import MerkleEpochSeal
from sentinel.provenance.models import RatchetEpochPublicKey


async def test_get_engine_enables_sqlite_secure_delete(tmp_path):
    db_path = tmp_path / "secure.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        async with engine.connect() as conn:
            val = (await conn.exec_driver_sql("PRAGMA secure_delete")).scalar_one()
            assert int(val) == 1
    finally:
        await engine.dispose()


async def test_migrations_017_to_022_upgrade_from_016_and_widen_pq_columns(tmp_path):
    db_path = tmp_path / "v3_to_v4.db"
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
                "CREATE TABLE users (id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, email VARCHAR(255) NOT NULL, is_platform_admin BOOLEAN NOT NULL DEFAULT 0, password_change_required BOOLEAN NOT NULL DEFAULT 0)"
            )
            await conn.exec_driver_sql(
                """
                CREATE TABLE ratchet_epoch_pubkeys (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    vault_id VARCHAR(64) NOT NULL,
                    epoch_id INTEGER NOT NULL,
                    backend_type VARCHAR(32) NOT NULL,
                    public_key_b64 VARCHAR(128) NOT NULL,
                    public_key_pem TEXT NOT NULL,
                    public_key_fingerprint VARCHAR(64) NOT NULL,
                    prev_epoch_fingerprint VARCHAR(64) NOT NULL,
                    sealed_at DATETIME NOT NULL
                )
                """
            )
            await conn.exec_driver_sql(
                """
                CREATE TABLE merkle_epoch_seals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL,
                    epoch_index INTEGER NOT NULL,
                    start_sequence INTEGER NOT NULL,
                    end_sequence INTEGER NOT NULL,
                    merkle_root VARCHAR(64) NOT NULL,
                    signature_base64 VARCHAR(128) NOT NULL,
                    public_key_fingerprint VARCHAR(64) NOT NULL,
                    sealed_at DATETIME NOT NULL
                )
                """
            )
            await conn.execute(
                text("INSERT INTO schema_migrations(version, applied_at) VALUES (:v, '2026-12-15')"),
                [{"v": f"{v:03d}"} for v in range(2, 17)],
            )

        applied = await run_migrations(engine)
        assert applied == list(MIGRATION_VERSIONS[MIGRATION_VERSIONS.index("017"):])
        # Idempotent second run
        assert await run_migrations(engine) == []

        # ORM model column types allow >4096 chars (ML-DSA-65 hybrid keys & signatures)
        assert RatchetEpochPublicKey.__table__.c.public_key_b64.type.length is None
        assert MerkleEpochSeal.__table__.c.signature_base64.type.length is None

        long_pk = "P" * 2604
        long_sig = "S" * 4500
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO ratchet_epoch_pubkeys "
                    "(vault_id, epoch_id, backend_type, public_key_b64, public_key_pem, "
                    "public_key_fingerprint, prev_epoch_fingerprint, sealed_at) "
                    "VALUES ('v1', 1, 'pq_hybrid', :pk, 'pem', 'fp', 'prev', '2026-12-17T00:00:00Z')"
                ),
                {"pk": long_pk},
            )
            stored_pk = (
                await conn.exec_driver_sql("SELECT public_key_b64 FROM ratchet_epoch_pubkeys WHERE vault_id='v1'")
            ).scalar_one()
            assert len(stored_pk) == 2604

            await conn.exec_driver_sql("INSERT INTO tenants (id, name, slug) VALUES (1, 'T', 't')")
            await conn.execute(
                text(
                    "INSERT INTO merkle_epoch_seals "
                    "(tenant_id, epoch_index, start_sequence, end_sequence, merkle_root, "
                    "signature_base64, public_key_fingerprint, sealed_at) "
                    "VALUES (1, 1, 1, 10, 'root', :sig, 'fp', '2026-12-17T00:00:00Z')"
                ),
                {"sig": long_sig},
            )
            stored_sig = (
                await conn.exec_driver_sql("SELECT signature_base64 FROM merkle_epoch_seals WHERE epoch_index=1")
            ).scalar_one()
            assert len(stored_sig) == 4500

        async with engine.connect() as conn:
            tables = {
                r[0]
                for r in (
                    await conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'")
                )
            }
            assert {
                "tamper_events",
                "radar_sensors",
                "thermal_configs",
                "fleet_ota_bundles",
                "disclosure_packs",
                "e2ee_key_envelopes",
                "dp_federated_rounds",
                "digital_twin_assets",
            } <= tables
    finally:
        await engine.dispose()


def test_pg_dialect_triggers_and_upsert_helper():
    from sentinel.models.audit_chain import APPEND_ONLY_TRIGGERS_PG
    from sentinel.models.upsert import insert_do_nothing_sql

    joined = "\n".join(APPEND_ONLY_TRIGGERS_PG)
    assert "RAISE EXCEPTION" in joined
    assert "merkle_audit_blocks" in joined
    assert "ON CONFLICT" in insert_do_nothing_sql("postgresql", "pattern_events", "source_msg_id")
