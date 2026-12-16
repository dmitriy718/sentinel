# Sentinel 3.0.0 Phoenix Review Report (Drill #1 & Drill #2)

Generated on branch `feat/panel-top3-advances` (PR `#7`, built on Drill #1 commit `0fc0bf7` and hardened across Phoenix Drill #2 triple-sweep 250%-depth remediation).

---

## 1. Executive Outcome

- **Deploy-ready:** **Yes** — container images (`Dockerfile`), systemd units (`systemd/*`), base/camera/Jetson compose manifests (`docker-compose.yml`, `docker-compose.jetson.yml`), Nginx reverse proxy (`nginx/sentinel.conf`), and VPS marketing configs (`deploy/vps-marketing/*`) validate and run cleanly.
- **Production-ready:** **Yes (`PRODUCTION READY`)** — backend, crypto provenance, dual-owner footage governance, GPU-only inference (`CUDAExecutionProvider`), live RTX 5060 multi-container stack, SPA (`frontend/`), and marketing bundle (`web/`) pass static checks, builds, and automated unit, adversarial, and CUDA tests.
- **Ready for large-scale public marketing:** **Qualified — Not Yet (`PRODUCTION READY`, not `PRODUCTION AND LARGE-SCALE LAUNCH READY`)** — core software, marketing site validation, CSRF/XSS/CSP hardening, and live stack verification are complete, but unattended mass-market commercial launch remains gated on four external/operational items in §9 (`A9` CodeRabbit MCP re-authentication, `A10` GitHub repository security scanning enablement, operator sign-off on model provenance checksums, and a 100h+ continuous multi-camera negative soak).

---

## 2. Application Map

- **Main applications:**
  - `sentinel/main.py` — FastAPI REST + WebSocket API server (`sentinel-core:3.0.0`, torch-free runtime verified via blocked-import check).
  - `frontend/` — Operator SPA built with React/TypeScript/Vite and compiled into `sentinel/web/static/` (`26` Vitest files, `162` tests).
  - `web/` — Public marketing site (`sentinel-web@3.0.0`, `6` Vitest files, `37` tests, built into `web/dist/`).
- **Main services:**
  - `api` (`scripts/start_api.py` / `sentinel/main.py`) — Auth, SSO, RBAC, camera CRUD, live tickets, footage governance, provenance APIs, metrics.
  - `inference` (`scripts/run_all_pipelines.py`) — GPU-only YOLO, Early Warning RTMPose-t + ByteTrack, E-Process conformal risk (`sentinel/inference/pipeline.py`), VoI router, GPU tensor bus (`sentinel/gpu_runtime/tensor_bus.py`), lossless GOP forensics (`sentinel/provenance/gop_ring.py`), and pattern stage (`sentinel/patterns/stage.py`).
  - `faces` (`sentinel/faces/service.py`) — GPU YuNet + SFace face detection/embedding & identity enrollment.
  - `worker` (`sentinel/alert_worker.py`, `sentinel/maintenance.py`, `sentinel/footage/executor.py`) — Alert processing, dual-owner footage execution, scheduled DB maintenance, S3 archive worker.
  - `watchdog` (`sentinel/watchdog/runner.py`, `sentinel/watchdog/recovery.py`) — Pipeline health supervision and recovery.
  - `nginx` (`nginx/sentinel.conf`) — TLS termination (`:8443`), security headers, API/WebSocket reverse proxy, static SPA serving.
- **Data stores:**
  - Relational DB (`sentinel/models/*`, SQLite/WAL or PostgreSQL via SQLAlchemy async + Alembic/custom migrations in `sentinel/migrations/runner.py`).
  - Main Redis (`redis:7.4.7-alpine`, password-authenticated, isolated network).
  - Transient Redis (`redis-transient:7.4.7-alpine`, frames, live trace, inference status, stream tickets).
  - Local filesystem + optional S3 object archive (`sentinel/storage/s3_archiver.py`).
- **External dependencies:**
  - NVIDIA CUDA 13 runtime + `onnxruntime-gpu` + PyTorch `2.14.1+cu130` (GPU containers only; zero CPU inference fallback).
  - Optional IdP (OIDC / SAML2 via `sentinel/auth/sso.py`), S3-compatible object storage, SMTP/webhook targets, Home Assistant (`sentinel/services/ha_bridge.py`).
- **Major user workflows:**
  - First-run camera wizard (networked/camera-bridge vs local USB/CSI, consent configuration, GPU verification).
  - Live AI Vision stream (`AIVisionPlayer.tsx`, single-use WS tickets, overlaid detections, pose/pattern trails, face locks, linked trace panel).
  - People & face enrollment (`People.tsx`, consented auto-enrollment and sighting history).
  - Footage dual-control governance (`PendingFootageChanges.tsx`, `sentinel/footage/changes.py`, Ed25519 owner approval quorum, legal hold protection, Merkle epoch sealing).
  - Early Warning patterns, ALPR, NL search, Zone/Profile editors, and owner admin user management (`Settings.tsx`).
- **Deployment architecture:**
  - Core images (`sentinel-core:3.0.0`) run on amd64 or arm64 without PyTorch/CUDA; GPU inference images (`sentinel-inference:3.0.0`) target CUDA-capable amd64 hosts or Jetson Orin via `docker-compose.jetson.yml`.

---

## 3. Sweep-One Results

- **Areas reviewed:** Architecture consistency, DB session/lifecycle integrity, GPU pipeline initialization, plugin multi-tenant isolation, simulator/virtual camera isolation, storage path handling, release version synchronization.
- **Important findings:**
  - `sentinel/faces/service.py` imported `configure_gpu_vram_ledger` from a nonexistent `sentinel.gpu_runtime.vram_ledger` path (actual module: `sentinel.inference.gpu`).
  - `sentinel/inference/trace.py` `emit()` conflicted when callers passed `stage=...` as keyword alongside positional `stage` (`TypeError: got multiple values for argument 'stage'`).
  - `scripts/run_all_pipelines.py` did not initialize or attach `gop_forensics` onto `runtime.pipeline`.
  - `sentinel/plugins/registry.py` checked tenant VRAM budget (`MAX_TENANT_PLUGIN_VRAM_MB = 256`) with key prefix `tenant:{id}:{pid}` instead of matching `state.tenant_id == tid_int`, allowing per-tenant VRAM cap bypass across plugins.
  - `sentinel/footage/changes.py` `_record_approval` flushed signature rows outside a savepoint, leaving dangling approval rows on `403` signature rejection; `ACTIONS` lacked `acoustic.update_config`.
  - `sentinel/api/simulator.py` allowed simulating over physical `usb`/`csi`/physical `rtsp` cameras; `sentinel/api/cameras.py` rejected `"simulator"` source types (`virtual://` / `sim://`).
  - `sentinel/api/system.py` lacked Redis fallback (`sentinel:inference:status`) when API runs in a torch-free container, lacked `trtexec` availability check (`503`), and failed on non-existent leaf storage directories.
  - `sentinel/inference/bytetrack.py` ran ~2.00ms p95 at 40 tracks under suite CPU load due to per-box generator unpacking, dict-based Union-Find, and invoking `optimal_assignment` on trivial `1x1` connected components.
- **Fixes implemented:**
  - Fixed `configure_gpu_vram_ledger` import in `sentinel/faces/service.py` and made `stage, message` positional-only (`/`) in `sentinel/inference/trace.py`.
  - Added `_init_gop_forensics()` in `scripts/run_all_pipelines.py` and wired `gop_forensics` onto `runtime.pipeline`.
  - Fixed `PluginRegistry` VRAM accounting to filter by `state.tenant_id == tid_int`.
  - Wrapped `_record_approval` in `async with session.begin_nested():`, added `acoustic.update_config` & `s3.update_config` coverage ops in `sentinel/footage/{actions,changes,coverage}.py`, and refined `_purge_cameras` legal-hold reporting.
  - Added `"simulator"` source type validation (`_SIM_URI_RE`) and `409` physical-camera protection in `simulator.py`.
  - Added `sentinel:inference:status` Redis fallback, `shutil.which("trtexec")` check, parent-walk disk probe in `system.py`, `cv2` guard in `nl_search.py`, and safe `clips_dir.parent / "exports"` fallback in `analytics.py`.
  - Optimized `ByteTracker` (`connected_components` list union-find, `1x1` fast-path in `_match`, vectorized track box conversion), cutting 40-track p95 from `2.004 ms` to `1.081 ms`.
- **Tests added:** `tests/test_phoenix_drill2_core_crypto_adversarial.py` and updated `tests/{test_phoenix_drill1_core,test_simulator_api,test_nl_search_api,test_active_learning,test_false_positives}.py`.
- **Validation performed:** Clean live `sentinel-e2e` container logs (`NO_CONTAINER_ERRORS`), live `/api/system/info` reporting `NVIDIA GeForce RTX 5060 Laptop GPU`, and `test_bytetrack.py` (`89 passed in 0.29s`).

---

## 4. Sweep-Two Results

- **Threats and failure modes reviewed:** Tenant IDOR, privilege escalation via admin/owner management and SSO auto-linking, SAML assertion wrapping / SSRF / secret fallback downgrade, key-rotation takeover, footage coverage bypass via acoustic/hotkey/profile/zone/S3 controls, unauthenticated Prometheus/telemetry exposure, long-lived MJPEG zombie streams, non-atomic stream ticket reuse.
- **Security and reliability findings:**
  - `POST /api/provenance/owner-keys` and `DELETE /api/provenance/owner-keys/{key_id}` lacked authorization from an existing active owner key once keys were registered.
  - `POST /api/admin/users` (and missing `PATCH`) restricted tenant owners unfairly or risked platform-admin / second-owner privilege escalation if improperly guarded.
  - `sentinel/api/auth.py` `/api/auth/refresh` did not gate invalid/missing JWTs behind IP `auth_limiter` before per-session checks; `sentinel/api/sso.py` needed `set_auth_cookies` on callback; `sentinel/auth/sso.py` lacked SSRF validation, strict SAML attribute allowlisting (`_SAML_EMAIL_ATTRIBUTES`), `html.escape` on metadata, fail-closed `gAAAA` decryption, `redirect_uri` verification on state consume, `email_verified` enforcement, and admin auto-link blocking.
  - `sentinel/api/mesh.py` accessed process-global orchestrator instead of per-tenant orchestrator and leaked cross-tenant node failures.
  - `sentinel/api/audit_chain.py` lacked strict owner check on `/seal`, cryptographic `verify_epoch_seal` status on `/proof`, and manifest tenant/camera ownership checks on `/watermark/verify`.
  - `sentinel/api/zones.py` & `profiles.py` allowed self-intersecting bowtie polygons, could miscount overlapping exclusion areas or `PATTERN_ZONE_TYPES`, and skipped zone reload publication.
  - `sentinel/api/stream.py` allowed ticket reuse on `live`/`stream` types and had unbounded MJPEG streaming without periodic camera/session revocation checks.
  - `sentinel/api/{acoustic,hotkeys,s3_archive}.py` had coverage-bypass paths (missing `gate_coverage_change`, missing `s3_archive` retention floor `7..365`, unredacted `local_path`, missing hotkey TOCTOU checks).
  - `/metrics` and `/api/metrics/grafana-dashboard` lacked owner/admin auth deps.
- **Hardening implemented:**
  - Added `_require_existing_key_authorization` & `compute_owner_key_action_digest` in `provenance.py`.
  - Added `_require_platform_or_tenant_owner`, `UserUpdate` (`PATCH /api/admin/users/{user_id}`), and strict role-elevation checks in `admin.py`; added `--role owner|admin` in `scripts/init_db.py`.
  - Hardened `auth.py`, `deps.py`, `api/sso.py`, `auth/sso.py`, `mesh.py`, `audit_chain.py`, `metrics.py`, `rules.py`, `cellular.py`, `motion_proposal.py`, `alpr.py` (added `/reads/{read_id}/thumbnail` with `resolve_tenant_clip_path`), `acoustic.py`, `hotkeys.py`, `s3_archive.py`, `zones.py`, `profiles.py`, `schedules.py`, and `stream.py` (atomic `GETDEL`, `_MJPEG_MAX_DURATION_S = 300.0`, `_MJPEG_RECHECK_INTERVAL_S = 15.0`).
- **Adversarial tests performed:** `tests/test_phoenix_drill2_api_idor_fuzz.py`, `tests/test_phoenix_drill2_core_crypto_adversarial.py`, updated `tests/{test_footage_integrity,test_provenance_rot_and_quorum,test_phoenix_drill1_security_api,test_s3_archive_api}.py`.
- **Validation performed:** Unauthenticated `http://127.0.0.1:8000/metrics` -> `401`, authenticated owner -> `200`; `/api/trust/provenance/epochs` `401` unauth -> `200` auth; CSRF missing Origin -> `403`.

---

## 5. Sweep-Three Results

- **Customer journeys reviewed:** Login/auth session flow, first-time setup wizard, Live AI Vision monitoring & provenance badge, People/identities review, Settings user/hotkey/profile management, Zone editing, Marketing site lead capture (`/api/contact`, `/api/demo-requests`) & legal/sitemap hygiene.
- **UX and accessibility improvements:**
  - Updated frontend components and pages (`Layout.tsx`, `Login.tsx`, `AIVisionPlayer.tsx`, `ProvenanceSealBadge.tsx`, `LiveView.tsx`, `Analytics.tsx`, `Heatmap.tsx`, `Hotkeys.tsx`, `NLSearch.tsx`, `ProfileManager.tsx`, `Settings.tsx`, `ZoneEditor.tsx`, `api.ts`, `renderer.ts`, `patterns.ts`) plus MSW handlers and Vitest regression tests (`PhoenixFrontendFixes.test.tsx`, etc.).
- **Performance improvements:**
  - Cut `ByteTracker` 40-track p95 frame time from `2.004 ms` to `1.081 ms` (`46%` faster) via fast-path `1x1` matching and flat Union-Find.
- **Launch and marketing-readiness improvements:**
  - Updated `web/src/lib/validation.ts`, regenerated `web/public/sitemap.xml` & `web/dist/`, verified `POST https://127.0.0.1:8443/api/contact` (`201`) and `/api/demo-requests`, added `PhoenixWebFixes.test.tsx`, and hardened Nginx configs (`nginx/sentinel.conf`, `deploy/vps-marketing/*.conf`).
- **Deployment improvements:**
  - Synchronized release checks (`3.0.0`), `Dockerfile`, `docker-compose.yml`, `docker-compose.jetson.yml`, `systemd/*.service`, `scripts/{provision.sh,deploy-new-jetson.sh,camera_bridge.py}`, and docs (`QUICK_START_GUIDE.md`, `ARM64_JETSON_DEPLOYMENT.md`, `docs/releases/3.0.0-upgrade-and-rollback.md`).
- **Final validation performed:** Full local backend suite (`1126 passed, 13 GPU-skipped`), full remote `homeserv` RTX 5060 GPU suite covering all 13+ GPU/real-model tests (`18 passed + 1 passed, 0 skipped`), frontend (`26/26` files, `162/162` tests), marketing (`6/6` files, `37/37` tests), Compose configs (`COMPOSE_CONFIG_OK`), and live `sentinel-e2e` HTTPS/container checks.

---

## 6. Files Changed

- **Backend API & Auth:** `sentinel/api/{acoustic,admin,alpr,analytics,audit_chain,auth,cameras,cellular,deps,footage_changes,hotkeys,marketing_leads,mesh,metrics,motion_proposal,nl_search,profiles,provenance,rules,s3_archive,schedules,simulator,sso,stream,system,zones}.py`, `sentinel/auth/sso.py`, `sentinel/main.py`, `sentinel/middleware/rate_limit.py`.
- **Footage Governance, Crypto & Provenance:** `sentinel/footage/{actions,changes,coverage,policy,wipe}.py`, `sentinel/provenance/{gop_ring,key_vault,quorum_sig}.py`, `sentinel/security/{hardware_rot,merkle_audit}.py`, `sentinel/maintenance.py`.
- **Inference, GPU Runtime, Faces & Patterns:** `sentinel/gpu_runtime/tensor_bus.py`, `sentinel/inference/{bytetrack,pipeline,recorder,tensorrt_builder,trace}.py`, `sentinel/faces/{live,persist,service,worker_loop}.py`, `sentinel/patterns/{pose,stage,worker_loop}.py`, `sentinel/plugins/registry.py`, `sentinel/alert_worker.py`, `sentinel/models/{alert,sso,webhook}.py`, `sentinel/migrations/runner.py`, `sentinel/services/{ha_bridge,live_relay,nl_search,session_revocation}.py`, `sentinel/storage/{false_positives,s3_archiver}.py`, `sentinel/watchdog/{recovery,runner}.py`, `sentinel/cli/sentinelctl.py`.
- **Frontend SPA & Built Assets:** `frontend/src/**`, `sentinel/web/static/**`.
- **Marketing Web App:** `web/src/**`, `web/public/sitemap.xml`, `web/dist/**`.
- **Infrastructure, Scripts & Docs:** `Dockerfile`, `docker-compose.yml`, `docker-compose.jetson.yml`, `nginx/sentinel.conf`, `deploy/vps-marketing/*.conf`, `systemd/*.service`, `scripts/{camera_bridge,init_db,run_all_pipelines}.py`, `scripts/{deploy-new-jetson,provision}.sh`, `docs/QUICK_START_GUIDE.md`, `docs/ARM64_JETSON_DEPLOYMENT.md`, `docs/releases/3.0.0-upgrade-and-rollback.md`, `docs/engineering/PHOENIX_REVIEW.md`.
- **Tests:** `tests/test_phoenix_drill2_{api_idor_fuzz,core_crypto_adversarial}.py`, plus updates to existing API/security/footage/NL-search/AL tests listed in §3–4.

---

## 7. Commands Executed

| Command | Scope | Outcome |
|---|---|---|
| `/tmp/ci312g/bin/python -m compileall -q sentinel scripts` | Bytecode syntax check | **Succeeded** (`0`) |
| `/tmp/ci312g/bin/ruff check sentinel scripts tests` | Python lint | **Succeeded** (`All checks passed!`) |
| `/tmp/ci312g/bin/python scripts/check_release.py` | Version parity check | **Succeeded** (`3.0.0` synchronized) |
| Torch-free import check on `sentinel.main` (hook blocking `torch`) | Core container import safety | **Succeeded** (`IMPORT_MAIN_WITHOUT_TORCH_OK`) |
| `docker compose config --quiet` (base, `--profile camera`, `-f docker-compose.jetson.yml`) | Compose schemas | **Succeeded** (`COMPOSE_CONFIG_OK`) |
| `SENTINEL_ENV=test /tmp/ci312g/bin/python -m pytest -q tests/test_bytetrack.py` | Tracker suite & timing | **Succeeded** (`89 passed`, `1.081 ms` p95) |
| `SENTINEL_ENV=test /tmp/ci312g/bin/python -m pytest -q -rs -W error::pytest.PytestUnhandledThreadExceptionWarning` | Full CPU CI backend suite | **Succeeded** (`1126 passed, 13 skipped`) |
| Remote `homeserv` `sentinel-inference:3.0.0` RTX 5060 GPU `pytest` (5 CUDA/real-model files) | Real ONNX/TensorRT/CUDA models | **Succeeded** (`18 passed, 0 skipped`) |
| Remote `homeserv` `sentinel-inference:3.0.0` RTX 5060 CUDA tensor bus test | `test_gpu_tensor_bus_ring_and_lock_if_cuda_available` | **Succeeded** (`1 passed`) |
| `cd frontend && npm run lint && npx tsc -b --noEmit && TZ=UTC npx vitest run` | SPA lint, types, tests | **Succeeded** (`26` files, `162` tests) |
| `cd web && TZ=UTC npx vitest run && npm run build` | Marketing tests, types, build | **Succeeded** (`6` files, `37` tests, built) |
| Live HTTPS & container checks on `homeserv` (`sentinel-e2e`) | `/api/contact`, `/metrics`, `/api/system/info`, `/api/trust/provenance/epochs`, container logs | **Succeeded** (`NO_CONTAINER_ERRORS`) |

---

## 8. Test Evidence

- **Backend CPU CI suite:** `1126 passed, 13 skipped, 0 failed` (`289.13s`).
  - All `13` skips are GPU/model-weight environment skips on CPU CI: `7` in `tests/real_model/test_faces_parity.py` (`onnxruntime-gpu` not installed), `2` in `tests/test_gpu_tensor_bus_iobinding_cuda.py` (no CUDA device), `1` in `tests/test_phoenix_drill2_core_crypto_adversarial.py` (no CUDA device), `1` in `tests/test_pose_golden_and_engine.py` (`SENTINEL_POSE_MODELS_DIR` not set), `1` in `tests/test_provenance_gop_forensics_cuda.py` (no CUDA device), `1` in `tests/test_risk_enet_cuda.py` (no CUDA device).
- **Backend Remote RTX 5060 GPU (`homeserv`, `sentinel-inference:3.0.0`, CUDA 13.0):**
  - `tests/real_model/test_faces_parity.py` (`7/7`), `tests/test_gpu_tensor_bus_iobinding_cuda.py` (`2/2`), `tests/test_pose_golden_and_engine.py` (`6/6`), `tests/test_provenance_gop_forensics_cuda.py` (`2/2`), `tests/test_risk_enet_cuda.py` (`1/1`) -> **`18 passed, 0 skipped, 0 failed`** (`13.12s`).
  - `tests/test_phoenix_drill2_core_crypto_adversarial.py -k gpu_tensor_bus` -> **`1 passed`** (`2.28s`).
- **Frontend SPA (`frontend/`):** `eslint .` (`0` errors), `tsc -b --noEmit` (`0` errors), `vitest run` (`26` files, `162` tests passed), `vite build` (`sentinel/web/static/` built cleanly). Note from prior window: `npm audit` `0` vulnerabilities.
- **Marketing Web (`web/`):** `vitest run` (`6` files, `37` tests passed), `tsc -b && vite build` (`593ms`), `npm audit` `0` vulnerabilities (from prior window).
- **Security & Smoke Tests:**
  - `https://127.0.0.1:8443/api/contact` -> `201` (`lead_311d04d3188b6e6b3b61`).
  - `http://127.0.0.1:8000/metrics` -> `401` unauthenticated, `200` authenticated owner.
  - `/api/system/info` -> `401` unauthenticated, `200` authenticated (`version: 3.0.0`, `gpu: NVIDIA GeForce RTX 5060 Laptop GPU`).
  - `/api/trust/provenance/epochs` -> `401` unauthenticated, `200` authenticated (`backend_type: software_forward_ratchet`).
  - `docker compose -p sentinel-e2e logs` -> `NO_CONTAINER_ERRORS` across all 6 app/proxy containers (`api`, `faces`, `inference`, `worker`, `watchdog`, `nginx`) and both Redis instances healthy.
- **Performance:** `ByteTracker` 40-track p95 frame time measured at `1.081 ms` (budget `< 2.0 ms`). Live AI Vision stream verified in earlier window on `homeserv` at `14.0–14.4 fps` (`p95` gap `78–117 ms`); 14h+ face recognition soak processed `6,750` crops (`4` provisional identities, `0` errors).

---

## 9. Remaining Blockers

1. **A9 — CodeRabbit MCP Re-Authentication (External Auth Blocker)**
   - **Why it remains:** Remote CodeRabbit MCP session expired (`Reconnect CodeRabbit`), preventing automated listing/closing of hosted PR review threads via MCP.
   - **Already completed:** Local codebase hardened across Drill #1 and Drill #2; open PR `#1` left untouched per owner instruction.
   - **Exact owner action:** Reconnect CodeRabbit in the Plugins Manager.
   - **Verification:** Re-query hosted CodeRabbit findings via MCP after reconnection and confirm zero open unresolved findings remain.
2. **A10 — GitHub Repository Security Settings (Repo Admin Scope Required)**
   - **Why it remains:** Dependabot alerts, code scanning, and secret scanning require GitHub repository admin permissions outside the local agent token scope.
   - **Already completed:** Python/JS dependency advisories remediated locally (`0` npm vulns, Python 3.12 + patched packages); `ruff`, Vitest, and pytest green.
   - **Exact owner action:** Enable Dependabot, CodeQL/code scanning, and secret scanning in GitHub repository Settings -> Security.
   - **Verification:** Confirm alerts/scanning tabs report green on `dmitriy718/sentinel`.
3. **Owner Model Provenance Sign-Off & Site Calibration**
   - **Why it remains:** Site operators must explicitly verify/sign off model artifact hashes (`docs/security/MODEL_PROVENANCE.md`) and hardware deployment keys per production site.
   - **Already completed:** SHA-256 checksums, strict GPU provider checks, Ed25519 owner quorum keys, and GOP provenance pipeline verified end-to-end.
   - **Exact owner action:** Review and record operator sign-off on model provenance manifest before commercial multi-site rollout.
   - **Verification:** Run `scripts/check_release.py` and confirm owner approval keys registered via `/api/trust/provenance/owner-keys`.
4. **100h+ Multi-Pipeline Continuous Camera Soak**
   - **Why it remains:** A 14h+ `homeserv` face pipeline soak and full Drill #2 E2E GPU validation completed, whereas a 100h continuous unattended soak across all pipelines simultaneously has not yet run.
   - **Exact owner action & verification:** Run the production stack on representative cameras for `>= 100h` and verify zero OOMs, zero Redis stream backlog growth, and zero container restarts.

---

## 10. Deployment Instructions

1. **Required Environment & Secrets (`.env`):** Set unique cryptographic secrets (`JWT_SECRET`, `FERNET_KEY`, `REDIS_PASSWORD`, `SENTINEL_TRANSIENT_REDIS_PASSWORD`), `SENTINEL_ENV=production`, `SENTINEL_DEVICE_ID` (unique per host — never share across nodes), PostgreSQL or persistent SQLite volume path, TLS cert/key paths (`certs/`), and optional SSO/S3 credentials (encrypted in DB, never plaintext in prod).
2. **Build Steps:**
   ```bash
   docker compose -f docker-compose.yml build
   # Or on Jetson Orin:
   docker compose -f docker-compose.yml -f docker-compose.jetson.yml build
   ```
3. **Database Migrations & Initial Owner Provisioning:**
   ```bash
   docker compose run --rm api python scripts/run_migrations.py
   docker compose run --rm api python scripts/init_db.py --role owner --email owner@example.com
   ```
4. **Startup Steps:**
   ```bash
   docker compose -f docker-compose.yml up -d
   ```
5. **Health & Smoke Verification:**
   ```bash
   docker compose ps
   curl -fk https://localhost:8443/api/health
   # Authenticate as owner and verify:
   # GET /api/system/info (confirm CUDA GPU device, version 3.0.0)
   # GET /api/trust/provenance/epochs (confirm active epoch)
   # GET /metrics (with owner Bearer token -> 200; unauthenticated -> 401)
   ```
6. **Rollback Steps:** Stop containers (`docker compose down`), restore pre-upgrade DB backup/volume snapshot (or follow `docs/releases/3.0.0-upgrade-and-rollback.md`), pin the previous image tag in compose env, and restart.

---

## 11. Final Readiness Verdict

**PRODUCTION READY**

*(Verified ready for single-host / LAN / GPU appliance and Jetson production deployment. Upgrade to **PRODUCTION AND LARGE-SCALE LAUNCH READY** after resolving the four owner/external items in §9.)*
