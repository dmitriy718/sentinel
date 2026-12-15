# Sentinel 3.0 Edge Operations Guide

This guide covers day-to-day operational observability, GPU and circuit-breaker verification, thermal and load-shedding controls, outage disk spools, post-upgrade database maintenance, and edge capacity rules for Sentinel 3.0 appliances.

---

## 1. Readiness Center checks (`GET /api/system/readiness`)

A generic process liveness response (`GET /api/live` or `GET /api/health`) only confirms the FastAPI process is running. **Settings > System** (backed by tenant-scoped `GET /api/system/readiness`) is the authoritative operational readiness checklist. Resolve checks in order:

1. **`database`:** Verifies SQLite WAL connectivity. After upgrading from 2.x (migration `012`), the detail reads `"Database query completed · pending vacuum (post-upgrade maintenance runs automatically)"` until the worker completes the deferred secure `VACUUM` (see §6). `ready` remains `true` while pending.
2. **`redis`:** Verifies authenticated connectivity to persistent main `redis` (`--requirepass`).
3. **`model`:** Confirms the configured YOLO detector (`.engine` or `.pt`) and its `.sha256` and `.provenance.json` records are present and verified.
4. **`gpu`:** Reads `sentinel:inference:status` (30 s TTL). Must show `ready: true` with the detected NVIDIA GPU name and CUDA version. Because **Sentinel never runs AI inference on the CPU**, a missing or unusable GPU reports `gpu_unavailable` and halts inference cleanly while keeping the dashboard and footage accessible.
5. **`faces`:** When `faces.enabled=true` (the 3.0 default), verifies a fresh, HMAC-signed heartbeat (`sentinel:faces:heartbeat`, `face-heartbeat-v1`) from the GPU `faces` service (`state == "ready"`). When switched off via `faces.enabled=false`, reports `ready: true` (`"Face recognition is switched off"`).
6. **`cameras`:** Confirms every enabled camera in the caller's tenant has an active `sentinel:heartbeat:{camera_id}` key (30 s TTL).
7. **`storage`:** Requires less than `90%` disk utilization (`>= 10%` free) on the footage storage volume.

---

## 2. GPU, Face, and Early Warning status diagnostics

### Primary GPU detector (`sentinel:inference:status`)
At startup `sentinel.inference.gpu.require_gpu(0)` verifies `torch.cuda.is_available()`, checks compiled `sm_XX` compute architecture support, and executes a `64×64` CUDA matrix-multiply kernel probe before loading YOLO. Status refreshes every 10 s.

### Face service (`GET /api/faces/status`)
Reports:
- `enabled` (`faces.enabled` kill switch), `models_ready` (`YuNet` + `SFace` pinned SHA-256 artifacts in `<models_dir>/face`), `service` (`"ready"`, `"degraded"`, or `"not_reporting"`), and overall `ready`.
- `onboarding_state` and `auto_enroll` status for the caller's tenant.
- Live crop counters in main Redis hash `sentinel:faces:metrics` (`crops_consumed`, `crops_stale`, `crops_rejected`, `crops_gate_closed`, `nogroup_recreated`, `recognized`, `uncertain`, `novel`, `enroll_proposed`, `events_emitted`).

### Early Warning pose engine & circuit breaker (`GET /api/patterns/status`)
`PatternStage` (`sentinel/patterns/stage.py`) publishes `sentinel:patterns:status` (30 s TTL) and `sentinel:patterns:metrics` (120 s TTL) every ~5 s. `GET /api/patterns/status` merges live GPU telemetry with per-camera jurisdiction policy:

- **Top-level runtime fields:**
  - `kill_switch`: `true` when `patterns.enabled=false`.
  - `inference.running`: `true` only when `RTMPose-t` (`rtmpose-t-body7@a6c2f6a3`) is loaded on `CUDAExecutionProvider` and the pose circuit breaker is not `open`.
  - `inference.provider`: `"CUDAExecutionProvider"` (CPU sessions are rejected at startup).
  - `inference.model_sha256` and `provenance` (`"pending_signoff"` until legal sign-off is recorded for release, or `"signed_off"`).
  - `inference.breaker`: `{"state": "closed|open|half_open", "backoff_s": 30.0, "retry_in_s": ..., "opened": N}`.
  - `inference.last_error`: URL-, credential-, and path-redacted error string.
- **Pose `CircuitBreaker` behavior (`sentinel/patterns/pose.py`):**
  - Trips from `closed` to `open` after **5 ONNX Runtime / CUDA errors within 60 s**.
  - Backoff starts at **30 s** and doubles on consecutive failed probes up to **600 s (10 minutes)**.
  - When `retry_in_s` reaches zero, transitions to `half_open` and allows one pose batch: success resets the breaker to `closed` (`30 s` base backoff); failure doubles backoff and re-opens.
  - While `open`, YOLO object/zone alerts, `LiveFaceStage`, and AI Vision video continue unaffected.
- **Per-camera `inactive_reason` values** (when `inactive_low_fps` is `true`, the pattern never emits events):
  - `not_running` — pose engine unavailable or circuit breaker open.
  - `thermal` — GPU thermal throttle (`throttle` or `pause`) has disabled pose bursts.
  - `load` — main inference loop p95 exceeded `patterns.loop_p95_target_ms` (`120 ms`), shedding bursts first.
  - `budget` — `patterns.max_burst_cameras` or `patterns.pose_budget_per_s` cannot allocate the pattern's `min_fps`.
  - `low_fps` — measured posed frame rate fell below `min_fps`, or `> 50%` of windows abstained due to frame gaps over 10 s.
  - `insufficient_tracks` / `track_churn` — `crowd_convergence` needs `>= 6` tracks settled for `>= 1 s` without high entry/exit churn.

---

## 3. Resource modes, thermal throttling, and burst shedding

### Resource modes (`inference.resource_mode`)

| Mode | Pacing target | Recommended use |
|---|---|---|
| `efficiency` | ~10 FPS (`0.10 s` target loop interval) | Jetson Orin Nano 8 GB, passive/compact enclosures, higher camera density |
| `balanced` | ~20 FPS (`0.05 s` target loop interval) | Default for actively cooled servers, workstations, and Jetson Orin NX / AGX |
| `detail` | ~30 FPS (`0.033 s` target loop interval) | Validated thermal/VRAM headroom and high-motion scenes (`contact_impulse` / `multi_person_rapid_movement` require `>= 12` posed FPS during bursts) |

### Watchdog thermal throttle (`sentinel:control:throttle`)
`sentinel.watchdog.runner` polls GPU temperature every 10 s and publishes `sentinel:control:throttle` (30 s TTL):

| GPU Temp | `sentinel:control:throttle` | Main Inference Effect | `PatternStage` Pose Burst Effect |
|---|---|---|---|
| `<= 80°C` | *(absent / `"normal"`)* | Normal pacing for configured `resource_mode` | Pose bursts allowed within `pose_budget_per_s` and `max_burst_cameras` |
| `> 80°C` | `reduce` | Loop pacing interval multiplied by `1.5×` | Pose bursts still allowed unless main-loop p95 triggers `load` shedding |
| `> 85°C` | `throttle` | Loop pacing interval multiplied by `2.0×` | **All pose bursts shed immediately**; keypoint patterns report `inactive_reason: "thermal"` |
| `> 90°C` | `pause` | `CaptureReader` threads paused; YOLO loop paused (`AI PAUSED – video only`) | **All pose bursts shed** (`inactive_reason: "thermal"`) until GPU cools `<= 90°C` |

`PatternStage` polls `sentinel:control:throttle` every `5 s`. If main Redis is briefly unreachable, `PatternStage` preserves the last known thermal state for `30 s` before assuming `"normal"`.

### Main-loop latency shedding (`patterns.loop_p95_target_ms`)
Even at normal temperatures, `BurstScheduler` protects primary intrusion/safety detection by monitoring main-loop cycle p95:
- **Shed:** If loop p95 stays above `patterns.loop_p95_target_ms` (default `120 ms`) for **10 s**, pose bursts are shed (`shed: true`, `inactive_reason: "load"`).
- **Restore:** Bursts resume only after loop p95 stays below `80%` of target (`96 ms`) for **30 s** (hysteresis prevents oscillation).
- **Preemption:** When `max_burst_cameras` is saturated, higher-priority bursts (`person_down` welfare -> `multi_person_rapid_movement` / `weapon_near_hand` -> `contact_impulse` -> `rapid_approach`) preempt lower-priority cameras (`burst_preemptions` metric).

---

## 4. Continuity ledger and outage disk spools

### Continuity ledger (`GET /api/system/continuity`)
Reports `alert_stream` (`pending`, `dead_letter`, `reachable`), `notifications_pending`, `webhooks_pending`, `webhooks_failed`, and `data_loss_detected` (`true` when `sentinel:alerts:dead-letter` is non-empty). Pattern worker stream health is tracked in Redis hash `sentinel:patterns:worker` (`stream_length`, `pending`, and `counts`).

### Durable disk spools during Redis outages
If persistent `redis` becomes temporarily unreachable, inference never blocks the GPU loop and buffers events to local disk under `<storage.logs_dir>`:

1. **Object/zone alert spool (`logs/alert-spool/camera-<id>.jsonl`):**
   - Capped at **64 MiB** per camera (`_SPOOL_LIMIT_BYTES`).
   - Atomically rotated to `camera-<id>.draining.jsonl` and drained in batches of `256` into `sentinel:alerts` on the camera's 10 s heartbeat once Redis recovers.
   - Deduplicated in `alert_worker` via `alerts.source_event_id` (`UNIQUE`).
2. **Early Warning pattern spool (`logs/pattern-spool/camera-<id>.jsonl`):**
   - Directory mode `0700`, file mode `0600` (`fsync`ed on append), capped at **10,000 lines** per camera (`spool_overflow` counter increments if full).
   - Stores **unsigned** payloads (`{kind, camera_id, payload, spooled_at}`) while preserving the original 32-hex `msg_id` and `capture_ts`.
   - On the next successful publish/drain, entries older than **15 minutes (`900 s`)** are dropped and counted (`spool_dropped_stale`), while valid entries are HMAC-signed with `pattern-event-v1` using a fresh `ts` and pushed to `sentinel:patterns`. Empty spool files are unlinked automatically.
   - `PatternEventPersister` accepts envelopes up to `max_age=900 s`, marks events delayed by `> 30 s` as `delayed=true` (suppressing stale `early_warning` notifications while still delivering `alert`, `critical`, and `welfare` notifications labeled delayed), and deduplicates idempotently in a single SQLite transaction via `ON CONFLICT (source_msg_id) DO NOTHING`.

---

## 5. Notification budgets and retention

- **Hourly notification budgets:** Cap repetitive non-critical outbound notifications per user and channel (default `60/hour`). `critical` alerts and Early Warning `critical` and `welfare` (`person_down`) stages bypass the user's hourly budget, subject to a safety ceiling of **10 budget-bypass notifications per camera-hour**.
- **Storage runway & dual-owner floors:** `GET /api/system/storage` estimates remaining days from a 30-day measured clip window (or configured assumption on new sites) bounded by the smaller of physical free space and tenant quota. Retention enforces a **7-day minimum floor** (`RETENTION_MIN_DAYS`), skips incident-linked and escalated evidence (`alerts.evidence_protected_at`), seals every run into the tenant's Merkle audit chain (`retention.run`), and purges Early Warning shadow/timeline-only clips, feature samples (`<= 30` days), and orphaned DPIA files.

---

## 6. Post-upgrade `pending_vacuum` maintenance

Migration `012` enables `PRAGMA secure_delete=ON`, overwrites legacy pre-3.0 plaintext face embeddings (`embedding = x''`), and sets `maintenance_flags.key = 'vacuum_after_012'`.
- Every hour, `alert_worker` invokes `sentinel.maintenance.vacuum_if_pending()`.
- It checks that free space on the SQLite volume is at least **`2×` the current size of `sentinel.db`**. If free space is below `2×`, it logs `"Deferred VACUUM postponed: less than 2x the database size is free"` and retries next hour without failing readiness.
- Once space is available, it runs `PRAGMA secure_delete=ON`, `VACUUM`, and `PRAGMA wal_checkpoint(TRUNCATE)`, then deletes `'vacuum_after_012'`.

---

## 7. Edge sizing rules

- Keep one shared YOLO detector, one `LiveFaceStage` (`YuNet`), and one `PoseEngine` (`RTMPose-t`, `pose_gpu_mem_limit_mb: 512`) per inference container, plus one `SFace` session in `faces`.
- On 8 GB unified-memory devices (Jetson Orin Nano), keep `inference.batch_size: 1`, `patterns.max_burst_cameras: 1`, `patterns.pose_budget_per_s: 60` (or lower after on-device measurement), and `720p` 15 fps camera streams unless a 60-minute soak test proves thermal and memory headroom.
- If a site does not use Face Recognition or Early Warning, switch them off cleanly via `faces.enabled: false` (and stop the `faces` container) or `patterns.enabled: false` to reclaim GPU VRAM without database changes.
