# Changelog

All notable changes to Sentinel by Horizon are documented here.

Format: [Semantic Versioning](https://semver.org/). Dates in YYYY-MM-DD.

---

## [Unreleased]

### Security

- AI Vision live view sockets (`/ws/live/{camera_id}`) are locked down:
  - single-use `live` stream tickets (atomic `GETDEL`), refused while Redis is
    down (no in-memory fallback for live); the existing memory fallback for
    setup tickets now expires with the ticket TTL and is bounded;
  - browser Origin must be same-origin or in `streaming.live_allowed_origins`;
  - the ticket's user, role, token version, session and camera tenant are
    re-checked on connect, every 60 s, and immediately after logout, password,
    role or deactivation changes (in this or another API process);
  - caps of 4 viewers per camera, 12 per API process and 6 sockets per user
    (close code 4429); sessions end at access-token expiry (the browser rolls
    over to a fresh ticket without a gap) and after 12 h at most;
  - connect and disconnect are audited (`live.connect`, `live.disconnect`).
- Video frames never touch the persistent main Redis. Live frames and the
  setup still (`sentinel:frame:{camera}`) live only in the new non-persistent
  `redis-transient` service (no AOF/RDB, LRU, password from a generated secret
  file, read-only, all capabilities dropped, internal network).
- Identity names never transit Redis: face packets carry only an
  `identity_id` and the API resolves names per socket, for owner/admin
  sessions in Analyst mode only. Every packet is rebuilt from a whitelist.
- The WebRTC/WHEP stub was removed (`POST/DELETE /api/stream/{id}/whep`,
  `WebRTCManager` with its synthesized SDP, `streaming.webrtc_*` settings and
  the dashboard WHEP attempt). It never carried media.

- Dependency advisories fixed:
  - PyJWT 2.13.0 → 2.15.0 (13 advisories);
  - urllib3 2.7.0 → 2.8.0;
  - Pillow 12.3.0 → 13.0.0 (12 CVEs);
  - setuptools → 84.2.1;
  - dashboard axios 1.18.1 → 1.22.0, react-router-dom → 7.18.7, plus vite, vitest, postcss, and typescript-eslint;
  - marketing site react-router-dom and toolchain.

  `npm audit` now reports 0 vulnerabilities in both web apps.
- Python 3.10 reached end of life, so images, CI, and locks move to Python 3.12. The Jetson lock is now resolved for 3.12, the Python its NVIDIA base image actually ships.
- Optional capabilities (ALPR, parking, face recognition) no longer report "ready" just because `SENTINEL_ENV` is `development`, `demo`, or `e2e`. Fixture mode exists only inside the test process.

### Fixed

- Live video was about 7.5 fps with 0.27 s gaps and drifting latency, because
  frames were only published from the inference loop and cameras were read
  once per inference cycle. Each camera now has a capture reader thread that
  reads at source rate and keeps only the newest frame, so inference never
  processes a stale frame and live viewers get source-rate video.
- CI was failing on every branch:
  - the backend job could not install the CPU torch wheels (missing PyTorch index, and `--no-deps` like the image build);
  - a dashboard lint error in the alert clip preview;
  - `.env.example` was excluded by `.gitignore`;
  - the camera override duplicated the `video` group.

### Added

- AI Vision live view (Live View grid and expanded view, Dashboard previews):
  - WebSocket video at source fps (binary frames with `seq` and capture time)
    plus one perception packet per detector pass (tracks, scores, boxes,
    velocity, zone hits, focus, GPU time, AI fps) and alert events;
  - a canvas overlay drawn for exactly the frame on screen, with a jitter
    buffer (≈ p95 metadata latency, ≤ 200 ms) so boxes interpolate; dashed
    predicted boxes, capped and decaying extrapolation, and an
    "AI PAUSED – video only" state when detections stop;
  - Guard (default, saved per user), Analyst (owners and administrators) and
    Cinematic modes; lock-on reticles, trails, heading chevron, zone glow,
    face cards ("Known"/"New", names only where permitted), critical-only
    shockwave, HUD with video/AI fps, GPU time sparkline and AI heartbeat,
    and a 5-minute timeline ribbon; reduced motion forces Guard with no
    animation;
  - adaptive quality: JPEG quality drops first (72 → 55 → 40), then fps
    (15 → 10 → 5), from the browser's receive-rate reports;
  - the model trace is linked with the overlay: shared track colors, hover
    highlighting both ways, a "Now watching" strip and stage filters; alert
    and face lines appear instantly.
- `redis-transient` Compose service and `systemd/sentinel-redis-transient.service`
  for native installs; `redis.transient_url`, `redis.transient_password_file`
  and `redis.password_file` settings; `sentinel/utils/transient_redis.py`.
- Live-plane Prometheus metrics: reader fps, reader/queue/backpressure drops,
  encode time, viewers, relay bytes, transient Redis memory and pub/sub
  clients.
- `GET/PUT /api/live/preferences` (overlay mode per user) and a `mode`
  parameter on `GET /api/inference/trace/{camera_id}`.
- First-run camera setup wizard (`/setup`). It asks whether cameras are
  networked or plugged in, and can add cameras shared from another computer
  through the new camera bridge (`scripts/camera_bridge.py`: MediaMTX with
  authenticated RTSP, MJPEG capture, RTSP over TCP).
- Live model trace in Live View: a terminal-style panel beside the expanded
  video that streams what the models actually reported for that camera
  (detector classes, confidences, GPU time, tracker changes, rule decisions,
  suppressed duplicates, alerts). Metadata only, with no pixels or biometric
  data; tenant-scoped `GET /api/inference/trace/{camera_id}`; kept in a capped
  Redis stream that expires one hour after inference stops.

### Changed

- Live View and Dashboard previews use the AI Vision WebSocket player; boxes
  are no longer burned into JPEGs. Setup previews (zone editor, camera setup,
  setup wizard) keep the MJPEG/still path, now read from `redis-transient`
  and refreshed by the capture reader (5 fps while a preview is open, 1 fps
  otherwise).
- `inference.capture_workers` was removed (capture now uses one reader thread
  per licensed camera). New `streaming.live_*` settings replace the
  `streaming.webrtc_*` and `mjpeg_fallback_enabled` keys; old keys are ignored.
- `GET /api/stream/config` now describes the WebSocket live view and its limits.
- Inference is GPU-only. Inference refuses to start on CPU and reports
  `gpu_unavailable` in readiness. The inference image is CUDA 13.0 (cu130) on amd64
  only (NVIDIA driver 580+).

### Face recognition (PR #3)

- On by default (`faces.enabled: true` is the kill switch). Live faces are
  processed only for cameras whose compliance gate is open: onboarding
  acknowledged against the versioned biometric policy, and a site jurisdiction
  and camera audience that allow it. Otherwise the model trace says why it is off
  and what unlocks it.
- GPU-only face engine: YuNet detection and SFace embedding on ONNX Runtime's
  CUDA execution provider, with no CPU fallback (`onnxruntime-gpu==1.32.0`, CUDA
  13).
- New `faces` service (GPU) for identity matching:
  - Crops arrive encrypted over the non-persistent `redis-transient`.
  - Bands: recognized at 0.42 or above with a 0.05 identity margin, and 2 of 3
    frames must agree; uncertain from 0.30 to 0.42; new person below 0.30.
  - Events to the worker are signed and replay-protected. Names never travel
    over Redis.
- Identify and store at consented sites (automatic enrollment):
  - Only on cameras classified "consented population", at US sites, after an
    owner attestation approved under dual control. With a single owner, an admin
    approves, or the owner re-confirms after 24 hours.
  - New faces need 3 sharp, frontal samples at least 1 second apart.
  - New identities are provisional ("auto-enrolled · unverified") and expire
    after 7 days unless linked to a signed release on the roster.
  - Linked identities expire at the earliest of: release end, withdrawal, 90
    days unseen, or 3 years. Sightings are kept 30 days.
  - Per-camera daily cap (default 50).
  - Server-side dedup and an idempotent enrollment key.
  - Optional nameless do-not-re-enroll template, kept only under a written
    release.
- Face API rewritten: onboarding, site, policy acknowledgement, per-camera
  audience and enable, automatic enrollment, release roster (stores a hash of the
  signed document, not the document), identities (link, rename, merge, erase),
  and owner-only sightings.
  - Names and face images are visible to owners and admins only.
  - Every read of identities, images, or sightings is audited.
  - The legacy InsightFace upload API is removed.
- The live model trace shows identity names to owners and admins; everyone else
  sees "a known person".
- Readiness reports the faces service, and "pending vacuum" until the
  post-upgrade VACUUM has run.
- Migration 012 (additive):
  - New tables: face settings, sites, enrollment samples, release roster,
    suppression templates, compliance records, subject requests.
  - Cameras gain `site_id`, `audience`, and `face_recognition_enabled`.
  - Legacy plaintext embeddings are overwritten under `secure_delete`, and a
    deferred VACUUM rewrites the file.
  - Legacy identities become `legacy_unverified`; legacy watchlist rows expire
    in 30 days.
  - **Back up before upgrading:** 2.4.0 cannot read the migrated face tables.

### Security

- The tenant data export is owner-only. It was previously available to any
  signed-in user, including viewers.
- Redis now requires a password (generated secret files, never environment
  variables). nginx can no longer reach Redis (network split).
- Production Compose no longer bind-mounts the host's `sentinel/` and `scripts/`
  over the image, or the host's entire `/dev` into every service. Jetson-only
  host paths moved to `docker-compose.jetson.yml`; they previously broke
  `docker compose up` on x86 servers.

---

## [2.4.0] — 2026-12-13

### Security

- Footage is evidence and is now immutable to users. Only tenant owners can
  change footage; admins, viewers, and platform administrators cannot. With two
  or more owners, a second, different owner must approve every change
  (72-hour expiry). See `docs/releases/2.4.0.md`.
- Pre-roll buffers are read-only: `POST /api/preroll/cameras/{id}/push` and
  `/clear` were removed. Pre-roll reads and telemetry are tenant-scoped.
- `POST /api/trust/sign` (signing arbitrary bytes) was removed because it let
  any user attach the device signature to forged footage. Use
  `POST /api/trust/sign/alert/{alert_id}`, which signs only stored clips whose
  on-disk hash matches the hash recorded at finalization.
- `POST /api/audit/chain/record` was removed; only Sentinel writes the chain.
- SSO can no longer create owners or sign in to existing owner or
  platform-admin accounts, and only owners can configure SSO providers.
- Platform administrators can create only a tenant's first owner and cannot
  deactivate an owner when that would leave a single owner.
- Changes that reduce recording coverage (zones, profiles, schedules, camera
  removal, detect-all off, frame sampling) need owner approval.
- Owners add and remove owners under dual control; removing an owner without
  consent waits 7 days and can be stopped.
- Platform administrators can no longer turn off a tenant's detect-all, and
  demo mode only runs on virtual cameras.
- Docker Compose mounts clip and timelapse storage read-only in the API
  container.
- `GET /api/alerts/{id}/receipt` no longer writes a missing hash on read.
- The audit chain is append-only (database triggers), per-tenant sequence
  numbers fix a failure for every tenant after the first, and verification now
  detects removed blocks at the start or in the middle of the chain.

### Changed

- These endpoints now return `202` with a change request instead of acting
  immediately: `DELETE /api/privacy/delete-all`, `DELETE /api/incidents/{id}`,
  `DELETE /api/cameras/purge/deleted`, `POST /api/s3-archive/reclaim`,
  `POST /api/settings/toggle/clip-saving?enabled=false`, and shortening
  retention via `PUT /api/settings/system` (`status: pending_approval|scheduled`).
- New `/api/footage/changes` list/approve/reject endpoints and a Footage
  Changes card in Settings → System.
- API version is now 2.2.
- Approved changes are executed by the alert worker, which re-checks approvals
  against current owners. The API service has read-only access to clip storage
  (`ReadOnlyPaths` in `sentinel-api.service`).
- Privacy delete-all keeps the tenant audit log and audit chain.
- Platform administrators can re-enable but no longer disable a tenant's clip
  saving.
- Face enrollment images are stored in `/mnt/sentinel-data/faces` instead of
  clip storage.

### Fixed

- Retention is hardened: 7-day minimum (API and enforcement), shorter retention
  takes effect 7 days after approval, escalated and incident-linked clips are
  protected, symlinks and face images are never deleted, a file must be old by
  both its timestamp and its recording-date folder, and every run is recorded
  in the audit chain.
- Finalized clips and thumbnails are made read-only (0440) and their SHA-256 is
  sealed in the audit chain.
- Archived-clip reclaim only deletes files inside the tenant's clip storage.

---

## [2.3.0] — 2026-07-20

### Added

- A searchable, authenticated in-product Knowledge Base directly below
  Settings in the System navigation, with mobile access and deep-linkable
  articles.
- Thirty-five premium guides across Start Here, Monitor, Configure,
  Intelligence, Administration, AI & Hardware, and Troubleshooting.
- Complete documentation of every dashboard route, Settings tab, nested camera
  commissioning/profile/zone workflow, all eleven profile templates, and every
  availability state.
- Responsive visual aids for operating flows, decision trees, comparisons,
  status legends, control maps, tables, and numbered commissioning paths
  without adding heavy bitmap assets or runtime dependencies.
- Detailed FP32, FP16, FP8, and INT8 guidance that distinguishes floating-point
  and integer quantization and clearly labels FP8 as unsupported in Sentinel
  2.3 even when the accelerator has FP8 hardware.
- Printable model/precision guidance and a complete route-to-article index.
- Regression tests for content coverage, unique deep links, search, direct
  article URLs, desktop/mobile navigation, Smart Search filters, and
  mixed-scope settings saves.
- Mandatory first-login password replacement for bootstrap and
  administrator-created accounts that were issued an assigned password.
- A database-backed Settings change guard that keeps the active subsection,
  desktop/mobile dashboard links, and browser unload protected until the user
  saves or explicitly discards the edited values.

### Changed

- Minor version advanced because the Knowledge Base is a backward-compatible
  customer-facing product capability.
- System tuning controls now have explicit label associations for keyboard,
  screen-reader, and test automation access.
- Existing Markdown customer guides identify the in-product library as the
  canonical versioned source and use current Settings names and model guidance.
- Login and session discovery now return an explicit
  `password_change_required` state. Assigned-password sessions are routed to a
  dedicated full-screen security step rather than the operational dashboard.
- The browser password checklist now matches the complete shared server policy:
  12 characters, uppercase, lowercase, number, supported symbol, no
  whitespace, a 72-byte maximum, exact confirmation, and a value different
  from the current password.

### Fixed

- Smart Search date controls now call the dedicated search endpoint and send
  object, camera, inclusive local-day timestamp, and minimum-confidence
  filters instead of displaying nonfunctional date inputs.
- Settings > System now separates tenant retention/timezone updates from
  platform-admin inference updates as required by the backend contract, sends
  only changed fields, and reports inference restart requirements honestly.
- Stale customer documentation that incorrectly described unconditional vendor
  audit emails, old Settings tab names, and manual YOLOv8 selection.
- Settings controls no longer allow silent loss of an edited manual camera,
  channel destination, alert preference, system value, or password form when
  the user switches sections.

### Security

- Knowledge Base content is packaged locally and performs no external content,
  analytics, search, or image request.
- Specialist model, license, policy, biometric, and privacy boundaries remain
  explicit even when the related feature is unavailable.
- Support guidance directs users to sanitized bundles and prohibits sharing
  credentials, unapproved footage, biometrics, plates, or database files.
- Schema migration `010` records whether a user must replace an assigned
  password. Existing system platform administrators rotate once on upgrade;
  new bootstrap and administrator-created users start in the required state.
- The API—not only the React route—blocks assigned-password sessions from
  operational endpoints. Identity, logout, policy validation, and password
  replacement remain available so the account can be activated safely.
- Successful password replacement rejects reuse, clears the required state,
  advances token revocation state, revokes every refresh session, removes
  authentication cookies, and requires a fresh sign-in.

---

## [2.2.0] — 2026-07-20

### Added

- Hardware-aware detector recommendations based on accelerator type, available
  accelerator memory, host architecture, system memory, and enabled-camera
  count.
- A one-click, platform-admin model installation flow in Settings > System
  that provisions an exact allow-listed artifact, verifies its pinned SHA-256
  digest and size, updates the inference configuration atomically, records an
  audit event, and requests a clean inference restart.
- A pinned YOLO11 detector catalog covering Nano, Small, Medium, Large, and
  Extra Large variants without allowing arbitrary download hosts.
- Explicit `Ready`, `Upgrade Available`, `Hardware Limited`, and
  `Module Required` profile-template states.
- Full visibility for all eleven camera profile templates, including honest
  explanations when hardware, policy, or a specialist module prevents use.
- Regression tests for workstation, Jetson, ARM CPU, camera-density,
  authorization, artifact-integrity, and disabled-template behavior.

### Changed

- Sentinel now recommends YOLO11 Extra Large in FP16 Detail mode for the
  validated RTX 5090 Laptop GPU and scales down for denser camera workloads or
  smaller edge devices.
- Camera Setup keeps unavailable capabilities visible in a subdued,
  struck-through presentation rather than hiding them.
- Model readiness now requires the artifact, checksum sidecar, and provenance
  sidecar together.
- Model selection accepts the pinned YOLO11 family while retaining supported
  legacy YOLOv8 configurations.
- Minor version advanced because hardware recommendation, secure provisioning,
  and capability discovery are backward-compatible product capabilities.

### Security

- Recommended model downloads are HTTPS-only, host-allow-listed, bounded,
  streamed to a temporary file, flushed before replacement, and rejected on
  any exact-size or SHA-256 mismatch.
- The recommendation and installation endpoints require platform-admin
  authorization; installation is audit logged.
- A larger general detector never unlocks specialist ALPR, face, weapon,
  smoke/fire, queue, checkout, parking, or loitering claims by implication.

---

## [2.1.0] — 2026-07-20

### Added

- A tenant-scoped Readiness Center with actionable database, Redis, model,
  camera, storage, architecture, and edge-resource checks.
- Camera commissioning after one-click discovery, including source, broker,
  capture-heartbeat, and first-live-frame results without opening the camera a
  second time in the API process.
- Evidence integrity receipts that compare each finalized clip's recorded and
  observed SHA-256 digest.
- Measured storage runway based on the tenant's recent clip sizes and alert
  rate, bounded by both physical free space and tenant quota.
- A continuity ledger for pending stream work, dead letters, notifications,
  and webhook deliveries without exposing payloads.
- A sanitized outbound-data map, commissioning report, and one-click support
  bundle that omit credentials, footage, biometric data, plates, and evidence.
- Efficiency, Balanced, and Detail resource modes. Frame sampling combines the
  selected mode with thermal throttling so edge protection always wins.
- Per-channel notification alert budgets for noncritical events; critical
  alerts bypass the budget.
- Durable webhook outbox delivery, scheduled notification retries, periodic
  Redis pending-entry reclaim, poison-message dead letters, and bounded
  inference outage spooling.
- Complete privacy export coverage across operational, audit, incident,
  notification, webhook, schedule, plate, face, and evidence-inventory records.
- Runtime model provenance records, a repository license, third-party notices,
  and checked-in CI validation for backend, dashboard, marketing, Compose, and
  shell contracts.
- Digest-pinned GitHub Actions, a synchronized-version gate, and AMD64/ARM64
  portable image builds with read-only-root smoke imports in CI.
- Focused regression coverage for the alert worker, evidence finalization,
  model provenance, camera commissioning UI, and hardened delivery behavior.

### Changed

- Minor version advanced because the release adds backward-compatible
  commissioning, continuity, integrity, privacy, and edge-control capabilities.
- The About panel continues to report the current host dynamically rather than
  naming the original Jetson development hardware.
- Core dashboard storage statistics use indexed clip metadata instead of a
  recursive filesystem scan.
- Jetson installs now use an ARM64 hash lock for Sentinel/Ultralytics packages
  while retaining NVIDIA's JetPack-matched Torch, CUDA, TensorRT, NumPy, and
  OpenCV stack.
- Portable AMD64 and ARM64 inference locks use Pillow 12.3.0. Jetson uses
  Pillow 12.3.0, Requests 2.34.2, and Ultralytics 8.4.102.
- Camera/profile setup renders the backend's single capability-filtered
  template contract instead of maintaining dashboard copies.
- User removal is a recoverable deactivation that revokes sessions and
  preserves audits and historical attribution.
- Alert and incident exports are bounded and streamed; timelapse generation,
  retention reconciliation, compression, and false-positive storage now use
  bounded or tenant-scoped operations.

### Fixed

- Reuse of a consumed stream ticket for preview fallback.
- Core-image preview failures caused by attempting OpenCV capture inside the
  API container.
- Demo-mode OpenCV imports, rejected event fields, fabricated production
  health, and cross-tenant demo state.
- Race conditions and unbounded reads in the inference outage spool.
- Access tokens remaining usable after their authentication session was
  revoked.
- Audit failures poisoning a caller's database transaction.
- Negative or unbounded pagination, date windows, privacy exports, CSV
  exports, and timelapse input.
- Cross-tenant false-positive paths and dataset aggregation.
- Stale ready-clip rows after retention removed files.
- Partial or larger FFmpeg outputs replacing original evidence.
- Windows backup-root derivation and ambient executable discovery.
- Notification validation drift and raw provider exception disclosure.
- Generic zone creation bypassing the profile template contract.
- Nullable camera references breaking alert and search responses.
- Per-frame Ultralytics precision deprecation warnings that caused unbounded
  inference log growth; prediction and TensorRT export now use the current
  unified quantization option.
- Native workstation launches returning an API 404 at the documented dashboard
  URL; the packaged SPA is now served directly when Nginx is not present.
- SQLite reconciliation creating and closing an asyncio loop every five
  seconds, which could race aiosqlite worker callbacks and flood edge storage
  with closed-loop tracebacks.
- Native inference remaining stopped after a watchdog memory-recovery request,
  and repeated restart requests during one sustained pressure episode. The
  runtime now replaces itself after a clean shutdown and the watchdog rearms
  only after memory recovers below its hysteresis threshold.
- Backups that copied a live SQLite file without its WAL or offered no
  integrity-checked restore path. Backup sets now use SQLite's online backup
  API, include bounded local key files, carry a SHA-256 manifest, reject
  tampering, and restore the database only after every input is verified.
- Migration timestamps relying on Python's deprecated process-global SQLite
  datetime adapter; textual migration statements now bind explicit UTC ISO
  values.
- Nginx's deprecated HTTP/2 listen syntax and Ultralytics attempting to place
  runtime settings under the read-only inference container home.
- Repository ignore rules that did not independently exclude local virtual
  environments, coverage data, TypeScript build metadata, or Sentinel runtime
  state containing footage and secrets.
- Obsolete cron review and split-test scripts with hard-coded paths, stale test
  counts, automatic repository mutation, and unrestricted third-party CLI
  execution. CI and the documented full-suite commands are now the single
  validation contract.
- Real VPS addresses and root-SSH instructions committed to deployment docs.
- Interactive OpenAPI documentation remaining enabled in production.

### Security and licensing

- Sentinel is declared AGPL-3.0-or-later to remain compatible with the default
  Ultralytics runtime/model license. Closed-source distribution requires
  separately documented compatible commercial rights.
- Model startup now requires both a matching SHA-256 sidecar and a bounded
  provenance record containing artifact, source, acquisition method, license,
  and digest.
- Webhook delivery remains SSRF-validated, redirect-free, signed, timed out,
  sanitized, persisted, and independently retried.
- Production support artifacts contain only allow-listed operational fields.

---

## [2.0.0] — 2026-07-19

### Added

- Rotating refresh-session records with replay rejection, logout revocation,
  and password-change revocation.
- Explicit platform-administrator privilege separated from tenant roles.
- Tenant-scoped audit records for sensitive administrative and configuration
  operations.
- Authenticated, short-lived stream tickets and authorized alert/face media
  routes.
- Encrypted-at-rest camera source credentials with safe redaction.
- Windows DirectShow and Linux V4L2 camera scan, bounded probes, measured
  resolution/FPS, and one-click camera creation.
- Dynamic CPU, GPU, RAM, OS, architecture, and version reporting in About.
- Readiness and optional-capability reporting that distinguishes unavailable
  dependencies from core service failure.
- Durable Redis Streams alert delivery with consumer groups,
  acknowledgement, pending-message recovery, and dead-letter handling.
- One shared inference model across isolated per-camera pipelines.
- Explicit model provisioning with atomic installation and SHA-256 sidecars;
  runtime inference performs no download.
- Compressed byte-bounded clip pre-roll, serialized writers, completion
  callbacks, and safe MP4V fallback when FFmpeg is absent.
- Universal hash-locked core requirements and architecture-specific AMD64 and
  ARM64 inference locks.
- Separate compact core and inference images plus a JetPack 6.1 ARM64 image.
- Camera, migration, session, tenant, media, queue, bootstrap, recorder,
  optional-capability, and form-transport regression coverage.
- Canonical quick start, ARM64/Jetson, security, development, release,
  capability, troubleshooting, support, sales, and release-note documents.

### Changed

- Major version advanced because authentication/session semantics, deployment
  topology, packaging, migrations, and operational contracts changed.
- Core API/worker dependencies are isolated from inference dependencies.
- Linux inference uses headless OpenCV and one bounded runtime process.
- Generic inference supports AMD64 and ARM64 CPU deployment; Jetson retains
  NVIDIA's CUDA-integrated Torch stack rather than replacing it from PyPI.
- Python, Redis, NGINX, and Jetson container bases are pinned; production
  Python installs use hashed locks where portable.
- Containers run non-root with read-only roots, dropped capabilities,
  `no-new-privileges`, bounded tmpfs, persistent Redis AOF, and explicit memory
  ceilings.
- SQLite enables foreign keys, WAL, busy timeout, and transactional migrations.
- Camera capture reads concurrently with bounded workers and exponential retry,
  preventing one slow camera from stalling every source.
- Marketing copy and forms now distinguish implemented, optional, measured,
  and proposal-specific behavior; forms require an explicit HTTPS API target,
  use idempotency keys, and surface client/server/offline failures.
- Provisioning reads passwords from a TTY or stdin, enforces the production
  policy, validates identity fields, and never resets an existing account.
- Deployment scripts validate untrusted fields, avoid credential logging,
  minimize permissions, and fail closed on unsuccessful verification.

### Fixed

- Cross-tenant and cross-role access weaknesses across admin, alerts, cameras,
  profiles, zones, analytics, parking, schedules, incidents, faces, ALPR,
  exports, privacy, settings, and media.
- Refresh tokens remaining reusable after rotation, logout, or password change.
- Weak/device-derived secret behavior and ambiguous production configuration.
- Camera, webhook, and remote-management SSRF paths, redirect behavior,
  unbounded reads, and credential-bearing log messages.
- Destructive startup migrations and partially applied schema upgrades.
- Lost or duplicated alert work caused by ephemeral pub/sub semantics.
- Per-camera model duplication and unbounded frame/clip memory use.
- Camera discovery assuming Linux/Jetson paths on Windows.
- About always claiming NVIDIA Jetson Orin Nano 8GB.
- Inference silently downloading missing model weights.
- Ambient-PATH FFmpeg execution and partial transcode output handling.
- Unpinned and architecture-dependent dependency resolution.
- Misleading generic-container CUDA configuration and duplicate GUI/headless
  OpenCV packages.
- Stale operational documentation with unsafe password-reset commands,
  hard-coded hardware, and unsupported performance/sales claims.

### Security

- Added ownership checks to all customer media and exports.
- Added bounded authentication throttling and normalized authentication errors.
- Hardened cookies/tokens, security headers, proxy trust, path handling, URL
  validation, file permissions, and secret initialization.
- Audits completed with zero known npm vulnerabilities at release validation.

### Edge validation

- Core image measured approximately 89 MB.
- Generic inference image measured approximately 446 MB after removing the
  duplicate GUI OpenCV distribution.
- Core and generic inference images build and smoke-import on AMD64.
- ARM64 dependency resolution and Compose topology validate off-device.
- Jetson CUDA execution is an explicit on-device release gate because NVIDIA's
  iGPU image is ARM64-only.

---

## [1.3.0] — 2026-07-19

### Added

- One-click **Scan for cameras** workflow on the camera management page.
- Discovered camera resolution and frame-rate metadata on Windows and Linux.
- Direct **Add camera** action that supplies the detected source, resolution,
  and FPS without manual device-path entry.
- Dynamic About-panel hardware identity sourced from the current host CPU,
  GPU, memory, operating system, and running API version.
- Backend and frontend coverage for scanned-camera setup.

### Changed

- Manual RTSP, CSI, and device-path entry remains available as a secondary
  **Add manually** action.
- Version bumped to 1.3.0 across the API, dashboard package, and health endpoint.

---

## [1.2.1] — 2026-07-19

### Added

- Native Windows USB camera discovery using DirectShow camera indices.
- Cross-platform capture helpers shared by preview, inference, and batch processing.
- Windows camera-index validation and automated coverage.

### Changed

- Local inference logging now follows the configured Sentinel logs directory.
- Camera setup accepts Windows indices such as `0` as well as Linux paths such as `/dev/video0`.
- Version bumped to 1.2.1 across the API, dashboard package, and health endpoint.

### Fixed

- Missing `fakeredis` backend test dependency.
- Missing Ultralytics and Windows OpenCV runtime dependencies.
- Passlib authentication failures caused by incompatible newer bcrypt releases.
- Stale frontend incident and dashboard test fixtures.
- Authentication interceptor cleanup when a 401 response lacks request metadata.
- Zero-second parking verification timeouts reporting `waiting` instead of `unverified`.

---

## [1.2.0] — 2026-03-15

### Added
- **Scheduled Profiles** — Auto-switch detection profiles by time and day of week (cron-like scheduler)
- **Smart Daily Digest** — Automated summary of alerts, foot traffic, and activity delivered via email/Telegram
- **Heat Map Visualization** — Spatial detection density overlay showing where activity concentrates per camera
- **Queue/Wait Time Detection** — New queue_monitor profile template to alert when checkout lines exceed thresholds
- **Smoke & Fire Detection** — Critical safety alerts for smoke/flame detection via camera (new smoke_fire profile template)
- **After-Hours Timelapse** — Generate compressed timelapses from overnight footage for quick review
- **Incident Timeline / Case Builder** — Group related alerts into investigation incidents with timeline, status tracking, and export
- **License Plate Recognition (ALPR)** — Log plate reads, search by plate number, vehicle-of-interest watch list with instant alerts
- **Natural Language Video Search** — CLIP-based AI search: query video history using plain English (e.g., "person in red jacket at back door")
- New profile templates: Queue Monitor, Smoke & Fire, License Plate Reader
- New zone types: queue_zone, smoke_fire_zone, alpr_zone
- New alert types: smoke_fire, queue_long, plate_read (with severity mappings)
- 6 new frontend pages: Schedules, Digest, Heat Map, Incidents, ALPR, AI Video Search
- 7 new API routers: schedules, digest, heatmap, incidents, alpr, timelapse, nl-search
- Heatmap data accumulation service with Redis-backed grid counters
- Profile scheduler background service (60s polling interval)
- CLIP embedding service for frame indexing and cosine similarity search

### Changed
- Version bumped to 1.2.0 across main.py, package.json, health endpoint
- Sidebar navigation expanded with Intelligence and Operations sections
- Detection pipeline now records person centroids for heatmap and detects smoke/fire classes
- Alert engine severity map expanded with smoke, fire, queue_long, plate_read types
- VALID_ZONE_TYPES expanded with queue_zone, smoke_fire_zone, alpr_zone

---

## [1.1.0] — 2026-03-15

### Added
- Visual camera zone setup wizard with live feed drawing
- Camera profile system for switching between detection modes
- 7 built-in profile templates: Foot Traffic, Restricted Area, Merchandise Watch, Parking, Property Boundary, Anti-Theft, Weapons Scan
- Konva.js canvas with rectangle, polygon, and line drawing tools
- Touch/mobile support for zone drawing (pinch zoom, pan, drag)
- Profile quick-switch from live view
- Unconfigured camera banner prompting zone setup
- Redis pub/sub for real-time zone reload on profile switch
- Extra notification recipients for critical templates (Weapons Scan)
- New zone types: exit_zone, weapons_scan

### Changed
- Zone model now supports profile_id for profile-scoped zones
- Alert FK cascades updated for safe camera/zone deletion
- VALID_ZONE_TYPES moved to shared constants module

---

## [1.0.0] — 2026-03-15

### Summary
First production release of Sentinel by Horizon. Complete premium dashboard redesign, full settings API, smart search, knowledge base, graceful error handling, and automated code review infrastructure.

### Added
- **Sentinel by Horizon branding** — Custom SVG logo (shield with horizon line and surveillance lens), Outfit/DM Sans typography, warm amber accent color scheme, glass morphism cards, noise texture overlays
- **Dashboard home page** — Animated stat cards (people inside, alerts today, cameras online, parking available), 2x2 camera grid with live MJPEG feeds, recent alerts timeline with severity badges
- **Collapsible sidebar navigation** — Sectioned nav (Overview, Intelligence, Operations, System), camera status dots with online count, Horizon Services footer
- **Mobile bottom tab bar** — Responsive navigation for mobile viewports
- **Smart Search page** — Filter past detections by object type, camera, date range, confidence threshold; thumbnail grid with detail panel
- **Enhanced Live View** — Expandable full-screen camera mode, hover-to-expand overlay, camera selector strip, responsive grid layout
- **Enhanced Analytics** — 7x24 traffic heatmap, system health gauges with warning states, people count stat cards
- **Redesigned Alerts** — Severity color bars, camera name resolution, split-panel with video playback, bulk severity/camera filtering
- **Redesigned Parking** — Stat cards with icons, visual lot map with hover animations, status legend
- **Redesigned Login** — Grid background, radial glow, password visibility toggle, loading spinner, Horizon branding
- **Settings API** (`/api/settings/`) — Full CRUD for notification prefs (email SMTP, Telegram, Twilio SMS, WhatsApp), system config (confidence, model, precision, retention), pipeline toggles, read-only account info
- **Settings page (4 tabs)** — Cameras, Notifications (expandable channel cards with test buttons), System (AI inference controls, storage), Account (protected fields with Horizon Services contact)
- **Search API** (`/api/search/`) — Date range, confidence, class, camera, severity filtering with pagination
- **Password change with validation** — Live requirement checklist (12+ chars, uppercase, number, symbol) with red X / green check indicators
- **Granular notification preferences** — Users choose which notification types to receive (security alerts by severity, system events, camera status, account changes)
- **Audit trail notifications** — SMTP emails on any dashboard settings change to customer contact and support@horizonsvc.com
- **Global error handler middleware** — Catches all unhandled exceptions, logs full context, sends error notifications, returns safe 500 response
- **Error notification system** — Critical errors emailed to both customer and Horizon support with full stack traces and context
- **Automated code review cron** — 3x daily (06:00, 14:00, 22:00) agent-driven codebase reviews, output to `CODEREVIEWS/MMDDYY_##.md`
- **Log sweep cron** — Every 15 minutes, checks logs for errors/warnings, reports anomalies
- **CLAUDE.md** — Development standards and housekeeping rules
- **Customer knowledge base** (`docs/knowledge-base/`) — Feature guides, troubleshooting, FAQ
- **Internal support manual** (`docs/internal/`) — Horizon staff troubleshooting runbook
- **Skeleton loading states** — All pages show animated skeletons while data loads
- **Count-up animations** — Stat cards animate values on load and update
- **UI component library** — Card, Badge, StatusDot, Skeleton, StatCard, Logo components
- **Path aliases** — `@/` imports configured in tsconfig and vite

### Changed
- Default route changed from LiveView (`/`) to Dashboard home (`/`)
- LiveView moved to `/live`
- Navigation restructured from top bar to collapsible sidebar
- Color scheme changed from generic blue (#3b82f6) to amber/gold (#f59e0b)
- Font stack changed from system fonts to Outfit (display) + DM Sans (body)
- `system.health()` API client renamed to `systemApi.health()` to avoid naming conflicts
- Settings page completely rewritten from single-section to 4-tab layout

### Fixed
- Camera type name conflict in Search.tsx (renamed import to CameraType)
- Unused import warnings in all page files

---

## [0.1.0] — 2026-03-14

### Summary
Initial functional prototype. Core surveillance pipeline, basic dashboard, authentication, alert system, parking detection, and notification dispatch.

### Added
- FastAPI backend with JWT authentication (device-derived secrets)
- YOLOv8 inference pipeline on TensorRT (FP16)
- MJPEG live streaming via NGINX
- Alert detection, deduplication, and clip recording
- People counting (entry/exit/occupancy)
- Parking spot detection with multi-frame verification
- Zone-based detection with polygon regions
- Notification dispatch (email, SMS, Telegram, WhatsApp) via Celery
- Basic React dashboard (LiveView, Alerts, Analytics, Parking, Settings)
- ROI Calculator page
- Admin API for tenant/user management
- Rate-limited login endpoint
- Privacy zone masking
- System health monitoring (CPU, memory, disk, GPU temp)
- Automated backup and clip retention
- 127 backend tests
