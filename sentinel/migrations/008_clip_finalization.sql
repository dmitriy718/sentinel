-- Migration 008: durable asynchronous clip finalization state.
ALTER TABLE alert_clips
    ADD COLUMN recording_status VARCHAR(20) NOT NULL DEFAULT 'ready';
ALTER TABLE alert_clips ADD COLUMN failure_reason VARCHAR(200);
ALTER TABLE alert_clips ADD COLUMN finalized_at DATETIME;
CREATE INDEX ix_alert_clips_recording_status
    ON alert_clips(recording_status, created_at);
