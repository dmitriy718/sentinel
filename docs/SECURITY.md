# Sentinel 3.0 Security Architecture

Sentinel is a local-first edge video security appliance. Every inference pipeline, biometric gallery, and evidence store runs on-premises without cloud dependencies. This document specifies the technical security controls enforced in Sentinel 3.0.

---

## 1. Deployment Boundary & Container Hardening

### Network Perimeter & Reverse Proxy
- **Loopback API binding:** The FastAPI application (`api`) binds to `127.0.0.1:8000` by default. Production deployments expose traffic solely through the `nginx` TLS reverse proxy on port `8443` inside a trusted site network or VPN. Do not port-forward the API directly to the public Internet.
- **Production introspection lockdown:** Interactive OpenAPI (`/docs`, `/openapi.json`) and ReDoc (`/redoc`) endpoints are disabled when `SENTINEL_ENVIRONMENT=production`.

### Three-Tier Docker Network Isolation
`docker-compose.yml` segments services across three isolated bridge networks so a compromise at the web edge cannot reach internal state or ephemeral video frames:

| Network | `internal` | Attached Services | Security Purpose |
|---|---|---|---|
| `frontend` | `false` | `nginx`, `api` | Terminates TLS and proxies HTTP/WebSocket requests to `api`. `nginx` has **no network route** to `redis`, `redis-transient`, `inference`, `faces`, `worker`, or `watchdog`. |
| `backend` | `false` | `api`, `redis`, `inference`, `faces`, `worker`, `watchdog` | Carries authenticated main-Redis control/event streams, RTSP camera ingest (`inference`), and configured outbound notifications (`worker`). |
| `transient` | **`true`** | `api`, `redis-transient`, `inference`, `faces`, `worker`, `watchdog` | Host-internal air-gapped network with no external gateway. Isolates live AI Vision frames and AES-GCM encrypted head crops on `redis-transient`. |

### Read-Only Root Filesystems & Least Privilege
All runtime containers (`api`, `inference`, `faces`, `worker`, `watchdog`, `redis`, `redis-transient`, `nginx`) enforce:
- `read_only: true` root filesystems with bounded `noexec,nosuid` `tmpfs` mounts (`/tmp`, `/var/cache/nginx`, `/var/run`).
- `cap_drop: [ALL]` and `security_opt: [no-new-privileges:true]`. Only the one-shot `data-init` container (`CHOWN`, `DAC_OVERRIDE`, `FOWNER`) and `nginx` (`NET_BIND_SERVICE`, `CHOWN`, `SETUID`, `SETGID`) receive narrow capabilities.
- Non-root execution (`sentinel` UID/GID `10001:10001` for application services; `999:999` for Redis) and explicit `mem_limit` ceilings (`api` 512 MiB, `worker` 512 MiB, `faces` 1 GiB, `inference` 3 GiB, `redis` 256 MiB, `redis-transient` 96 MiB, `watchdog` 192 MiB, `nginx` 96 MiB).
- Supply-chain pinning: container base images (`python:3.12-slim-bookworm`, `redis:7.4.7-alpine`, `nginx:1.28.2-alpine`) are pinned by SHA-256 digest, and Python dependencies install exclusively with `pip install --require-hashes` against committed `.lock` files.

### Redis Authentication (`requirepass`) & Non-Persistent Transport
- **Generated secret files:** On startup, `data-init` generates 32-byte URL-safe random tokens (`secrets.token_urlsafe(32)`) into `/mnt/sentinel-data/redis-secrets/redis.password` and `redis-transient.password` (`chown 10001:999`, mode `0440`).
- **No command-line or log leakage:** Both Redis instances enforce `requirepass` read from secret volume subpaths (`redis-transient` writes a mode-`0600` `/tmp/redis-transient.conf` on tmpfs so the password never appears in `ps` output or environment variables). `RedisConfig.__repr__` redacts URLs in logs and tracebacks.
- **Zero-disk transient broker:** `redis-transient` runs with `--appendonly no --save "" --maxmemory 64mb --maxmemory-policy allkeys-lru` and bounded pub/sub client buffers. Live frames and head crops are never written to the persistent `redis-data` volume.

---

## 2. Secrets, Credentials & Per-Host License Binding

### Secret Management
- Store JWT secrets, the installation device key (`<secret_dir>/encryption.key`), camera credential keys, and notification provider tokens in `/mnt/sentinel-data/secrets` (`0750`) outside version control.
- Supply bootstrap administrator passwords via interactive prompt or standard input, never CLI arguments.
- Key rotation is supported transparently: keeping the prior device key at `<secret_dir>/encryption.key.previous` allows decryption and HMAC verification of existing records while new writes use the current `encryption.key`.
- Back up `/mnt/sentinel-data/secrets` alongside the SQLite database when disaster recovery of encrypted camera credentials or biometric galleries is required; keep backups encrypted and access-controlled. Note that routine database backups deliberately exclude the biometric key when configured per the public biometric retention policy.

### Per-Host `machine-id` License Binding
`sentinel/license.py` binds commercial licenses to the physical host using offline **Ed25519** signatures:
- **Asymmetric verification:** The licensing private key (`license_sign.key`, mode `0600`) stays exclusively on the offline licensing authority. Appliances ship only with `license_verify.pub`.
- **Signature-first validation:** `validate_license()` verifies the 64-byte Ed25519 signature over canonical sorted JSON *before* inspecting semantic fields (`customer_name`, `device_id`, `expiry_date`, `max_cameras`, `features`, `issued_at`), preventing attacker-controlled payloads from reaching parser branches.
- **Container-stable host binding:** Container hostnames change whenever containers are recreated. `docker-compose.yml` bind-mounts `/etc/machine-id` read-only at `/host/machine-id` (`SENTINEL_HOST_MACHINE_ID_FILE=/host/machine-id`), and `get_device_id()` derives `SHA-256("sentinel-device:" + host_id)[:16].upper()`. Licenses survive container upgrades on the licensed appliance while failing validation (`License does not match this device`) if copied to another host.
- **Graceful expiry degradation:** Expired licenses enter a 7-day grace period with dashboard warnings; after 7 days, outbound notifications disable while local camera recording and evidence preservation continue uninterrupted. Development bypasses apply only when `SENTINEL_ENVIRONMENT=development` is explicitly configured; malformed configs fail closed to production enforcement.

---

## 3. Authentication, Authorization & Tenant Isolation

### Session Lifecycle & Role Boundaries
- **Tokens & sessions:** Short-lived HS256 access tokens (default 15 minutes) pair with revocable, rotated refresh sessions (`AuthSession`, default 7 days). Passwords hash with `bcrypt` (12 rounds). Sign-out, password changes, role changes, and tenant wipes increment `User.token_version`, immediately invalidating outstanding tokens and live sockets.
- **Tenant roles vs. platform administration:** Tenant users hold `owner`, `admin`, or `viewer`. `is_platform_admin` is a separate explicit privilege that **cannot** mutate a tenant's footage, bypass dual-owner quorum, or access tenant biometric workflows.
- **SSO owner protection:** Single Sign-On (`sentinel/api/sso.py`) can only provision `viewer` or `admin` defaults, cannot authenticate into existing `owner` or `is_platform_admin` accounts, and can only be configured by tenant owners. Platform administrators may bootstrap a tenant's first owner only and cannot deactivate an owner when doing so would reduce a multi-owner tenant to a single owner.

### API Scoping & Zero-Disk Pre-Roll Isolation
- **Mandatory `tenant_id` scoping:** Every database query across cameras, sites, zones, profiles, alerts, clips, incidents, face identities/releases/sightings, and Early Warning events/calibrations/DPIAs filters on `user.tenant_id`. Accessing a foreign tenant's resource ID returns `404 Not Found` rather than `403 Forbidden` to prevent cross-tenant ID enumeration.
- **Pre-Roll RAM circular buffer isolation (`sentinel/api/preroll.py`):** In-memory pre-roll buffers reside in a process-wide manager keyed by `camera_id`. Both `GET /api/preroll/telemetry` and `GET /api/preroll/cameras/{camera_id}/extract` resolve `Camera.tenant_id == current_user.tenant_id` before touching buffer memory (returning `404` for unknown or foreign cameras). Pre-roll frames are treated as read-only footage: external mutation endpoints (`push` and `clear`) do not exist, so only Sentinel's in-process capture pipeline can write frames.
- **Protected media delivery:** Clips, thumbnails, face media, and DPIA documents are never served from unauthenticated static roots. Every download route validates `Path.resolve().is_relative_to(tenant_root)` and emits `X-Content-Type-Options: nosniff` and `Cache-Control: no-store` (or `private, no-store`).

### AI Vision Live View (`/ws/live/{camera_id}`)
- Validates browser `Origin` (same-origin or `streaming.live_allowed_origins`) before `websocket.accept()`.
- Redeems a single-use, camera- and purpose-bound `live` ticket via atomic Redis `GETDEL` (refused if Redis is unavailable).
- Re-validates user active status, `tenant_id`, `role`, `token_version`, `AuthSession` validity, and camera ownership every 60 seconds (`live_revalidate_seconds`) and immediately upon auth state changes.
- Enforces viewer concurrency caps per camera (default 4), per process (12), and per user (6), closes at access-token expiry or `live_session_max_hours` (12 h ceiling), and audits both `live.connect` and `live.disconnect`.
- Strips identity PII in the relay (`sentinel/services/live_relay.py`): face packets over Redis carry `identity_id` only; display names are resolved per socket exclusively for `owner`/`admin` sessions in `analyst` mode, and `seen_today` counts are attached exclusively for `owner` sessions in `analyst` mode. On Early Warning shadow cameras, `viewer` sockets receive pose skeletons (`sk`) without `stage`, `risk`, or `groups`.

---

## 4. Dual-Owner Footage Immutability & Privacy-Gate Dual Control

### Read-Only API Separation
Once finalized, camera clips and thumbnails are `chmod 0440` on disk and anchored in the tenant's Merkle audit chain (`footage.sealed`). The `api` service mounts `/mnt/sentinel-data/clips` and `/mnt/sentinel-data/timelapses` **read-only** (Docker volume subpaths with `read_only: true`; `ReadOnlyPaths=/mnt/sentinel-data/clips -/mnt/sentinel-data/timelapses` in `systemd/sentinel-api.service`). Even a compromised API worker cannot overwrite or unlink finalized footage files.

### Dual-Owner Change-Request Quorum (`sentinel/footage/changes.py`)
Destructive footage operations (`retention.decrease`, `recording.disable_clip_saving`, `tenant.wipe_footage`, `incident.delete`, `camera.purge_deleted`, `storage.reclaim_archived`) and coverage-altering operations (`owner.promote`, `owner.remove`, `detect_all.disable`, `zone.*`, `profile.*`, `schedule.*`, `camera.delete`, `motion.update_config`, `hotkey.trigger`) do not execute inline on mutation requests. Instead, they create a `FootageChangeRequest` (`HTTP 202 Accepted`) governed by `evaluate_quorum`:
- **Owner-only authority:** Only active users with `role == "owner"` (`require_footage_owner`) can request, approve (`POST /api/footage/changes/{id}/approve`), or reject (`POST /api/footage/changes/{id}/reject`) footage changes.
- **Two-owner sign-off:** Tenants with `<= 1` active owner require 1 approval; tenants with `>= 2` active owners require **2 distinct active owners**. Pending requests expire after **72 hours**.
- **Mandatory delays:** `retention.decrease` enforces a hard **7-day minimum retention floor** (`7..365` days), allows only one open request per tenant, and waits **7 days after approval** (`execute_after`) before execution, during which any owner can reject it. `owner.remove` executes immediately if the target owner consents, or waits **7 days** after quorum of the remaining owners (with a 7-day re-file cooldown if rejected).
- **Worker re-verification:** File-mutating actions execute only in `sentinel.footage.executor` inside `alert_worker`, which re-evaluates quorum against *currently active* owners at execution time and atomically claims `APPROVED -> EXECUTING` (never auto-retried on crash so wipes cannot run twice). Every state transition is appended to the Merkle audit chain.

### Privacy-Gate Asymmetric Friction & Single-Owner Controls
Biometric scope changes enforce **asymmetric friction**:
- **Restricting privacy is immediate:** Turning face recognition off on a camera, narrowing camera audience to `public_facing` or `residential_private`, disabling automatic enrollment (`DELETE /api/faces/auto-enroll`), revoking a biometric release (`POST /api/faces/releases/{id}/revoke`), turning off Early Warning patterns, lowering sensitivity, or enabling shadow mode applies **immediately** for any `owner` or `admin`, writes an audit record, and notifies tenant owners.
- **Expanding biometric scope requires dual control (`privacy_sensitive=True`):**
  - Actions: `faces.auto_enroll.enable`, `faces.camera.audience` (when widening to `consented_population` or `employee_only`), and `faces.camera.enable`.
  - **Multi-owner tenants (`>= 2` active owners):** Requires **2 distinct active owners**.
  - **Single-owner tenants (`1` active owner):** A single owner cannot unilaterally expand biometric capture immediately. Quorum requires either **(a) seconding approval from an active tenant `admin`**, or **(b) a second confirmation by the owner after a mandatory 24-hour cooling-off period** (`PRIVACY_COOLING_OFF = 24 hours`, upgrading the approval record to `confirmed`).

---

## 5. HKDF Key Hierarchy & AES-GCM Biometric Cryptography

### Purpose-Bound HKDF Derivation (`sentinel/faces/crypto.py`)
Sentinel never shares a cryptographic key across storage and transport hops. From the installation `device_key`, Sentinel derives 32-byte (256-bit) subkeys via **HKDF-SHA256** (`salt = b"sentinel-face-keys"`, `info = purpose.encode("ascii")`), tagging ciphertexts with an 8-character hex key identifier `kid = SHA-256(subkey)[:8]`:

| HKDF Purpose String (`info`) | Primitive | Producer → Consumer | Bound AAD / Signed Fields & Security Role |
|---|---|---|---|
| `face-embedding-v1` | AES-256-GCM | `worker` / `api` → `faces` / `worker` | At-rest encryption of 128-d float32 SFace embeddings in `known_face_samples` (AAD: `tenant_id\|face_id\|sample_id\|model`) and `face_suppression_templates` (AAD: `tenant_id\|suppression\|template_id\|model`). Prevents cross-row, cross-tenant, or cross-model blob swapping. |
| `face-media-v1` | AES-256-GCM | `worker` / `api` → `api` | At-rest encryption of enrollment thumbnails and sighting crops at `<faces_dir>/<tenant_id>/{enroll,log}/*.jpg.enc` (AAD: `tenant_id\|kind\|ref`). |
| `face-crop-v1` | AES-256-GCM | `inference` → `faces` | Ephemeral transport encryption of aligned 112×112 head crops and thumbnails over `redis-transient` stream `sentinel:faces:crops` (AAD: `camera_id\|track_id\|capture_ts\|msg_id`). Dropped if `> 2 s` old and `XDEL`ed immediately after processing. |
| `face-event-v1` | HMAC-SHA256 | `faces` → `worker` | Authenticates signed face event envelopes (`recognized`, `grow_sample`, `enroll_new`) on main Redis stream `sentinel:faces:events` over canonical JSON `{type, msg_id, ts, camera_id, payload}`. |
| `face-job-v1` | AES-256-GCM | `faces` → `worker` | Encrypts biometric payloads (float32 embeddings and JPEG thumbnails) embedded inside `face-event-v1` envelopes (AAD: `camera_id\|msg_id\|ts\|kind`) so main Redis never holds plaintext biometrics. |
| `face-heartbeat-v1` | HMAC-SHA256 | `faces` → `api` / `worker` | Authenticates `sentinel:faces:heartbeat` (30 s TTL), covering `device_id`, `state`, `models_verified`, `loop_tick_at`, and applied `gallery_versions`. |
| `audit-subject-v1` | HMAC-SHA256 | `api` / `worker` → Merkle chain | Derives pseudonymous `subject_ref = HMAC(key, f"{tenant_id}\|{face_id}")[:32]` for `merkle_audit_blocks`, keeping all names and PII out of the immutable hash chain. |
| `pattern-event-v1` | HMAC-SHA256 | `inference` → `worker` | Authenticates Early Warning `pattern` and `pattern_clip` envelopes on dedicated stream `sentinel:patterns`, cryptographically isolated from all face keys. |

### AES-256-GCM Storage & Legacy Plaintext Purge
- **Wire format:** Every encrypted blob is formatted as `v1:<8-hex-kid>:<12-byte-random-nonce><ciphertext><16-byte-GCM-tag>`.
- **Memory-only galleries:** `api` never decrypts embeddings during routine operation (only when re-binding AAD during an owner/admin identity merge or computing a consented nameless mean suppression vector during erasure). Tenant galleries exist in plaintext solely in `sentinel-faces` and `alert_worker` RAM.
- **Migration 012 sanitization:** Upgrading from 2.x executes `PRAGMA secure_delete=ON` and zeroes legacy `known_faces.embedding` blobs (`x''`), scheduling an automatic maintenance `VACUUM` + `PRAGMA wal_checkpoint(TRUNCATE)` (`sentinel/maintenance.py`) once free disk space is `>= 2x` the SQLite file size so zero residual plaintext vector bytes remain on disk.

---

## 6. Signed Redis Envelopes & Transactional Idempotency

Inter-service streams are treated as untrusted transport channels (`sentinel/faces/messages.py`, `sentinel/patterns/messages.py`):
- **No payload tenant trust:** Envelopes carry `camera_id`, a 32-hex `msg_id`, `ts`, `type`, `payload`, and `sig`. `PatternEventPayload` enforces `extra="forbid"`, rejecting any injected `tenant_id`, `bbox`, or `track_id`. The worker resolves `tenant_id` exclusively from the `Camera` row in SQLite (dropping events for deleted cameras) and re-evaluates compliance gates/policies before writing.
- **Face events (`sentinel:faces:events`):** Verified with `face-event-v1` within a **30-second** freshness window and deduplicated via atomic Redis `SET sentinel:faces:seen:face-event-v1:<msg_id> 1 NX EX 120`.
- **Early Warning events (`sentinel:patterns`, `MAXLEN ~ 100,000`):**
  - **Outage spooling:** If Redis is unreachable, `PatternStage` writes unsigned payloads to service-owned mode-`0600` spool files (`logs/pattern-spool/camera-<id>.jsonl`, bounded to 10,000 lines, entries `> 15 min` dropped at drain) and signs them with a fresh `ts` and the original `msg_id` upon drain.
  - **Single-transaction DB idempotency:** The worker verifies `pattern-event-v1` with `max_age=900` s (15-minute `capture_ts` window; events `> 30 s` marked `delayed=true`) and writes the `pattern_events` row (`INSERT ... ON CONFLICT (source_msg_id) DO NOTHING`), `Alert` upsert/escalation, and `AlertNotification` outbox rows inside **one SQLite/PostgreSQL transaction**. `XACK` is sent only after `COMMIT`. Stale or invalidly signed messages are counted, logged, and `XACK`ed immediately so they cannot block consumer-group progress.

---

## 7. DPIA PDF Upload Hardening

For EU/EEA/UK sites, Early Warning requires an uploaded Data Protection Impact Assessment (`sentinel/api/patterns.py`, `sentinel/patterns/storage.py`):
- **Strict owner upload (`POST /api/patterns/sites/{site_id}/dpia`):** Enforces `require_tenant_owner` (`admin`, `viewer`, and `is_platform_admin` receive `403`; foreign `site_id` receives `404`).
- **Size & magic-byte validation:** Reads at most `10 MiB + 1 byte` (`DPIA_MAX_BYTES = 10,485,760`), rejecting larger payloads with `413 Content Too Large`, and checks the leading magic bytes for `%PDF-` (`415 Unsupported Media Type` otherwise), ignoring client-supplied `Content-Type` and filenames.
- **Isolated storage:** Stored outside all static/web directories at `<data_root>/pattern-dpia/<tenant_id>/<32-hex-random>.pdf` (`secrets.token_hex(16)`), directory mode `0700`, created with `O_WRONLY | O_CREAT | O_EXCL` and mode `0600`. The SHA-256 digest, byte size, uploader ID, and timestamp are recorded in `pattern_dpia_documents` and anchored in the Merkle audit chain (`patterns.dpia_uploaded`); if the DB transaction fails, the file is unlinked immediately.
- **Hardened download (`GET /api/patterns/sites/{site_id}/dpia`):** Restricted to same-tenant `owner` or `admin` (`404` cross-tenant), verified via `Path.resolve().is_relative_to(tenant_dpia_root)`, and served with `Content-Disposition: attachment; filename="dpia-site-{site_id}.pdf"`, `X-Content-Type-Options: nosniff`, and `Cache-Control: no-store`. Orphaned DPIA rows/files are purged automatically by daily retention when a site or tenant is deleted.

---

## 8. Model Supply Chain, Network Sources & Support Artifacts

- **Code-pinned model verification & GPU-only runtime:** Inference, `sentinel-faces`, and `PatternStage` never download models at runtime and never run on CPU (`CUDAExecutionProvider` enforced with `session.disable_cpu_ep_fallback=1`). `scripts/download_models.py` streams from allowlisted HTTPS hosts (`github.com`, `download.openmmlab.com`) with hard byte-size caps and verifies code-pinned 64-character SHA-256 digests (`sentinel/inference/recommendation.py`, `sentinel/faces/model_manifest.py`, `sentinel/patterns/manifest.py`). Face and pose runtime loaders verify files directly against code-pinned hashes rather than sidecar files. See [OUTBOUND_DATA.md](OUTBOUND_DATA.md) and [legal/MODEL_PROVENANCE.md](legal/MODEL_PROVENANCE.md).
- **SSRF & outbound protection:** Camera URLs and webhook destinations are untrusted input. Webhook delivery (`sentinel/notifications/webhook.py`) enforces HTTPS public IP validation (blocking loopback, RFC 1918, link-local, and cloud metadata addresses), disables redirects (`follow_redirects=False`), ignores ambient proxy variables (`trust_env=False`), enforces 3 s connect / 10 s total timeouts, redacts URL credentials, and auto-disables endpoints after 10 consecutive failures.
- **Sanitized support bundles:** `GET /api/system/support-bundle` uses a strict JSON allow-list and never includes secrets, logs, database rows, camera credentials, video clips, frames, face crops/embeddings, DPIA PDFs, or license keys.

---

## 9. Vulnerability Reporting

Report suspected security vulnerabilities privately to the Horizon Services security contact configured for your deployment. Never attach live customer footage, biometric media, `sentinel.db` files, or secret directories to an unencrypted support ticket.

*This document specifies engineered security controls in Sentinel 3.0; it is not a claim of formal regulatory certification or an independent penetration test.*
