# Internal System Architecture Notes (Sentinel 3.0)

Sentinel 3.0 separates a portable **Python 3.12** control plane from **GPU-only CUDA inference** and isolates public ingress, durable control state, and high-rate transient video/crop traffic onto separate Docker networks and authenticated Redis brokers. Refer to [`../TECHNICAL_REFERENCE.md`](../TECHNICAL_REFERENCE.md) for full schema and endpoint specifications.

## 1. Runtime images and hardware profiles

| Image / Compose File | Target Platform | Purpose & GPU Requirement |
|---|---|---|
| `Dockerfile` (`sentinel-core`) | `linux/amd64`, `linux/arm64` | Python 3.12 control & durability plane (`data-init`, `api`, `worker`, `watchdog`). Contains zero PyTorch/ORT GPU wheels. |
| `Dockerfile.inference` (`sentinel-inference`) | `linux/amd64` only | Python 3.12 + CUDA 13.0 (`cu130`) PyTorch & `onnxruntime-gpu` wheels. Supports NVIDIA Turing through Blackwell / RTX 50-series on driver `580+` (`runtime: nvidia`). Fails fast at build time on `arm64`. |
| `Dockerfile.jetson` + `docker-compose.jetson.yml` | `linux/arm64` (Jetson Orin) | Python 3.12 venv (`--system-site-packages`) layered over pinned `nvcr.io/nvidia/pytorch:24.12-py3-igpu` for **JetPack 6.1** (L4T 36.4), exposing Tegra `nvhost`/`nvmap` device cgroup rules and `/etc/nv_tegra_release`. |
| `docker-compose.camera.yml` | Host V4L2 overlay | Passes `${SENTINEL_VIDEO_DEVICE:-/dev/video0}` into `api` and `inference`. Used **only** for USB/CSI V4L2 cameras plugged directly into the Sentinel GPU host; IP cameras and Camera Bridge streams need no overlay. |

### GPU-only invariant

Sentinel never falls back to CPU neural execution:

- `YOLO` requires `torch.cuda.is_available()`.
- `YuNet`, `SFace`, and `RTMPose-t` run through `create_cuda_session()` (`sentinel/faces/engine.py`) with `CUDAExecutionProvider` asserted as primary provider (`disable_cpu_ep_fallback=1` for face models; host scalar shape metadata allowed for dynamic-batch `RTMPose-t` while all neural kernels stay on CUDA).
- If CUDA is missing or unhealthy, `api`, stored clips, audit chains, and configuration endpoints remain online while Readiness Center reports `gpu_unavailable`.

## 2. Service topology (`docker-compose.yml`)

All long-running services run `read_only: true`, `no-new-privileges:true`, `cap_drop: [ALL]`, non-root (`uid 10001` for Sentinel Python services, `uid 999` for Redis), and explicit `mem_limit` bounds:

1. **`data-init`**: One-shot root initializer (`cap_add: [CHOWN, DAC_OVERRIDE, FOWNER]`). Creates `/mnt/sentinel-data/{analytics,clips,models,logs,backups,exports,secrets,timelapses,faces,false_positives}` (`10001:10001`, `0750`) and `/mnt/sentinel-data/redis-secrets` (`10001:999`, `0750`), then atomically generates 32-byte URL-safe passwords (`0440`) for `redis.password` and `redis-transient.password` if absent.
2. **`redis`** (`256m` container cap, `192mb` `--maxmemory`, `noeviction`, AOF `everysec`): Durable state broker.
3. **`redis-transient`** (`96m` container cap, `64mb` `--maxmemory`, `allkeys-lru`, `--appendonly no --save ""`, `--client-output-buffer-limit "pubsub 8mb 2mb 10"`): Ephemeral live-frame and encrypted face-crop broker.
4. **`api`** (`scripts/start_api.py`, `512m`): FastAPI control plane, `/ws/live/{camera_id}` WebSocket relay, and inline DB-only approved change executor. Mounts `/mnt/sentinel-data/clips` and `/mnt/sentinel-data/timelapses` **read-only** via Docker Engine 26+ `volume.subpath` so a compromised API worker can never overwrite or unlink video evidence.
5. **`inference`** (`scripts/run_all_pipelines.py`, `3g`, `runtime: nvidia`): Per-camera `CaptureReader` threads (source-rate latest-frame slot), `YOLO` + two-stage `ByteTrack`, `LiveFaceStage` (`YuNet` 2.0 Hz head detection + AES-256-GCM crop emission), and `PatternStage` (`InteractionGate`, `BurstScheduler`, off-loop `PoseWorker` running `RTMPose-t`, One-Euro kinematic features, and signed Early Warning events).
6. **`faces`** (`scripts/run_faces_service.py`, `1g`, `runtime: nvidia`): Dedicated GPU `FacesService` (`sentinel-faces`). Consumes encrypted crops from `redis-transient` (`sentinel:faces:crops`), runs `SFace` 128-d embedding on ORT CUDA, matches against in-memory tenant galleries, publishes live overlay metadata + trace lines, and emits HMAC-signed events to `sentinel:faces:events` on main `redis`. Never writes to SQLite directly; identity names never transit Redis.
7. **`worker`** (`python -m sentinel.alert_worker`, `512m`): Consumes durable alert, face, and pattern streams; persists atomic SQLite transactions + notification outbox dispatches; executes approved dual-owner footage file operations (`sentinel/footage/executor.py`); enforces 7-day-floor tenant retention; and runs hourly maintenance including deferred post-migration SQLite `VACUUM` (`sentinel/maintenance.py`).
8. **`watchdog`** (`python -m sentinel.watchdog.runner`, `192m`): Service health monitoring, stale clip recovery, and self-healing supervision.
9. **`nginx`** (`8443:8443`, `96m`): TLS termination, static web bundle serving, and `/ws/live/` WebSocket proxy forwarding `Host $http_host` for strict Origin validation.

## 3. Three-network Docker Compose isolation

```text
  [ Browser / Operator :8443 ]
               │
               ▼
           ┌───────┐
           │ nginx │  (frontend ONLY — zero route to Redis, GPU, or LAN cameras)
           └───┬───┘
               │ frontend
               ▼
           ┌───────┐
           │  api  │  (bridges frontend + backend + transient; clips/timelapses mounted :ro)
           └─┬───┬─┘
     backend │   │ transient (internal: true — no external routing)
   ┌─────────┴┐ ┌┴────────────────┐
   ▼          │ │                 ▼
┌───────┐     │ │        ┌─────────────────┐
│ redis │     │ │        │ redis-transient │
└───────┘     │ │        └─────────────────┘
   ▲          │ │                 ▲
   │  ┌───────┴─┴────────────────┐│
   ├──┤ inference (CUDA GPU)     ├┤  (backend reaches RTSP/Bridge cameras; transient carries frames/crops)
   ├──┤ faces     (CUDA GPU)     ├┤
   ├──┤ worker    (alert_worker) ├┤
   └──┤ watchdog                 ├┘
      └──────────────────────────┘
```

- **`frontend`**: Connects `nginx` and `api` exclusively. `nginx` cannot open sockets to `redis`, `redis-transient`, `inference`, `faces`, or internal camera networks.
- **`backend`**: Connects `api`, `redis`, `inference`, `faces`, `worker`, and `watchdog`. Non-internal so `inference` can pull RTSP/ONVIF/Camera Bridge streams and `worker` can deliver outbound webhooks/email/Telegram/SMS/WhatsApp when configured.
- **`transient` (`internal: true`)**: Host-internal network with no external gateway. Carries live JPEG frames, setup stills, and encrypted transient face crops through `redis-transient`.

## 4. Dual password-protected Redis brokers

Neither Redis password is ever passed via environment variables:

- **Main `redis` (`SENTINEL_REDIS_URL=redis://redis:6379/0`)**: Authenticates via `/mnt/sentinel-data/redis-secrets/redis.password` (`SENTINEL_REDIS__PASSWORD_FILE`). Holds durable Redis Streams (`sentinel:alerts`, `sentinel:faces:events`, `sentinel:patterns`), single-use WebSocket stream tickets (atomic `GETDEL`), `sentinel:patterns:status` / `sentinel:patterns:metrics`, `sentinel:faces:heartbeat`, `sentinel:inference:trace:*`, and zone/throttle pub/sub channels.
- **Transient `redis-transient` (`SENTINEL_REDIS__TRANSIENT_URL=redis://redis-transient:6379/0`)**: Writes `requirepass` into a `0077`-umask tmpfs file (`/tmp/redis-transient.conf`) from `redis-transient.password` (`SENTINEL_REDIS__TRANSIENT_PASSWORD_FILE`) so the secret never appears in `ps` output. Holds `sentinel:live:{cam}:v[:lvl]`, `sentinel:frame:{cam}`, and `sentinel:faces:crops`. If `redis-transient` fails or evicts keys under memory pressure, Live View degrades to `"Live view unavailable"` and face crops drop, while core YOLO detection, durable alerts, and evidence clip recording continue uninterrupted.

## 5. Hardware-bound licensing (`/etc/machine-id`)

Every container mounts `/etc/machine-id:/host/machine-id:ro` and sets `SENTINEL_HOST_MACHINE_ID_FILE=/host/machine-id`. `sentinel.license.get_device_id()` computes:

```text
SHA-256("sentinel-device:<host_machine_id>")[:16].upper()
```

Because the ID derives solely from the host's `/etc/machine-id` rather than ephemeral container `/etc/machine-id` or container hostnames, `docker compose up -d --force-recreate` and image upgrades preserve the exact 16-character hex Device ID. Licenses are Ed25519-signed payloads verified offline against `/opt/sentinel/config/keys/license_verify.pub` (7-day expiry grace period with UI banner; after grace, recording continues while outbound notifications pause).

## 6. Support invariants

- Every database, media, live-ticket, face-gallery, and pattern operation is strictly role- and tenant-scoped.
- Runtime services **never** download model weights from the internet; `YOLO`, `FACE_MODELS`, and `POSE_MODEL` are verified against code-pinned SHA-256 hashes (or `ModelManager` provenance records for approved custom YOLO weights) at load time.
- Finalized evidence clips are `chmod 0440`, hashed into per-tenant Merkle chains, and protected from modification by the `api` container. Destructive footage operations, retention decreases (7-day floor + 7-day delay), coverage changes, owner changes, and biometric scope expansions require **two-owner dual control** (`/api/footage/changes`).
- Early Warning (`sentinel/patterns/*`) is architecturally isolated from Face Recognition (`sentinel/faces/*`): pattern payloads, `pt` HUD packets, and trace lines contain zero identity IDs, names, embeddings, or persistent track IDs.
- Record real CPU, GPU model, NVIDIA driver / JetPack version, VRAM, RAM, OS, architecture, active models, camera resolutions/FPS, and GPU/SoC temperature in every performance ticket. Never quote a single-camera lab FPS as a universal site guarantee.
