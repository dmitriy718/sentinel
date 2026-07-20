-- Sentinel 2.0 tenant-local scheduling.

ALTER TABLE tenants ADD COLUMN timezone VARCHAR(64) NOT NULL DEFAULT 'UTC';
