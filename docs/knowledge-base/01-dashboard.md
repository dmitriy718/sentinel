# Dashboard Overview

## What is the Dashboard?
The Dashboard is your command center — a single screen that shows the health of your entire security system at a glance. It's the first thing you see after logging in.

## What problem does it solve?
Without a unified dashboard, you'd need to check cameras, alerts, parking, and analytics on separate screens. The Dashboard saves time by putting the most critical information front and center.

## What you'll see

### Stat Cards (top row)
- **People Inside** — Current occupancy count. Shows how many people entered today.
- **Alerts Today** — Number of alerts fired. Shows how many are unreviewed.
- **Cameras Online** — How many cameras are currently streaming. Shows total configured.
- **Parking Available** — Open parking spots (if parking detection is configured).

These numbers animate when they update, so you can spot changes instantly.

### Camera Feeds (middle)
A 2x2 grid showing your first 4 camera feeds. Click any camera to jump to the full Live View page. A green dot means the camera is streaming; red means it's offline.

### Recent Alerts (right side)
The 5 most recent alerts with severity badges (critical, high, medium, low). Click any alert to jump to the Alerts page for details.

## Tradeoffs
- The dashboard shows a summary, not every detail. For deep dives, use the dedicated pages.
- Camera feeds on the dashboard are live MJPEG streams — they use bandwidth. If you're on a slow connection, the dedicated Live View page gives you more control.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| Stat cards show 0 | The system may still be starting up. Wait 30 seconds and refresh. If it persists, check that cameras are enabled in Settings. |
| Camera feeds show "Stream unavailable" | The detection pipeline may not be running for that camera. Check Settings > Cameras to verify the camera is enabled and online. |
| Alerts show "No recent alerts" | This is normal if nothing has been detected. Verify your confidence threshold isn't set too high in Settings > System. |
