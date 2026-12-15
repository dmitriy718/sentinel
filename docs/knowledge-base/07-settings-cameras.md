# Settings: Camera Management, First-Run Wizard & USB Camera Bridge

## Overview
Sentinel 3.0 connects IP cameras, local V4L2 USB/CSI devices, and remote USB webcams attached to another workstation. Operators can onboard cameras during initial setup with the **First-Run Camera Wizard** (`/setup`) or manage them anytime under **Settings > Cameras**.

## First-Run Camera Wizard (`/setup`)
When a tenant has no cameras configured (or when opened directly at `/setup`), the guided wizard walks through four steps:
1. **GPU Readiness Check** — Displays live NVIDIA GPU readiness upfront (`AI runs on GPU` vs `No GPU available for AI yet`). Sentinel 3.0 runs inference exclusively on NVIDIA CUDA GPUs and never falls back to CPU; you can still add and preview cameras while GPU setup finishes.
2. **Choose Connection Path**:
   - **Networked** — IP cameras on your LAN, or USB webcams plugged into another computer running the **Sentinel Camera Bridge**.
   - **Plugged into this Sentinel device** — USB (`docker-compose.camera.yml` / `/dev/videoN`) or Jetson CSI cameras connected directly to the Sentinel appliance.
3. **Discover & Name Cameras** — Select discovered streams or devices, assign clear location names (such as `"North Lobby"`), and add them in one batch.
4. **Live Video Verification** — Polls authenticated preview tickets until each card confirms **`Receiving video`**, then completes onboarding and opens **Live View**.

## Sharing Remote USB Webcams (`camera_bridge.py`)
When Sentinel runs on a headless GPU server or container host while USB cameras are plugged into a nearby Linux desktop or mini-PC:
1. In the wizard (or from the appliance at `GET /api/camera-bridge/script`), click **Download `camera_bridge.py`** onto the Linux machine with the USB cameras. Ensure `ffmpeg` is installed (`sudo apt install ffmpeg`).
2. Inspect or start the bridge using standard-library Python 3:
   ```bash
   python3 camera_bridge.py list      # list detected V4L2 video capture nodes
   python3 camera_bridge.py run       # start authenticated RTSP bridge (1280x720 @ 15 fps default)
   python3 camera_bridge.py show      # reprint Address, Username (sentinel), and Password
   python3 camera_bridge.py install   # enable automatic startup via systemd --user
   ```
3. On first run, `camera_bridge.py` downloads and verifies pinned **MediaMTX `v1.22.1`** by SHA-256, stores mode-`0600` random credentials in `~/.config/sentinel-bridge/bridge.json`, prefers V4L2 MJPEG capture so multiple webcams share one USB controller cleanly, and publishes RTSP-over-TCP streams (`:8554`, API `:9997`, 1400-byte RTP packets).
4. In Sentinel's wizard (**Networked > Cameras on another computer**), enter the printed **Address** (LAN IP or Tailscale `100.64.0.0/10` address), **Username** (`sentinel`), and **Password**, click **Find cameras**, name the streams, and click **Add cameras**.

> **Network security note:** RTSP is authenticated with the bridge's generated password (encrypted at rest in Sentinel) but is unencrypted on the wire. Run the Camera Bridge only across a trusted LAN segment or an encrypted mesh such as Tailscale.

## Managing Cameras in Settings > Cameras
- **Scan for cameras** — Probes local V4L2 (`/dev/videoN`) or Windows DirectShow indices without opening already-owned streams, skipping UVC metadata-only nodes.
- **Add manually** — Add an `RTSP` (`rtsp://...`), `USB`, or `CSI` source directly. Prefer least-privilege, read-only streaming credentials on IP cameras.
- **Commissioning card** — Verifies **Configured**, **Broker** (Redis), **Capture** (inference reader thread heartbeat), and **Live frame** without opening a competing second handle on the physical camera.
- **Coverage governance** — Deleting a camera or narrowing its active profile/zone coverage reduces recorded evidence and therefore requires **tenant-owner sign-off** (two distinct owners on multi-owner tenants) under **Settings > System > Footage Changes**. Purging soft-deleted camera records (`camera.purge_deleted`) is likewise dual-owner gated.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| Bridge says `"Could not reach the camera bridge"` | Confirm `python3 camera_bridge.py run` is active, `ffmpeg` is installed, and TCP ports `8554` (RTSP) and `9997` (discovery API) are reachable across your LAN or Tailscale subnet (`100.64.0.0/10`). |
| Local USB cameras not visible in Docker | Start Sentinel with the USB device compose overlay (`docker-compose.camera.yml`) so V4L2 `/dev/video*` nodes are mapped into `inference`, then click **Scan again**. |
| Scan picks up an IR sensor or phone camera on Windows | Close Teams/Zoom/Camera apps, disable Windows linked-phone camera handoff, and choose the color webcam sensor rather than a Windows Hello IR node. |
| Camera online in Commissioning, no alerts firing | Live capture runs even before zones exist. Click **Set up now** on the Live View banner to select a profile template and draw zones, and confirm **Readiness Center** shows GPU CUDA ready. |
