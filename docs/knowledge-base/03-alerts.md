# Alerts

## What is the Alerts page?
The Alerts page is where you review every security event Sentinel has detected. Each alert includes the detection type, severity level, confidence score, which camera triggered it, and (when available) a 30-second video clip. You can filter, triage, and mark alerts so your team always knows what has been handled.

## What problem does it solve?
Without a central alert review screen, detections would pile up with no way to distinguish real threats from false alarms. The Alerts page gives you a single place to assess, prioritize, and close out events so nothing falls through the cracks.

## How to use

### Reviewing alerts
1. Navigate to **Alerts** in the sidebar.
2. The left panel shows all alerts sorted newest-first (up to 50 at a time).
3. Each row displays:
   - A **severity color bar** (red = critical, orange = high, amber = medium, blue = low)
   - The detection type (e.g., "person detected", "restricted zone breach")
   - A **severity badge**, camera name, and confidence percentage
   - A **status dot** indicating whether the alert is New, Reviewed, False Positive, or Escalated
   - Relative time ("2 min ago", "1 hour ago")

### Filtering
Use the controls at the top of the page:
- **Severity filter buttons** — Click All, Critical, High, Medium, or Low to show only that severity level.
- **Camera dropdown** — Select a specific camera to see only its alerts, or choose "All Cameras".

### Viewing details and clips
1. Click any alert row to open its detail panel on the right.
2. The detail panel shows:
   - **Video player** — If a clip was recorded, it plays inline. If no clip is available, a placeholder message is shown.
   - **Metadata grid** — Confidence, Status, Camera, and exact timestamp.
3. Use the video controls (play, pause, scrub) to review the clip.

### Marking alerts
At the bottom of the detail panel, two action buttons appear:
- **Reviewed** — Marks the alert as acknowledged. Use this when the alert is legitimate and you have handled it.
- **False Positive** — Marks the alert as incorrect. This data is saved for future model retraining so the system gets smarter over time.

The alert status can also be set to **Escalated** via the API for integrations that need a three-tier workflow.

## Tradeoffs
- Alerts are paginated at 50 per request. Very busy systems may need to filter by camera or severity to find a specific event.
- Clips are only available if "Save Alert Clips" is enabled in Settings > System. Disabling clip saving reduces disk usage but removes video evidence.
- Marking an alert as False Positive cannot be undone from the UI. Contact support if you need to reverse it.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| "No alerts found" even though cameras are running | Verify your confidence threshold is not set too high in Settings > System. A threshold of 90%+ may suppress most detections. |
| Alert has no video clip | Check that "Save Alert Clips" is toggled on in Settings > System > Pipeline Controls. Clips require disk space, so also check disk usage in Analytics > System Health. |
| Clicking an alert does not load the detail panel | Refresh the page. If the alert was recently deleted (e.g., by retention cleanup), it may no longer be available. |
| False Positive button does not seem to work | The status update is sent to the server immediately. Refresh the alert list to confirm the change. If it still shows "New", check your network connection. |
| Filters show 0 results for a severity I know exists | The severity must match exactly (critical, high, medium, low). Custom alert types do not have a severity filter override. |
