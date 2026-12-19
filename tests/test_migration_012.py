"""Migration 012: face recognition schema without a table rebuild (spec section E)."""

from __future__ import annotations

from sqlalchemy import text

from sentinel.migrations.runner import run_migrations
from sentinel.models.base import get_engine

MARKER = b"LEGACYFACEEMBED!" * 128  # 2048 bytes, like a 512-d float32 InsightFace vector


def _disk_bytes(db_path) -> bytes:
    """Main file plus WAL/journal: every place SQLite may keep page images."""
    return b"".join(p.read_bytes() for p in db_path.parent.glob(db_path.name + "*"))


async def _legacy_db(engine):
    async with engine.begin() as c:
        await c.exec_driver_sql(
            "CREATE TABLE schema_migrations (version VARCHAR(20) PRIMARY KEY, applied_at DATETIME NOT NULL)"
        )
        await c.exec_driver_sql("CREATE TABLE tenants (id INTEGER PRIMARY KEY, slug VARCHAR(63) NOT NULL)")
        await c.exec_driver_sql(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, email VARCHAR(255) NOT NULL, "
            "is_platform_admin BOOLEAN NOT NULL DEFAULT 0, password_change_required BOOLEAN NOT NULL DEFAULT 0)"
        )
        await c.exec_driver_sql(
            "CREATE TABLE cameras (id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, name VARCHAR(100) NOT NULL, "
            "source_type VARCHAR(20) NOT NULL, source_uri VARCHAR(500) NOT NULL, deleted_at DATETIME)"
        )
        await c.exec_driver_sql(
            "CREATE TABLE known_faces (id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, name VARCHAR(100) NOT NULL, "
            "label VARCHAR(50) NOT NULL, embedding BLOB NOT NULL, thumbnail_path VARCHAR(500), "
            "alert_on_sight BOOLEAN, notes TEXT, is_active BOOLEAN, created_at DATETIME, updated_at DATETIME)"
        )
        await c.exec_driver_sql(
            "CREATE TABLE face_recognition_log (id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, "
            "camera_id INTEGER NOT NULL, known_face_id INTEGER, matched_name VARCHAR(100), matched_label VARCHAR(50), "
            "confidence FLOAT NOT NULL, bbox JSON, thumbnail_path VARCHAR(500), is_recognized BOOLEAN, created_at DATETIME)"
        )
        await c.execute(
            text("INSERT INTO schema_migrations(version, applied_at) VALUES (:v, '2026-01-01T00:00:00+00:00')"),
            [{"v": f"{v:03d}"} for v in range(2, 12)],
        )
        await c.exec_driver_sql("INSERT INTO tenants(id, slug) VALUES (1, 'store')")
        await c.exec_driver_sql(
            "INSERT INTO cameras(id, tenant_id, name, source_type, source_uri) VALUES (1, 1, 'Door', 'rtsp', 'x')"
        )
        await c.execute(
            text(
                "INSERT INTO known_faces(id, tenant_id, name, label, embedding, alert_on_sight, is_active) VALUES "
                "(1, 1, 'Employee', 'employee', :e, 0, 1), (2, 1, 'Banned', 'banned', :e, 1, 1)"
            ),
            {"e": MARKER},
        )


async def test_migration_012_is_additive_blanks_embeddings_and_marks_legacy(tmp_path):
    db_path = tmp_path / "legacy.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        await _legacy_db(engine)
        assert MARKER in _disk_bytes(db_path)

        assert await run_migrations(engine) == [
            "012", "013", "014", "015", "016",
            "017", "018", "019", "020", "021", "022", "023",
        ]

        async with engine.connect() as c:
            tables = {r[0] for r in (await c.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'"))}
            assert {"sites", "face_settings", "known_face_samples", "face_compliance_records",
                    "face_subject_requests"} <= tables
            cam = (await c.exec_driver_sql(
                "SELECT site_id, audience, face_recognition_enabled FROM cameras WHERE id = 1"
            )).one()
            assert tuple(cam) == (None, "public_facing", 1)
            rows = (await c.exec_driver_sql(
                "SELECT id, length(embedding), legacy_unverified, enrollment_status, expires_at IS NOT NULL, "
                "false_match_count FROM known_faces ORDER BY id"
            )).fetchall()
            assert [tuple(r) for r in rows] == [
                (1, 0, 1, "needs_reenrollment", 0, 0),
                (2, 0, 1, "needs_reenrollment", 1, 0),  # legacy watchlist row expires in 30 days
            ]
            log_cols = {r[1] for r in (await c.exec_driver_sql("PRAGMA table_info(face_recognition_log)"))}
            assert {"similarity_band", "verify_outcome", "legal_hold", "source_event_id"} <= log_cols

        from sentinel.config import load_config
        from sentinel.maintenance import pending_vacuum, vacuum_if_pending

        assert await pending_vacuum(engine) is True
        config = load_config()
        config.database.url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
        assert await vacuum_if_pending(engine, config) == "done"
        assert await pending_vacuum(engine) is False
        await engine.dispose()
        # After the deferred VACUUM no plaintext embedding bytes remain anywhere on disk.
        assert MARKER[:32] not in _disk_bytes(db_path)

        engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
        assert await run_migrations(engine) == []  # idempotent
        assert await vacuum_if_pending(engine, config) == "not_pending"
    finally:
        await engine.dispose()


async def test_migration_012_on_fresh_database_creates_face_tables(tmp_path):
    engine = get_engine(f"sqlite+aiosqlite:///{(tmp_path / 'fresh.db').as_posix()}")
    try:
        async with engine.begin() as c:
            await c.exec_driver_sql(
                "CREATE TABLE schema_migrations (version VARCHAR(20) PRIMARY KEY, applied_at DATETIME NOT NULL)"
            )
            await c.exec_driver_sql("CREATE TABLE tenants (id INTEGER PRIMARY KEY, slug VARCHAR(63) NOT NULL)")
            await c.execute(
                text("INSERT INTO schema_migrations(version, applied_at) VALUES (:v, '2026-01-01')"),
                [{"v": f"{v:03d}"} for v in range(2, 12)],
            )
        assert await run_migrations(engine) == [
            "012", "013", "014", "015", "016",
            "017", "018", "019", "020", "021", "022", "023",
        ]
        async with engine.connect() as c:
            cols = {r[1] for r in (await c.exec_driver_sql("PRAGMA table_info(known_faces)"))}
            assert {"legacy_unverified", "consent_basis", "suspended_at"} <= cols
    finally:
        await engine.dispose()
