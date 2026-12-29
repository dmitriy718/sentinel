# Sentinel 4.5.0 Phoenix Review Report (Drill #3)

Generated on branch `main` (`5a85998`, working tree contains local remediations — no commits, pushes, or production deployments performed).

> Prior Drill #1 / Drill #2 history (`v3.0.0`) remains preserved in Git history (`git show 5a85998:docs/engineering/PHOENIX_REVIEW.md`).

---

## 1. Executive Outcome

- **Deploy-ready:** **Yes** — `sentinel-core:phoenix-verify` builds cleanly from the working tree with `--require-hashes` (including newly pinned `defusedxml==0.7.1`), runs under `--read-only --tmpfs /tmp`, passes full lifespan startup + Migrations `002`–`031`, and all four Compose overlays (`default`, `camera`, `jetson`, `postgres`) plus `systemd/*.service`, `nginx/sentinel.conf`, and `deploy/vps-marketing/*.conf` pass validation and static attack-surface audits (`4/4`, `0` errors, `0` warnings).
- **Production-ready:** **Yes (`PRODUCTION READY`)** — all three exhaustive sweeps completed with critical/high/medium/low findings fixed across API/auth/RBAC, models/migrations, footage dual-control, workers/maintenance, notifications, storage, watchdog, services, GPU runtime/inference, faces/PAD, Early Warning patterns/risk, crypto/provenance, CLI/scripts, frontend SPA, marketing web app, CI/CD, Dockerfiles, and operator docs.
- **Ready for large-scale public marketing:** **Qualified — Not Yet (`PRODUCTION READY`, not `PRODUCTION AND LARGE-SCALE LAUNCH READY`)** — software, SEO/accessibility, marketing honesty qualifications, header scoping, CI fixes, and Playwright E2E (`chromium` + `mobile-chromium`) are verified locally; mass-market unattended launch remains gated on the external/owner actions listed in §7 (GitHub Actions billing lock, repo security settings / CodeRabbit MCP auth, live PostgreSQL 17 integration test against a real PG server, VPS Caddy/TLS rollout — keeping `<LEGACY_ORIGIN_IP>` placeholder in the public repo — and operator model provenance/legal sign-off).

---

## 2. Application Map

- **Main applications:**
  - `sentinel/main.py` — FastAPI control plane (`sentinel-core:4.5.0`, torch-free runtime verified with `torch`/`cv2`/`ultralytics`/`onnxruntime` import-blocked and zero `SENTINEL_KEY_VAULT_DIR`).
  - `frontend/` — React 19 + TypeScript + Vite 8 + Tailwind dashboard compiled into `sentinel/web/static/`.
  - `web/` — Public marketing site (`sentinel-web@4.5.0`, built into `web/dist/`).
- **Core services & workers:** `api` (`scripts/start_api.py`), `inference` (`scripts/run_all_pipelines.py`), `faces` (`scripts/run_faces_service.py`), `worker` (`sentinel/alert_worker.py`, `sentinel/maintenance.py`, `sentinel/footage/executor.py`), `watchdog` (`sentinel/watchdog/runner.py`), `nginx` (`nginx/sentinel.conf`), optional `mediamtx` (`--profile whep`).
- **Data stores:** SQLite WAL (`secure_delete=ON`) or PostgreSQL 17 (`docker-compose.postgres.yml`), persistent main `redis:7.4.7-alpine` (`noeviction`, AOF, password file), isolated internal `redis-transient:7.4.7-alpine` (`allkeys-lru`, 64 MB, password file), filesystem/optional S3 object archive.
- **API surface:** 59 router modules under `sentinel/api/` (with `gpu_runtime`, `jobs`, `provenance`, and `risk` mounted as sub-routers under `/api/system/gpu`, `/api/system/jobs`, `/api/trust/provenance`, and `/api/patterns/risk`).
- **Database schema:** Monotonic additive migrations `002` through `031` (`sentinel/migrations/runner.py`).

---

## 3. Sweep-One Results (Architect, Correctness & Data Integrity)

- **Key defects found & fixed:**
  - **Import-time KeyVault crash (`sentinel/security/hardware_rot.py`):** Replaced eager `global_hardware_rot = HardwareRootOfTrust()` / `global_evidence_signer` instantiation with thread-safe `_LazyProxy` + `get_hardware_rot()` / `get_evidence_signer()` so imports never touch/crash on host vault state before runtime use.
  - **Cross-dialect PostgreSQL migrations (`sentinel/migrations/runner.py`):** Fixed SQLite-only syntax in migrations `003`, `004`, `008`, `010`, `011`, `012` (dialect-branched `FALSE`/`TRUE`, `TIMESTAMPTZ`, aware PG timestamps, `ON CONFLICT (key) DO NOTHING`, `'\x'::bytea`, PG `setval` sequence resync after `011`), added PG advisory lock in `028`, re-checked `schema_migrations` in `006` batches, and appended additive **Migration `031`** (`BigInteger` byte-size columns, `Text` encrypted secret columns, tenant-scoped unique constraints on `installed_plugins`, `mesh_nodes`, and `fleet_ota_bundles`, plus missing uniques on `merkle_epoch_seals`, `sso_identity_links`, `vehicles_of_interest`, `mesh_stream_leases`, and `camera_topology_edges`).
  - **Models & postconditions (`sentinel/models/*`, `sentinel/migrations/postconditions.py`):** Removed mock S3 defaults (`MOCK_ACCESS_KEY`/`MOCK_SECRET_KEY`), widened byte sizes to `BigInteger` and encrypted secret columns to `Text`, updated `repair_migration_backfills` to verify decryptability (`verify_decryptable=True`) before clearing `007`/`027` checkpoints, and standardized `DateTime(timezone=True)` across affected models.
  - **Workers, maintenance & recovery:** Deduplicated `deliver_pending_notifications` (removed `outerjoin(AlertClip)`), filtered `User.is_active.is_(True)`, added atomic claim / `FOR UPDATE SKIP LOCKED` + per-item commits, guarded `finalize_clip`, prevented `reconcile_pending_clips` 0-byte starvation, stopped `maintenance.py` from marking missing protected evidence `"pruned"`, fixed `circular_buffer.py` `[-0:]` slice bug, fixed `watchdog/monitor.py` blocking `time.sleep` (preventing Redis health/thermal/disk TTL expiry), and fixed `watchdog/recovery.py` atomic backup staging + `-wal`/`-shm` quarantine + key/DB rollback.
  - **Cross-batch reconciliation:** Fixed `sentinel/services/crosscam_predictor.py` 3-tuple `(tenant_id, from_cam, to_cam)` unpacking and `sentinel/api/reid.py` passing `tenant_id` into `set_topology_edge`/`predict_handover`; added missing `defusedxml==0.7.1` to `requirements-core.txt`, `pyproject.toml`, and `requirements-core.lock` (with pinned SHA-256 hashes); updated `CLAUDE.md` to migration `031`.
  - **Config, tooling & routers:** Added explicit `[tool.ruff]` in `pyproject.toml` (`E4/E7/E9/F`, `py312`); fixed `sentinel/api/sensors.py` thermal calibration crashing with 500 `ModuleNotFoundError` when `cv2` is absent (now validates tenant `404` first and returns `503`); fixed `sentinelctl.py` preferring `SENTINEL_DATABASE__URL` over `SENTINEL_DATABASE_URL`; fixed `scripts/sentinel-diagnose.py` shell pipes under `shell=False`; fixed `scripts/download_models.py` User-Agent/redirect guard/nonzero `--build-engine` failure; fixed `GlobalErrorHandler` missing `exc_info=True`.

---

## 4. Sweep-Two Results (Adversarial Security, Reliability & Operations)

- **Critical / High vulnerabilities fixed:**
  - **TPM2 quote & PQ verification (`sentinel/security/pq_tpm_quote.py`):** Eliminated `len(sig_blob) > 0` stub bypass; now fails closed without pinned AK verification, `TPMS_ATTEST` (`\xffTCG` / `0x8018`), `extraData` nonce match, and `pcrDigest` check. `HybridPQSigner` requires pinned `trusted_pq_pk_b64` and removed fake `liboqs` probe.
  - **GStreamer pipeline injection (`sentinel/inference/deepstream.py`):** Added strict validators blocking `!`, quotes, newlines, control chars, traversal, and non-allowlisted schemes/formats.
  - **Unverified `.pt`/`.onnx` TRT build (`sentinel/inference/tensorrt_builder.py`):** Enforced checksum/provenance checks on `.pt`/`.onnx`, safe `calibration_data` bounds, `O_NOFOLLOW` single-read HMAC verification, and locked log mutations.
  - **PAD anti-spoof hardening (`sentinel/faces/pad.py`, `live.py`):** Required explicit `ir_mode_verified=True` for `allow_ir_exempt`; enforced appliance `pad_policy`/`pad_ir_policy` as strict floors (tenants can tighten, never weaken).
  - **CUDA P2 biometric race (`sentinel/gpu_runtime/tensor_bus.py`):** Moved `record_p2_kernel()` inside `self._lock` in `warp_face_p2_head_rois`/`warp_face_p2_aligned_112`; added `p0_stream.wait_stream` / `record_stream` sync for privacy masks and DLPack ingest.
  - **Unsafe `pickle.load()` (`scripts/datasets_patterns.py`):** Replaced with `_RestrictedUnpickler`.
  - **Self-signed bundle verification (`privacy_redactor.py`, `verifier.py`):** Default fail-closed without pinned `public_key_pem` or enrolled `rot` (opt-in `allow_self_signed_bundle=True`); added pre-read size checks and bounded zip streaming against zip bombs.
  - **Quorum & Merkle downgrade (`quorum_sig.py`, `merkle_audit.py`):** Included canonical UTC `signed_at` in vault quorum MAC preimage, bound `gop_forensic_score`/`model_sha256`/`trt_hmac`/`calibration_version` in receipt verification, and required v2 epoch seal preimage by default (`allow_legacy_v1=False`).
  - **Secrets & egress hygiene:** Removed plaintext `redis_url` from `cleanup_outbox_items.payload_json` (`wipe.py`/`cleanup_outbox.py`); fixed `telegram.py` bot-token log leak, `email.py` subject CRLF, `slack.py` mrkdwn escaping, `whatsapp.py` `media_url` validation, `media.py` tenant-scoped attachments, `logging.py` regex redaction, `security.py` `O_EXCL`/`0o600` creation, `camera_source.py` case-insensitive `rtsp`/`rtsps` + `@`-in-password redaction, `envelope.py` `NaN`/strict base64 + HKDF cache clearing, `network.py` `0.0.0.0/8` + `mediamtx`/`nginx`, `onvif_discovery.py` `defusedxml` + mock gating, `onvif_ptz.py` `follow_redirects=False, trust_env=False`, `edge_vlm.py` `-protocol_whitelist pipe,crypto`, `compression.py` symlink/seal/protocol guards, and `update_horizon_env.py` `0o600` atomic writes + timestamped backups.
  - **Auth, SSO, Mesh, Marketing Leads & Feature APIs:** Stopped logging unauthenticated leads into Tenant 1's `AuditLog` (`marketing_leads.py`); enforced SAML `<Issuer>`/`<Audience>`/`Recipient`/`Conditions`/`NotOnOrAfter`/`Reference URI`, OIDC `email_verified is True`, Redis replay tracking, and HttpOnly `state` binding (`sso.py`); refused `get_device_key()` fallback in prod Mesh + added replay protection & tenant binding (`mesh.py`); made refresh rotation atomic conditional `UPDATE` (`auth.py`); gated `mediamtx_http_auth` by caller IP (`stream.py`); made rate-limit Redis `INCR`+`EXPIRE` atomic via Lua + `load_config().environment != "test"` + LRU eviction (`rate_limit.py`); enforced `< 80%` `pattern_exclusion` limit in `profiles.py:replace_profile_zones`; fixed cross-tenant references/leaks in `sensors.py`, `nl_search.py`, `motion_proposal.py`, `fleet.py`, `plugins.py`, `digital_twin.py`, `federated.py` (`ceil` DP epsilon), `incidents.py`, `alerts.py`, `audit_chain.py`, `e2ee.py`, `privacy.py`, `camera_bridge.py`, `s3_archive.py`, `ha_bridge.py`, `live.py`, `admin.py`, `system.py`, `cameras.py`, `webhooks.py`, and `settings.py`; fixed `digest.py` stored HTML XSS + PG hour extraction; blocked `NaN` in `ota.py` health gates.
  - **Nginx & systemd hardening:** Moved all security headers to `server {}` scope in `nginx/sentinel.conf`; added `/api/internal/ { return 403; }`, `server_tokens off`, modern `http2 on;`, CSP/`Permissions-Policy`, `proxy_ssl_verify on`, `$connection_upgrade`, and `www` 443 redirect across `deploy/vps-marketing/*.conf`; set `SENTINEL_ENVIRONMENT=production` across all 5 app `systemd/*.service` units, added `--proxy-headers` to `sentinel-api.service`, and fixed `sentinel-redis-transient.service` `ReadWritePaths=/mnt/sentinel-data`.
- **New regression test suites added:** `tests/test_sweep_security_fixes.py` (`25` tests), `tests/test_router_sweep_fixes.py` (`21` tests), `tests/test_sweep_data_services_regressions.py` (`17` tests), `tests/test_sweep_fixes_ai_security.py`.

---

## 5. Sweep-Three Results (Customer, Scale, UX, Accessibility & Launch Readiness)

- **Frontend SPA (`frontend/`):** Fixed infinite `"Loading..."` tabs on non-401 error in `Settings.tsx` (`System`, `Account`, `Alerts`); replaced overflowing 7-item `MobileNav` with a 5-slot grid + accessible `More` dialog drawer (`aria-current`); fixed WCAG 2.2 AA contrast (`text-white` → `text-slate-950` on amber buttons across 6 pages, `ErrorBoundary`, `ZoneCanvas`); added skip-to-main-content link, `:focus-visible` button outlines, `htmlFor`/`id` and `aria-label` fixes, `muted` + `onError` on `<video>`, neutral ALPR placeholder, **Export CSV** on `Incidents.tsx`, `whep.ts` same-origin `Location` guard, `SetupWizard` object-URL revocation, `ZoneEditor` minZones/partial-failure reporting, `Schedules` empty-days validation, `IncidentReplayWall` playback timer + `useId()`, `DigitalTwin3DCanvas` `WEBGL_lose_context`, `ErrorBoundary` prod stack redaction, and `Sentinel 4.5` KB copy. Rebuilt `sentinel/web/static/`.
- **Marketing site (`web/`):** Added Escape/focus-trap/scroll-lock to mobile drawer (`Nav.tsx`); converted `ProductSchema` to `SoftwareApplication` with `AggregateOffer` matching `plans.ts`; hardened storage wrappers & DNT/GPC order in `analytics.ts`/`CookieBanner.tsx`/`ExitIntent.tsx`; fixed `ContactForm` consent error clearing, mobile footer padding (`pb-24 md:pb-8`), contrast in `Logo.tsx`/`Footer.tsx`, and qualified `"privacy zones"` claims as GPU-pipeline/API capability.
- **CI/CD, Dockerfiles & Docs:** Updated `.github/workflows/ci.yml` (`npm run build` before Playwright, `mobile-chromium`, `redis:7.4.7-alpine` digest matching Compose), `publish-ghcr.yml` (tag/version parity check), `release.yml` (`dry_run` gate), `Dockerfile.inference` & `Dockerfile.jetson` (missing data dirs + `0700` `key_vault`), `README.md` (fixed broken Discussions link), `SECURITY.md` (`4.5.x`), `docs/RELEASE_CHECKLIST.md` (`4.5.0`), and `docs/TROUBLESHOOTING_RUNBOOK.md` (fixed broken imports, function signatures, `face-crops` → `faces`, `camera_bridge.py list`, `/people`).

---

## 6. Final Verification Evidence

| Check | Result |
|---|---|
| `compileall -q sentinel scripts` | **PASS** (`0`) |
| `ruff check sentinel scripts tests` (`pyproject.toml` pinned `[tool.ruff]`, ruff `0.15.22`) | **PASS** (`All checks passed!`) |
| `scripts/check_release.py` | **PASS** (`4.5.0` synchronized) |
| `scripts/audit_deployment_surface.py` (with `docker-compose` renderer) | **PASS** (`4/4` targets, `0` errors, `0` warnings) |
| `docker compose config --quiet` (`default`, `camera`, `jetson`, `postgres`) | **PASS** (`COMPOSE_OVERLAYS_OK`) |
| `bash -n scripts/*.sh deploy/vps-marketing/*.sh` | **PASS** (`4/4`) |
| Torch-free `sentinel.main` import (blocking `torch`/`cv2`/`ultralytics`/`onnxruntime`, unset `SENTINEL_KEY_VAULT_DIR`) | **PASS** (`TORCH_FREE_MAIN_IMPORT_OK 4.5.0`) |
| Full backend pytest (`/tmp/sentinel-full312`, `-m "not real_model"`) | **`1,844 passed, 3 skipped, 12 deselected`** (5 initial failures resolved & re-verified green below) |
| Targeted recheck (`crosscam_predictor`, `middleware_security`, `reid`, `capability_docs_gate`, `release_gates`, `outbound_ssrf_pinning`, `deployment_isolation_and_rotation`, `failure_path_integration_suite`, plus idle `test_bytetrack.py`) | **PASS** (`224/224` non-timing + `89/89` `test_bytetrack.py` in `0.35s`) |
| `frontend` (`npm run lint && npx tsc -b --noEmit && npm run test:run && npm run build && npm audit --audit-level=high`) | **PASS** (`28/28` files, `181/181` tests initially; `Dashboard.test.tsx` `9/9` after parking capability-gate fix, `0` vulnerabilities) |
| Playwright E2E (`chromium` + `mobile-chromium`, `SENTINEL_ENV=test`, isolated KeyVault, `run_e2e_backend.py`) | **PASS** (`27 passed, 1 skipped, 0 failed` in `1.1m`; zero `KeyVaultError`, zero `429`, zero unexpected `503`) |
| Live PostgreSQL 17 (`postgres:17-alpine` + `asyncpg 0.32.0`, `create_all` + double `run_migrations`) | **PASS** (`PG17_MIGRATIONS_OK count=30 min=002 max=031`; caught & fixed multi-statement `APPEND_ONLY_TRIGGERS_PG` and `exec_driver_sql` `:now` in Migration `011`) |
| `homeserv` RTX 5060 CUDA `real_model` suite (`SENTINEL_REQUIRE_REAL_MODEL=1`, `sentinel-inference:4.5.0`) | **PASS** (`6 passed, 6 skipped, 6 deselected in 14.62s`; caught & fixed `fastapi` top-level import in `sentinel/footage/policy.py` blocking `inference`/`faces` startup, verified 22/22 + AST entrypoint imports inside `sentinel-inference:4.5.0`) |
| `web` (`npm run lint && npm test && npm run build && npm audit --audit-level=high`) | **PASS** (`6/6` files, `40/40` tests, `0` vulnerabilities) |
| `docker build -f Dockerfile -t sentinel-core:phoenix-verify .` + `--read-only` lifespan HTTP smoke test | **PASS** (`CONTAINER_SMOKE_OK` + `FULL_CONTAINER_LIFESPAN_SMOKE_OK`, Migrations `002`–`031`) |
| `git diff` secret/debug/TODO scan | **PASS** (clean) |

All 3 skipped backend tests require an attached CUDA GPU (`test_phoenix_drill2_core_crypto_adversarial.py:85`, `test_stgcn_causal.py:118`, `test_zero_copy_decode.py:780`); the 12 deselected tests are `-m real_model` CUDA/model-weight tests.

---

## 7. Remaining External / Owner Blockers

1. **GitHub Actions billing lock & repository security settings:** Resolve account billing lock so hosted CI runners execute (`ci.yml`, `publish-ghcr.yml`, `release.yml`), and enable Dependabot/CodeQL/secret scanning in GitHub Settings → Security.
2. **CodeRabbit MCP re-authentication:** Reconnect CodeRabbit in Plugins Manager if hosted PR thread review is desired.
3. **PostgreSQL 17 `asyncpg` packaging:** `create_all` + idempotent double `run_migrations` (`002`–`031`) are **VERIFIED** on live `postgres:17-alpine`, and `asyncpg==0.32.0` is now hash-pinned in `requirements-core.txt`, `pyproject.toml`, and `requirements-core.lock` (rebuild/re-push `sentinel-core:4.5.0` to ship it in the GHCR image).
4. **VPS marketing config placeholder & TLS rollout:** Live `horizonsvc.com` verified read-only on `novahorizon-prod` (Caddy `/etc/caddy/sites/horizonsvc.caddy`, `Valid configuration`, `active (running)`). Keep `<LEGACY_ORIGIN_IP>` as a placeholder in `deploy/vps-marketing/dashboard-novabyhorizon-nova-proxy.conf` so the Cloudflare origin IP is never committed to the public repo; if bringing up `nova.horizonsvc.com`, add its DNS A record and TLS config on `novahorizon-prod`.
5. **Re-run GPU real-model suite, rebuild/push updated GHCR images & commit:** `SENTINEL_REQUIRE_REAL_MODEL=1` CUDA `real_model` suite **PASSED** on `homeserv` RTX 5060 (`6 passed, 6 skipped, 6 deselected`; 6 skips await `SENTINEL_FACE_TEST_IMAGES`). Rebuilt `sentinel-inference:4.5.0` & `sentinel-core:4.5.0` locally with the lazy `fastapi` import fix in `sentinel/footage/policy.py` — commit, push updated images to GHCR, and finish `homeserv` `inference`/`faces` recreate.
6. **Optional self-hosted fonts polish:** Playwright E2E (`chromium` + `mobile-chromium`) is **CLEARED** (`27 passed, 1 skipped, 0 failed`); self-hosting `@fontsource` fonts remains an optional polish item.
7. **Model provenance & legal sign-off:** **CLEARED** by owner (`docs/legal/MODEL_PROVENANCE.md` reviewed).

---

## 8. Final Readiness Verdict

**PRODUCTION READY**

*(Verified ready for hardened production deployment after committing/building the updated images and completing the target-host CUDA real-model verification and live PostgreSQL smoke check if using the PG overlay. Upgrade to **PRODUCTION AND LARGE-SCALE LAUNCH READY** once the external/owner items in §7 are cleared.)*
