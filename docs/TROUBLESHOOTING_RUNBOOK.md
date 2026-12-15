# Sentinel 3.0 Troubleshooting Runbook

Use least-privilege, read-only diagnostics first. Never pass passwords or Redis secrets on a command line, never weaken auth or compliance gates to test a camera, and never delete `sentinel.db` or `merkle_audit_blocks` to recover an appliance.

---

## 1. First checks

Container deployment:

```bash
docker compose ps
docker compose logs --tail=100 api inference faces worker watchdog redis redis-transient
docker compose exec -T api python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/ready', timeout=3).read().decode())"
```

Authenticated operational snapshots (replace `$TOKEN` with a valid bearer token):

```bash
curl -sk -H "Authorization: Bearer $TOKEN" https://127.0.0.1:8443/api/system/readiness | python3 -m json.tool
curl -sk -H "Authorization: Bearer $TOKEN" https://127.0.0.1:8443/api/faces/status | python3 -m json.tool
curl -sk -H "Authorization: Bearer $TOKEN" https://127.0.0.1:8443/api/patterns/status | python3 -m json.tool
curl -sk -H "Authorization: Bearer $TOKEN" https://127.0.0.1:8443/api/system/continuity | python3 -m json.tool
```

Or download a sanitized ZIP diagnostic package (contains `readiness.json`, `continuity.json`, `outbound-map.json`, `safe-config.json`, and `hardware.json` — zero secrets, biometrics, or footage) from **Settings > System > Support bundle** (`GET /api/system/support-bundle`).

---

## 2. GPU unavailable or CUDA provider errors (`gpu_unavailable` / `not_running`)

Sentinel 3.0 **never falls back to CPU inference**. If `GET /api/system/readiness` shows `gpu.ready: false` (`gpu_unavailable` or `"Inference service is not reporting"`):

1. **Verify the host NVIDIA driver and container runtime:**

   ```bash
   # x86-64 Linux host (requires NVIDIA driver 580+ for CUDA 13.0 wheels):
   nvidia-smi

   # Jetson Orin host (requires JetPack 6.1 / L4T 36.4):
   cat /etc/nv_tegra_release
   ```

2. **Test PyTorch CUDA and ONNX Runtime `CUDAExecutionProvider` inside the container:**

   ```bash
   docker compose exec -T inference python -c "
   from sentinel.inference.gpu import require_gpu
   import onnxruntime as ort
   print('GPU:', require_gpu(0))
   print('ORT providers:', ort.get_available_providers())
   "
   ```

3. **Common causes and fixes:**
   - `no CUDA device is visible` / `nvidia-container-cli` error: Install/configure `nvidia-container-toolkit` (`sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker`) and ensure `runtime: nvidia` is active.
   - `GPU architecture sm_XX is not supported` or driver mismatch on x86-64: Upgrade the host NVIDIA driver to `580` or newer (required by CUDA 13.0 PyTorch wheels).
   - `CUDAExecutionProvider` missing from `ort.get_available_providers()`: On x86-64, ensure `onnxruntime-gpu` from `requirements-inference-amd64.lock` is installed (not CPU `onnxruntime`). On Jetson, verify a JetPack 6.1 CUDA-enabled `onnxruntime_gpu` wheel is installed if using Face Recognition or Early Warning (`YOLO` continues running on PyTorch/TensorRT even when ORT CUDA is absent).

---

## 3. Early Warning (`RTMPose-t`) circuit breaker or `inactive_low_fps`

Inspect `GET /api/patterns/status` and `/early-warning`:

| `GET /api/patterns/status` observation | Meaning and remediation |
|---|---|
| `kill_switch: true` | `patterns.enabled` is `false` in `sentinel.yaml` or `SENTINEL_PATTERNS__ENABLED=false`. Set `true` and restart/reconcile. |
| `inference.running: false`, reason `Pose model rtmpose-t-body7 is missing` or `SHA-256 mismatch` | Provision the pinned artifact: `docker compose run --rm --no-deps inference python scripts/download_models.py --pose`. Never edit manifest hashes to bypass a mismatch. |
| `inference.breaker.state: "open"` (`opened > 0`, `retry_in_s`) | `PoseWorker` recorded **5 ORT/CUDA errors within 60 s** and tripped the circuit breaker (30 s initial backoff, doubling up to 600 s, then `half_open` single-batch probe). Check `inference.last_error` and `docker compose logs inference` for GPU OOM. Lower `patterns.pose_budget_per_s`, keep `patterns.max_burst_cameras: 1`, or adjust `patterns.pose_gpu_mem_limit_mb` (default `512`). |
| `inactive_reason: "thermal"` | Watchdog set `sentinel:control:throttle` to `throttle` (`>85°C`) or `pause` (`>90°C`). Pose bursts automatically shed until GPU temperature drops `<= 85°C`. Clean fans/heatsinks, improve airflow, or switch `inference.resource_mode` to `efficiency`. |
| `inactive_reason: "load"` | Main detection loop p95 exceeded `patterns.loop_p95_target_ms` (`120 ms`) for 10 s; bursts shed to protect core alerts and restore automatically after 30 s below `96 ms`. Reduce `inference.input_size`, compile a TensorRT `.engine`, or lower camera resolution. |
| `inactive_reason: "budget"` | Global `pose_budget_per_s` (`60` default) or `max_burst_cameras` (`1` default) cannot supply the pattern's `min_fps` (`12` fps for `contact_impulse` / `multi_person_rapid_movement`, `8` for `rapid_approach`, `6` for `person_down` / `weapon_near_hand`). |
| `inactive_reason: "low_fps"` | Camera source FPS or `resource_mode` (`efficiency` paces at ~10 FPS) is below the pattern's `min_fps`, or `>50%` of pose windows had gaps exceeding `max_gap_s`. Raise source FPS to `>= 15` and use `balanced` or `detail` mode. |
| Pattern shows `disabled_by_policy` (`site_unknown`, `location_incomplete`, `dpia_required`, `employee_notice_required`, `eu_uk_restricted_site`) | Expected fail-closed policy gate. Complete site country/state onboarding (`/api/faces/onboarding/site`), upload the PDF DPIA (EU/EEA/UK), or have a tenant owner acknowledge the employee-monitoring notice (`POST /api/patterns/cameras/{id}/notice-ack`). |

---

## 4. Face Recognition not matching or `faces` service not reporting

1. **Check `GET /api/faces/status`:**
   - `models_ready: false`: Run `docker compose run --rm --no-deps inference python scripts/download_models.py --face` to install verified `YuNet` and `SFace` ONNX models into `/mnt/sentinel-data/models/face`.
   - `service: "not_reporting"`: Check `docker compose ps faces` and `docker compose logs --tail=100 faces`. The `faces` service requires `runtime: nvidia` and a fresh signed `sentinel:faces:heartbeat` every 10 s.
2. **Check camera compliance gates (`GET /api/faces/onboarding`):**
   - Every camera reports `gate.open`, `gate.reason`, and `gate.hint`. If `onboarding_state != "active"`, an owner must set the site jurisdiction and acknowledge the current `BIOMETRIC_POLICY_TEXT` hash.
   - `public_facing` cameras always keep the face gate closed and emit **zero crops**.
   - Widening changes (`faces.camera.enable`, `faces.camera.audience`, `faces.auto_enroll.enable`) stay pending in `GET /api/footage/changes` until approved by the required second owner (or cooling-off period).
3. **`redis-transient` restarted (`nogroup_recreated` incrementing):**
   - `FacesService` automatically recreates the `faces` consumer group on `sentinel:faces:crops` when `redis-transient` restarts; verify `docker compose ps redis-transient` is healthy, not crash-looping at its `96m` memory limit.
4. **Live overlay shows `"Known"` instead of names:**
   - By design: identity names are transmitted only to `owner` and `admin` sockets in **Analyst** mode (`PUT /api/live/preferences` `{"mode": "analyst"}`), and provisional auto-enrolled identities cannot be renamed until linked to an active signed release (`POST /api/faces/identities/{id}/link`).

---

## 5. Alert and pattern disk spool recovery (`logs/alert-spool`, `logs/pattern-spool`)

During a main `redis` outage, `inference` writes unsent events to `/mnt/sentinel-data/logs/`:

- **Object/zone alerts:** `/mnt/sentinel-data/logs/alert-spool/camera-<id>.jsonl` (and `.draining.jsonl`, 64 MiB limit).
- **Early Warning patterns:** `/mnt/sentinel-data/logs/pattern-spool/camera-<id>.jsonl` (`0600` permissions, 10,000-line limit per camera; unsigned payloads).

### How automatic drain works (and when to intervene)
1. **Do not manually edit or copy spool files into Redis.**
   - `alert-spool` drains automatically in 256-event batches on each camera's 10 s heartbeat once `redis` is healthy.
   - `pattern-spool` drains automatically on the next pattern publish (or runtime drain), signing each payload with `pattern-event-v1` at drain time, dropping entries older than **15 minutes (`900 s`)** (`spool_dropped_stale` in `sentinel:patterns:metrics`), and unlinking the file when empty.
2. **Check spool backlog and worker consumption:**

   ```bash
   docker compose exec -T inference sh -c 'ls -lh /mnt/sentinel-data/logs/alert-spool /mnt/sentinel-data/logs/pattern-spool 2>/dev/null || true'
   ```

3. **If spool files remain after `redis` recovers:**
   - Check `redis` memory (`maxmemory 192mb`, `noeviction`): if `redis` hit `OOM command not allowed`, confirm `worker` is running (`docker compose ps worker`) so `sentinel:alerts`, `sentinel:faces:events`, and `sentinel:patterns` are being consumed and trimmed.
   - Never point live video frames at persistent `redis`; verify `SENTINEL_REDIS__TRANSIENT_URL` points to `redis-transient`.

---

## 6. Post-upgrade `pending_vacuum` stays visible in Readiness Center

After migration `012`, `GET /api/system/readiness` displays `"Database query completed · pending vacuum (post-upgrade maintenance runs automatically)"` until `'vacuum_after_012'` is cleared from `maintenance_flags`.

If the note persists for more than 2 hours with `worker` running:
1. Check `docker compose logs worker | grep -i vacuum`.
2. If you see `"Deferred VACUUM postponed: less than 2x the database size is free"`, free disk space on `/mnt/sentinel-data` (export old archives or approve a dual-owner footage reclaim request) so free space exceeds **`2×` the size of `/mnt/sentinel-data/analytics/sentinel.db`**. The worker will complete `PRAGMA secure_delete=ON; VACUUM; PRAGMA wal_checkpoint(TRUNCATE)` automatically on its next hourly maintenance tick.

---

## 7. Camera Bridge and AI Vision Live View issues

### Camera Bridge (`scripts/camera_bridge.py`)
| Symptom | Check & fix |
|---|---|
| `Bridges must be on your local network or a private network such as Tailscale` (HTTP 400) | `/api/camera-bridge` only contacts RFC 1918 private IPs, Tailscale CGNAT (`100.64.0.0/10`), and IPv6 ULA (`fc00::/7`). Public, loopback (`127.0.0.1`), and link-local addresses are rejected to prevent SSRF. Use the bridge host's LAN or Tailscale IP. |
| `Could not reach the camera bridge` (HTTP 502) | Confirm `camera_bridge.py run` (or `systemctl --user status sentinel-camera-bridge`) is active and TCP ports `9997` (MediaMTX API) and `8554` (RTSP) are open from the Sentinel server. |
| `The bridge rejected the username or password` (HTTP 401) | Run `python3 camera_bridge.py show` on the camera PC and copy the exact `read_password` for user `sentinel`. |

### AI Vision Live View (`/ws/live/{camera_id}`)
| Symptom / WebSocket close code | Cause & fix |
|---|---|
| `"Viewer limit reached"` (`4429`) | Caps are `4` viewers/camera, `12`/API process, `6`/user (`streaming.live_*`). Close unused tabs. |
| Immediate disconnect (`4403`) behind a reverse proxy | Proxy must pass `Upgrade`, `Connection "upgrade"`, and `Host $http_host` (including port) on `/ws/`, or add the external origin to `streaming.live_allowed_origins`. |
| `"Live view unavailable"` (`4503` or blank preview) | Check both `docker compose ps redis` (required for single-use `live` tickets) and `docker compose ps redis-transient` (carries `sentinel:live:*` and `sentinel:frame:*`). |
| `"AI PAUSED – video only"` banner | Video frames are arriving from `CaptureReader`, but perception packets paused (`>1 s` stale): check `sentinel:control:throttle` (`pause` above `90°C`) or `inference` container logs. |

---

## 8. Verify or restore a backup

Read-only integrity check (safe while services are running):

```bash
docker compose exec -T api python scripts/restore_backup.py /mnt/sentinel-data/backups/<timestamp>
```

Full offline atomic restore (stop `api`, `worker`, `inference`, `faces`, and `watchdog` first):

```bash
docker compose stop api worker inference faces watchdog
docker compose run --rm --no-deps api python scripts/restore_backup.py \
  /mnt/sentinel-data/backups/<timestamp> \
  --data-dir /mnt/sentinel-data --restore --confirm-services-stopped
docker compose up -d
```

`restore_backup.py` verifies `manifest.json` SHA-256 digests and SQLite integrity before writing, restores `secrets/` keys before `sentinel.db`, saves a pre-restore database snapshot, and leaves `sentinel.yaml` untouched for manual review. After restarting, verify `/api/ready`, `/api/audit/chain/verify`, and `/api/alerts/{id}/receipt` on a known clip.
