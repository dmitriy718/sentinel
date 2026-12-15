# Troubleshooting Guide (Sentinel 3.0)

## Readiness Shows `gpu_unavailable` or `"AI PAUSED – video only"`
Sentinel 3.0 runs all AI inference (`YOLO11`, `ByteTrack`, `YuNet`/`SFace`, and `RTMPose-t`) exclusively on an **NVIDIA CUDA GPU** and never falls back to CPU:
1. Open **Settings > System > Readiness Center** and read the `gpu` check detail.
2. On `amd64` hosts, verify an NVIDIA driver supporting CUDA `13.0` (`580+`), run `nvidia-smi`, and confirm the NVIDIA Container Toolkit passes the GPU to `inference` and `faces`.
3. On ARM64 NVIDIA Jetson Orin devices, deploy with `Dockerfile.jetson` and `docker-compose.jetson.yml` on **JetPack 6.1**.
4. If live video plays while **`AI PAUSED – video only`** appears, check GPU temperature in **Analytics > System Health** (thermal pause) or wait 15–30 seconds if an administrator just applied a model restart.

## First-Run Camera Wizard & USB Camera Bridge (`camera_bridge.py`)
1. **`"Could not reach the camera bridge"`** — On the computer with the USB cameras, confirm `python3 camera_bridge.py run` (or `systemctl --user status sentinel-camera-bridge`) is active, `ffmpeg` is installed, and TCP ports `8554` and `9997` are reachable across your LAN or Tailscale (`100.64.0.0/10`) network. Run `python3 camera_bridge.py show` to verify the exact IP, username (`sentinel`), and generated password.
2. **`"The bridge is running but is not sharing any cameras"`** — Run `python3 camera_bridge.py list` on the remote host; confirm `/dev/video*` capture permissions (`video` group) and replug any disconnected USB cable.
3. **Direct local USB camera missing in Docker** — Include `docker-compose.camera.yml` when starting the stack so V4L2 `/dev/video*` devices are exposed to the `inference` container.
4. **Windows demo laptop picks a phone or IR camera** — Close Teams/Zoom/OBS/Camera, enable Windows desktop camera privacy permissions, turn off linked-phone camera handoff, and select the color webcam rather than the Windows Hello infrared sensor.

## Live View Shows `"Live view unavailable"` or `"Viewer limit reached"`
1. **No WebRTC settings needed** — Sentinel 3.0 uses authenticated raw WebSocket streaming (`/ws/live/{camera_id}`), not WebRTC/WHEP. Ensure any reverse proxy forwards WebSocket `Upgrade`, `Connection`, and `Host $http_host` headers on `/ws/` so strict `Origin` validation passes.
2. **`"Live view unavailable – retrying"`** — Verify `redis-transient` is running (`docker compose ps`). Detection, clip recording, and alerts continue on persistent `redis` even while `redis-transient` restarts.
3. **`"Viewer limit reached for this camera"`** — Default caps allow **4 concurrent viewers per camera** and **6 open live views per user**. Close extra tabs and Live View will reconnect automatically.

## People / Face Recognition Gate Is Blocked
1. Open **People** (`/faces`) as an **Owner** and check the **Compliance gate** column for each camera.
2. Confirm **Site location** (country, state/region, site type) is saved and the current **Biometric policy** version is acknowledged.
3. `Public-facing` cameras never run face capture by policy. Classifying a camera as `Employees only` or `Consented people only`, enabling face recognition, or turning on US consented auto-enrollment creates a pending dual-control request — approve it with a second owner (or on a single-owner tenant, an Admin approval or 24-hour Owner **Re-confirm**).

## Early Warning Patterns Show `inactive` or Do Not Alert
1. **Policy or DPIA gate** — US `employee_only` cameras in notice states (`CT`, `NY`, `DE`, `CA`) require an Owner employee-notice acknowledgement. EU/EEA/UK sites default off, require an Owner PDF **DPIA** upload, and disable confrontation patterns at workplace/school/unclassified sites.
2. **Shadow mode or uncalibrated `early_warning` stage** — Cameras in a 7-day **Shadow mode** pilot record reviewable `PatternEvent` clips (visible to Owners/Admins) without creating Alerts or sending notifications. Uncalibrated `rapid_approach` (`early_warning` stage) stays timeline-only until an Owner approves a site calibration.
3. **`inactive_low_fps`** — Under GPU thermal throttling or multi-camera pose budget saturation, Sentinel sheds pose bursts safely and marks affected patterns inactive rather than emitting unreliable low-FPS scores.

## Settings / Retention / Zone Edit Says `"Awaiting approval"` (`HTTP 202`)
Shortening clip retention, disabling clip saving, deleting incidents, deleting cameras, or narrowing/deleting detection zones requires **Owner sign-off** (two distinct Owners when a tenant has 2+ Owners) under **Settings > System > Footage Changes**. Retention reductions also enforce a **7-day waiting period** after approval.

## Still Need Help?
Export a **Sanitized Support Bundle** from **Settings > System > Readiness Center** and contact the verified support address in **Settings > Account** with your Sentinel 3.0 version and host hardware summary. Never email passwords, tokens, raw footage, or biometric files.
