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


@pytest.mark.asyncio
async def test_migration_creates_partial_unique_index():
    """Verify the partial unique index prevents two active profiles per camera."""
    async with aiosqlite.connect(":memory:") as db:
        await db.executescript("""
            CREATE TABLE tenants (id INTEGER PRIMARY KEY, name TEXT, slug TEXT UNIQUE);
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
            INSERT INTO tenants VALUES (1, 'Test', 'test');
            INSERT INTO cameras VALUES (1, 1, 'Cam1', 'rtsp', 'rtsp://x', '1920x1080', 30, 1, 0, NULL, NULL);
        """)

        with open("sentinel/migrations/002_camera_profiles.sql") as f:
            await db.executescript(f.read())

        # Insert one active profile — should work
        await db.execute("INSERT INTO camera_profiles (camera_id, name, template, is_active) VALUES (1, 'P1', 'custom', 1)")
        await db.commit()

        # Try to insert a second active profile for same camera — should fail
        import sqlite3
        with pytest.raises(sqlite3.IntegrityError):
            await db.execute("INSERT INTO camera_profiles (camera_id, name, template, is_active) VALUES (1, 'P2', 'custom', 1)")
