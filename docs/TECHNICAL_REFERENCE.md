# Sentinel 2.3 Technical Reference

## Runtime architecture

Sentinel separates orchestration from inference so the control plane remains
small on edge devices:

```text
camera sources -> shared inference runtime -> Redis frames/events
                                             |          |
                                             v          v
                                        FastAPI      alert worker
                                             |
                                        React dashboard
```

- **API**: authentication, tenant-scoped configuration, media authorization,
  analytics, system information, and the dashboard.
- **Inference**: one model instance shared across enabled cameras; each camera
  retains separate capture, tracker, profile, zone, recorder, and retry state.
- **Redis**: bounded current-frame data and durable consumer-group event
  streams. Production uses append-only persistence and `noeviction`.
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

Camera capture runs concurrently so one slow source does not block every feed.
Input batching is bounded. Backoff limits repeated camera-open failures.
Pre-roll frames are JPEG-compressed and bounded by both count and bytes; one
writer per camera prevents clip-write storms. FFmpeg H.264 conversion is
optional, invoked only through a resolved executable path, and falls back to
MP4V without losing the clip.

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
- `/api/alerts/{id}/receipt`: local evidence digest verification

OpenAPI is available at `/docs` only outside production. Production sets
`openapi_url`, Swagger, and ReDoc to disabled.
