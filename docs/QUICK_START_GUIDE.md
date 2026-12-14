# Sentinel 2.2 Quick Start

This guide covers a laptop/workstation demo and an installed edge appliance.
Sentinel detects the hardware it is actually running on; it is not tied to a
single Jetson model.

## 1. Sign in

Open the URL given by the installer. A native local demo normally uses
`http://127.0.0.1:8000`; the hardened container deployment uses
`https://DEVICE-IP:8443`.

Use the administrator email and password provisioned for the site. Change any
temporary demo password before exposing Sentinel beyond the local machine.

## 2. Scan for a camera

1. Open **Settings**.
2. Select **Cameras**.
3. Choose **Scan for cameras**.
4. Wait while Sentinel tests the local camera interfaces.
5. Select a working color camera, name it, and choose **Add camera**.

The detected source identifier, resolution, and frame rate are populated for
you. Use **Add manually** for an RTSP URL, a Jetson CSI source, or a known device
path.

If no laptop camera appears:

- Close Camera, Teams, Zoom, OBS, browsers, and other camera consumers.
- In Windows, enable **Camera access**, **Let apps access your camera**, and
  **Let desktop apps access your camera**.
- If Windows selects a linked phone, disable that camera under Windows Bluetooth
  and mobile-device camera settings, then scan again.
- Windows Hello infrared cameras are commonly separate from the color webcam
  and may not be exposed to desktop applications.
- Unplug and reconnect USB cameras; avoid unpowered hubs.

## 3. Verify the model

Sentinel never silently downloads a model at inference startup. A platform
administrator can review and install the recommendation under **Settings >
System**. For unattended or offline provisioning, an operator can install the
same hardware-aware recommendation from the command line:

```powershell
.\.venv\Scripts\python.exe scripts\download_models.py --recommended --camera-count 1 --apply
```

The command installs the artifact atomically and writes SHA-256 and provenance
sidecars. Inference refuses missing, changed, or origin-unrecorded artifacts.
On a disconnected site, copy the verified artifact, its `.sha256` sidecar, and
its `.provenance.json` record into the configured models directory.

Use the site's expected enabled-camera count. Larger is not automatically
better: Sentinel reserves headroom for decoding, tracking, recording, and
thermal stability. A general detector upgrade also does not install specialist
ALPR, face, weapon, smoke/fire, checkout, parking, or queue modules.

## 4. Start live inference

The API presents the dashboard. Redis carries durable alert events between
inference, API, and worker processes. A second, non-persistent Redis
(`redis-transient`) carries live video frames; they are never written to disk.

Native development terminals:

```powershell
redis-server
redis-server --port 6380 --appendonly no --save ""
.\.venv\Scripts\python.exe scripts\start_api.py
.\.venv\Scripts\python.exe scripts\run_all_pipelines.py
.\.venv\Scripts\python.exe -m sentinel.alert_worker
```

Container deployment:

```bash
docker compose up -d
docker compose ps
```

Open **Live View**. The inference service reconciles enabled cameras and loads
one verified model shared across their isolated tracking pipelines.

## 5. Configure useful alerts

Create or activate a camera profile, draw only the zones that matter, then tune
confidence using real footage. Start conservative and test both daytime and
nighttime conditions. Notification credentials are optional and outbound
channels remain disabled until configured.

## 6. Check system status

Open **Settings > About** for the current CPU, GPU, memory, operating system,
architecture, and Sentinel version. Open **Settings > System** for the
hardware-aware AI recommendation and the Readiness Center's model, database,
Redis, camera, storage, and resource-mode status. Commission every camera
until its capture heartbeat and first live frame are ready.

## Deployment expectations

- Keep the dashboard local or behind a trusted VPN.
- Use a valid TLS certificate for network access.
- Use unique, strong administrator credentials.
- Back up the database, secrets, license, configuration, model checksums, and
  model provenance records.
- Measure the exact camera/model workload on the target hardware.
- Preserve airflow and thermal headroom on compact edge devices.
