ALTER TABLE cameras ADD COLUMN source_fingerprint VARCHAR(64);
CREATE INDEX IF NOT EXISTS ix_cameras_source_fingerprint
    ON cameras(source_fingerprint);
