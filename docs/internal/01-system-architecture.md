# System Architecture

## Overview

Sentinel AI is an edge AI surveillance and business analytics platform. The
production appliance runs on an NVIDIA Jetson Orin Nano 8GB; development and
live demonstrations can also run locally on Windows with an NVIDIA RTX GPU.
No cloud dependency is required for inference, storage, or serving.

The system detects people, vehicles, and weapons in real time from security cameras, generates alerts with video clips, and sends notifications via Telegram, email, SMS, and WhatsApp.

## Hardware

- **NVIDIA Jetson Orin Nano 8GB** — ARM64, 1024-core GPU, 8GB shared CPU/GPU memory
- **Storage:** External SSD or SD card mounted at `/mnt/sentinel-data`
- **Cameras:** USB (V4L2), CSI (MIPI ribbon), or RTSP (IP cameras over network)
- **Windows demo camera:** USB webcam by DirectShow index (for example `0`)

### Camera discovery

`GET /api/cameras/detect` probes usable capture devices and excludes configured
sources. Windows uses DirectShow indices; Linux filters V4L2 nodes to capture
devices. The response includes source type, resolution, and FPS so the React
camera-management page can create a complete camera record with one click.
Manual entry remains available for RTSP, CSI, and known device paths.

### Hardware identity

`GET /api/system/info` returns the running API version and a concise hardware
profile generated on the host. Windows CPU identity comes from the system
registry, NVIDIA GPU identity comes from `nvidia-smi`, memory comes from
`psutil`, and Jetson identity comes from the device tree. The Settings About
panel consumes this response; it must never identify every installation as a
Jetson unconditionally.

## Component Stack

```
┌─────────────────────────────────────────────────────────────┐
│  Browser (React SPA)                                        │
│  https://<jetson-ip>:8443                                   │
└─────────────────────┬───────────────────────────────────────┘
                      │ HTTPS
┌─────────────────────▼───────────────────────────────────────┐
│  NGINX                                                      │
│  - Reverse proxy: /api/* → uvicorn :8000                    │
│  - Static files: React SPA build                            │
│  - Clip serving: /clips/* → /mnt/sentinel-data/clips/       │
│  - TLS termination (self-signed cert)                       │
│  Port: 8443 (external)                                      │
└──────┬──────────────────────────────────────────────────────┘
       │ HTTP
┌──────▼──────────────────────────────────────────────────────┐
│  FastAPI (sentinel-api)                                     │
│  - Uvicorn ASGI server, 1 worker                            │
│  - Auth: JWT (HS256, key derived from machine-id)           │
│  - Routes: /api/auth, /api/cameras, /api/alerts,            │
│    /api/analytics, /api/parking, /api/zones,                │
│    /api/system, /api/settings, /api/search,                 │
│    /api/stream, /api/privacy, /api/admin                    │
│  - Health check: GET /api/health (no auth)                  │
│  Port: 8000 (localhost only)                                │
└──────┬──────────────────────────────────────────────────────┘
       │ async SQLAlchemy (aiosqlite)
┌──────▼──────────────────────────────────────────────────────┐
│  SQLite                                                     │
│  /mnt/sentinel-data/analytics/sentinel.db                   │
│  Tables: tenants, users, cameras, zones, alerts,            │
│          alert_clips, parking_spots                          │
└─────────────────────────────────────────────────────────────┘
```

## Services

All services run under the `sentinel` system user and are managed by systemd.

### sentinel-api

- **Binary:** `/opt/sentinel/venv/bin/uvicorn sentinel.main:app --host 127.0.0.1 --port 8000`
- **Service file:** `/etc/systemd/system/sentinel-api.service`
- **Depends on:** redis-server
- **Purpose:** Serves the REST API. The React SPA talks exclusively to this.
- **Restart policy:** `on-failure`, 5-second delay

### sentinel-inference

- **Binary:** `/opt/sentinel/venv/bin/python scripts/run_pipeline.py --camera-id 1 --source /dev/video0 --source-type usb`
- **Service file:** `/etc/systemd/system/sentinel-inference.service`
- **Depends on:** redis-server
- **Purpose:** Captures camera frames, runs YOLOv8 inference, triggers alerts, publishes frames for live view.
- **GPU access:** Runs in the `video` supplementary group. `DevicePolicy=auto` allows GPU device access.
- **Environment:** `CUDA_VISIBLE_DEVICES=0`
- **Restart policy:** `on-failure`, 5-second delay

### sentinel-worker

- **Binary:** `/opt/sentinel/venv/bin/python -m sentinel.alert_worker`
- **Service file:** `/etc/systemd/system/sentinel-worker.service`
- **Depends on:** redis-server
- **Purpose:** Subscribes to Redis `sentinel:alerts` channel, persists alerts to SQLite, dispatches notifications via Celery tasks.
- **Restart policy:** `on-failure`, 5-second delay

### sentinel-watchdog

- **Binary:** `/opt/sentinel/venv/bin/python -m sentinel.watchdog.runner`
- **Service file:** `/etc/systemd/system/sentinel-watchdog.service`
- **Depends on:** redis-server
- **Purpose:** Monitors system health every 10 seconds. Manages thermal throttling, disk cleanup, memory pressure, service restarts, nightly backups.
- **Restart policy:** `on-failure`, 3-second delay

### nginx

- **Config:** `/etc/nginx/sites-available/sentinel`
- **Purpose:** TLS termination, reverse proxy to API, serves the React SPA static build, serves video clips.
- **External port:** 8443

### redis-server

- **Default config:** `/etc/redis/redis.conf`
- **Purpose:** Message broker (pub/sub for alerts and control commands), frame cache (JPEG frames for live view), health data store, Celery task broker, runtime config toggles.

## Data Flow

### Real-Time Detection Pipeline

```
Camera (USB/CSI/RTSP)
  │
  ▼
OpenCV VideoCapture (V4L2 for USB, GStreamer for CSI, RTSP direct)
  │
  ▼
Frame buffer → ClipRecorder (pre-roll ring buffer for clip recording)
  │
  ▼
YOLOv8 Inference (TensorRT FP16 engine on GPU)
  │  Model: /mnt/sentinel-data/models/yolov8s_fp16.engine
  │  Input: 640x640, confidence threshold from config (default 0.5)
  │
  ├─── Annotated frame → Redis SET sentinel:frame:<camera_id> (JPEG, 5s TTL)
  │                       └─→ Live View SSE stream in React SPA
  │
  └─── Detections
       │
       ├─── Zone check: point-in-polygon against configured zones
       ├─── Weapon check: knife/gun always triggers regardless of zones
       └─── Detect-all mode: person/vehicle alerts when no zones configured
            │
            ▼
       AlertEngine (dedup + flood detection + severity classification)
            │
            ▼
       ClipRecorder.trigger_recording() → saves MP4 clip + thumbnail
            │
            ▼
       Redis PUBLISH sentinel:alerts (JSON alert payload)
```

### Alert Processing Pipeline

```
Redis channel: sentinel:alerts
  │
  ▼
alert_worker (sentinel-worker service)
  │
  ├─── persist_alert() → SQLite INSERT into alerts + alert_clips tables
  │
  └─── dispatch_notifications()
       │
       ├─── Query all active users for the tenant
       ├─── For each user, check notification_prefs
       ├─── Route by severity:
       │    - critical/high → immediate dispatch
       │    - medium → 30-second delay before dispatch
       │    - low/info → no real-time notification
       │
       └─── Celery task: send_notification.delay()
            │
            ├─── telegram → Telegram Bot API (bot_token + chat_id)
            ├─── email → SMTP (HTML email with thumbnail)
            ├─── sms → Twilio API (rate-limited: 1 per type per 5 min)
            └─── whatsapp → Twilio WhatsApp API
```

### Watchdog Loop (every 10 seconds)

```
sentinel-watchdog
  │
  ├─── get_system_health() → CPU%, memory%, disk%, GPU temp, CPU temp, uptime
  │    └─── Redis SET sentinel:health (JSON, 30s TTL) → dashboard System Health card
  │
  ├─── Thermal management:
  │    - 80°C → reduce FPS
  │    - 85°C → throttle inference
  │    - 90°C → pause inference entirely
  │    └─── Redis PUBLISH sentinel:control → inference pipeline listens
  │
  ├─── Disk management:
  │    - >80% → cleanup old clips (beyond retention_days)
  │    - >95% → emergency cleanup (delete oldest clips regardless)
  │
  ├─── Memory management:
  │    - >90% → restart sentinel-inference service
  │
  ├─── Service monitoring:
  │    - Check all services are running
  │    - Auto-restart failed services (up to 3 attempts)
  │    - If repeated failures → safe mode (publish critical alert)
  │
  └─── Nightly tasks:
       - 3 AM UTC → database backup
       - 4 AM UTC → clip retention cleanup
```

### Live View Streaming

```
Browser → GET /api/stream/<camera_id> (SSE endpoint)
  │
  ▼
FastAPI SSE handler
  │
  └─── Loop: Redis GET sentinel:frame:<camera_id>
       - Returns JPEG bytes, base64-encoded over SSE
       - Frame expires after 5 seconds if pipeline stops
       - Dashboard polls and renders in <img> tag
```

## Storage Layout

```
/opt/sentinel/                      # Application code
├── config/
│   ├── sentinel.yaml               # Main config file
│   └── license.key                 # License key (device-locked)
├── venv/                           # Python virtual environment
└── (sentinel package + scripts)

/mnt/sentinel-data/                 # All persistent data
├── analytics/
│   └── sentinel.db                 # SQLite database
├── clips/
│   └── <tenant_id>/<camera_id>/<date>/
│       ├── <uuid>.mp4              # Alert video clips (10s pre + 20s post)
│       └── <uuid>_thumb.jpg        # Alert thumbnails
├── models/
│   ├── yolov8s.pt                  # PyTorch weights
│   ├── yolov8s_fp16.engine         # TensorRT engine (device-specific)
│   └── yolov8s_fp16.json           # Engine metadata
├── logs/                           # Application logs
├── backups/                        # Nightly DB backups
└── exports/                        # Data exports
```

## Configuration Precedence

Configuration values are resolved in this order (highest priority first):

1. **Environment variables** — `SENTINEL_<SECTION>_<KEY>` (e.g., `SENTINEL_SERVER_PORT=9000`)
2. **YAML file** — `/opt/sentinel/config/sentinel.yaml`
3. **Code defaults** — hardcoded in `sentinel/config.py`

## Network Ports

| Port | Service | Binding | Protocol |
|------|---------|---------|----------|
| 8443 | NGINX | 0.0.0.0 (all interfaces) | HTTPS |
| 8000 | Uvicorn | 127.0.0.1 (localhost only) | HTTP |
| 6379 | Redis | 127.0.0.1 (localhost only) | Redis |

The API is never directly exposed to the network. NGINX handles TLS and proxies to Uvicorn on localhost.

## Model Pipeline

Sentinel uses Ultralytics YOLOv8 for object detection:

1. **PyTorch model** (`yolov8s.pt`) — portable, works anywhere, slower
2. **TensorRT engine** (`yolov8s_fp16.engine`) — optimized for the specific Jetson GPU, 3-5x faster

The inference pipeline tries to load the TensorRT engine first. If it does not exist, it falls back to PyTorch. Engine files are device-specific and must be built on the target Jetson.

Default model: **YOLOv8s** (small) in **FP16** precision, running at 640x640 input resolution. This achieves ~31.8 FPS on the Orin Nano for a single camera stream.

## COCO Classes Relevant to Sentinel

| Class | Alert Type | Notes |
|-------|-----------|-------|
| person | intrusion / detection | Core detection target |
| car, truck, bus, motorcycle, bicycle | detection | Vehicle monitoring |
| knife, gun | weapon | Always triggers, regardless of zone config |

## Database Schema (Key Tables)

- **tenants** — Multi-tenant isolation (each customer is a tenant)
- **users** — Login credentials, roles (admin/viewer), notification_prefs (JSON)
- **cameras** — Camera config per tenant (name, source_type, source_uri)
- **zones** — Detection zones per camera (polygon coordinates, zone_type, config)
- **alerts** — All generated alerts (type, severity, confidence, bbox, timestamps)
- **alert_clips** — Video clips and thumbnails linked to alerts

## Licensing

- License key at `/opt/sentinel/config/license.key`
- Device-locked (tied to machine-id)
- Contains: customer name, device ID, expiry date, max cameras
- Checked on each API call
- 7-day grace period after expiry (notifications continue)
- Cameras always record regardless of license status
