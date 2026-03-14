# Sentinel AI — Edge AI Surveillance & Business Analytics Platform

## Design Specification

**Date:** 2026-03-14
**Platform:** NVIDIA Jetson Orin Nano 8GB (JetPack 6.1+)
**Purpose:** Commercial AI surveillance + business analytics product for small/medium businesses

---

## 1. Product Overview

Sentinel AI is an edge-deployed surveillance and analytics system that runs entirely on an NVIDIA Jetson Orin Nano 8GB. It processes live camera feeds through AI models to provide:

- **Security monitoring:** Object detection, behavior recognition (loitering, fighting, theft, vandalism, trespassing), weapon detection, zone intrusion alerts
- **Business analytics:** People counting, peak hour analysis, dwell time, parking lot management with occupancy and person verification
- **Multi-channel alerting:** Email, SMS (Twilio), WhatsApp, Telegram with deduplication and rate limiting
- **Self-healing operations:** Watchdog, camera health monitoring, thermal management, auto-recovery

### 1.1 Hardware

- **Compute:** NVIDIA Jetson Orin Nano 8GB (67 TOPS, Ampere GPU, 6-core ARM, 8GB shared CPU/GPU memory)
- **Storage:** External SSD mounted at `/mnt/sentinel-data`
- **Camera 1:** ArduCam IMX219 (USB)
- **Camera 2:** Raspberry Pi Global Shutter Camera (CSI)
- **Network:** Ethernet + WiFi

### 1.2 Deployment Model

One Jetson per customer. The data model is multi-tenant (tenant/user/camera hierarchy with RBAC) so the same codebase supports multi-customer deployments if needed. The system admin (seller) has a super-admin role with cross-tenant access.

---

## 2. Sub-Project Decomposition

The system is built in 7 vertical slices, each delivering a testable, demo-able capability:

| # | Sub-Project | Delivers | Depends On |
|---|------------|----------|------------|
| 1 | **Foundation** | Hardened OS, SSD, cameras, Python env, Nginx, Redis | — |
| 2 | **Detection + Alerts** | YOLO detection → clips with pre-roll → all 4 notification channels → minimal clip viewer UI | 1 |
| 3 | **People Counting** | Line-crossing counter → entries/exits/current → analytics API → traffic chart | 1, 2 (extends pipeline) |
| 4 | **Parking Intelligence** | Zone-based vehicle detection → occupancy map → person verification → dashboard | 1, 2 (extends pipeline) |
| 5 | **Notification Engine (Full)** | Deduplication, rate limiting, cooldown consolidation, priority routing, per-user preferences, HTML templates | 2 |
| 6 | **Dashboard & Live View** | WebRTC live view, zone editor, settings, user management, RBAC, analytics export, setup wizard | 1-5 |
| 7 | **Self-Healing & Production** | Watchdog, thermal mgmt, disk cleanup, false positive learning, backup/restore, auto-update, white-labeling | 1-6 |

Each sub-project gets its own implementation plan and review cycle.

**Note:** This document is a product-level architecture specification, not a single-plan spec. It defines the shared architecture, data model, and interfaces that all sub-projects build upon. Each sub-project will reference this document and have its own focused spec with detailed acceptance criteria.

---

## 3. System Architecture

### 3.1 Architecture Layers

```
Camera Layer → Inference Layer → Data Layer → Service Layer → Presentation Layer
                                                                      ↕
                                                              Operations Layer
```

**Camera Layer:** Camera Manager abstraction handles CSI (nvarguscamerasrc), USB (v4l2src), and RTSP (uridecodebin) sources. Config-driven, hot-pluggable. Health checks with exponential backoff reconnection.

**Inference Layer (Hybrid DeepStream + Python):** DeepStream handles hardware-accelerated decode, batching, TensorRT inference (YOLOv8s FP16), and ByteTrack tracking. Python probe functions tap structured metadata (track IDs, bboxes, classes, confidence) into business logic: zone engine, behavior classifier, people counter, alert engine.

**Data Layer:** Redis (pub/sub for real-time events, task queue broker, caching), SQLite with WAL mode (persistent state via SQLAlchemy async), SSD file storage (clips, models, exports, logs).

**Service Layer:** FastAPI (REST API, WebRTC signaling, WebSocket live updates, JWT+RBAC auth), Celery workers (async notification dispatch across 4 channels).

**Presentation Layer:** Nginx (reverse proxy, TLS 1.3, static file serving), React SPA with Tailwind CSS (live view, alerts, parking, analytics, settings, zone editor).

**Operations Layer:** Watchdog service (process monitoring, camera health, thermal management, disk cleanup), backup system (nightly DB + config backup), model manager (TensorRT build, version tracking, hot-swap, A/B testing).

### 3.2 Process Isolation

| Process | Role | Memory Estimate |
|---------|------|----------------|
| sentinel-inference | DeepStream pipeline, GPU owner | ~1.5-2GB (model + decode buffers + pipeline + tracker + pre-roll + Python runtime) |
| sentinel-api | FastAPI + uvicorn | ~200MB |
| sentinel-worker (x2) | Celery notification workers | ~150MB |
| redis-server | Queue broker + cache | ~50MB |
| sentinel-watchdog | Monitors all other processes | ~50MB |
| nginx | Reverse proxy + TLS | ~30MB |
| OS + system | Linux + JetPack services | ~1.5GB |
| **Total estimate** | | **~3.5-4GB** |
| **Headroom** | For spikes, additional cameras | **~4-4.5GB** |

**Validation plan:** These are preliminary estimates. During sub-project 1 (Foundation), actual memory usage will be measured on-device using `tegrastats` and `nvidia-smi` with the DeepStream pipeline running. The architecture will be adjusted if actual usage exceeds estimates — potential mitigations include reducing decode buffer count, lowering pre-roll duration, or reducing inference resolution to 480p.

Inter-process communication: Redis pub/sub for real-time events (alert triggered, camera status change), SQLite for persistent shared state. The inference process publishes; API and workers subscribe.

### 3.3 Memory Constraints

The 8GB is shared between CPU and GPU. Key constraints:
- YOLOv8s FP16 TensorRT engine: ~200MB GPU memory
- YOLOv8s-pose FP16 (optional, for Tier 2 behaviors): ~150MB additional
- ByteTrack tracker: ~100MB
- DeepStream pipeline (decode buffers, mux, tiler, encode): ~500-800MB
- Pre-roll circular buffers: ~30MB per camera (H.264 encoded, 10 seconds at 1080p/30fps)
- Python runtime hosting probe functions: ~100-200MB
- Always use batch size 1, FP16 precision
- Watchdog monitors memory usage; if >90%, restart inference pipeline to clear leaks

---

## 4. Data Model

### 4.1 Tables

**Tenant** — Customer/business entity.
- id, name, slug, subscription_tier, storage_quota_gb, storage_backend (local/s3), s3_config_encrypted, retention_days, branding (JSON: logo_url, primary_color, app_name), created_at

**User** — Belongs to a tenant. Has role-based access.
- id, tenant_id (FK), email, password_hash (bcrypt), role (admin/owner/viewer), notification_prefs (JSON: per-channel toggles + encrypted credentials), is_active, created_at

**Camera** — Belongs to a tenant. Represents a physical camera.
- id, tenant_id (FK), name, source_type (csi/usb/rtsp), source_uri, resolution, fps, is_enabled, is_online, last_seen_at, config (JSON: per-camera overrides)

**Zone** — Belongs to a camera. A polygon region with a purpose.
- id, camera_id (FK), name, zone_type (restricted/parking_spot/entry_line/merchandise/checkout/property), polygon (JSON: array of [x,y] normalized 0-1 coordinates), config (JSON: threshold_s, active_hours, sensitivity), is_enabled

**Alert** — A detected event linked to camera and optionally zone.
- id, tenant_id (FK), camera_id (FK), zone_id (FK, nullable), alert_type (intrusion/loiter/fight/theft/vandalism/weapon/trespass/parking/occupancy/system), severity (critical/high/medium/low/info), confidence (float), bbox (JSON), metadata (JSON), status (new/reviewed/false_positive/escalated), reviewed_by (FK→User, nullable), created_at

**AlertClip** — Video clip file metadata for an alert.
- id, alert_id (FK), file_path, storage_backend, s3_key (nullable), duration_s, thumbnail_path, size_bytes, created_at

**AlertNotification** — Delivery record per notification sent.
- id, alert_id (FK), user_id (FK), channel (email/sms/whatsapp/telegram), status (queued/sent/failed/suppressed), sent_at, error_message

**AnalyticsEvent** — People counter data, bucketed by minute.
- id, tenant_id (FK), camera_id (FK), event_type (entry/exit/dwell_end), count_in, count_out, currently_inside, timestamp, metadata (JSON)

**ParkingSpotState** — Real-time per-spot occupancy.
- id, zone_id (FK), is_occupied, vehicle_detected_at, person_verified (bool), person_verified_at, updated_at

**SystemConfig** — Key-value configuration store.
- id, tenant_id (FK, nullable for global), key, value (JSON), updated_at

**AuditLog** — All user actions for security audit trail.
- id, user_id (FK), action, resource_type, resource_id, details (JSON), ip_address, created_at

### 4.2 Multi-Tenancy

- Every query includes a `tenant_id` filter enforced at the SQLAlchemy session/query layer
- Admin (system) tenant has cross-tenant access
- Tenant isolation is a code convention backed by a base query mixin, not database-level row security (SQLite doesn't support RLS)

### 4.3 Encryption

- Passwords: bcrypt via passlib
- S3 credentials and notification API keys: Fernet symmetric encryption with device-derived key (hardware ID → PBKDF2 → Fernet key)
- JWT: RS256 with short-lived access tokens (15 min) + long-lived refresh tokens (7 days)
- All secrets stored encrypted at rest, decrypted only in memory at runtime

### 4.4 Performance

- SQLite WAL mode for concurrent reads during writes
- Composite indexes on (tenant_id, camera_id, created_at) for alert/analytics queries
- AnalyticsEvent: batch inserts (buffer 60 seconds of events, write in one transaction)
- Old analytics aggregated into hourly/daily summary rows by a nightly job
- Clip metadata in DB; actual video files on SSD filesystem

---

## 5. Inference Pipeline

### 5.1 DeepStream Pipeline (Hardware-Accelerated)

```
Camera Sources → nvvideoconvert → nvstreammux (batch) → nvinfer (YOLOv8s FP16) → nvtracker (ByteTrack) → probe → tiler → WebRTC sink
```

- **nvstreammux:** Batches one frame per source per batch. Batch size matches camera count (1-4).
- **nvinfer:** YOLOv8s TensorRT FP16 engine. Input 640x640. Detects: person, car, truck, bicycle, motorcycle, bag/backpack, knife, gun.
- **nvtracker:** ByteTrack via `libnvds_nvmultiobjecttracker`. Assigns persistent track IDs across frames. Configurable: max-age, min-hits, IoU threshold.
- **Probe function:** Python callback registered on tracker src pad. Extracts frame_meta and obj_meta per frame, passes structured data to Python business logic. No pixel copying — metadata only.

### 5.2 Python Business Logic

Runs in the same process as DeepStream, triggered by the probe function on each frame.

**Zone Engine:**
- Point-in-polygon test for each detected object centroid against all active zones for that camera
- Entry/exit line crossing: track centroid trajectory vs. line segment, determine direction (in/out)
- Parking spot occupancy: IoU between vehicle bbox and parking zone polygon
- Restricted area: zone intrusion + time-of-day check against configured active hours

**Behavior Classifier (heuristic, rule-based):**

Behaviors are classified into two tiers based on detection reliability:

*Tier 1 — Reliable (bbox + tracking heuristics):*
- Loitering: person in same zone for >threshold_s (configurable, default 60s)
- Trespassing: person in restricted zone during restricted hours
- Theft (basic): person near merchandise zone + movement toward exit + no checkout zone crossing

*Tier 2 — Experimental (higher false positive rate, requires YOLOv8-pose):*
- Fighting: 2+ persons within proximity threshold + rapid pose keypoint changes. Note: centroid-only detection is unreliable (hugging/playing triggers false positives). Requires pose estimation for acceptable accuracy. Labeled as "Beta" in the UI.
- Vandalism: rapid arm motion (via pose keypoints) near property zone + no authorized entry event. Also labeled as "Beta" in the UI.

Implementation notes:
- Maintains a track history buffer per track_id (last N positions + timestamps)
- YOLOv8s-pose added as optional secondary model for Tier 2 behaviors (additional ~150MB GPU memory)
- Tier 2 behaviors disabled by default; admin enables per-camera in settings
- All thresholds configurable per-zone via web UI
- False positive rates tracked per behavior type; auto-suggest threshold adjustments when rate >20%

**People Counter:**
- Directional line-crossing algorithm using entry_line zones
- Track centroid crosses line → check direction vector → increment in or out counter
- Deduplicate by track_id (each track counted at most once per line)
- Atomic counters: entered_today, exited_today, currently_inside
- Daily reset at configurable time (default: business open hour)

**Alert Engine:**
- Classifies severity based on alert type (weapon → critical, loitering → medium, etc.)
- Deduplication: suppress alerts for same event within configurable window (default 30s)
- Rate limiting: if 5+ alerts from same camera in 60s, consolidate to single "multiple incidents" alert
- Publishes alert to Redis channel; clip recorder and notification workers subscribe

### 5.3 Pre-Roll Buffer & Clip Recording

- Circular buffer per camera: 10 seconds of H.264-encoded frames in memory (~30MB per camera)
- On alert trigger: flush buffer (pre-event footage) + continue recording for 20 seconds (post-event)
- Mux to MP4 using FFmpeg or GStreamer splitmuxsink
- Extract thumbnail frame at the moment of detection
- Save clip + thumbnail to `/mnt/sentinel-data/clips/{tenant_id}/{camera_id}/{date}/{alert_id}.mp4`
- Optionally upload to customer's S3 bucket if configured

### 5.4 Model Management

- TensorRT engines built on-device (architecture-specific)
- Engine filename: `yolov8s_fp16_trt{version}_{date}.engine` with JSON metadata sidecar
- Auto-rebuild: on TensorRT version mismatch, rebuild from ONNX source automatically
- Fallback chain: TensorRT engine → ONNX Runtime GPU → error state (alert admin)
- Hot-swap: load new engine in background thread, atomically swap reference between frames
- A/B testing: run new model on every Nth frame, log detection divergence, manual cutover via admin UI
- Models stored at `/mnt/sentinel-data/models/`

### 5.5 Performance Targets

| Scenario | Target FPS | Notes |
|----------|-----------|-------|
| 2 cameras, 1080p | 25+ per stream | Primary target for MVP |
| 4 cameras, 1080p | 15-20 per stream | Customer upsell scenario |
| Alert latency | <100ms | Detection → Redis publish |
| Clip save latency | <2s | Alert → MP4 on disk |

---

## 6. Notification Engine

### 6.1 Alert Severity & Routing

| Severity | Trigger Examples | Routing Behavior |
|----------|-----------------|-----------------|
| CRITICAL | Weapon detected, active fight, break-in | Immediate, ALL channels |
| HIGH | Theft suspected, vandalism, unauthorized access | Immediate, user-preferred channels |
| MEDIUM | Loitering, unverified parking, restricted area | Delayed 30s (configurable), to avoid false positives |
| LOW | Unusual activity, occupancy threshold | Batch digest (hourly or end-of-day, configurable) |
| INFO | Daily analytics summary, system health | Scheduled delivery |

### 6.2 Channels

**Email (aiosmtplib):**
- HTML template: alert type, camera name, timestamp, thumbnail, link to clip viewer
- Support custom SMTP or SendGrid/Mailgun API
- Async sending via Celery worker

**SMS (Twilio):**
- Concise text with deep link to web UI
- Rate limit: max 1 per alert type per 5 minutes

**WhatsApp (Twilio WhatsApp or WhatsApp Business API):**
- Alert text + thumbnail image + deep link
- Async via Celery

**Telegram (python-telegram-bot):**
- Alert text + thumbnail + short video clip (Telegram supports inline video)
- Support group chats for multi-user notification
- Async via Celery

### 6.3 Deduplication & Rate Limiting

- Same-event suppression: alert with identical (camera_id, alert_type, zone_id) within configurable window (default 30s) is suppressed
- Flood consolidation: if 5+ alerts from same camera in 60 seconds, consolidate into single "multiple incidents" alert with count
- Cooldown per channel per user: prevent notification spam
- All suppressed/consolidated alerts still logged in DB with status=suppressed for audit

### 6.4 Resilience

- If network is down, notifications queued in Redis and sent when connectivity restores
- Failed sends retried with exponential backoff (3 attempts max)
- Permanent failures logged with error_message in AlertNotification table

---

## 7. Web Dashboard

### 7.1 Technology Stack

- **Backend:** FastAPI (async), uvicorn, served behind Nginx with TLS 1.3
- **Frontend:** React 18+ SPA with Tailwind CSS, built with Vite
- **Auth:** JWT (RS256) with RBAC — Admin (super-admin, cross-tenant), Owner (own tenant, full control), Viewer (read-only, live view + clips)
- **Streaming:** WebRTC for live view, HLS for recorded clip playback
- **Canvas:** Konva.js for zone polygon editor (draw on camera frame)
- **Charts:** Recharts for analytics visualizations

### 7.2 Pages

**Live View:**
- WebRTC stream for sub-second latency live viewing
- Grid layout for multiple cameras, click to expand single view
- Overlay: bounding boxes burned into the WebRTC stream server-side (avoids sync issues), zone polygons and parking spot status rendered client-side (static overlays from config)
- Camera status indicators (online/offline/reconnecting)

**Alerts & Clips:**
- Chronological feed with filters: date range, camera, alert type, severity
- Each card: thumbnail, timestamp, type badge, severity color, camera name
- Click to play MP4 clip (HLS.js player) — shows 10s pre-event + 20s post-event
- Actions: mark reviewed, mark false positive, escalate, download MP4
- Bulk operations: mark multiple as reviewed, export filtered alerts as CSV

**Parking Dashboard:**
- Visual grid/map of parking lot with color-coded spots: green (empty), red (occupied), yellow (unverified — vehicle parked but no person tracked to entrance)
- Summary stats: X/Y occupied, Z available, W unverified
- Historical occupancy chart by hour/day/week (Recharts)

**Business Analytics:**
- People counter: current inside count (live via WebSocket), today's entries/exits, hourly traffic chart
- Peak hours heatmap (7-day grid, colored by traffic volume)
- Dwell time: average entry-to-exit time
- Trends: weekly/monthly traffic comparison
- Export as CSV or PDF

**System Settings:**
- Camera management: add/remove/configure cameras (source URI, resolution, FPS)
- Zone editor: draw polygons on live camera frame (Konva.js canvas), set zone type, configure thresholds
- Notification preferences: per-user channel toggles, credential entry (encrypted on save)
- Storage management: used/available space bar, retention period slider, S3 bucket config
- Model settings: confidence thresholds per alert type, view active model version
- System health: CPU/GPU temperature, memory usage, disk space, per-camera status, uptime

**User Management (Admin only):**
- CRUD for customer accounts (tenants)
- Assign cameras to tenants
- Set subscription tier and storage quota
- View usage summary per tenant

**Setup Wizard (first-run only):**
- Welcome → Network check → Camera auto-detect & naming → Zone drawing (guided) → Notification config → Admin account creation → Summary & activate
- Runs once on first boot, accessible again from admin settings for reconfiguration

### 7.3 WebRTC Live Streaming

**Architecture:** The inference process encodes processed frames (with bounding box overlays burned in) to H.264 via Jetson's hardware encoder, then streams via a WebRTC peer connection.

**Signaling flow:**
1. Browser opens WebSocket to FastAPI `/ws/live/{camera_id}`
2. FastAPI creates SDP offer (or forwards from inference process), sends to browser
3. Browser responds with SDP answer
4. ICE candidates exchanged via the same WebSocket
5. Direct peer connection established between browser and Jetson

**Network constraints:**
- **LAN (primary use case):** Direct connection, no STUN/TURN needed. The Jetson and viewer are on the same network.
- **Remote access (future):** Requires a TURN relay server (e.g., coturn). Not in MVP scope — remote users access via VPN or Tailscale to the local network for now.
- **Fallback:** If WebRTC negotiation fails, fall back to MJPEG over WebSocket (higher bandwidth but universally compatible).

**Implementation options (decided during sub-project 6):**
- GstWebRTC element in the DeepStream pipeline (tightest integration, most complex)
- aiortc Python library (pure Python, easier to integrate with FastAPI signaling)
- mediamtx as a standalone WebRTC/RTSP bridge (simplest, inference process pushes RTSP, mediamtx converts to WebRTC)

### 7.4 Real-Time Updates

- WebSocket connection from React app to FastAPI
- Events pushed: new alert, camera status change, people count update, parking spot change, system health metrics
- React state updated via WebSocket messages — no polling

---

## 8. Storage Architecture

### 8.1 Local Storage (Default)

```
/mnt/sentinel-data/
├── clips/{tenant_id}/{camera_id}/{YYYY-MM-DD}/{alert_id}.mp4
├── clips/{tenant_id}/{camera_id}/{YYYY-MM-DD}/{alert_id}_thumb.jpg
├── analytics/sentinel.db          # SQLite database
├── models/*.engine, *.onnx        # AI model files
├── logs/sentinel.log              # Application logs (rotated)
├── backups/{YYYY-MM-DD}/          # Nightly backups
└── exports/{tenant_id}/           # User-downloadable files
```

### 8.2 Customer-Provided S3 Storage

- Customer configures S3-compatible bucket (AWS S3, MinIO, Wasabi, Backblaze B2) via settings UI
- Credentials encrypted with Fernet (device-derived key) and stored in Tenant.s3_config_encrypted
- Clips uploaded asynchronously after local save (local copy retained until confirmed uploaded)
- Fallback: if S3 upload fails, clip stays local, retry on next cycle

### 8.3 Retention

- Configurable per-tenant (default 30 days)
- Nightly cleanup job: delete clips older than retention period
- Emergency cleanup: if disk <10% free, delete oldest reviewed clips first, then oldest unreviewed
- Clips marked as "escalated" are exempt from auto-deletion

---

## 9. Self-Healing & Operations

### 9.1 Watchdog Service

Runs as `sentinel-watchdog.service`, monitors all other Sentinel processes.

**Process monitoring:**
- Check each service is running every 10 seconds
- If crashed: restart with backoff (5s, 15s, 30s, 60s)
- If 3 restart failures in 10 minutes: enter safe mode (web UI up, inference paused), send CRITICAL alert to admin

**Camera health:**
- Ping each camera every 30 seconds (attempt frame grab)
- Offline → retry with exponential backoff (5s, 15s, 30s, 60s, 5m)
- Send notification after 2 minutes of continuous downtime
- Auto-reconnect when camera responds

**Thermal management:**
- Read GPU/CPU temperature via tegrastats or sysfs
- GPU >80°C: reduce inference FPS (skip every other frame)
- GPU >85°C: throttle to 50% FPS
- GPU >90°C: pause inference, alert admin, resume when <80°C

**Disk management:**
- Monitor free space every 5 minutes
- <20% free: warn admin
- <10% free: trigger emergency cleanup
- <5% free: pause clip recording, alert admin

**Memory management:**
- Monitor RSS of each process
- Total >90% of 8GB: restart inference pipeline (clear potential leaks)
- Log memory usage to analytics for trend tracking

### 9.2 Network Resilience

- Notification queue: if network down, notifications buffered in Redis, sent on restore
- Web UI works on local network even without internet
- All features degrade gracefully — inference and local alerting never depend on internet

### 9.3 Backup & Restore

- Nightly automated backup: SQLite database, YAML config, zone definitions
- Backups stored on SSD at `/mnt/sentinel-data/backups/` (keep last 7)
- Optional cloud sync to configured S3 bucket
- One-click restore from any backup via admin settings page
- Backup includes schema version for safe migration on restore

### 9.4 Self-Improvement

**False positive feedback loop:**
- User marks alert as "false positive" → log frame, bboxes, classification to false_positive dataset
- Export dataset in YOLO format for offline retraining
- Track false positive rate per alert type per camera

**Confidence calibration:**
- Monitor confirmed vs. false positive ratio per alert type
- If false positive rate >20% (configurable): auto-suggest threshold adjustment in admin dashboard
- Display accuracy metrics: precision, recall estimates per alert type

**Adaptive sensitivity (post-MVP, deferred to future iteration):**
- Track per-camera activity patterns over 7+ days using hourly detection count histograms stored in AnalyticsEvent
- Learn "normal" baseline per camera per hour-of-week (rolling 4-week average)
- During learned routine periods, raise confidence threshold by configurable multiplier (e.g., 1.2x)
- Flag deviations from normal (>2 standard deviations) as potentially interesting
- Deferred because: manual per-zone thresholds (already specified) cover the need for initial release. Auto-learning adds complexity and requires weeks of data before it's useful.

**Model updates:**
- Hot-swap: load new TensorRT engine in background, swap atomically between frames
- A/B testing (post-MVP): run new model on every Nth frame, log detection divergence, compare before cutover. Deferred because running two models simultaneously on 8GB shared memory adds significant pressure. For MVP, use manual model swap with rollback.
- Version history maintained; one-click rollback to previous engine

### 9.5 Auto-Updates

- Check for Sentinel software updates daily from configured repository
- Download but DO NOT auto-install
- Notify admin via web UI; require manual approval to install
- One-click rollback if update causes issues (keep previous version's files)

---

## 10. Security

### 10.1 Network

- UFW firewall: allow SSH (22), HTTPS (443), RTSP (554), web UI (8443); block all else
- SSH: key-based auth only, password login disabled
- fail2ban for SSH brute-force protection
- Nginx: TLS 1.3, HSTS, self-signed cert (Let's Encrypt for production domains)
- All API endpoints behind auth except health check

### 10.2 Application

- JWT RS256 tokens: 15-minute access, 7-day refresh
- RBAC enforced at API middleware level (admin/owner/viewer)
- Input validation on all endpoints (Pydantic models)
- CORS restricted to configured origins
- Rate limiting on auth endpoints (5 attempts per minute)
- CSRF protection for state-changing operations
- All user-facing errors are generic (no stack traces leaked)

### 10.3 Data

- Passwords: bcrypt (12 rounds) via passlib
- API keys and S3 credentials: Fernet symmetric encryption, key derived from device hardware ID via PBKDF2
- No plaintext secrets anywhere — config file, database, or logs
- Audit log tracks all user actions with IP address
- Clip files not guessable (UUID-based alert IDs in paths)

### 10.4 System

- Dedicated `sentinel` system user with minimal privileges
- Services run as `sentinel` user (not root)
- Log rotation configured for all Sentinel logs
- Unattended-upgrades for security patches only

---

## 11. Deployment

### 11.1 Systemd Services

| Service | Description | Restart Policy |
|---------|------------|---------------|
| sentinel-inference | DeepStream pipeline | on-failure, RestartSec=5 |
| sentinel-api | FastAPI + uvicorn | on-failure, RestartSec=5 |
| sentinel-worker | Celery notification workers | on-failure, RestartSec=5 |
| sentinel-watchdog | Self-healing monitor | on-failure, RestartSec=3 |
| sentinel-redis | Redis (if not system) | on-failure, RestartSec=5 |

All services: start on boot, run as `sentinel` user, log to journald + file.

### 11.2 Directory Structure

```
/opt/sentinel/
├── sentinel/
│   ├── __init__.py
│   ├── config.py              # YAML + env var config loader
│   ├── main.py                # FastAPI app entry point
│   ├── models/                # SQLAlchemy models
│   ├── api/                   # Route handlers (auth, alerts, cameras, analytics, parking, storage, admin)
│   ├── inference/             # AI pipeline (engine, pipeline, tracker, zones, behaviors, recorder)
│   ├── notifications/         # Alert dispatch (dispatcher, email, sms, whatsapp, telegram)
│   ├── watchdog/              # Self-healing (monitor, health, recovery)
│   ├── storage/               # Storage backends (local, s3, retention)
│   ├── web/                   # React SPA build output + static assets
│   └── utils/                 # Security (encryption, JWT), imaging, structured logging
├── tests/                     # Unit + integration tests
├── scripts/                   # Utilities (backup, restore, model convert, setup)
├── config/                    # Default YAML configs
│   └── sentinel.yaml
├── systemd/                   # Service files
├── nginx/                     # Nginx site config
├── requirements.txt
├── setup.py
└── README.md
```

### 11.3 Configuration

All configurable values in `/opt/sentinel/config/sentinel.yaml` with environment variable overrides (env vars take precedence). No hardcoded magic numbers. Config loaded once at startup, hot-reloadable for select keys (zone thresholds, notification preferences) via admin API endpoint.

### 11.4 White-Labeling

- Brand name, logo URL, primary/secondary colors stored per-tenant in `branding` JSON column
- React app reads branding from API on load, applies as CSS custom properties
- Default branding: "Sentinel AI" with placeholder logo (replaced by seller)

---

## 12. Testing Strategy

### 12.1 Unit Tests

- Zone geometry: point-in-polygon, line-segment intersection, IoU calculations
- Alert deduplication and rate limiting logic
- Notification routing by severity and user preferences
- Retention cleanup (which clips to delete, which to preserve)
- Config loading and validation
- Encryption/decryption round-trips
- JWT token generation and validation

### 12.2 Integration Tests

- API endpoints: full auth flow (register, login, refresh, RBAC enforcement)
- Camera CRUD: create, list, update, delete with tenant isolation
- Alert lifecycle: create → notify → review → mark false positive
- Storage: local save, S3 upload mock, retention cleanup

### 12.3 Hardware Tests (on-device)

- Camera frame capture from both CSI and USB sources
- TensorRT engine load and single-frame inference
- DeepStream pipeline start/stop without leaks
- Full pipeline: camera → detection → alert → clip → notification (end-to-end)

---

## 13. Decisions Log

| Decision | Choice | Rationale |
|----------|--------|-----------|
| Inference pipeline | Hybrid DeepStream + Python | DeepStream for hardware acceleration (decode, infer, track); Python for readable business logic (zones, behaviors, alerts) |
| Frontend | React + Tailwind CSS | Zone polygon editor and WebRTC live view require rich interactivity; client-side rendering offloads Jetson |
| Database | SQLite via SQLAlchemy (async) | Zero ops on 8GB device; WAL mode handles concurrent reads; SQLAlchemy abstraction allows Postgres migration later |
| Live streaming | WebRTC live, HLS for clips | Sub-second latency for live security monitoring; HLS for reliable recorded playback |
| Notifications | All 4 channels from day one | Sales flexibility — demo any channel to any prospect |
| Multi-tenancy | Data model is multi-tenant, typical deploy is single-tenant | Build once, deploy flexibly; no retrofit needed |
| Object tracker | ByteTrack | Low memory, good accuracy, native DeepStream support via nvtracker |
| Model precision | FP16 | Best speed/accuracy tradeoff on Orin Nano Ampere GPU |
| Task queue | Celery + Redis | Proven async dispatch; Redis already needed for pub/sub and caching |
| Secrets encryption | Fernet with device-derived key | Secrets tied to physical hardware; portable enough for backup/restore on same device |
| Behavior detection tiers | Tier 1 (bbox heuristics) + Tier 2 (pose-based, experimental) | Fighting/vandalism detection from centroids alone is unreliable; pose estimation required for acceptable accuracy; labeled "Beta" to set expectations |
| WebRTC scope | LAN-only for MVP, remote via VPN/Tailscale | Avoids TURN server complexity; most customers access on-premises |
| Adaptive sensitivity | Deferred to post-MVP | Manual thresholds cover the need; auto-learning requires weeks of data and adds complexity |
| A/B model testing | Deferred to post-MVP | Running two models on 8GB shared memory is risky; manual swap with rollback is sufficient initially |
