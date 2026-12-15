# Internal Issue Triage & Subsystem Troubleshooting (Sentinel 3.0)

Start with [`../TROUBLESHOOTING_RUNBOOK.md`](../TROUBLESHOOTING_RUNBOOK.md) and collect a sanitized diagnostic snapshot (`scripts/sentinel-diagnose.py` or Settings → Support Bundle) before changing any variable.

## 1. Required ticket facts

- UTC timestamp, Sentinel version (`3.0.0`), and active Docker image digests
- Output of `GET /api/system/info`: OS, architecture (`amd64` vs Jetson `arm64`), GPU name, NVIDIA driver / CUDA / JetPack version, VRAM/RAM, disk free space, and host-bound 16-hex `device_id`
- Subsystem health endpoints when relevant: `GET /api/ready`, `GET /api/faces/status`, `GET /api/patterns/status`
- `docker compose ps` state across all services (`data-init`, `redis`, `redis-transient`, `api`, `inference`, `faces`, `worker`, `watchdog`, `nginx`)
- Affected tenant ID, site ID, and camera IDs (**never** include RTSP/Bridge passwords, tokens, or biometric names)
- Provisioned model filenames and SHA-256 hashes (`models/`, `models/face/`, `models/pose/`)
- Recent changes to site config, camera firmware, USB hubs, firewall rules, NVIDIA driver updates, or pending `/api/footage/changes` requests

## 2. Prohibited recovery shortcuts

- **No secrets on command lines**: never pass `redis.password`, `redis-transient.password`, JWT secrets, or bootstrap passwords as CLI arguments visible in `ps`.
- **No direct SQLite tampering**: never directly rewrite `users.password_hash`, `users.role`, `footage_change_requests`, `footage_change_approvals`, `face_settings`, or `pattern_calibrations` in `sentinel.db`.
- **No deleting secret or state directories**: never delete `sentinel.db`, `/mnt/sentinel-data/secrets/encryption.key` (which permanently renders encrypted camera URIs, face embeddings, and sealed face thumbnails undecryptable), or `/mnt/sentinel-data/redis-secrets/`.
- **No weakening security controls to "test"**: never `chmod 777`, disable TLS, bypass `CUDAExecutionProvider` assertions, comment out SHA-256 model manifest checks, unmount `/host/machine-id`, or override biometric/DPIA compliance gates.
- **No customer media in tickets**: never attach raw footage clips, face thumbnails, or unredacted SQLite files to standard support tickets or email.

---

## 3. Sentinel 3.0 subsystem triage playbooks

### A. GPU-only inference & CUDA 13 / JetPack 6.1 failures

- **Symptom**: Readiness Center reports `gpu_unavailable`, or `inference` / `faces` exits with `CUDA PyTorch required`, `GPUUnavailableError`, or `pose model is not running on CUDA`.
- **Checks**:
  1. On `amd64`, verify the host runs **NVIDIA driver `580` or newer** (required by CUDA 13.0 `cu130` wheels in `Dockerfile.inference`) via `nvidia-smi` on the host, and confirm `nvidia-container-toolkit` is configured (`docker info | grep -i nvidia`).
  2. On Jetson Orin, confirm `docker-compose.jetson.yml` is layered (`docker compose -f docker-compose.yml -f docker-compose.jetson.yml ...`) on **JetPack 6.1** (`/etc/nv_tegra_release` R36.4) so `nvhost`/`nvmap` device cgroup rules and `sentinel-inference-jetson` are active.
  3. Confirm `CUDA_VISIBLE_DEVICES` points to a healthy GPU (`"0"`) and check `dmesg` / `nvidia-smi -q` for Xid errors or ECC/thermal faults.

### B. Dual Redis (`redis` vs `redis-transient`) & AI Vision Live View

- **Symptom 1 (`redis-transient` degraded)**: Live View shows `"Live view unavailable"` or `"AI PAUSED – video only"`, and face matching pauses, while alerts and recorded clips continue working.
  - Inspect `docker compose logs redis-transient`. Verify `/mnt/sentinel-data/redis-secrets/redis-transient.password` exists with mode `0440` and owner `10001:999` (re-run `docker compose up -d data-init` if missing on fresh storage).
  - Check `/metrics` (`sentinel_transient_redis_*` and `sentinel_live_*`). Remember `redis-transient` uses a `64mb` `allkeys-lru` ceiling by design—evictions under heavy multi-viewer load step quality down (`72 → 55 → 40` JPEG quality, `15 → 10 → 5` fps) without affecting durable alerts.
- **Symptom 2 (WebSocket `/ws/live/{camera_id}` closes immediately)**:
  - Close code `4429`: viewer cap reached (`4` per camera, `12` per API process, `6` per user). Close stale tabs.
  - `403` / immediate disconnect on reverse proxy: verify `nginx/sentinel.conf` preserves `Host $http_host` and `Origin` matches the configured HTTPS host, and confirm main `redis` is healthy (single-use `live` tickets require atomic Redis `GETDEL`).

### C. Hardware license mismatch after 2.x → 3.0 upgrade (`/etc/machine-id`)

- **Symptom**: License banner reports `"License does not match this device"` or 7-day grace period countdown after upgrading a Docker host to 3.0.
- **Cause**: Pre-3.0 containers hashed the ephemeral container ID/hostname; Sentinel 3.0 mounts `/etc/machine-id:/host/machine-id:ro` (`SENTINEL_HOST_MACHINE_ID_FILE=/host/machine-id`) for a permanent host-bound ID.
- **Resolution**: Confirm `/etc/machine-id` is non-empty on the Linux host and mounted at `/host/machine-id`. Read the stable 16-hex `device_id` from `GET /api/system/info` and issue a replacement Ed25519 `license.key` from the offline licensing workstation (`scripts/generate_license.py`). Do **not** set `SENTINEL_ENVIRONMENT=development` in production to bypass licensing.

### D. Camera Bridge support workflow (`scripts/camera_bridge.py`)

When USB cameras are plugged into a separate Linux computer and shared over the network to the Sentinel GPU server (see [`../CAMERA_BRIDGE.md`](../CAMERA_BRIDGE.md)):

1. **Wizard reports `"Bridges must be on your local network or a private network such as Tailscale"` (`HTTP 400`)**:
   - Sentinel's SSRF guard (`sentinel/api/camera_bridge.py`) permits **only** RFC 1918 (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), CGNAT/Tailscale (`100.64.0.0/10`), and IPv6 ULA (`fc00::/7`). Public IPs, link-local (`169.254.x.x`), and loopback (`127.0.0.1`) are rejected. If cameras are plugged directly into the Sentinel GPU server itself, use `docker-compose.camera.yml` instead of Camera Bridge.
2. **Wizard reports `"Could not reach the camera bridge at that address"` (`HTTP 502`)**:
   - On the bridge workstation, check `systemctl --user status sentinel-camera-bridge` (or run `python3 camera_bridge.py run` interactively).
   - Verify the bridge host firewall allows inbound **TCP `9997`** (MediaMTX stream-list API) and **TCP `8554`** (RTSP-over-TCP media) from the Sentinel GPU server IP.
3. **Wizard reports `"The bridge rejected the username or password"` (`HTTP 401`)**:
   - Run `python3 camera_bridge.py show` on the bridge host; verify username is `sentinel` (never `publisher`, which is restricted to `127.0.0.1` on the bridge host) and paste the `read_password` from `~/.config/sentinel-bridge/bridge.json`.
4. **Stream listed with `ready: false` or choppy multi-camera video**:
   - Check `python3 camera_bridge.py list` and `fuser -v /dev/video*` for local apps holding the V4L2 node.
   - `camera_bridge.py` automatically captures `-input_format mjpeg` when supported and streams RTSP-over-TCP with `-pkt_size 1400`. If 3+ cameras share a single USB 2.0 root hub, move cameras across separate USB 3.0 controllers or lower `--width 640 --height 480 --fps 10` on `run` / `install`.

### E. Face service (`faces` / `sentinel-faces`) troubleshooting

1. **Service health & models**: Query `GET /api/faces/status`. Confirm `sentinel:faces:heartbeat` is fresh (`<= 10 s` cadence), `models_verified: true`, and `CUDAExecutionProvider` is active. If startup raises `FaceModelError`, verify `<models_dir>/face/` contains `face_detection_yunet_2026may.onnx` and `face_recognition_sface_2021dec.onnx` matching code-pinned sizes and SHA-256 digests in `sentinel/faces/model_manifest.py` (re-provision offline via `python scripts/download_models.py --face`). Sidecar `.sha256` files are ignored by design.
2. **Zero detections / gate closed (`crops_gate_closed` incrementing or zero crops emitted)**:
   - Check `GET /api/faces/onboarding`. The compliance gate fails closed unless: (a) `faces.enabled` is true, (b) site `country`, `region`, and `site_type` are set, (c) the owner acknowledged the current `BIOMETRIC_POLICY_TEXT` hash (`2.x` upgrades start in `awaiting_confirmation`), (d) `camera.face_recognition_enabled` is true, and (e) `camera.audience` is permitted (`public_facing` cameras never emit crops).
3. **Crops dropped as stale (`crops_stale` incrementing)**:
   - `FacesService` drops crops older than `2.0 s` (`CROP_MAX_AGE_S`). Check GPU contention (`nvidia-smi`), `faces` container memory (`1g` limit), and `redis-transient` latency.
4. **Auto-enrollment not creating provisional visitors**:
   - Confirm US site jurisdiction, `camera.audience == "consented_population"`, active dual-control attestation (`AUTO_ENROLL_ATTESTATION_VERSION = "2026-12-14"`), and check `auto_enroll_paused_until` (daily per-camera cap reached). Subjects must present 3 frontal frames `>= 1.0 s` apart (`IOD >= 40 px`, `|yaw| <= 15°`, sharpness `>= 60`, score `>= 0.90`, pairwise cosine `>= 0.50`).

### F. Early Warning Pattern stage troubleshooting

1. **Inspect runtime status blob**: Query `GET /api/patterns/status` (reads `sentinel:patterns:status` and `sentinel:patterns:metrics` from main `redis`).
2. **`running: false` or `breaker.state == "open"`**:
   - Check `reason` and `last_error`. If `PoseModelError` appears, re-provision `<models_dir>/pose/rtmpose-t_body7_end2end.onnx` (`python scripts/download_models.py --pose`, SHA-256 `a6c2f6a3896a4d51131d14d7a80a3d08b50f559af5a58a45d5b098aef510a70f`).
   - `PoseWorker` opens its `CircuitBreaker` after `5` ORT/CUDA errors within `60 s`, backing off exponentially from `30 s` up to `600 s` (`half_open` probe). YOLO and Face Recognition continue unaffected while the pose breaker is open.
3. **Pattern listed under `cameras.<id>.inactive` or `disabled`**:
   - `disabled`: blocked by site policy (`sentinel/patterns/policy.py`)—e.g., unconfigured site country, missing owner-uploaded PDF DPIA (`POST /api/patterns/sites/{id}/dpia`) in EU/EEA/UK, confrontation patterns permanently blocked at EU/EEA/UK workplace/education sites, or unacknowledged employee notice in `CT`, `NY`, `DE`, `CA` (`POST /api/patterns/cameras/{id}/notice-ack`).
   - `inactive: "low_fps"` (`inactive_low_fps`): measured posed FPS fell below the pattern's `min_fps` (`12` for `contact_impulse` / `multi_person_rapid_movement`, `8` for `rapid_approach`, `6` for `person_down` / `weapon_near_hand`, `4` for `crowd_convergence`), or `> 50%` of windows abstained over 10 s. Check source camera FPS, `patterns.pose_budget_per_s` (`60` default), and `patterns.max_burst_cameras` (`1` default).
   - `inactive: "thermal"` or `"load"`: `BurstScheduler` automatically sheds pose bursts during GPU thermal `throttle`/`pause` or when main-loop p95 exceeds `120 ms` for 10 s (restores after 30 s below `96 ms`).
   - Note: `rapid_approach` (`early_warning` stage) records to the timeline only and suppresses push notifications until an owner activates a site calibration for `rapid_approach`. Cameras in **shadow mode** (`shadow: true`) record `PatternEvent` rows (`<= 60`/cam-hr) without creating `Alert` rows or notifying, and hide shadow scores from `viewer` accounts.
4. **Spool backlog (`spool_lines > 0`)**:
   - During main `redis` hiccups, `PatternStage` spools unsigned payloads to `/mnt/sentinel-data/logs/pattern-spool/camera-{id}.jsonl` (`0600`, max `10,000` lines) and drains/signs them automatically once Redis recovers (dropping events older than `15 min`).
5. **Occlusion track-ID change (`ByteTrack`)**:
   - If a site observes changed zone/line counts compared to 2.x during partial occlusions and needs immediate 2.x parity while investigating, set `inference.tracker: centroid` in `sentinel.yaml` and restart `inference`.

### G. Deferred SQLite `VACUUM` maintenance (`vacuum_after_012`)

- **Background**: Migration `012` zeroes legacy 2.x plaintext 512-d face embeddings under `PRAGMA secure_delete=ON` inside a transaction and sets `maintenance_flags.key = 'vacuum_after_012'`. Because SQLite cannot execute `VACUUM` inside an open transaction, `alert_worker` executes `vacuum_if_pending()` hourly (`sentinel/maintenance.py`).
- **Symptom**: Worker logs `"Deferred VACUUM postponed: less than 2x the database size is free"`, and `vacuum_after_012` remains in `maintenance_flags`.
- **Resolution**:
  1. Check `/mnt/sentinel-data` free space (`df -h /mnt/sentinel-data` and `ls -lh /mnt/sentinel-data/analytics/sentinel.db*`).
  2. Free at least **2× the size of `sentinel.db`** on `/mnt/sentinel-data` (for example by archiving old exports/backups or allowing owner-approved archive reclamation—never manually deleting protected `0440` incident clips).
  3. On the next hourly maintenance tick (or after restarting `worker`), `alert_worker` automatically executes `PRAGMA secure_delete=ON; VACUUM; PRAGMA wal_checkpoint(TRUNCATE)` and clears `vacuum_after_012`, guaranteeing zero residual plaintext embedding pages remain in free list or WAL segments on disk.

---

## 4. Escalate immediately (S0 / S1)

Escalate without attempting ad-hoc workarounds if you observe:

- cross-tenant data, clip, live-stream, or face-gallery visibility
- unconsented biometric crop generation on a closed-gate or `public_facing` camera
- Merkle audit chain verification failure or unauthorized clip modification
- model SHA-256 mismatch (`ModelManager`, `FaceModelError`, or `PoseModelError`) on untouched storage
- secret, `encryption.key`, or camera credential disclosure
- customer request to bypass dual-owner change control during an ownership dispute (see [`05-escalation-procedures.md`](05-escalation-procedures.md))
- SQLite database corruption, stuck `executing` wipe request, or failed backup restore
- repeated thermal shutdown or hardware damage risk
- durable alert or pattern event loss after a confirmed `XACK`
