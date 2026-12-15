# Sentinel 3.0 Technical Reference

## 1. Container and network topology

Sentinel 3.0 separates the portable control plane from GPU inference and isolates high-churn video/crop traffic onto an internal-only memory broker:

```text
camera sources (RTSP / ONVIF / camera_bridge.py / V4L2 / CSI)
        |
        v
  [CaptureReader threads] ---> redis-transient (non-persistent, internal network)
        |                        |-- sentinel:live:{cam}:v[:lvl] (16B hdr + raw JPEG)
        | (latest-frame slot)    |-- sentinel:live:{cam}:m       (JSON p/f/e/s + pt layer)
        v                        |-- sentinel:frame:{cam}        (setup still)
  [inference (NVIDIA GPU)]       +-- sentinel:faces:crops        (AES-GCM face-crop-v1)
   |- YOLO (conf=0.1) -> ByteTrack -> re-filter (conf=0.5)               |
   |- Rules / Counting / ClipRecorder -> sentinel:alerts (main Redis)    v
   |- LiveFaceStage (YuNet CUDA EP)  ---------------------------------> [faces (NVIDIA GPU)]
   +- PatternStage + PoseWorker (RTMPose-t CUDA EP)                      |- SFace CUDA EP
        |                                                                +- match / auto-enroll
        | HMAC pattern-event-v1                                                |
        v                                                HMAC face-event-v1    |
   sentinel:patterns (main Redis)                       sentinel:faces:events  |
        |                                                                |     |
        +-------------------------------+--------------------------------+     |
                                        v                                      |
                                  [alert_worker]                               |
                                   |- Alert + outbox + webhook delivery        |
                                   |- FaceEventPersister + face retention      |
                                   |- PatternEventPersister (single DB tx)     |
                                   +- Scheduled maintenance + deferred VACUUM  |
                                        |                                      |
                                        v                                      v
                        SQLite WAL (/mnt/sentinel-data) <---> [api] <---> [nginx :8443]
                                                                ^              ^
                                                                +-- /ws/live --+
```

### Services (`docker-compose.yml`)

Every long-running container runs with `read_only: true`, `no-new-privileges:true`, `cap_drop: [ALL]`, `init: true`, bounded `tmpfs` mounts, and explicit memory ceilings (`mem_limit`). Application services run as non-root `sentinel` (`10001:10001`) and mount `/etc/machine-id:/host/machine-id:ro` (`SENTINEL_HOST_MACHINE_ID_FILE=/host/machine-id`) so Ed25519 hardware licenses stay bound to the physical host across container rebuilds.

| Service | Image / Dockerfile | Runtime & Role | `mem_limit` | Networks |
|---|---|---|---|---|
| `data-init` | `sentinel-core:3.0.0` (`Dockerfile`) | One-shot setup creating `/mnt/sentinel-data` directories (`0750`, `10001:10001`), `/mnt/sentinel-data/secrets/key_vault` (`0700`, `10001:10001`), and 32-byte random password files in `/mnt/sentinel-data/redis-secrets/{redis,redis-transient}.password` (`0440`, `10001:999`) | — | none |
| `redis` | `redis:7.4.7-alpine` (digest-pinned) | Persistent runtime broker (`--dir /data --appendonly yes --appendfsync everysec --maxmemory 192mb --maxmemory-policy noeviction`). Password written to private `0600` `/tmp/redis.conf` tmpfs file so it never appears in `/proc/<pid>/cmdline`. Never holds JPEGs. | `256m` | `backend` |
| `redis-transient` | `redis:7.4.7-alpine` (digest-pinned) | Non-persistent frame & crop broker (`--appendonly no --save "" --maxmemory 64mb --maxmemory-policy allkeys-lru --client-output-buffer-limit "pubsub 8mb 2mb 10"`). Password written to private `tmpfs` config so it never appears in `ps`. | `96m` | `transient` |
| `api` | `sentinel-core:3.0.0` (`Dockerfile`) | FastAPI control plane (`scripts/start_api.py`), WebSocket live relay, stream tickets, media authorization. Mounts `clips` and `timelapses` **read-only** via Docker Engine 26+ volume `subpath` mounts so the API process can never modify or delete evidence files. | `512m` | `frontend`, `backend`, `transient` |
| `inference` | `sentinel-inference:3.0.0` (`Dockerfile.inference` / `Dockerfile.jetson`) | `runtime: nvidia`. Runs `scripts/run_all_pipelines.py`: per-camera `CaptureReader` threads, shared YOLO detector, `ByteTrack`, `LiveFaceStage` (`YuNet`), `PatternStage` + `PoseWorker` (`RTMPose-t`), and `ClipRecorder`. | `3g` | `backend`, `transient` |
| `faces` | `sentinel-inference:3.0.0` (`Dockerfile.inference` / `Dockerfile.jetson`) | `runtime: nvidia`. Runs `scripts/run_faces_service.py`: consumes encrypted crops from `redis-transient`, computes 128-d `SFace` embeddings on ONNX Runtime CUDA EP, matches tenant galleries in memory, and emits signed face events. | `1g` | `backend`, `transient` |
| `worker` | `sentinel-core:3.0.0` (`Dockerfile`) | Runs `python -m sentinel.alert_worker`: consumes `sentinel:alerts`, `sentinel:faces:events`, and `sentinel:patterns`, dispatches notifications/webhooks, seals finalized clips into Merkle audit chains, executes dual-owner footage changes, and runs retention and deferred `VACUUM`. | `512m` | `backend`, `transient` |
| `watchdog` | `sentinel-core:3.0.0` (`Dockerfile`) | Runs `python -m sentinel.watchdog.runner`: publishes `sentinel:health`, drives GPU thermal protection (`sentinel:control:throttle`), guards disk/memory pressure, and writes nightly online SQLite backups at 03:00 UTC. | `192m` | `backend`, `transient` |
| `nginx` | `nginx:1.28.2-alpine` (digest-pinned) | TLS 1.3 reverse proxy on `:8443`, static SPA serving (`/var/www/sentinel`), `/api/` proxy, and `/ws/` WebSocket upgrade forwarding (`Host $http_host` preserved for Origin validation). | `96m` | `frontend` |

### Network segmentation

- **`frontend`:** Shared only by `nginx` and `api`. A compromised edge proxy has no network path to `redis`, `redis-transient`, `inference`, or `faces`.
- **`backend`:** Connects `api`, `inference`, `faces`, `worker`, `watchdog`, and persistent `redis`. Non-internal because `inference` pulls RTSP/ONVIF/bridge streams and `worker` delivers outbound notifications/webhooks.
- **`transient` (`internal: true`):** Air-gapped internal bridge connecting `api`, `inference`, `faces`, and `redis-transient` with no route outside the Docker host. All live frames and encrypted face crops stay on `transient`.

### Packaging and dependency boundaries

- **Control plane (`Dockerfile`):** Python 3.12 (`python:3.12-slim-bookworm`, digest-pinned) with hash-locked `requirements-core.lock`. Portable across `linux/amd64` and `linux/arm64`; excludes PyTorch, ONNX Runtime, and OpenCV.
- **x86-64 GPU inference (`Dockerfile.inference`):** Python 3.12 with hash-locked `requirements-inference-amd64.lock` installed against `https://download.pytorch.org/whl/cu130` (CUDA 13.0 wheels supporting Turing through Blackwell / RTX 50-series on NVIDIA driver 580+), headless OpenCV, and `onnxruntime-gpu`. Build-time assertion verifies `torch.version.cuda`; ARM64 builds exit with code `2` directing operators to `Dockerfile.jetson`.
- **Jetson Orin (`Dockerfile.jetson` + `docker-compose.jetson.yml`):** Layers hash-locked `requirements-jetson.lock` (`--no-deps --require-hashes`) inside a `--system-site-packages` Python 3.12 venv on top of `nvcr.io/nvidia/pytorch:24.12-py3-igpu` (JetPack 6.1 / L4T 36.4), preserving NVIDIA's ABI-matched Torch, CUDA, TensorRT, NumPy, and OpenCV packages. Used by both `inference` and `faces`.
- **Direct USB cameras (`docker-compose.camera.yml`):** Optional overlay passing `${SENTINEL_VIDEO_DEVICE:-/dev/video0}` into `api` and `inference`. Networked RTSP cameras and remote `camera_bridge.py` hosts need no Compose overlay.

---

## 2. Configuration

Configuration precedence (highest to lowest):

1. `SENTINEL_*` environment variables (nested delimiter `__`, e.g., `SENTINEL_PATTERNS__POSE_BUDGET_PER_S=60`)
2. Explicit constructor arguments
3. `/opt/sentinel/config/sentinel.yaml` (override path via `SENTINEL_CONFIG_PATH`)
4. Pydantic model defaults in `sentinel/config.py`

Unambiguous legacy single-underscore variables (e.g., `SENTINEL_REDIS_URL`, `SENTINEL_DATABASE_URL`) are mapped automatically; new deployments should always use double underscores (`__`).

### Key 3.0 configuration sections (`sentinel/config.py`)

- **`redis`:** `url` (`redis://127.0.0.1:6379/0`), `transient_url` (`redis://127.0.0.1:6380/0`), `password_file`, `transient_password_file`. Passwords are read from disk once at startup and never printed in `__repr__` or logs.
- **`storage`:** `clips_dir`, `models_dir`, `logs_dir`, `backups_dir`, `exports_dir`, `faces_dir` (`/mnt/sentinel-data/faces`), `retention_days` (default `30`, enforced minimum floor `7`).
- **`inference`:** `model_name` (`yolov8s` or hardware-recommended `yolo11*`), `precision` (`fp32|fp16|int8`), `confidence_threshold` (`0.5`), `input_size` (`640`), `batch_size` (`1`), `resource_mode` (`efficiency|balanced|detail`), `tracker` (`bytetrack|centroid`, default `bytetrack`), `tracker_low_threshold` (`0.1`).
- **`streaming`:** `live_max_viewers_per_camera` (`4`), `live_max_viewers_per_process` (`12`), `live_max_sockets_per_user` (`6`), `live_session_max_hours` (`12.0`), `live_revalidate_seconds` (`60`), `live_allowed_origins` (`[]`), `live_max_fps` (`15`), `live_max_side` (`1280`), `live_jpeg_quality` (`72`), `live_encode_budget_fps` (`60`).
- **`faces`:** `enabled` (`True` — global kill switch when `False`), `live_fps` (`2.0`), `max_people_per_frame` (`4`).
- **`patterns`:** `enabled` (`True` — global kill switch when `False`), `pose_budget_per_s` (`60.0`), `max_burst_cameras` (`1`), `burst_max_fps` (`15.0`), `loop_p95_target_ms` (`120.0`), `cooldown_s` (`30.0`), `shadow_events_per_camera_hour` (`60`), `pose_gpu_mem_limit_mb` (`512`), `employee_notice_states` (`["CT", "NY", "DE", "CA"]`).

### Environment variable overrides (`SENTINEL_<SECTION>__<KEY>`)

| Environment Variable | Maps to / Purpose | Default in Compose / Runtime |
|---|---|---|
| `SENTINEL_ENVIRONMENT` | Root `environment` (`production` enforces Ed25519 license & hides OpenAPI; `development` enables local dev/OpenAPI) | `${SENTINEL_ENVIRONMENT:-production}` |
| `SENTINEL_CONFIG_PATH` | Path to `sentinel.yaml` loaded by `load_config()` | `/opt/sentinel/config/sentinel.yaml` |
| `SENTINEL_KEY_VAULT_DIR` | Directory holding Ed25519 / asymmetric provenance & dual-control key material (`0700`, `10001:10001`) | `/mnt/sentinel-data/secrets/key_vault` |
| `SENTINEL_SECURITY__SECRET_DIR` | `security.secret_dir` (`jwt.secret`, `encryption.key`, optional `encryption.key.previous`) | `/mnt/sentinel-data/secrets` |
| `SENTINEL_HOST_MACHINE_ID_FILE` | Physical host `/etc/machine-id` mount used to derive stable 16-hex `Device ID` | `/host/machine-id` |
| `SENTINEL_DATABASE__URL` (`SENTINEL_DATABASE_URL`) | `database.url` SQLite WAL path | `sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db` |
| `SENTINEL_REDIS__URL` (`SENTINEL_REDIS_URL`) | `redis.url` persistent broker | `redis://redis:6379/0` |
| `SENTINEL_REDIS__PASSWORD_FILE` | `redis.password_file` read once at boot | `/mnt/sentinel-data/redis-secrets/redis.password` |
| `SENTINEL_REDIS__TRANSIENT_URL` | `redis.transient_url` non-persistent frame/crop broker | `redis://redis-transient:6379/0` |
| `SENTINEL_REDIS__TRANSIENT_PASSWORD_FILE` | `redis.transient_password_file` read once at boot | `/mnt/sentinel-data/redis-secrets/redis-transient.password` |
| `SENTINEL_INFERENCE__TRACKER` | `inference.tracker` (`bytetrack` or `centroid` rollback switch) | `bytetrack` |
| `SENTINEL_FACES__ENABLED` | `faces.enabled` global Face Recognition kill switch | `true` |
| `SENTINEL_PATTERNS__ENABLED` | `patterns.enabled` global Early Warning kill switch | `true` |
| `SENTINEL_VIDEO_DEVICE` | Host V4L2 device node passed by `docker-compose.camera.yml` | `/dev/video0` |

---

## 3. GPU runtime and multi-stage inference pipeline

### GPU-only enforcement

Sentinel never executes AI inference on the CPU:

1. **PyTorch CUDA gate (`sentinel/inference/gpu.py`):** Before loading any model, `require_gpu(0)` checks `torch.cuda.is_available()`, verifies the device's `sm_XX` compute capability is compiled into the PyTorch build, and executes a `64×64` CUDA matrix multiplication followed by `torch.cuda.synchronize()`. On failure, `SharedInferenceRuntime` logs a critical message, writes `{"state": "gpu_unavailable", "reason": ...}` to `sentinel:inference:status` (TTL 30 s), and retries every 60 s without falling back to CPU.
2. **ONNX Runtime CUDA gate (`sentinel/faces/engine.py`, `sentinel/patterns/pose.py`):** `create_cuda_session()` disables ORT's implicit CPU fallback (`session.disable_fallback` / explicit `CUDAExecutionProvider` assertion via `ensure_gpu_session()`). If `CUDAExecutionProvider` is not the active primary provider, `LiveFaceStage`, `FacesService`, or `PoseEngine` refuses to start and reports its redacted reason in status endpoints while leaving unrelated stages operational.

### Capture, low-floor detection, ByteTrack, and confidence re-filtering

1. **Per-camera `CaptureReader` (`sentinel/inference/live.py`):** One reader thread per licensed enabled camera reads continuously at source frame rate (preserving Jetson `nvv4l2` hardware decode when configured), manages 5 s open/read timeouts and exponential reconnect backoff, and overwrites a lock-protected latest-frame `(frame, seq, capture_ts)` slot. Inference always takes `take_new(last_seq)`, eliminating decoder queue lag and duplicate-frame inference.
2. **Low-threshold detector pass:** `SharedInferenceRuntime` runs one shared verified YOLO artifact (`<model>_<precision>.engine` preferred over `<model>.pt`) across bounded camera frame batches at `inference.tracker_low_threshold` (default `0.1`).
3. **Two-stage `ByteTrack` (`sentinel/inference/bytetrack.py`):** All detections down to `0.1` feed `ByteTrack` (`inference.tracker: bytetrack`; `centroid` remains available as an instant rollback switch). `ByteTrack` runs a constant-velocity Kalman filter in `(x, y, a, h)` state space using exact `dt` from capture timestamps:
   - **Stage 1:** High-score detections (`>= confidence_threshold`, default `0.5`) associate against active tracks per class by IoU using an exact numpy Munkres (Hungarian) solver per IoU connected component (with a deterministic greedy fallback above 64 boxes).
   - **Stage 2:** Remaining low-score detections (`0.1` to `< 0.5`) associate against unmatched active tracks to bridge partial occlusions and motion blur without fragmenting track IDs.
   - New tracks initialize only from detections `>= confidence_threshold` and require 2 hits before becoming confirmed (`current()`), keeping people counts identical to high-threshold detection.
4. **Confidence re-filtering:** After tracking, detections are re-filtered at `inference.confidence_threshold` (`0.5`) before zone intrusion rules, people counting, `AlertEngine`, live perception `objs`, trace `detect` summaries, and `LiveFaceStage`. Only `PatternStage` consumes confirmed tracks across occlusion bridges plus raw `0.25`-threshold weapon-like boxes (`knife`, `scissors`, `baseball bat` seen in 2 of 3 frames).

### Front-Line Face Recognition pipeline (`sentinel/faces/`)

1. **Compliance gate (`sentinel/compliance/gate.py`, `sentinel/faces/gates.py`):** Every 5 s the runtime evaluates per-camera gates (`faces.enabled`, site country/region configured, current `BIOMETRIC_POLICY_TEXT` hash acknowledged, camera `face_recognition_enabled`, and permitted camera `audience`). Closed-gate or `public_facing` cameras produce **zero crops**.
2. **Crop producer (`LiveFaceStage` in `inference`):** Checks head regions of up to `faces.max_people_per_frame` (`4`) people at `faces.live_fps` (`2.0` Hz) using `YuNet` (`face_detection_yunet_2026may.onnx`, SHA-256 pinned) on ORT CUDA EP. Faces must lie inside the person box's x-range and top 40% (top 80% on bottom-clipped close-ups) and pass the live quality gate. Rate-capped at 1 crop per track per 500 ms and `<= 6` crops/s per camera. Aligned `112×112` crops + `160 px` thumbnails are sealed with AES-256-GCM (`face-crop-v1`, AAD `camera|track|capture_ts|msg_id`) and pushed to `redis-transient` stream `sentinel:faces:crops` (`MAXLEN ~256`).
3. **GPU matcher (`FacesService` in `faces`):** Reads `sentinel:faces:crops` via consumer group `faces` (auto-recreating the group on `NOGROUP` if `redis-transient` restarts), drops crops `> 2 s` old, immediately `XACK` + `XDEL`s entries after decrypting, re-verifies the DB compliance gate, and embeds with `SFace` (`face_recognition_sface_2021dec.onnx`, 128-d L2-normalized) on ORT CUDA EP:
   - **Matching bands:** Cosine `< 0.30` = novel; `0.30` to `< 0.42` = uncertain (neither recognized nor enrolled); `>= 0.42` (`>= 0.50` watchlist) with top-1/top-2 identity margin `>= 0.05` and **2-of-3** frame agreement on the track = recognized. Confident matches (`>= 0.55`, `> 10°` pose difference, enrollment quality) emit `grow_sample` up to 5 samples per identity.
   - **Consented auto-enrollment:** Allowed only at US `consented_population` cameras when `auto_enroll_consented` is approved via dual control with owner attestation. Collects 3 samples `>= 1 s` apart (`IOD >= 40 px`, `|yaw| <= 15°`, pairwise cosine `>= 0.50`, no box jump or overlap), caches a provisional in-memory vector (256-entry cap, 120 s TTL), and emits signed `enroll_new` (`face-event-v1` HMAC + `face-job-v1` AES-GCM blobs) to `sentinel:faces:events`.
4. **Worker persistence (`FaceEventPersister` in `worker`):** Sole DB writer for face records. Verifies HMAC, 30 s freshness, and `SET NX EX 120` replay cache; re-checks compliance gate, daily per-camera auto-enroll cap (default `50`), suppression templates (`>= 0.42` blocks enrollment), and server-side gallery deduplication (`< 0.30` create provisional identity expiring in 7 days; `0.30` to `< 0.55` discard; `>= 0.55` with margin `>= 0.05` attach sample); encrypts stored embeddings (`face-embedding-v1`, AAD `tenant|face|sample|model`) and media (`face-media-v1`); bumps `gallery_version`; and `XACK` + `XDEL`s the stream message.

### Early Warning: Physical Events pipeline (`sentinel/patterns/`)

1. **`InteractionGate` (`sentinel/patterns/gate.py`):** Runs on every inference frame using confirmed person track boxes and Kalman velocities only (zero GPU cost when idle). Opens on close foot-point distance (`< 1.2` mean box heights), high closing speed (`> 1.5 h/s` within `2.5 h`), corroborated weapon-like object near an expanded person box, rapid vertical descent / aspect change (`person_down` candidate), or `>= 6` settled tracks (`crowd_convergence` when `venue_crowd` is enabled).
2. **`BurstScheduler` (`sentinel/patterns/burst.py`):** Allocates pose inference within `patterns.pose_budget_per_s` (`60` crops/s default) and `patterns.max_burst_cameras` (`1` default, `<= 15` fps per camera, held while gate is open + 2 s, up to 10 s for unresolved `person_down`). Preempts lower-priority bursts using `BURST_PRIORITY` (`person_down` -> `multi_person_rapid_movement` / `weapon_near_hand` -> `contact_impulse` -> `rapid_approach`). Sheds bursts automatically when `sentinel:control:throttle` is `throttle` or `pause` (`inactive_reason: "thermal"`) or when main-loop p95 exceeds `patterns.loop_p95_target_ms` (`120 ms`) for 10 s (restoring after 30 s below 80% of target, `inactive_reason: "load"`). If effective posed FPS drops below a pattern's `min_fps` (or `> 50%` window abstentions over 10 s), that pattern reports `inactive_low_fps` and never fires.
3. **Off-loop `PoseWorker` & `PoseEngine` (`sentinel/patterns/pose.py`):** Runs `RTMPose-t` (`rtmpose-t_body7_end2end.onnx`, `rtmpose-t-body7@a6c2f6a3`, pinned SHA-256 `a6c2f6a3…a70f`) on a dedicated daemon thread fed by a 2-batch drop-oldest queue. Crops are affine-warped (`1.25` padding, `192×256` RGB, ImageNet mean/std) and padded to fixed batch buckets `(1, 2, 4, 8, 16)` on an ORT CUDA session capped at `pose_gpu_mem_limit_mb=512` (`kSameAsRequested`). SimCC outputs `(N, 17, 384)` and `(N, 17, 512)` decode with split ratio `2.0` (keypoints `< 0.3` masked). Results `> 500 ms` old are discarded. A `CircuitBreaker` opens after 5 errors in 60 s and backs off exponentially from `30 s` to `600 s` (`half_open` single-batch probe).
4. **Kinematics, allowlisted features & scoring (`history.py`, `features.py`, `scoring.py`, `catalog.py`):** Per-track `KeypointHistory` applies One-Euro smoothing before differentiation and resets on Kalman Mahalanobis gate violations or gaps exceeding `max_gap_s = max(0.2, 2.0 / min_fps) * 1.1`. `FeatureExtractor` computes only the 18 torso-normalized scalars in `FEATURE_ALLOWLIST` (plus per-camera hourly `MotionBaseline` z-score clipped to `±5`). `score_pattern()` evaluates `σ(w·((x−μ)/σ) + b)` using documented uncalibrated priors or active site calibrations (`platt` scale+bias at `N >= 30` events / `>= 10` positives; `full` L2-regularized IRLS refit at `>= 100` positives / `>= 300` negatives).

| Pattern key | Display label | `min_fps` | Default | Stage -> Severity | Notes |
|---|---|---|---|---|---|
| `rapid_approach` | Close-proximity rapid approach | `8` | On* | `early_warning` -> `low` | Timeline-only until pattern is calibrated for the site |
| `contact_impulse` | Contact impulse (push or strike) | `12` | On* | `alert` -> `high` | Requires reaction impulse/asymmetry; sustained low-velocity overlap suppresses |
| `multi_person_rapid_movement` | Multi-person rapid movement | `12` | On* | `critical` -> `critical` | `>= 2` people, repeated alternation, `1500 ms` persistence; bypasses hourly budget |
| `person_down` | Person down — welfare check | `6` | On* | `welfare` -> `high` | Box/Kalman descent + pose horizontal stillness; non-red welfare UX; bypasses hourly budget |
| `weapon_near_hand` | Knife-like object near hand | `6` | On* | `alert` (`high`) / `critical` | `knife` on (`scissors`, `baseball bat` opt-in); `critical` only with raised arm + proximity within 3 s |
| `crowd_convergence` | Convergence/dispersal (tracked people) | `4` | Opt-in | `alert` -> `high` | Track-velocity divergence (`>= 6` tracks `>= 1 s` old); requires `venue_crowd` flag |
| `extended_dwell` | Extended dwell (owner zones) | `1` | Off | `info` -> `info` | Owner `pattern_dwell` zones only; events list only, never notifies |

*\*Default on where site jurisdiction policy permits (fail-closed: US non-office sites with state set; US `employee_only` cameras in `employee_notice_states` require owner notice acknowledgement; EU/EEA/UK defaults off, requires uploaded site PDF DPIA, and permanently disables confrontation patterns at workplace, school, or unclassified sites).*

---

## 4. HKDF purpose keys and Redis stream/channel contracts

### HKDF-SHA256 purpose keys (`sentinel/faces/crypto.py`)

From the installation master key `<secret_dir>/encryption.key` (with seamless decryption/verification rollover via `encryption.key.previous`), Sentinel derives 8 isolated 256-bit keys via `HKDF-SHA256(salt=b"sentinel-face-keys", info=purpose)`:

| Purpose ID | Primitive | Producer -> Consumer | Bound AAD / Signed Fields |
|---|---|---|---|
| `face-crop-v1` | AES-256-GCM | `inference` -> `faces` (`redis-transient`) | `camera_id\|track_id\|capture_ts\|msg_id` |
| `face-event-v1` | HMAC-SHA256 | `faces` -> `worker` (`sentinel:faces:events`) | Canonical JSON `{type, msg_id, ts, camera_id, payload}` |
| `face-job-v1` | AES-256-GCM | `faces` -> `worker` (blobs inside face events) | `camera_id\|msg_id\|ts\|kind` |
| `face-heartbeat-v1` | HMAC-SHA256 | `faces` -> `api` (`sentinel:faces:heartbeat`) | Canonical JSON `{type:"heartbeat", msg_id, ts, camera_id:0, payload}` |
| `face-embedding-v1` | AES-256-GCM | `worker` / `api` <-> SQLite (`known_face_samples`, suppression) | `tenant_id\|face_id\|sample_id\|model` (or `suppression\|tenant_id\|id\|model`) |
| `face-media-v1` | AES-256-GCM | `worker` -> `api` (`/mnt/sentinel-data/faces/...`) | `tenant_id\|kind\|filename` |
| `audit-subject-v1` | HMAC-SHA256 | `api` / `worker` -> `merkle_audit_blocks` | Pseudonymous `subject_ref` over `tenant_id\|face_id` (no names in chain) |
| `pattern-event-v1` | HMAC-SHA256 | `inference` -> `worker` (`sentinel:patterns`) | Canonical JSON `{type:"pattern"\|"pattern_clip", msg_id, ts, camera_id, payload}` |

AES-256-GCM ciphertexts use the self-identifying wire format `b"v1:" + key_id(8 hex) + b":" + nonce(12B) + ciphertext_and_tag`.

### Persistent `redis` keys and streams

| Key / Stream | Type / Consumer Group | Purpose & Retention / Durability |
|---|---|---|
| `sentinel:alerts` | Stream (`sentinel-alert-workers`) | Object/zone alerts and `clip_finalized` events; `XAUTOCLAIM` after 60 s; trimmed past slowest acked cursor; disk fallback `logs/alert-spool/camera-{id}.jsonl` (64 MiB cap) |
| `sentinel:alerts:dead-letter` | Stream (`MAXLEN ~1000`) | Poison alert payloads exceeding validation or 5 retries (surfaces `data_loss_detected` in `/api/system/continuity`) |
| `sentinel:faces:events` | Stream (`face-persist`, `MAXLEN ~10000`) | Signed `recognized`, `grow_sample`, and `enroll_new` envelopes (30 s freshness, `sentinel:faces:seen:*` 120 s replay guard); `XACK` + `XDEL` on commit |
| `sentinel:faces:heartbeat` | String (`EX 30`) | Signed 10 s heartbeat from `faces` (`state`, `models_verified`, `gallery_versions`, `provisional_pending`) |
| `sentinel:faces:live:status` | String (`EX 30`) | `LiveFaceStage` detector readiness and open-gate camera list |
| `sentinel:faces:metrics` | Hash (`EX 120`) | `FacesService` crop/match/enrollment counters |
| `sentinel:faces:gallery_version:{tid}` | String | Monotonic tenant gallery version polled every 5 s by `faces` |
| `sentinel:patterns` | Stream (`pattern-persist`, `MAXLEN ~100000`) | Signed Early Warning envelopes (`pattern-event-v1`, `max_age=900 s`). Unsigned payloads spool on Redis outage to `logs/pattern-spool/camera-{id}.jsonl` (`0600`, 10,000-line cap, entries `> 900 s` dropped on drain) and are signed at publish/drain time. Single-transaction persistence with `ON CONFLICT (source_msg_id) DO NOTHING` before `XACK`. |
| `sentinel:patterns:status` | String (`EX 30`) | `PatternStage` provider, model SHA-256, `provenance`, `CircuitBreaker` snapshot, throttle/shed state, and per-camera `inactive` / `disabled` reasons |
| `sentinel:patterns:metrics` | Hash (`EX 120`) | `pose_ms_p50/p95`, `crops_posed_per_s`, `crops_dropped_*`, `cameras_in_burst`, `events_total`, `spool_lines`, `loop_p95_ms` |
| `sentinel:patterns:worker` | Hash | `stream_length`, `pending`, and `PatternEventPersister` outcome counts |
| `sentinel:patterns:settings_version` | String (counter) | Bumped by `/api/patterns` writes to trigger immediate runtime reconciliation |
| `sentinel:trace:{camera_id}` | Stream (`MAXLEN ~500`, `EX 3600`) | Metadata-only live model trace (`system`, `detect`, `track`, `rule`, `alert`, `face`, `pattern`); names resolved per caller role/mode at API read time |
| `sentinel:inference:status` | String (`EX 30`) | GPU probe status (`running` with `GPUInfo` or `gpu_unavailable` with reason) |
| `sentinel:stream_ticket:{ticket}` | String (`EX 60`) | Purpose-bound tickets (`live` uses atomic `GETDEL` with no memory fallback) |
| `sentinel:control:throttle` | String (`EX 30`) | Watchdog thermal level: `reduce` (`>80°C`), `throttle` (`>85°C`), `pause` (`>90°C`) |
| `sentinel:control:restart_inference` | String (`EX 30..120`) | Clean `os.execv` replacement signal for model changes or `>90%` memory pressure |
| `sentinel:control:disable_clip_writes` | String (`EX 60`) | Watchdog emergency brake when disk usage exceeds `95%` |

### Non-persistent `redis-transient` keys, streams, and pub/sub

| Key / Channel / Stream | Kind | Purpose |
|---|---|---|
| `sentinel:live:{cam}:v` / `:v:1` / `:v:2` | Pub/Sub | Binary live frames: 16-byte little-endian header (`seq u64`, `capture_ts f64`) + raw JPEG (quality `72` / `55` / `40`) |
| `sentinel:live:{cam}:m` | Pub/Sub | JSON live packets (`<= 4 KB`): perception `t:"p"` (with optional Early Warning `pt` layer: `{stage?, risk?, groups?, sk: [{b, k:[[x,y,c]x17]}], inactive}` — aligned by box, **no track IDs**), face `t:"f"` (`identity_id` only), event `t:"e"`, status `t:"s"` |
| `sentinel:live:{cam}:demand[:level]` | String (`EX 5`) | Refreshed every 2 s by `api` while viewers watch; zero JPEG live encoding when absent |
| `sentinel:frame:{cam}` & `:demand` | String | Latest still JPEG refreshed at 5 fps during setup preview and 1 fps idle |
| `sentinel:live:stats` | String | Per-camera `CaptureReader` FPS, frame age, and drop metrics scraped by `/metrics` |
| `sentinel:faces:crops` | Stream (`faces`, `MAXLEN ~256`) | AES-GCM (`face-crop-v1`) head crops (`<= 2 s` max age); `XACK` + `XDEL` immediately on read |
| `sentinel:faces:resolved:{cam}:{track}` | String (`EX 5`) | Short-lived cache telling `LiveFaceStage` a track was recently matched (invalidated on box jump or person overlap `IoU > 0.2`) |

### AI Vision WebSocket relay (`/ws/live/{camera_id}`)

Each API worker maintains at most one `redis-transient` subscription per viewed camera and fans out to local sockets using a 2-frame drop-oldest video queue and a 64-entry metadata queue (2 s send timeout). Origin must match `Host` or `streaming.live_allowed_origins`. Sessions re-validate user active status, `token_version`, role, `AuthSession`, and camera ownership every 60 s and close immediately via `session_revocation` hooks on logout, password rotation, or role change. Identity names are resolved only for `owner`/`admin` sockets in `analyst` mode; `guard` (default) and `cinematic` / `viewer` sockets receive `"Known"` / `"New"` labels, and `viewer` sockets on shadow cameras receive skeletons without `stage`, `risk`, or `groups`.

| WebSocket Close Code | Meaning |
|---|---|
| `4000` | Session ended (`exp` or 12 h cap; `t:"s"` warning sent 30 s prior for seamless ticket rollover) |
| `4401` | Missing, expired, invalid, or reused `live` ticket, or session/user revoked |
| `4403` | Disallowed `Origin`, wrong camera/purpose on ticket, or cross-tenant camera |
| `4404` | Camera missing or soft-deleted |
| `4408` | Per-socket 2 s send timeout |
| `4429` | Viewer limit exceeded (`4`/camera, `12`/process, `6`/user) |
| `4503` | Main Redis unavailable (`live` tickets refuse in-memory fallback) |

---

## 5. SQLite WAL schema, migrations 011–013, and deferred `VACUUM`

Sentinel uses SQLite in `WAL` mode with `FOREIGN KEYS=ON`, busy timeout, and deterministic additive migrations recorded in `schema_migrations` (`sentinel/migrations/runner.py`).

### Migration `011` — Dual-owner footage integrity & per-tenant Merkle chains
- Creates `footage_change_requests` and `footage_change_approvals` backing dual-owner approval workflows (`sentinel/footage/`).
- Adds `alerts.evidence_protected_at` (backfilled for `status = 'escalated'`), protecting escalated and incident-linked clips from retention pruning (`sentinel/footage/protection.py`).
- Rebuilds `merkle_audit_blocks` **only** if a legacy global `UNIQUE(sequence_number)` index is present (preserving all existing rows and block hashes while switching to per-tenant `(tenant_id, sequence_number)` uniqueness) and installs `APPEND_ONLY_TRIGGERS` forbidding `UPDATE` or `DELETE` on `merkle_audit_blocks`.

### Migration `012` — Face recognition 3.0 & deferred `VACUUM` flag
- Enables `PRAGMA secure_delete=ON` and creates `maintenance_flags(key, created_at)`, inserting `'vacuum_after_012'`.
- Creates `sites`, `face_settings`, `face_releases`, `known_face_samples`, `face_compliance_records`, `face_subject_requests`, and `face_suppression_templates`, and additively extends `cameras`, `known_faces` (`uq_known_faces_enroll_key`), and `face_recognition_log`.
- Marks pre-3.0 `known_faces` rows `legacy_unverified = 1` and `enrollment_status = 'needs_reenrollment'` (30-day expiry on legacy watchlist rows) and overwrites legacy plaintext 512-d InsightFace `embedding` blobs with `x''`.
- **Deferred `VACUUM` (`sentinel/maintenance.py`):** Because SQLite cannot execute `VACUUM` inside a migration transaction, the `worker` checks `pending_vacuum()` hourly via `vacuum_if_pending()`. It verifies free disk space on the database volume is at least **`2×` the size of `sentinel.db`** (returning `"insufficient_space"` and postponing safely if not), then runs `PRAGMA secure_delete=ON`, `VACUUM`, and `PRAGMA wal_checkpoint(TRUNCATE)` to rewrite free pages and clears `'vacuum_after_012'`. Until completed, `GET /api/system/readiness` annotates the `database` check with `pending vacuum (post-upgrade maintenance runs automatically)`.

### Migration `013` — Early Warning: Physical Events (strictly additive)
Creates 8 new tables with no changes to existing 2.x tables:
- `pattern_camera_settings` (`camera_id` PK, `enabled`, `shadow`, `sensitivity`, `patterns_json`, `weapon_classes_json`, `venue_crowd`, `notice_ack_at`, `notice_ack_user_id`, `notice_version`)
- `pattern_site_settings` (`site_id` PK, `sampling_opt_in`, `sop_json`, `sop_version`)
- `pattern_dpia_documents` (PDF metadata, SHA-256, random non-static storage path)
- `pattern_events` (`source_msg_id` UNIQUE idempotency key, `pattern`, `stage`, `severity`, `score`, `threshold`, `calibrated`, `shadow`, `delayed`, `signals_json`, `features_json`, `group_size`, `effective_fps`, `model`, `scorer_version`, `sop_version`, `escalation_count`; indexed on `(tenant_id, camera_id, created_at)`; **no `bbox`, no `track_id`**)
- `pattern_event_clips` (clips for shadow and timeline-only events, purged at `min(30 days, tenant retention)` unless protected by a footage hold)
- `pattern_feedback` (`UNIQUE(event_id, user_id)`, fixed `label` and `reason_code` enums — no free text)
- `pattern_feature_samples` (opt-in allowlisted scalar samples only, purged at `<= 30` days, on sampling opt-out, or upon calibration approval)
- `pattern_calibrations` (`platt` or `full` weights/bias/scale, `n_events`, `n_pos`, `n_neg`, `model`, `scorer_version`, `status`, `proposed_by`, `approved_by`, `self_approved`)

---

## 6. Storage layout and backup/restore

```text
/mnt/sentinel-data/
  analytics/        sentinel.db (SQLite WAL)
  clips/            <tenant_id>/<camera_id>/ finalized read-only (0440) MP4 clips & thumbnails
  timelapses/       compressed timelapse artifacts (read-only to api)
  faces/            AES-256-GCM (face-media-v1) enrollment & sighting thumbnails + site DPIA PDFs
  models/           detector (.pt/.engine + .sha256 + .provenance.json), face/ (YuNet, SFace), pose/ (RTMPose-t)
  logs/             structured logs, alert-spool/camera-N.jsonl, pattern-spool/camera-N.jsonl (0600)
  backups/          nightly UTC online SQLite + config + secrets snapshots with SHA-256 manifest.json
  exports/          authenticated operator exports
  secrets/          jwt.secret, encryption.key (+ optional encryption.key.previous), key_vault/ (0700)
  redis-secrets/    redis.password, redis-transient.password (0440, 10001:999)
```

Read-only backup verification and offline atomic restore:

```bash
python scripts/restore_backup.py /mnt/sentinel-data/backups/<timestamp>
python scripts/restore_backup.py /path/to/verified/backup \
  --data-dir /mnt/sentinel-data --restore --confirm-services-stopped
```

---

## 7. Sentinel 3.0 API surface

Interactive OpenAPI documentation (`/docs`, `/redoc`, `/openapi.json`) is enabled only when `environment != "production"`. Every response carries `X-API-Version` and `X-Request-ID`. All operational routes require a valid JWT bearer token (with `password_change_required == False`) and enforce tenant isolation (`404` on cross-tenant IDs).

### Camera Bridge & First-Run Onboarding
- `GET /api/camera-bridge/script` (`owner`/`admin`): Download standalone `camera_bridge.py`.
- `POST /api/camera-bridge/discover` (`owner`/`admin`): Query MediaMTX `:9997/v3/paths/list` on validated private/RFC1918, Tailscale CGNAT (`100.64.0.0/10`), or IPv6 ULA (`fc00::/7`) hosts.
- `POST /api/camera-bridge/add` (`owner`/`admin`): Register selected `:8554` RTSP streams with encrypted-at-rest credentials and license-cap enforcement.
- `GET /api/onboarding/status` (`viewer+`), `POST /api/onboarding/step/{1..5}` (`owner`), `POST /api/onboarding/complete` (`owner`), `POST /api/onboarding/reset` (`owner`): Guided 5-step first-run setup state.

### AI Vision Live View, Stream Tickets & Model Trace
- `POST /api/stream/ticket` (`viewer+`): Issue 60 s purpose-bound ticket (`live`, `stream`, `preview`).
- `GET /api/stream/config` (`viewer+`): Live WebSocket path and viewer/FPS limits.
- `GET /api/stream/{camera_id}`, `GET /api/stream/{camera_id}/preview`, `GET /api/stream/{camera_id}/preview/stream`: Ticket-authenticated setup MJPEG and still endpoints from `redis-transient`.
- `WS /ws/live/{camera_id}?ticket=...`: AI Vision binary video + JSON perception/face/pattern/event relay; accepts client `{"t":"mode","mode":...}` and `{"t":"rx","fps":...}` adaptive-quality reports.
- `GET /api/live/preferences`, `PUT /api/live/preferences` (`viewer+`; `analyst` mode restricted to `owner`/`admin`): Per-user overlay mode persistence (`sentinel/api/live.py`).
- `GET /api/inference/trace/{camera_id}` (`viewer+`, `sentinel/api/inference_trace.py`): Cursor-paginated live model trace with role/mode identity redaction and stage availability summary.

### Dual-Owner Footage Integrity & Merkle Audit Chain
- `GET /api/footage/changes` (`viewer+`), `POST /api/footage/changes/{request_id}/approve` (`owner`), `POST /api/footage/changes/{request_id}/reject` (`owner`): Inspect, approve, or stop dual-control change requests (`sentinel/api/footage_changes.py`).
- `GET /api/footage/owners`, `POST /api/footage/owners/{user_id}/promote`, `POST /api/footage/owners/{user_id}/remove` (`owner` only; unconsented owner removal enforces a 7-day stoppable delay).
- `GET /api/audit/chain/verify`, `GET /api/audit/chain/blocks`, `GET /api/audit/chain/proof/{sequence_number}`, `POST /api/audit/chain/watermark/verify` (`viewer+`), `POST /api/audit/chain/seal` (`owner`): Per-tenant cryptographic Merkle audit verification and epoch sealing.
- `GET /api/alerts/{alert_id}/receipt` (`viewer+`): Re-hash local clip file in 1 MiB chunks against its sealed SHA-256 digest.

### Front-Line Face Recognition (`/api/faces`)
- `GET /api/faces/status` (`viewer+`): Signed `faces` GPU heartbeat, model verification, onboarding state, and similarity thresholds (`0.42` recognized, `0.50` watchlist, `unmeasured`).
- `GET /api/faces/onboarding` (`owner`/`admin`), `PUT /api/faces/onboarding/site` (`owner`), `POST /api/faces/onboarding/acknowledge` (`owner`): Site jurisdiction configuration, per-camera gate diagnostics, and `BIOMETRIC_POLICY_TEXT` hash acknowledgement.
- `PATCH /api/faces/cameras/{camera_id}` (`owner`): Audience and per-camera face toggle (restricting changes apply immediately; widening changes create dual-control requests).
- `POST /api/faces/auto-enroll` (`owner`, US sites only, dual-control + attestation), `DELETE /api/faces/auto-enroll` (`owner`/`admin`, immediate).
- `POST /api/faces/releases`, `GET /api/faces/releases`, `POST /api/faces/releases/{release_id}/revoke` (`owner`/`admin`): Signed biometric release roster (`<= 3`-year term, parental verification for minors; revocation immediately erases linked identities and suppression templates).
- `GET /api/faces/identities`, `GET /api/faces/identities/{face_id}/thumbnail`, `POST /api/faces/identities/{face_id}/link`, `PATCH /api/faces/identities/{face_id}`, `POST /api/faces/identities/merge`, `DELETE /api/faces/identities/{face_id}?suppress_release_id=...` (`owner`/`admin`, audited).
- `GET /api/faces/sightings`, `GET /api/faces/sightings/{log_id}/thumbnail` (`owner` only, audited, 30-day retention).

### Early Warning: Physical Events (`/api/patterns`)
- `GET /api/patterns/status` (`viewer+`): Kill switch, `RTMPose-t` CUDA provider & SHA-256, `provenance` (`pending_signoff` / `signed_off`), `CircuitBreaker` state, per-camera policy-resolved pattern states, `inactive_low_fps` reasons, and active calibrations.
- `GET /api/patterns/cameras/{camera_id}/settings`, `PUT /api/patterns/cameras/{camera_id}/settings` (`owner`/`admin`; downgrades and `shadow=true` apply immediately; upgrades checked against jurisdiction policy; all changes notify owners).
- `POST /api/patterns/cameras/{camera_id}/notice-ack` (strict `owner`): Audited employee-monitoring notice acknowledgement.
- `GET /api/patterns/events`, `GET /api/patterns/events/{event_id}`, `GET /api/patterns/events/{event_id}/clip` (`viewer+`; shadow events return `404` for `viewer`).
- `POST /api/patterns/events/{event_id}/feedback` (`owner`/`admin`): Enumerated feedback label and reason code (`owner` overrides `admin` on conflict; ties resolve to `unsure`).
- `GET /api/patterns/sites/{site_id}/sop` (`viewer+`), `PUT /api/patterns/sites/{site_id}/sop` (`owner`/`admin`): Versioned plain-text SOP playbooks (`<= 2048 B` per stage, non-editable safety footer).
- `GET /api/patterns/sites/{site_id}/sampling`, `PUT /api/patterns/sites/{site_id}/sampling` (`owner`/`admin`; EU/EEA/UK requires DPIA on file; turning off purges stored samples).
- `POST /api/patterns/sites/{site_id}/dpia` (strict `owner`, PDF magic check, `<= 10 MB`), `GET /api/patterns/sites/{site_id}/dpia` (`owner`/`admin`, `attachment` + `nosniff`).
- `GET /api/patterns/calibration` (`owner`/`admin`): Per-camera precision, Poisson alert-rate fairness (`z > 2` after 24 camera-hours), noisy-camera suggestions (`precision < 30%` over 7 days, `N >= 10`), and calibration history.
- `POST /api/patterns/calibration/propose` (`owner`/`admin`), `POST /api/patterns/calibration/{id}/approve`, `POST /api/patterns/calibration/{id}/reject`, `POST /api/patterns/calibration/{id}/rollback` (strict `owner`; proposer `!=` approver when 2+ owners exist, else `self_approved=true` and audited).
- `GET /api/patterns/risk/status`, `POST /api/patterns/risk/evaluate`, `POST /api/patterns/risk/eprocess/step` (`owner`/`admin`): Conformal / Laplace / anytime-valid e-process calibration diagnostics.

### Cryptographic Provenance & GPU Runtime Telemetry
- `GET /api/trust/provenance/status`, `GET /api/trust/provenance/public-key`, `POST /api/trust/provenance/verify-clip`, `POST /api/trust/provenance/verify-gop-manifest`, `GET /api/trust/provenance/owner-keys`, `POST /api/trust/provenance/owner-keys`: Ed25519 provenance sealing, GOP manifest verification, and dual-control owner public keys.
- `GET /api/system/gpu/telemetry`, `GET /api/system/gpu/vram-ledger`, `GET /api/system/gpu/voi-scheduler`: NVML governor state, typed VRAM budget ledger, and VoI multi-camera burst scheduler telemetry.

### System Health, Probes & Observability
- Anonymous probes: `GET /api/live` (liveness), `GET /api/health` (compatibility liveness), `GET /api/ready` (Redis + SQLite readiness, HTTP `200`/`503`), `GET /api/system/status`.
- Authenticated diagnostics: `GET /api/system/readiness` (database + `pending_vacuum`, Redis, detector model, GPU CUDA state, `faces` GPU heartbeat, camera heartbeats, `<90%` storage), `GET /api/system/capabilities`, `GET /api/system/info`, `GET /api/system/health`, `GET /api/system/continuity`, `GET /api/system/storage`, `GET /api/system/license`, `GET/POST /api/system/model-recommendation[/apply]`, `GET /api/system/outbound-map`, `GET /api/system/commissioning-report`, `GET /api/system/support-bundle`, and Prometheus `GET /metrics`.
