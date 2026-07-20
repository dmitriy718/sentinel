-- Sentinel 2.0 durable alert ingestion and notification delivery.

ALTER TABLE alerts ADD COLUMN source_event_id VARCHAR(64);
CREATE UNIQUE INDEX IF NOT EXISTS ix_alerts_source_event_id
    ON alerts(source_event_id);

ALTER TABLE alert_notifications ADD COLUMN next_attempt_at DATETIME;
CREATE UNIQUE INDEX IF NOT EXISTS uq_alert_notification_recipient_channel
    ON alert_notifications(alert_id, user_id, channel);
CREATE INDEX IF NOT EXISTS ix_alert_notifications_due
    ON alert_notifications(delivery_status, next_attempt_at);
