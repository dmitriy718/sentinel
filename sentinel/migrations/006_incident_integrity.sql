CREATE TABLE IF NOT EXISTS incident_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id INTEGER NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    alert_id INTEGER NOT NULL REFERENCES alerts(id) ON DELETE CASCADE,
    CONSTRAINT uq_incident_alert UNIQUE (incident_id, alert_id)
);

CREATE INDEX IF NOT EXISTS ix_incident_alerts_incident
    ON incident_alerts(incident_id);
CREATE INDEX IF NOT EXISTS ix_incident_alerts_alert
    ON incident_alerts(alert_id);

INSERT OR IGNORE INTO incident_alerts (incident_id, alert_id)
SELECT incidents.id, CAST(json_each.value AS INTEGER)
FROM incidents, json_each(
    CASE WHEN json_valid(incidents.alert_ids) THEN incidents.alert_ids ELSE '[]' END
)
JOIN alerts ON alerts.id = CAST(json_each.value AS INTEGER)
           AND alerts.tenant_id = incidents.tenant_id;
