-- Sentinel 2.1 durable webhook outbox and evidence integrity metadata.
CREATE TABLE IF NOT EXISTS webhook_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    webhook_id INTEGER NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
    event VARCHAR(50) NOT NULL,
    delivery_id VARCHAR(64) NOT NULL,
    payload JSON NOT NULL,
    delivery_status VARCHAR(20) NOT NULL DEFAULT 'pending',
    retry_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at DATETIME,
    last_error VARCHAR(500),
    delivered_at DATETIME,
    created_at DATETIME NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_webhook_deliveries_tenant_id
    ON webhook_deliveries(tenant_id);
CREATE INDEX IF NOT EXISTS ix_webhook_deliveries_webhook_id
    ON webhook_deliveries(webhook_id);
CREATE INDEX IF NOT EXISTS ix_webhook_deliveries_due
    ON webhook_deliveries(delivery_status, next_attempt_at);

ALTER TABLE alert_clips ADD COLUMN sha256 VARCHAR(64);
