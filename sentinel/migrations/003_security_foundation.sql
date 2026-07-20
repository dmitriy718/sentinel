-- Sentinel 2.0 security and session foundation.
-- Apply through the migration runner; statements are intentionally additive.

ALTER TABLE users ADD COLUMN is_platform_admin BOOLEAN NOT NULL DEFAULT 0;
ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 1;

UPDATE users
SET is_platform_admin = 1
WHERE role = 'admin'
  AND tenant_id IN (SELECT id FROM tenants WHERE slug = 'system');

UPDATE users
SET email = 'admin@sentinel.com'
WHERE email = 'admin@sentinel.local'
  AND tenant_id IN (SELECT id FROM tenants WHERE slug = 'system');

CREATE TABLE IF NOT EXISTS auth_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    refresh_token_hash VARCHAR(64) NOT NULL,
    user_agent VARCHAR(500),
    ip_address VARCHAR(45),
    created_at DATETIME NOT NULL,
    expires_at DATETIME NOT NULL,
    last_used_at DATETIME,
    revoked_at DATETIME
);

CREATE INDEX IF NOT EXISTS ix_auth_sessions_user_id ON auth_sessions(user_id);
CREATE INDEX IF NOT EXISTS ix_auth_sessions_user_active ON auth_sessions(user_id, revoked_at);
CREATE INDEX IF NOT EXISTS ix_auth_sessions_expires ON auth_sessions(expires_at);
