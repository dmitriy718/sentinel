# CLAUDE.md — Sentinel 4.1 Engineering & Agent Reference

Sentinel 4.1 is a local-first AI camera operations, physical-event early warning, and consented face recognition platform running on Python 3.12 and Node.js 22 across Linux x86-64 NVIDIA GPU servers, ARM64 NVIDIA Jetson Orin edge appliances (JetPack 6.1), and CUDA development workstations.

## Non-negotiable architectural invariants

1. **GPU-only inference (never CPU):** Every AI workload — Ultralytics YOLO detection, `YuNet` face detection, `SFace` face embedding, `RTMPose-t` pose estimation, ST-GCN precursors, and E-Net conformal scoring — runs exclusively on an NVIDIA GPU (`torch.cuda` verified by `sentinel.inference.gpu.require_gpu` and ONNX Runtime `CUDAExecutionProvider` verified by `sentinel.faces.engine.create_cuda_session` with CPU fallback disabled). If no usable GPU is available, inference/face stages stay idle and report `gpu_unavailable` or `not_running`; never add a CPU inference fallback.
2. **Strict tenant, role, and ownership boundaries:** Scope every SQL query, Redis key lookup, stream ticket, WebSocket session, and filesystem media path by `tenant_id` using `sentinel/utils/tenant_scope.py` (`tenant_select`, `get_tenant_entity`, `assert_tenant_match`). Roles are `owner`, `admin`, and `viewer` (plus `is_platform_admin`, which is deliberately excluded from tenant footage ownership and required for host-wide telemetry such as `/metrics` and host NVML status). Session revocation propagates across workers via `sentinel/services/session_revocation.py` and terminates active WebSocket and MJPEG streams immediately.
3. **Zero identity linkage in Early Warning (`sentinel/patterns/`, `sentinel/risk/`):** Early Warning evaluates only allowlisted geometric/kinematic scalars (`FEATURE_ALLOWLIST` in `sentinel/patterns/catalog.py`). `sentinel/patterns/` and `sentinel/risk/` must never import `sentinel/faces/`, read `sentinel:faces:resolved:*`, or persist bounding boxes or track IDs (`pattern_events` has no `bbox` or `track_id`; pattern `Alert` rows write `bbox=NULL`; `pattern:*` clips return `403` on face search and are excluded from ReID and NL-search).
4. **Observable physical-event copy discipline:** Operator-facing Early Warning copy, trace lines, notifications, and Early Warning release notes must describe observable physical movement only and never contain banned words (`BANNED_WORDS` in `sentinel/patterns/catalog.py`), raw percentage confidence claims, or unverified accuracy/lead-time claims.
5. **Dual-owner footage & biometric governance (`sentinel/footage/`):** Footage is evidence. The `api` container mounts `clips` and `timelapses` read-only. Destructive or coverage-reducing footage actions, owner promotions/removals, and widening biometric changes (`faces.camera.enable`, `faces.camera.audience`, `faces.auto_enroll.enable`) create `FootageChangeRequest` rows executed only after required owner approvals (`1` for single-owner tenants, `2` when 2+ active owners exist) and statutory/policy cooling-off windows.
6. **Dual-Redis isolation:** Persistent main `redis` (`appendonly yes`, `noeviction`, `--requirepass`) holds durable event streams, tickets, control flags, per-camera face funnel counters, and status keys — **never JPEGs or video frames**. Non-persistent `redis-transient` (`appendonly no`, `save ""`, `allkeys-lru`, 64 MB, `requirepass`) carries live frames (`sentinel:live:*`, `sentinel:frame:*`) and AES-GCM encrypted face crops (`sentinel:faces:crops`). Nothing hard-depends on `redis-transient` at startup; if it is down, live view and face crops degrade gracefully while detection and alerts continue.
7. **Offline-only startup, startup validation & pinned model manifests:** Services never download weights or packages at startup. All models (`ModelManager`, `sentinel/faces/model_manifest.py`, `sentinel/patterns/manifest.py`) are provisioned explicitly via `scripts/download_models.py` and verified against code-pinned sizes and SHA-256 digests before loading. `sentinel/startup_validation.py` runs in API lifespan, fails closed on fatal production misconfigurations, and surfaces structured findings in `/api/ready` and `/api/system/capabilities`.
8. **Truthful capability contract & release gates:** Runtime capability probes live in `sentinel/capabilities.py`. Every documented capability row in `docs/CAPABILITY_MATRIX.md` is bound to a maturity tier (`production_ready`, `hardware_gated`, `experimental`, `contract_only`) and an executable test gate in `sentinel/capability_contract.py`, enforced automatically by `scripts/check_release.py`. Never advertise an un-wired or un-provisioned capability as ready.
9. **Secrets & credential hygiene:** Never pass passwords, tokens, RTSP credentials, or Redis/PostgreSQL URLs with injected passwords on CLI arguments, logs, tracebacks, or support bundles. `RedisConfig` and `DatabaseConfig` inject passwords from secret files (`SENTINEL_REDIS__PASSWORD_FILE`, `SENTINEL_REDIS__TRANSIENT_PASSWORD_FILE`, `SENTINEL_DATABASE__PASSWORD_FILE`), fail loudly in production if a configured secret file is missing/unreadable, and redact `__repr__`. Use `scripts/rotate_secrets.py` for atomic secret and evidence-volume rotation.
10. **Monotonic, additive database migrations:** Schema changes live in `sentinel/migrations/runner.py` (currently monotonic through migration `023`, spanning SQLite WAL with `secure_delete=ON` and PostgreSQL 17 HA). Never rewrite or renumber existing migrations; append new schema versions monotonically. Operations that cannot run inside a transaction (such as post-`012` `VACUUM`) use `maintenance_flags` and execute in `sentinel/maintenance.py`.
11. **Core vs. inference dependency split:** `Dockerfile` (`requirements-core.lock`) must remain lightweight and portable across `linux/amd64` and `linux/arm64` with zero GPU/PyTorch/OpenCV packages. GPU packages live only in `Dockerfile.inference` (`requirements-inference-amd64.lock`, CUDA 13.0 wheel index) and `Dockerfile.jetson` (`requirements-jetson.lock` layered over NVIDIA's `24.12-py3-igpu` base image without replacing vendor Torch/CUDA/TensorRT/NumPy/OpenCV).

## Codebase directory map

```text
sentinel/
  main.py                 FastAPI entry point, lifespan migrations, startup validation, middleware, SPA mount
  config.py               Pydantic Settings loader (SENTINEL_<SECTION>__<KEY> > YAML > defaults)
  version.py              Single source of truth for __version__ and API_VERSION
  capabilities.py         Truthful runtime capability manifest (probed deps, models & active pipelines)
  capability_contract.py  Canonical machine-checkable contract binding docs/CAPABILITY_MATRIX.md to test gates
  startup_validation.py   Pre-traffic cross-setting, secret-file, model & runtime capability validation
  license.py              Ed25519 license validation bound to host /etc/machine-id
  alert_engine.py         Deduplication, severity classification, flood collapse
  alert_worker.py         Durable worker: sentinel:alerts, outbound delivery, face & pattern loops, maintenance
  maintenance.py          Scheduled jobs: deferred VACUUM (vacuum_after_012), heatmaps, retention, footage changes
  api/                    FastAPI routers (cameras, camera_bridge, live, stream, inference_trace, gpu_runtime,
                          faces, patterns, footage_changes, onboarding, audit_chain, provenance, alerts, system, ...)
  gpu_runtime/            Deterministic 8 GB VRAM slot ledger & P2 zeroization (vram_ledger.py),
                          zero-copy GpuTensorBus, contextual bandit VoI router
  inference/              GPU runtime (gpu.py), CaptureReader & live packets (live.py), zero-copy decode
                          (zero_copy_decode.py), live NVENC/WHEP (live_nvenc.py), DetectionPipeline (pipeline.py),
                          ByteTrack (bytetrack.py), CentroidTracker rollback (tracker.py), live model trace (trace.py),
                          ClipRecorder (recorder.py), ModelManager (engine.py), optical tamper forensics
  faces/                  Default-on consent-gated face pipeline: HKDF/AES-GCM/HMAC (crypto.py, messages.py),
                          ORT CUDA sessions (engine.py), YuNet crop stage & main-Redis funnels (live.py),
                          SFace matcher, tiered auto-enroll & FacesService (matching.py, gallery.py, service.py),
                          MiniFASNet-V2 PAD (pad.py), worker persistence & retention (persist.py, worker_loop.py)
  patterns/               Early Warning: catalog & allowlist (catalog.py), pinned RTMPose-t manifest (manifest.py),
                          ORT CUDA PoseEngine & CircuitBreaker worker (pose.py), InteractionGate (gate.py),
                          BurstScheduler (burst.py), One-Euro KeypointHistory (history.py, smoothing.py),
                          kinematic FeatureExtractor (features.py), causal ST-GCN precursors (stgcn.py),
                          scoring/calibration (scoring.py, calibration.py), jurisdiction policy (policy.py),
                          PatternStage & spool (stage.py), signed transport & persistence (messages.py, persist.py)
  risk/                   E-Process conformal risk bounds & E-Net fusion (zero identity linkage)
  footage/                Dual-owner change requests (changes.py, policy.py, actions.py, executor.py, wipe.py)
  compliance/             Biometric jurisdiction rules, camera audience gates, policy text & hash (gate.py, jurisdictions.py)
  provenance/             C2PA 2.1 JUMBF, RFC 3161 TSA, post-quantum ML-DSA-65 & TPM2_Quote attestation
  security/               Per-tenant append-only Merkle audit chain (merkle_audit.py), SEI watermarking, hardware RoT
  services/               Cross-worker session revocation (session_revocation.py), edge VLM triage, NL search, ReID
  utils/                  Tenant scoping (tenant_scope.py), camera URI encryption (camera_source.py), envelope crypto
  migrations/             Monotonic additive migration runner (002 through 023 in runner.py)
  models/                 SQLAlchemy 2.0 async ORM models (camera, alert, face, pattern, footage_change, audit_chain, ...)
  notifications/          Email, Telegram, SMS, WhatsApp, Slack, and HMAC webhook dispatchers
  watchdog/               Process/health monitor, GPU thermal throttle (sentinel:control:throttle), nightly online backups
  web/static/             Built React SPA bundle served by Nginx (container) or FastAPI (native dev)
scripts/
  run_all_pipelines.py    Shared GPU inference runtime (one detector + LiveFaceStage + PatternStage across cameras)
  run_faces_service.py    Dedicated GPU faces service entry point (SFace matching & auto-enroll proposals)
  faces_mem_watcher.py    Host-side rolling-window memory watcher & cgroup limit escalator for faces-1
  camera_bridge.py        Standalone stdlib helper sharing remote Linux V4L2 USB cameras over MediaMTX RTSP
  download_models.py      Explicit offline model provisioner (detector, --face, --pose, --build-engine)
  init_db.py              Idempotent tenant/admin bootstrap (--password-stdin)
  restore_backup.py       Read-only backup verification and offline atomic restore
  rotate_secrets.py       Atomic rotation for Redis passwords, JWT key, device encryption key & evidence volumes
  audit_deployment_surface.py  Static & rendered Docker Compose attack-surface auditor across all overlays
  bump_version.py         Atomic version synchronizer across Python, npm lockfiles, Docker, Compose & docs
  check_release.py        Release gate: version parity, dist assets, deployment audit & capability contract check
  generate_release_manifest.py Deterministic CycloneDX SBOM, SHA256SUMS & Ed25519 release signing
frontend/                 React 19 + TypeScript + Vite 8 + Tailwind CSS dashboard (builds into sentinel/web/static)
web/                      Marketing site package
```

## Container & network topology

`docker-compose.yml` defines three isolated Docker networks (with optional overlays `docker-compose.camera.yml`, `docker-compose.jetson.yml`, and `docker-compose.postgres.yml`):

- **`frontend`:** `nginx` (port `8443`, TLS 1.3) and `api` only. `nginx` has no network route to `redis` or `redis-transient`.
- **`backend`:** `api`, `inference`, `faces`, `worker`, `watchdog`, and persistent `redis` (plus optional `postgres` in `docker-compose.postgres.yml`). Non-internal so `inference` can reach RTSP/bridge cameras and `worker` can deliver outbound notifications.
- **`transient` (`internal: true`):** `api`, `inference`, `faces`, `redis-transient`, and opt-in `mediamtx` (`--profile whep`). Carries raw JPEG live frames, perception/overlay packets, and encrypted face crops with no route outside the host.

`data-init` initializes `/mnt/sentinel-data` directories with UID `10001` (`sentinel`) and generates 32-byte random passwords in `/mnt/sentinel-data/redis-secrets/{redis,redis-transient}.password` (`0440`, group `999`) consumed by `redis` and `redis-transient` without appearing in environment variables.

## Essential development, lint, and test commands

### Python backend (Python 3.12)

```bash
# Static syntax, lint, deployment surface audit, and release/capability contract gate
python -m compileall -q sentinel scripts
python -m ruff check sentinel scripts tests
python scripts/audit_deployment_surface.py --no-docker
python scripts/check_release.py

# Standard unit & integration test suite (no GPU required; CI default)
SENTINEL_ENV=test SENTINEL_REDIS_URL=redis://127.0.0.1:6379/0 \
  python -m pytest -m "not real_model" --cov=sentinel --cov-report=term-missing --cov-fail-under=55

# Targeted fast test run
SENTINEL_ENV=test python -m pytest tests/test_capability_docs_gate.py tests/test_release_gates.py -q

# Real-model CUDA GPU verification (requires NVIDIA GPU + provisioned face & pose models)
# SENTINEL_REQUIRE_REAL_MODEL=1 fails (never skips) if GPU, models, or golden fixtures are missing
SENTINEL_FACE_MODELS_DIR=/mnt/sentinel-data/models/face \
  SENTINEL_REQUIRE_REAL_MODEL=1 \
  python -m pytest -m real_model --noconftest
```

### Dashboard (`frontend/`, Node.js 22)

```bash
cd frontend
npm ci
npm run lint          # eslint .
npm run test:run      # vitest run (includes axe accessibility & overlay math tests)
npm run build         # tsc -b && vite build -> outputs to ../sentinel/web/static
npm audit --audit-level=high
```

### Marketing site (`web/`, Node.js 22) & deployment contracts

```bash
cd web && npm ci && npm run lint && npm test && npm run build && npm audit --audit-level=high
cd ..
shellcheck scripts/*.sh
docker compose config --quiet
docker compose -f docker-compose.yml -f docker-compose.camera.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.jetson.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.postgres.yml config --quiet
```

## Change discipline

- Add regression tests for every bug fix and unit + tenant-isolation + role-matrix tests for every new endpoint or worker path.
- Keep `sentinel/version.py`, `frontend/package.json`, `frontend/package-lock.json`, `web/package.json`, `web/package-lock.json`, Dockerfiles, Compose files, `CITATION.cff`, `CLAUDE.md`, and `docs/CAPABILITY_MATRIX.md` synchronized via `python scripts/bump_version.py <X.Y.Z>` and verified with `python scripts/check_release.py`.
- Keep `sentinel/capability_contract.py` and `docs/CAPABILITY_MATRIX.md` aligned whenever a subsystem's maturity tier or verification gate changes.
- Update `CHANGELOG.md`, `docs/TROUBLESHOOTING_RUNBOOK.md`, and affected operator docs whenever behavior, configuration keys, migrations, or recovery procedures change.
- Never weaken a security gate, compliance policy check, hash verification, or test assertion merely to make a check pass.
