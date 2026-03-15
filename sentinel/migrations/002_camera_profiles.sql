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

DROP TABLE alerts;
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

DROP TABLE zones;
ALTER TABLE zones_new RENAME TO zones;

-- 7. Re-run backfill for zones that lost profile_id in rebuild
UPDATE zones SET profile_id = (
    SELECT cp.id FROM camera_profiles cp
    WHERE cp.camera_id = zones.camera_id AND cp.is_active = 1
) WHERE profile_id IS NULL AND camera_id IN (SELECT camera_id FROM camera_profiles);

PRAGMA foreign_keys = ON;
