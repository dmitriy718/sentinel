# Sentinel 2.3 Technical Reference

## Runtime architecture

Sentinel separates orchestration from inference so the control plane remains
small on edge devices:

```text
camera sources -> capture readers -> shared inference runtime -> Redis events
                       |                     |                       |
                       v                     v                       v
                 redis-transient  <-- perception packets        alert worker
                 (frames, live)                 |
                       |                        v
                       +-------------------> FastAPI (live relay, API)
                                                |
                                         React dashboard
```

- **API**: authentication, tenant-scoped configuration, media authorization,
  analytics, system information, and the dashboard.
- **Inference**: one model instance shared across enabled cameras; each camera
  retains separate capture, tracker, profile, zone, recorder, and retry state.
- **Redis**: durable consumer-group event streams, tickets and runtime state.
  Production uses append-only persistence and `noeviction`. It never holds
  video frames.
- **redis-transient**: a separate, non-persistent Redis (no AOF, no RDB
  snapshots, `allkeys-lru`, 64 MB, bounded pub/sub buffers, password from a
  generated secret file, internal network) for live frames, the setup still
  and live demand keys. Nothing depends on it at startup: if it is down, live
  view reports "unavailable" and detection continues.
- **Worker**: consumes alert events through a Redis consumer group, persists
  alerts/outboxes before acknowledgement, periodically reclaims abandoned
  entries, quarantines poison events, and services bounded due deliveries.
- **Watchdog**: monitors process and resource health.
- **SQLite**: durable site configuration and analytics with foreign keys, WAL,
  busy timeout, migrations, and transactional writes.

## Architecture and packaging

Core dependencies are hash-locked in `requirements-core.lock`. Inference is
GPU-only and uses:

- `requirements-inference-amd64.lock` (CUDA 13.0 PyTorch, x86-64)
- `requirements-jetson.lock` (Jetson, on NVIDIA's CUDA PyTorch base)

Linux images install headless OpenCV and omit dashboard/API-only packages from
inference. The Jetson image uses NVIDIA's JetPack 6.1 PyTorch iGPU base, pinned
by digest, and does not replace its CUDA-integrated Torch stack.

`Dockerfile.inference` is the CUDA image for x86-64 hosts with an NVIDIA GPU
(driver 580 or newer); it refuses to build for ARM64. Jetson uses
`Dockerfile.jetson`. Inference verifies the GPU with a real CUDA kernel at
startup and never falls back to the CPU. TensorRT engines are hardware/runtime-specific and must be
generated and validated on their target Jetson.

## Configuration

Configuration priority is:

1. `SENTINEL_*` environment variables
2. explicit constructor values
3. YAML
4. defaults

Nested names use a double underscore, for example:

```text
SENTINEL_DATABASE__URL
SENTINEL_STORAGE__MODELS_DIR
SENTINEL_SECURITY__SECRET_DIR
SENTINEL_INFERENCE__INPUT_SIZE
SENTINEL_INFERENCE__RESOURCE_MODE
```

Legacy single-underscore names are mapped only when unambiguous. Production
sets `SENTINEL_ENVIRONMENT=production`, which enables stricter secret and
license requirements.

## Identity, tenancy, and sessions

Users authenticate with an email address. Password hashes use bcrypt. Short
access tokens and rotated, server-tracked refresh sessions separate normal API
traffic from session continuation. Logout and password changes revoke the
appropriate sessions. Authorization checks include role, platform-admin state,
tenant identity, and ownership of requested records/media.

The explicit bootstrap command reads passwords from a TTY or standard input;
it never accepts a password argument. Re-running it does not reset an existing
account. Bootstrap and administrator-created accounts carry a database-backed
`password_change_required` state. Until the assigned password is replaced,
the ordinary authenticated-user dependency rejects operational API access;
only self identity, logout, policy validation, and password replacement use
the limited authenticated dependency. Migration `010` adds this state and
requires one rotation from existing system platform administrators.

Password replacement validates the shared 12-character/72-byte policy, rejects
reuse, clears the marker, increments token revocation state, revokes every
refresh session, clears cookies, and requires a new login. The dashboard's
route guard is an additional usability layer, not the security boundary.

## Camera sources

Supported source forms:

- Windows DirectShow integer indices such as `0`
- Linux V4L2 device paths such as `/dev/video0`
- Jetson CSI/GStreamer sources after site-specific validation
- RTSP URLs with encrypted-at-rest credentials

Discovery performs bounded probes and returns only usable local devices.
Network source validation rejects loopback, link-local, multicast, unspecified,
and disallowed private targets unless deployment policy explicitly permits the
site network.

## Inference and model lifecycle

`ModelManager` accepts validated artifact names, provisions downloads
explicitly, uses atomic replacement, and stores SHA-256 and provenance
sidecars. Runtime model resolution verifies both records and does not contact
the network.

`recommendation.py` exposes a fixed YOLO11 Nano/Small/Medium/Large/Extra Large
catalog with exact release URLs, artifact sizes, and SHA-256 digests. Its
deterministic policy considers:

- accelerator name and reported memory;
- shared-memory Jetson constraints;
- host architecture and installed memory; and
- enabled-camera count.

The policy selects model, precision, input size, and Efficiency/Balanced/Detail
mode together. Camera-density thresholds preserve decode, tracking, recording,
and thermal headroom instead of spending the entire device budget on one
detector. Jetson 8 GB
starts with Nano or Small depending on camera count.

The recommendation is separate from `capabilities.py`. Detector rank may move a
general profile from `upgrade_available` to `ready`, but specialist profiles
remain `module_required` until their own pipeline/model and any relevant policy
are present.

Selection order:

1. verified `<model>_<precision>.engine`
2. verified portable `<model>.pt`

INT8 requires a calibrated TensorRT engine. FP16 is used only when supported by
the selected artifact and CUDA runtime; otherwise inference falls back safely.

Each camera has one capture reader thread (capped by the licensed camera
count). It reads continuously at the source rate, owns reconnect/backoff and
the 5 s OpenCV open/read timeouts (the Jetson nvv4l2 hardware-decode path is
kept), and stores only the newest frame in a lock-protected `(frame, seq,
capture_ts)` slot. The inference loop takes the newest frame and never infers
the same or a stale frame twice, so latency cannot drift. Input batching is
bounded. Backoff limits repeated camera-open failures.
Pre-roll frames are JPEG-compressed and bounded by both count and bytes; one
writer per camera prevents clip-write storms. FFmpeg H.264 conversion is
optional, invoked only through a resolved executable path, and falls back to
MP4V without losing the clip.

## Live view (AI Vision)

**Video plane.** While a viewer is connected the API keeps
`sentinel:live:{camera}:demand` (and `:demand:1` / `:demand:2` for lower
quality levels) alive on redis-transient with a 5 s expiry, refreshed every
2 s. Only then does the capture reader JPEG-encode raw frames (longest side
≤ 1280, quality 72/55/40 per level) at source fps, capped by
`streaming.live_max_fps` and a global budget (`live_encode_budget_fps`,
default 60 encodes/s shared evenly across cameras). Frames are published on
`sentinel:live:{camera}:v[:level]` as a 16-byte little-endian header
(`seq` u64, `capture_ts` f64) followed by the JPEG. The setup still
`sentinel:frame:{camera}` is refreshed at 5 fps while a setup preview is open
(`sentinel:frame:{camera}:demand`) and at 1 fps otherwise. With no viewers
there is no live encode.

**Perception plane.** After every detector pass the pipeline publishes a JSON
packet (≤ 4 KB) on `sentinel:live:{camera}:m`:

```json
{"t":"p","seq":1234,"ts":1797240000.123,"w":1280,"h":720,"ms":6.1,"fps":11.8,
 "objs":[{"id":3,"c":"person","p":0.91,"b":[x1,y1,x2,y2],"age":14.2,"v":[dx,dy]}],
 "zones":[{"id":2,"hit":[3]}],"focus":[3]}
```

`seq`/`ts` identify the captured frame; `v` is pixels per second from
EMA-smoothed centres in the capture-time domain, capped so a 300 ms
extrapolation moves at most half a box width. Alerts are published as
`{"t":"e","kind":"alert",…}` with the matched track id. The faces service
publishes `{"t":"f",…,"identity_id":…}` packets (never names) and
`{"t":"s","faces":"ok|stale"}` status.

**Relay.** `/ws/live/{camera_id}?ticket=…` (ticket purpose `live`). Each API
process holds one transient subscription per viewed camera and fans out to
its sockets. Per socket: a 2-frame video queue (drop oldest, so backpressure
drops video, never metadata), a 64-packet metadata queue, and one sender with
a 2 s send timeout (close 4408). Packets are rebuilt from a per-type whitelist;
names come from `sentinel.services.live_identity.resolve_identity_names`
only for owner/admin sockets in Analyst mode, others get "Known"/"New". The
browser reports its receive rate every 2 s; the relay lowers JPEG quality,
then fps, to keep the queue at one frame or less.

| Close code | Meaning |
|---|---|
| 4000 | Session ended (access-token expiry or 12 h cap); the browser reconnects. A warning 30 s earlier lets it roll over to a fresh ticket first. |
| 4401 | Ticket invalid or reused, or the user was signed out, deactivated or changed role |
| 4403 | Origin not allowed, ticket for another camera or purpose, or another tenant |
| 4404 | Camera missing or deleted |
| 4408 | Send timeout |
| 4429 | Viewer cap (4 per camera, 12 per process, 6 per user; `streaming.live_*`) |
| 4503 | Runtime broker (main Redis) unavailable |

**Browser.** One canvas per view. Frames wait in a jitter buffer of about the
p95 metadata latency (≤ 200 ms) so the overlay interpolates between packets;
past the newest packet boxes are extrapolated with decaying velocity, drawn
with dashed corners, and dropped after max(300 ms, 2× the packet interval).
With no packet for max(1 s, 2× the interval), or a stale faces heartbeat, the
overlay stops moving, greys out and shows "AI PAUSED – video only". Modes are
Guard (default, saved per user via `/api/live/preferences`), Analyst
(owner/admin) and Cinematic (no names or counts); `prefers-reduced-motion`
forces Guard without animation.

**Metrics** (`/metrics`): `sentinel_live_reader_fps`, `…_reader_drops_total`,
`…_encode_ms`, `…_encoded_frames_total`, `…_reader_frame_age_seconds`,
`sentinel_live_viewers`, `sentinel_live_relay_bytes_total{kind}`,
`sentinel_live_drops_total{kind,reason}`, `sentinel_transient_redis_up`,
`…_memory_bytes`, `…_pubsub_clients`.

Budget: decoding two 720p 15 fps cameras plus live encoding is about one CPU
core, and a viewed camera at full quality is about 0.8 MB/s. JPEG encoding is
not inference; detection remains GPU-only.

## Edge sizing

Do not derive camera capacity from GPU marketing specifications. Benchmark:

- exact source codecs and resolutions
- intended model artifact and input size
- peak simultaneous motion
- clip and notification activity
- shared RAM and storage pressure
- sustained temperatures and configured power mode

For an 8 GB shared-memory device, start with a compact model, batch size 1,
Efficiency or Balanced mode, 720p sources where acceptable, and a small camera
count. Increase only after a sustained soak test. Resource mode adjusts frame
sampling; thermal protection applies the more conservative divisor. Optional
face and natural-language models are disabled until explicitly installed
because they increase storage and memory.

## Data and storage

Runtime data belongs under the configured storage root:

```text
analytics/  SQLite database
clips/      tenant/camera/date evidence
models/     weights, engines, checksums, and provenance records
logs/       structured service logs
backups/    database/config backups
exports/    operator-requested exports
secrets/    generated JWT and encryption material
```

Media is served through authenticated API routes, not a public static clips
directory. Retention and deletion remain tenant-scoped.

## Backup and restore

The watchdog creates one nightly backup set under `backups/<UTC timestamp>`.
SQLite is copied with its online backup API so committed WAL transactions are
included. Each set contains the database when present, the configuration when
present, bounded regular key files from `secrets/`, and a SHA-256
`manifest.json`. Seven sets are retained by default.

Verification is read-only:

```bash
python scripts/restore_backup.py /mnt/sentinel-data/backups/<timestamp>
```

A restore requires API, worker, inference, and watchdog to be stopped:

```bash
python scripts/restore_backup.py /path/to/verified/backup \
  --data-dir /mnt/sentinel-data --restore --confirm-services-stopped
```

The restore rejects absolute, traversing, unlisted, oversized, altered, or
nonregular members and checks SQLite integrity before writing anything. Secret
keys are restored before the database, with atomic replacement and private
permissions; the database is restored last. If a database exists, Sentinel
first writes a timestamped online copy beside the backup sets. Configuration
is retained in the backup for comparison but is never restored automatically.
Models and evidence are intentionally outside these compact nightly sets and
must be protected by the site's offline backup policy.

## Operational endpoints

- `/api/health`: liveness
- `/api/ready`: dependency readiness
- `/api/system/info`: dynamic hardware and version identity
- `/api/system/health`: CPU, memory, disk, GPU, and temperature
- `/api/system/status`: service status
- `/api/system/capabilities`: optional feature availability
- `/api/system/model-recommendation`: detected-hardware detector recommendation
- `/api/system/model-recommendation/apply`: verified install, atomic
  configuration update, audit, and clean inference restart
- `/api/system/storage`: storage estimate
- `/api/system/readiness`: actionable tenant readiness center
- `/api/system/continuity`: queue and delivery continuity ledger
- `/api/system/outbound-map`: sanitized configured outbound categories
- `/api/system/commissioning-report`: installer handoff JSON
- `/api/system/support-bundle`: allow-listed diagnostic ZIP
- `/api/system/license`: license state
- `/api/cameras/{id}/commissioning`: capture and first-frame preflight
  (the live-view check reads the still from redis-transient)
- `/api/stream/ticket`: purpose-bound tickets (`live` is single use)
- `/ws/live/{camera_id}`: AI Vision live view (see "Live view")
- `/api/live/preferences`: per-user overlay mode
- `/api/alerts/{id}/receipt`: local evidence digest verification

OpenAPI is available at `/docs` only outside production. Production sets
`openapi_url`, Swagger, and ReDoc to disabled.
