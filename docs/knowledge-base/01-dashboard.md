# Dashboard Overview

## What is the Dashboard?
The Dashboard is your operational command center — a single screen showing live camera activity, occupancy estimates, recent alerts, and appliance health right after sign-in. If no cameras have been commissioned yet, owners and administrators can launch the **First-Run Camera Wizard** (`/setup`) to connect networked, USB-bridged, or direct local cameras in minutes.

## What you'll see

### Stat Cards (top row)
- **People Inside** — Current occupancy estimate derived from configured line-crossing profiles (`ByteTrack` multi-object tracking preserves track continuity across brief partial occlusions).
- **Alerts Today** — Total alerts recorded today, including the unreviewed count across zone rules, specialist modules, and active Early Warning physical-event stages.
- **Cameras Online** — Cameras with an active capture heartbeat out of all configured sources.
- **Parking Available** (or **Exited Today**) — Open spaces when the specialist parking workflow is active, or daily exit count otherwise.

### Camera Previews (middle)
A compact 2x2 preview grid of your first four cameras with online/offline status dots. Click any camera tile to open **Live View**, where the full source-rate WebSocket video stream, synchronized AI Vision canvas HUD, zone overlays, and side-by-side Live Model Trace are available.

### Recent Alerts & System Health
- **Recent Alerts** — Chronological pulse of the latest alerts with severity badges (`critical`, `high`, `medium`, `low`). Welfare checks (`Person down — welfare check`) and urgent detections link directly to the **Alerts** queue for clip and SOP review.
- **System Health** — Live CPU, memory, disk, GPU temperature, and thermal throttle/safe-mode indicators.

## Tradeoffs
- Dashboard camera tiles are compact overview previews rather than full inspection views. Use **Live View** for smooth source-rate video, AI Vision HUD layers, and profile switching.
- Green system health gauges confirm host responsiveness, not full operational readiness. Check **Settings > System > Readiness Center** to verify NVIDIA GPU availability, model provenance, Redis brokers, camera heartbeats, and storage runway.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| Stat cards show `0` | Allow 30 seconds after startup. Confirm cameras are enabled, an active profile with counting/detection zones is assigned, and **Readiness Center** reports the NVIDIA GPU as ready (`Sentinel 3.0` runs inference on GPU only). |
| Camera preview unavailable | Open **Settings > Cameras** (or `/setup`) and check the camera's **Commissioning** card (Broker, Capture, Live Frame). If using `camera_bridge.py`, confirm the bridge process is running on the remote host. |
| No recent alerts | Normal on a calm site or while Early Warning cameras are running a **Shadow mode** pilot (shadow events record review clips without creating Alerts). Also verify detector confidence in **Settings > System**. |
