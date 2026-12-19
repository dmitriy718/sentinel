# Sentinel 4.0.0 → 4.5.0 Comprehensive 40-Subsystem Rankings Upgrade Plan

**Date:** 2026-12-19  
**Source Inputs:** `~/Desktop/rankings.md` (Ranks 1–40), `~/Desktop/sentinelocreview.md` (Findings F-01–F-22), and live codebase audits of `.worktrees/sentinel-4.5` (which builds on `feat/sentinel-4.0` @ `57dd925` plus the 10-item `v4.5.0` Patterns & Faces implementation).  
**Execution Model:** Sequential one-by-one implementation from **Rank 1 → Rank 40**, with verified tests and honest side-by-side re-scoring after every single rank.  
**Version Progression:** Five evenly distributed `0.1.0` increments — **8 ranked subsystems per milestone**:
- **`v4.1.0`** after Rank 8 (Ranks 1–8)
- **`v4.2.0`** after Rank 16 (Ranks 9–16)
- **`v4.3.0`** after Rank 24 (Ranks 17–24)
- **`v4.4.0`** after Rank 32 (Ranks 25–32)
- **`v4.5.0`** after Rank 40 (Ranks 33–40 + final integration, CI verification, `homeserv` deployment, GitHub push)

---

## Global Engineering & Scoring Guardrails

1. **Zero-PII Separation:** `sentinel/patterns/*` and `sentinel/risk/*` MUST NEVER import `sentinel/faces/*`.
2. **GPU-Only Neural Inference/Training:** No silent CPU fallback for neural models; CPU is allowed only for non-neural pre/post-processing, geometric analytics, and explicit test mocks.
3. **BANNED_WORDS Compliance:** No intent/emotion/criminality assertions in any prompt, label, UI copy, or VLM output.
4. **Truthful Operations:** No endpoint may report `completed`, `canary_active`, `installed_and_active`, or `valid: true` unless the underlying verification/action actually occurred.
5. **Version Sync Helper (`scripts/bump_version.py`):** Every milestone bump updates ALL version-tracked files atomically (`sentinel/version.py`, `frontend/package.json`, `frontend/package-lock.json`, `web/package.json`, `web/package-lock.json`, `Dockerfile`, `Dockerfile.inference`, `Dockerfile.jetson`, `docker-compose.yml`, `docker-compose.jetson.yml`, `CITATION.cff`, `CLAUDE.md`, `docs/CAPABILITY_MATRIX.md`, `CHANGELOG.md`) and passes `python scripts/check_release.py`.
6. **Monotonic Immutable Migration Registry (Zero Collisions Across Milestone Tags):**
   - `023`: Face auto-enroll DB threshold columns (Task 10 baseline)
   - `024` (Rank 7): Durable outbox, cleanup outbox & migration checkpoint tables (`outbox_jobs`, `cleanup_outbox_items`, `migration_checkpoints`) + widen `footage_change_requests.status` from `VARCHAR(20)` to `VARCHAR(40)` (prevents PostgreSQL `StringDataRightTruncationError`)
   - `025` (Rank 13): Face embedding metadata (`embedding_dim`, `encryption_version`) on `KnownFaceSample` & `FaceSuppressionTemplate`
   - `026` (Rank 19): PAD policy columns (`pad_policy`, `pad_ir_policy`) on `FaceSettings`
   - `027` (Rank 20): Post-007 camera credential audit pass recording any unresolved legacy plaintext RTSP rows into `migration_checkpoints`
   - `028` (Rank 33): Durable DP privacy accountant (`dp_privacy_accountants`, `federated_site_keys`)
   - `029` (Rank 34): Mesh durable `term`/`fencing_token`/`voted_for` & lease handoff state columns in `sentinel/models/mesh.py`
   - `030` (Rank 35): OTA anti-rollback state (`ota_anti_rollback_state`)
   - Export a canonical `MIGRATION_VERSIONS` tuple from `sentinel/migrations/runner.py` and keep the 5 migration-list tests (`test_migration_runner.py`, `test_migrations_4_0.py`, `test_migration_012.py`, `test_phoenix_drill1_core.py`, `test_faces_catalog_diagnostics_api.py`) aligned on every migration addition.
7. **Honest Re-Scoring Rubric (1–10):**
   - Scores reflect **verified code + passing automated tests + runtime wiring** in this repo.
   - A subsystem reaches `9–10` only when its core contracts, security/privacy invariants, failure paths, and runtime wiring are verified end-to-end.
   - Where physical external hardware or third-party legal sign-off is outside a software repo (e.g., physical Jetson NVMM board, physical TPM 2.0 chip, external legal counsel signature, physical mmWave/LWIR sensor hardware), the software layer + deterministic HIL/mocked verification earns an honest `7–8.5` (capped below `10` with explicit hardware/external caveat noted).

---

## Milestone 1: `v4.0.0 → v4.1.0` (Ranks 1–8 — Security, Isolation, CI, Config, Docs, API & DB Core)

### Rank 1 — Authentication and session controls (Baseline: 8/10)
- **Suggestion:** Add adversarial integration coverage for revocation during active streams, tenant-bound mutations, and multi-worker session changes.
- **Files:** `sentinel/services/session_revocation.py`, `sentinel/footage/wipe.py`, `sentinel/api/admin.py`, `sentinel/api/auth.py`, `sentinel/api/stream.py`, `tests/test_auth_adversarial_integration.py`.
- **Changes:**
  1. Ensure `logout` revokes active sessions and emits revocation notifications; add explicit `session_revocation.notify(affected_user_ids)` after bulk SQL `User`/`AuthSession` updates in `wipe.py` and `admin.py` (which bypass SQLAlchemy ORM flush listeners).
  2. Subscribe MJPEG streams (`sentinel/api/stream.py`) to `session_revocation` events so logout/demotion/deactivation terminates streams immediately.
  3. Add comprehensive `tests/test_auth_adversarial_integration.py` covering active WS + MJPEG stream termination on logout/password-change/role-demotion/deactivation, multi-worker Redis pub/sub (`REVOCATION_CHANNEL`) propagation across two subscribers, refresh token replay rejection, cookie CSRF origin/referer bypass attempts, and tenant-bound mutation denial immediately after revocation.
- **Verification:** `pytest tests/test_auth_adversarial_integration.py tests/test_auth.py tests/test_live_ws.py`.

### Rank 2 — Tenant isolation and authorization patterns (Baseline: 8/10)
- **Suggestion:** Centralize tenant-scoped query helpers and enforce tenant context at service boundaries; add cross-tenant mutation tests for every API resource.
- **Files:** `sentinel/utils/tenant_scope.py` (new), `sentinel/api/stream.py`, `sentinel/api/faces.py`, `sentinel/api/metrics.py`, `sentinel/api/gpu_runtime.py`, `sentinel/api/alerts.py`, `sentinel/api/incidents.py`, `sentinel/api/cameras.py`, `sentinel/api/zones.py`, `sentinel/api/webhooks.py`, `sentinel/api/s3_archive.py`, `sentinel/api/audit_chain.py`, `sentinel/api/provenance.py`, `tests/test_cross_tenant_mutations.py`.
- **Changes:**
  1. Create `sentinel/utils/tenant_scope.py` (`TenantContext`, `tenant_select`, `get_tenant_entity`, `assert_tenant_match`) and adopt across major routers and child-table queries (`FaceSuppressionTemplate`, `KnownFaceSample`, `Camera` in `stream.py`).
  2. Restrict global `/metrics` and `/api/metrics/summary` (`sentinel/api/metrics.py`) and host-level NVML endpoint (`sentinel/api/gpu_runtime.py`) so non-platform-admin tenants cannot read global cross-tenant counters or host GPU telemetry; update existing tests (`tests/test_metrics_api.py`, `tests/test_gpu_runtime_ledger_and_voi.py`, `tests/test_phoenix_drill1_security_api.py`) to verify `403` for non-platform-admin tenants and `200` for platform admin.
  3. Add `tests/test_cross_tenant_mutations.py` exercising cross-tenant POST/PUT/PATCH/DELETE against every tenant-scoped API resource (cameras, alerts, incidents, zones, faces, releases, webhooks, s3-archive, schedules, profiles, rules, footage-changes, audit-chain, provenance, stream tickets, metrics).
- **Verification:** `pytest tests/test_cross_tenant_mutations.py tests/test_phoenix_drill2_api_idor_fuzz.py`.

### Rank 3 — Container and network isolation (Baseline: 8/10)
- **Suggestion:** Validate the production deployment on each supported target with an external attack-surface scan and a tested secret/volume rotation procedure.
- **Files:** `scripts/audit_deployment_surface.py` (new), `scripts/rotate_secrets.py` (new), `docker-compose.yml`, `docker-compose.postgres.yml`, `tests/test_deployment_isolation_and_rotation.py`.
- **Changes:**
  1. Update `docker-compose.postgres.yml` to support secret-file password injection (`POSTGRES_PASSWORD_FILE` / `SENTINEL_DATABASE__PASSWORD_FILE`) and refuse placeholder passwords in production; pin `mediamtx` image digest in `docker-compose.yml`.
  2. Add `scripts/audit_deployment_surface.py` scanning rendered `docker compose config` across `default`, `camera`, `jetson`, and `postgres` overlays for exposed ports, `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges`, `transient.internal: true`, API read-only evidence mounts, pinned digests, and zero plaintext default passwords.
  3. Add `scripts/rotate_secrets.py` implementing and testing rotation of Redis passwords, JWT signing secret, device encryption key (`encryption.key` -> `encryption.key.previous` with live decrypt verification and re-encryption for camera URIs, face embeddings, webhook/S3 secrets), AND staged encrypted media volume rotation/swap verification (`rotate_volume`).
  4. Add `tests/test_deployment_isolation_and_rotation.py`.
- **Verification:** `pytest tests/test_deployment_isolation_and_rotation.py` + `python scripts/audit_deployment_surface.py`.

### Rank 4 — CI and release automation (Baseline: 8/10)
- **Suggestion:** Add required hardware/browser integration lanes for camera, GPU contention, WHEP, migrations, and destructive recovery; publish signed, reproducible artifacts.
- **Files:** `.github/workflows/ci.yml`, `.github/workflows/release.yml` (new), `scripts/check_release.py`, `scripts/bump_version.py` (new), `tests/test_release_gates.py`.
- **Changes:**
  1. Add `scripts/bump_version.py` to atomically keep all version-tracked files in sync (`sentinel/version.py`, `frontend/package.json`, `frontend/package-lock.json` root + `packages[""]`, `web/package.json`, `web/package-lock.json` root + `packages[""]`, Dockerfiles, Compose files, `CITATION.cff`, `CLAUDE.md`, `docs/CAPABILITY_MATRIX.md`). Replace hardcoded `"4.0.0"` in `sentinel/sdk/generator.py`, `sentinel/api/sdk.py`, `sentinel/provenance/c2pa_tsa.py`, and `tests/test_pg_ha_and_sdk_v4.py` with `sentinel.version.__version__`/`API_VERSION`, and run `scripts/bump_version.py 4.0.0` so baseline lockfiles & `CLAUDE.md` header are normalized before enabling strict version gates.
  2. Extend `scripts/check_release.py` to enforce `CITATION.cff`, `CLAUDE.md` version header, `package-lock.json` sync, and Compose surface audit (capability-contract parity check is added in Rank 6).
  3. Upgrade `.github/workflows/ci.yml`: add `docker-compose.postgres.yml` & `audit_deployment_surface.py` to `deployment-contracts`, add `integration-hardening` job (legacy migrations, destructive recovery, stream revocation, GPU/WHEP contract tests, Playwright browser E2E), add `gpu-hardware-integration` lane for `self-hosted, gpu` runners.
  4. Add `.github/workflows/release.yml` building deterministic distributions, CycloneDX/JSON SBOM, SHA-256 checksums, and build-provenance attestations (`actions/attest-build-provenance`).
- **Verification:** `python scripts/check_release.py` + YAML validation + `pytest tests/test_release_gates.py`.

### Rank 5 — Configuration and deployment profiles (Baseline: 7/10)
- **Suggestion:** Add startup validation that checks cross-setting compatibility, secrets, model availability, and actual runtime capabilities before accepting traffic.
- **Files:** `sentinel/startup_validation.py` (new), `sentinel/config.py`, `sentinel/capabilities.py`, `sentinel/main.py`, `sentinel/api/system.py`, `tests/test_startup_validation.py`.
- **Changes:**
  1. Implement `validate_startup_config(config, *, role="api", engine=None) -> StartupValidationReport` checking cross-setting invariants (`debug` in production, GPU-only accelerator, retention floor, WHEP/NVENC pairing, PAD policy vs model availability, Redis password files readable in production, non-default DB credentials, model SHA-256 verification).
  2. Make `RedisConfig._url_with_password` fail loudly in `production` when `password_file` is configured but missing/unreadable; deprecate contradictory `InferenceConfig.face_model="buffalo_s"` / `face_recognition_enabled` fields cleanly.
  3. Wire `validate_startup_config` into `sentinel/main.py` lifespan (storing report on `app.state.startup_validation` and failing closed on fatal production errors) and expose in `/api/ready` and `/api/system/capabilities`.
  4. Update `sentinel/capabilities.py` to honestly report actual runtime capabilities (removing hardcoded `nl_search=True` without checking dependencies and adding 4.0/4.5 capability entries).
- **Verification:** `pytest tests/test_startup_validation.py tests/test_optional_capability_gates.py tests/test_system_api.py`.

### Rank 6 — Documentation and operator guidance (Baseline: 7/10)
- **Suggestion:** Tie capability claims to executable release gates and maintain a versioned operator runbook with observed failure and recovery procedures.
- **Files:** `sentinel/capability_contract.py` (new), `docs/CAPABILITY_MATRIX.md`, `CLAUDE.md`, `docs/TROUBLESHOOTING_RUNBOOK.md`, `sentinel/main.py`, `scripts/check_release.py`, `tests/test_capability_docs_gate.py`.
- **Changes:**
  1. Create `sentinel/capability_contract.py` mapping every capability ID in `docs/CAPABILITY_MATRIX.md` to its verified maturity tier (`production_ready`, `hardware_gated`, `experimental`, `contract_only`) and executable verification hook; wire into `scripts/check_release.py`.
  2. Fix `docs/CAPABILITY_MATRIX.md` (remove duplicate table separator at lines 21–22, align every row with verified runtime status) and update `CLAUDE.md` (migrations `002..030`, current architecture & version) and `sentinel/main.py` OpenAPI tag descriptions.
  3. Expand `docs/TROUBLESHOOTING_RUNBOOK.md` with versioned, step-by-step recovery procedures for: migration 006/007 repair, cleanup outbox dead-letter replay, Merkle append recovery, stale GPU lease recovery, PAD degradation recovery, and secret rotation.
- **Verification:** `pytest tests/test_capability_docs_gate.py` + `python scripts/check_release.py`.

### Rank 7 — Core API and service structure (Baseline: 7/10)
- **Suggestion:** Define shared API result/status contracts and require durable job states for long-running, external, or privacy-sensitive work.
- **Files:** `sentinel/api/contracts.py` (new), `sentinel/models/outbox.py` (new), `sentinel/models/__init__.py`, `sentinel/migrations/runner.py` (Migration `024`), `sentinel/api/s3_archive.py`, `sentinel/api/jobs.py` (new or under `system.py`), `tests/test_api_operation_contracts.py`.
- **Changes:**
  1. Define `OperationStatus = Literal["queued", "running", "completed", "partial", "unavailable", "failed"]`, `OperationResult`, and `DurableJobResponse` in `sentinel/api/contracts.py`.
  2. Create ORM models `DurableJob`, `CleanupOutboxItem`, and `MigrationCheckpoint` in `sentinel/models/outbox.py` + Migration `024` (additive, idempotent across SQLite & PostgreSQL, also widening `footage_change_requests.status` from `VARCHAR(20)` to `VARCHAR(40)`).
  3. Fix `POST /api/s3-archive/test-connection` to explicitly return `status="signed_only_not_probed"` when `probe=False` and run a bounded HTTP `HEAD` check when `probe=True` (upgraded to `create_safe_public_async_client` in Rank 9); update `tests/test_s3_archive_api.py` accordingly.
  4. Expose tenant-scoped `GET /api/system/jobs` / `GET /api/system/jobs/{job_id}` so operators can inspect durable job states for long-running/privacy operations.
- **Verification:** `pytest tests/test_api_operation_contracts.py tests/test_migration_runner.py`.

### Rank 8 — Database models and tenant data layer (Baseline: 7/10)
- **Suggestion:** Add migration postconditions, resumable checkpoints, rollback/repair plans, and tests against representative legacy datasets.
- **Files:** `sentinel/utils/camera_source.py`, `sentinel/migrations/runner.py`, `sentinel/migrations/postconditions.py` (new), `sentinel/cli/sentinelctl.py`, `tests/test_migration_resilience_and_legacy_datasets.py`.
- **Changes:**
  1. Add `is_camera_uri_protected` and `scan_unprotected_camera_uris` in `sentinel/utils/camera_source.py` (reused in Rank 20) so postcondition checks have zero forward dependencies.
  2. Fix **F-11 (Migration `006`)**: replace SQLite-only `json_each` + swallowed `except Exception` with a dialect-safe Python/SQLAlchemy batched backfill recording per-batch progress in `migration_checkpoints`; verify `alert.tenant_id == incident.tenant_id`; fail migration on DB error (never mark `006` complete while broken); record malformed legacy JSON rows as explicit unresolved repair records.
  3. Create `sentinel/migrations/postconditions.py` (`verify_migration_postconditions`, `repair_migration_backfills`) checking 006 backfill completeness, 007 zero plaintext RTSP URIs, 011 append-only Merkle triggers & per-tenant uniqueness, 012 zero legacy plaintext embeddings, 017 TEXT columns.
  4. Add `sentinelctl db verify` and `sentinelctl db repair --dry-run` subcommands and wire postconditions into `startup_validation.py`.
  5. Add `tests/test_migration_resilience_and_legacy_datasets.py` testing pre-006/pre-007/pre-011/pre-012 legacy SQLite schemas, simulated mid-backfill interruption & resume, malformed JSON repair reporting, and postcondition gating.
- **Verification:** `pytest tests/test_migration_resilience_and_legacy_datasets.py tests/test_migration_runner.py tests/test_migration_012.py tests/test_migrations_4_0.py`.
- **→ MILESTONE CUT: Bump version `4.0.0 → 4.1.0` via `scripts/bump_version.py`, update `CHANGELOG.md`, run `check_release.py`, commit & tag `v4.1.0`.**

---

## Milestone 2: `v4.1.0 → v4.2.0` (Ranks 9–16 — Outbound Security, Consent, Pipeline Replay, Cleanup Outbox, Face Versioning, GPU Scheduler, Fail-Closed Live, Merkle Proofs)

### Rank 9 — Notifications and outbound webhooks (Baseline: 7/10)
- **Suggestion:** Pin each connection to the validated resolved address, revalidate redirects/IPv6, and enforce outbound egress policy at the host/container layer.
- **Files:** `sentinel/utils/network.py`, `sentinel/notifications/webhook.py`, `sentinel/notifications/slack.py`, `sentinel/notifications/email.py`, `sentinel/auth/sso.py`, `sentinel/remote.py`, `sentinel/api/s3_archive.py`, `docs/OUTBOUND_DATA.md`, `tests/test_outbound_ssrf_pinning.py`.
- **Changes:**
  1. Fix **F-06**: harden `_is_disallowed_public_ip` for IPv4-mapped IPv6 (`::ffff:127.0.0.1`, `::ffff:169.254.169.254`), `sixtofour`, `teredo`, CGNAT (`100.64.0.0/10`), link-local, loopback, RFC1918, ULA.
  2. Implement `PinnedPublicAsyncTransport` (`httpx.AsyncHTTPTransport` backed by custom `httpcore` network backend dialing ONLY the validated resolved IP while preserving `Host` header and TLS `sni_hostname`, with `follow_redirects=False` and `trust_env=False`) + `create_safe_public_async_client`.
  3. Adopt across `webhook.py`, `slack.py`, `sso.py`, `remote.py`, and S3 probe; pin resolved IP + peer-address verification in `email.py` SMTP delivery.
  4. Document concrete container/host nftables egress rules in `docs/OUTBOUND_DATA.md`.
- **Verification:** `pytest tests/test_outbound_ssrf_pinning.py tests/test_webhooks_api.py tests/test_notifications.py`.

### Rank 10 — Face consent, onboarding, and jurisdiction policy (Baseline: 7/10)
- **Suggestion:** Add policy decision traces, expiry/withdrawal race tests, and an independently reviewed legal-policy matrix for supported jurisdictions.
- **Files:** `sentinel/compliance/gate.py`, `sentinel/compliance/jurisdictions.py`, `sentinel/faces/matching.py`, `sentinel/faces/gallery.py`, `sentinel/api/faces.py`, `docs/legal/JURISDICTION_POLICY_MATRIX.md` (new), `tests/test_face_policy_traces_and_races.py`.
- **Changes:**
  1. Add `PolicyDecisionStep` and ordered `decision_trace` + `rules_version` to `GateDecision` (`gate.py`), surfaced in `/api/faces/status` and `/api/faces/onboarding`.
  2. Add `expires_at: float | None` onto `Identity` (`matching.py`), populated in `load_gallery`, and enforce `expires_at > now` inside `Gallery.match()` so expired identities stop matching immediately even before the next retention sweep/reload.
  3. Add structured `counsel_review_status` metadata (`reviewed | pending_external_counsel`) to `JurisdictionRule` and publish `docs/legal/JURISDICTION_POLICY_MATRIX.md` (truthfully separating verified statutory rules from those pending external counsel sign-off).
  4. Add `tests/test_face_policy_traces_and_races.py` covering all 15 reason codes, expiry-boundary match cutoff without gallery reload, and concurrent withdrawal vs. in-flight crop/event persistence races.
- **Verification:** `pytest tests/test_face_policy_traces_and_races.py tests/test_compliance_gate.py`.

### Rank 11 — Alerting and core event pipeline (Baseline: 7/10)
- **Suggestion:** Add deterministic replay fixtures from camera frame through alert, tenant authorization, persistence, and client delivery.
- **Files:** `sentinel/alert_engine.py`, `tests/fixtures/replay_pipeline.py` (new), `tests/test_event_pipeline_e2e_replay.py`.
- **Changes:**
  1. Add injectable `clock: Callable[[], float] = time.monotonic` to `AlertEngine.__init__` for deterministic timing without monkeypatching global clocks.
  2. Build deterministic frame-to-client replay harness (`tests/fixtures/replay_pipeline.py` + `tests/test_event_pipeline_e2e_replay.py`) exercising `DetectionPipeline` -> `ByteTrack` -> `Zone` -> `AlertEngine` (dedup + flood collapse) -> Redis `sentinel:alerts` -> `alert_worker.persist_alert` (tenant/camera/zone auth, idempotency, notifications, webhooks) -> `finalize_clip` -> `live_relay` role-filtered & tenant-isolated delivery.
- **Verification:** `pytest tests/test_event_pipeline_e2e_replay.py tests/test_alert_worker.py`.

### Rank 12 — Media storage and path scoping (Baseline: 7/10)
- **Suggestion:** Put all deletion and external side effects behind a durable cleanup outbox with reconciliation and per-object completion state.
- **Files:** `sentinel/storage/cleanup_outbox.py` (new), `sentinel/faces/media.py`, `sentinel/footage/actions.py`, `sentinel/footage/wipe.py`, `sentinel/faces/persist.py`, `sentinel/api/faces.py`, `sentinel/api/provenance.py`, `sentinel/storage/s3_archiver.py`, `sentinel/maintenance.py`, `tests/test_cleanup_outbox.py`.
- **Changes:**
  1. Fix **F-03** (`sentinel/footage/actions.py:287`): fix broken import (`sentinel.faces.crypto` -> `sentinel.faces.media`) and remove silent `except Exception: pass`.
  2. Build `sentinel/storage/cleanup_outbox.py` (`enqueue_cleanup_items`, `process_cleanup_outbox`, `cleanup_summary_for_action`) backed by `CleanupOutboxItem` (`pending | completed | failed | dead_letter`, per-object `attempts`, `next_attempt_at`, `last_error`).
  3. Route `actions.py` (`camera.purge`), `wipe.py` (`_destroy_staged_media` / Redis purge), `faces/persist.py` (`erase_identity`, `apply_face_retention`), `api/faces.py` merge/erase, and `s3_archiver.py` local reclaim through the durable outbox + periodic reconciliation in `maintenance.py`.
  4. Gate legacy flat clip path fallback in `resolve_tenant_clip_path` (`api/provenance.py:135`) to `environment != "production"` (rejecting flat fallback strictly in production while preserving existing test/dev fixtures, and migrating clip tests to tenant-scoped paths).
- **Verification:** `pytest tests/test_cleanup_outbox.py tests/test_footage_integrity.py`.

### Rank 13 — Face recognition: detection, embedding, and gallery (Baseline: 6/10)
- **Suggestion:** Version the model/dimension/encryption metadata per embedding and implement an explicit, reversible gallery migration before enabling new models.
- **Files:** `sentinel/faces/model_manifest.py`, `sentinel/faces/gallery.py`, `sentinel/faces/engine.py`, `sentinel/faces/messages.py`, `sentinel/faces/service.py`, `sentinel/faces/persist.py`, `sentinel/faces/migration.py` (new), `sentinel/models/face.py`, `sentinel/migrations/runner.py` (Migration `025`), `sentinel/api/faces.py`, `tests/test_face_model_versioning_and_migration.py`.
- **Changes:**
  1. Fix **F-09**: define `EMBEDDING_MODELS: dict[str, EmbeddingModelSpec]` in `model_manifest.py` mapping `model_id -> (dim, input_size, encryption_version, sha256, size_bytes)`.
  2. Persist `embedding_dim` & `encryption_version` on `KnownFaceSample` / `FaceSuppressionTemplate` (Migration `025`); parameterize `encrypt_embedding`, `decrypt_embedding`, `encrypt_suppression`, `embedding_from_bytes` by `model` (checking exact dimension and AAD match on both encrypt and decrypt).
  3. Thread `embedding_model` & `embedding_dim` end-to-end (`service.py` -> `messages.py` -> `persist.py` -> `gallery.py`); fix `api/faces.py:1012-1035` to group samples by `embedding_model` when creating suppression templates.
  4. Implement `sentinel/faces/migration.py` (`GalleryModelMigration`: dual-partition shadow enrollment, per-identity coverage tracking, atomic cutover, reversible rollback retaining source-model samples until confirmed).
- **Verification:** `pytest tests/test_face_model_versioning_and_migration.py tests/test_faces_live.py tests/test_faces_tiered_enroll.py`.

### Rank 14 — GPU capability checks and VRAM ledger (Baseline: 6/10)
- **Suggestion:** Build a single process-aware GPU scheduler that pauses/resumes real workers, reconciles with NVML, and stores leases with independent expirations.
- **Files:** `sentinel/gpu_runtime/vram_ledger.py`, `sentinel/gpu_runtime/coordinator.py` (new), `sentinel/gpu_runtime/__init__.py`, `scripts/run_all_pipelines.py`, `sentinel/faces/service.py`, `sentinel/api/gpu_runtime.py`, `tests/test_vram_ledger_leases_and_coordinator.py`.
- **Changes:**
  1. Fix **F-08** (`vram_ledger.py`): replace shared-hash TTL renewal with per-lease independent expirations (`expires_at_ts` companion expiry ZSET / per-lease key pruned atomically before admission; heartbeats renew ONLY `owner_id == self.owner_id`, keeping `test_vram_ledger_4_0.py` compatible or updating it explicitly).
  2. Fix **F-07** (`coordinator.py` + `vram_ledger.py`): implement a Redis-backed process-aware GPU pause/resume coordinator with worker registration leases, pause requests with deadline, per-worker CUDA stream drain + ACK (`sentinel:gpu:pause_ack:{gpu_uuid}:{worker_id}`), and fail-closed refusal (`VRAMAllocationError`) if any registered live worker fails to ACK before releasing reservations; wire worker heartbeat/pause-poll hooks into `run_all_pipelines.py` and `faces/service.py`.
  3. Add `reconcile_with_nvml(probe_fn)` comparing logical ledger allocations against actual NVML `vram_used_mb` (`drift_mb`, `untracked_vram_warning`, `reconciled_at`), surfaced in `snapshot()` and `/api/system/gpu/ledger`.
- **Verification:** `pytest tests/test_vram_ledger_leases_and_coordinator.py tests/test_vram_ledger_4_0.py tests/test_gpu_runtime_ledger_and_voi.py`.

### Rank 15 — Live video over existing WebSocket/MJPEG path (Baseline: 6/10)
- **Suggestion:** Fail closed on revalidation failure and test authorization revocation during real long-lived streams under DB/network disruption.
- **Files:** `sentinel/api/stream_auth.py` (new shared helper), `sentinel/api/stream.py`, `sentinel/api/live.py`, `tests/test_stream_revalidation_fail_closed.py`.
- **Changes:**
  1. Fix **F-02**: extract unified fail-closed `revalidate_stream_ticket(db_bind_or_session, camera_id, ticket_payload)` used by BOTH `api/stream.py` and `api/live.py`.
  2. Return `False` (close immediately with explicit unavailable/revoked reason) on `db_bind is None` or ANY DB/unexpected exception — never fail open.
  3. Enforce ALL checks on every revalidation: `Camera.id == camera_id AND Camera.tenant_id == ticket.tenant_id AND deleted_at IS NULL`, `User.is_active`, `User.tenant_id == ticket.tenant_id`, `not User.password_change_required`, `User.token_version == ticket.token_version`, `User.role == ticket.role`, `AuthSession.user_id == user.id AND revoked_at IS NULL AND expires_at > now`, and `ticket.exp > now`.
  4. Add `tests/test_stream_revalidation_fail_closed.py` covering mid-stream DB `OperationalError`, Redis disconnect, session expiry, deactivation, role demotion, and cross-tenant camera mismatch across both MJPEG and WebSocket streams.
- **Verification:** `pytest tests/test_stream_revalidation_fail_closed.py tests/test_live_ws.py`.

### Rank 16 — Evidence clip creation and integrity (Baseline: 6/10)
- **Suggestion:** Recompute block hashes, prove inclusion against the signed sealed root, validate complete ordered ranges, and independently verify packaged evidence.
- **Files:** `sentinel/security/merkle_audit.py`, `sentinel/api/audit_chain.py`, `sentinel/provenance/verifier.py` (new), `sentinel/cli/sentinelctl.py`, `tests/test_merkle_proof_and_evidence_verifier.py`.
- **Changes:**
  1. Fix **F-01** (`merkle_audit.py` + `api/audit_chain.py`):
     - Recompute `compute_block_hash(...)` for `target_block` AND every block in `[range_start, range_end]`.
     - Verify complete, contiguous, ordered sequence numbers (`list(range(range_start, expected_end + 1))`) and unbroken `prev_hash` linkage (`GENESIS_PREV_HASH` at seq 1).
     - Require `computed_merkle_root == seal.merkle_root` and verify `MerkleTree.verify_proof(recomputed_target_hash, proof, seal.merkle_root)`.
     - Expose separate booleans `sealed`, `block_hash_valid`, `range_valid`, `inclusion_valid`, `root_matches_seal` (`bool | None` when unsealed), `seal_verified` (`bool | None` when unsealed), and `valid` (when sealed: requires all 5 checks; when unsealed: `block_hash_valid & range_valid & inclusion_valid` with `sealed=False`, preserving `test_audit_chain_api.py:35-38`).
  2. Implement `sentinel/provenance/verifier.py` (`verify_evidence_bundle`) + `sentinelctl evidence verify <bundle>` independently verifying clip SHA-256, receipt Ed25519 signature, epoch seal signature, and Merkle inclusion proof without trusting DB booleans.
  3. Add tamper test suite (`payload_json` edit, `block_hash` edit, missing leaf, reordered leaf, forged seal, offline bundle tamper).
- **Verification:** `pytest tests/test_merkle_proof_and_evidence_verifier.py tests/test_merkle_audit.py`.
- **→ MILESTONE CUT: Bump version `4.1.0 → 4.2.0`, update `CHANGELOG.md`, run `check_release.py`, commit & tag `v4.2.0`.**

---

## Milestone 3: `v4.2.0 → v4.3.0` (Ranks 17–24 — Footage Outbox, Tickets, PAD, Camera Creds, Incident VLM, Observability, OpenAPI SDKs, Frontend WHEP)

### Rank 17 — Footage dual-owner workflow and destructive actions (Baseline: 6/10)
- **Suggestion:** Use a transactional outbox/state machine so deletion, cleanup, and Merkle append are retryable and the action is final only after all required work is verified.
- **Files:** `sentinel/footage/changes.py`, `sentinel/footage/executor.py`, `sentinel/footage/actions.py`, `sentinel/footage/wipe.py`, `sentinel/api/footage_changes.py`, `sentinel/maintenance.py`, `tests/test_footage_outbox_state_machine.py`.
- **Changes:**
  1. Fix **F-12** & **F-03** end-to-end: add non-final status `EXECUTED_PENDING_FINALIZATION` to `FootageChangeRequest`.
  2. In `executor.py`, atomically commit handler DB changes + `merkle_append` outbox item + all required `CleanupOutboxItem` rows in the SAME transaction, then run immediate finalize attempt; transition to final `EXECUTED` ONLY after BOTH Merkle execution block (`merkle_block_seq` persisted) AND every required cleanup outbox item are verified `completed`.
  3. Reconcile pending finalizations & detect stale `EXECUTING` requests in `run_due_footage_changes` and `maintenance.py`; expose `pending_finalization_count` and `stuck_executing_count` in `/api/footage-changes`.
- **Verification:** `pytest tests/test_footage_outbox_state_machine.py tests/test_footage_executor.py tests/test_footage_integrity.py`.

### Rank 18 — Authentication-linked stream tickets (Baseline: 6/10)
- **Suggestion:** Bind tickets to tenant, camera, user, session expiry, and audience; close on any revalidation error and test revocation races.
- **Files:** `sentinel/api/stream.py`, `sentinel/api/live.py`, `tests/test_stream_tickets_hardening.py`.
- **Changes:**
  1. Standardize ticket payload in `create_stream_ticket` for ALL 4 purposes (`live`, `stream`, `preview`, `whep`): always bind `user_id`, `tenant_id`, `camera_id`, `purpose`, `audience = f"stream:{purpose}"`, `role`, `token_version`, `sid`, `exp`, `session_exp` (from `AuthSession.expires_at`), `issued_at`.
  2. Align `issue_ticket` and `redeem_ticket` Redis failure policy: refuse `live` and `whep` with HTTP 503 when Redis is down (and disallow process-local fallback in `production`).
  3. Validate `audience`, `exp`, and `session_exp` inside `redeem_ticket`, and call fail-closed `revalidate_stream_ticket` inside `mediamtx_http_auth` before authorizing WHEP reads.
- **Verification:** `pytest tests/test_stream_tickets_hardening.py`.

### Rank 19 — Face presentation-attack detection (PAD) (Baseline: 5/10)
- **Suggestion:** Require a pinned, health-checked PAD model under policy; treat abstention/unavailable as no match and validate with a documented attack dataset.
- **Files:** `sentinel/faces/model_manifest.py`, `sentinel/faces/pad.py`, `sentinel/faces/live.py`, `sentinel/config.py`, `sentinel/models/face.py`, `sentinel/migrations/runner.py` (Migration `026`), `scripts/download_models.py`, `docs/FACE_PAD_EVALUATION.md` (new), `tests/test_face_pad_policy.py`, `tests/test_face_pad.py`, `tests/test_faces_live.py`, `tests/test_faces_catalog_diagnostics_api.py`.
- **Changes:**
  1. Fix **F-04**: pin `minifasnet-v2-80` in a dedicated `PAD_MODELS` registry in `model_manifest.py` (preserving exact `FACE_MODELS` keys checked by `test_faces_engine.py:33`) and wire into `scripts/download_models.py --face`.
  2. Add `pad_policy: Literal["required", "advisory", "disabled"] = "required"` and `pad_ir_policy: Literal["abstain_block", "allow_ir_exempt"] = "abstain_block"` to `FacesConfig` & `FaceSettings` (Migration `026`).
  3. Harden `MiniFASNetPAD`: add `health_check()` startup self-test, monochrome/IR detection returning `PADResult(is_live=False, is_ir_abstain=True, status="ir_abstain")` (fail-closed — NEVER `is_live=True` on abstention!), and error status returning `is_live=False`; update monochrome test crops in `tests/test_face_pad.py` to non-monochrome RGB + add explicit IR abstention tests.
  4. Wire `LiveFaceStage.from_models_dir` to load and health-check verified `MiniFASNetPAD`; when `pad_policy == "required"` and PAD is unavailable/unhealthy/abstained, block face matching (`pad_ok = False`, funnel `skip_pad_unavailable` / `skip_pad_ir_abstain`) and publish degraded PAD status; pass explicit `pad_policy="disabled"` in existing `LiveFaceStage` unit tests that construct without `pad_gate`.
  5. Document attack-dataset validation protocol (print/replay/mask/IR benchmark harness) in `docs/FACE_PAD_EVALUATION.md` and validate with deterministic synthetic attack fixtures.
- **Verification:** `pytest tests/test_face_pad_policy.py tests/test_face_pad.py tests/test_faces_live.py`.

### Rank 20 — Camera credential protection and migrations (Baseline: 5/10)
- **Suggestion:** Make migration atomic/resumable, verify every stored URI is encrypted, and block readiness until unresolved credentials are repaired.
- **Files:** `sentinel/utils/camera_source.py`, `sentinel/migrations/runner.py` (007 + Migration `027` post-007 verification), `sentinel/api/system.py`, `sentinel/cli/sentinelctl.py`, `scripts/run_all_pipelines.py`, `tests/test_camera_credential_migration_007.py`.
- **Changes:**
  1. Fix **F-05**: reuse `is_camera_uri_protected` and `scan_unprotected_camera_uris` from `camera_source.py` (added in Rank 8).
  2. Fix Migration `007` so any conversion error records failed row IDs and raises (NEVER marking `007` applied while plaintext RTSP rows remain); add post-007 audit pass in Migration `027` to catch legacy DBs where `007` was previously recorded.
  3. Block `/api/ready` (`503`, `credential_protection="unresolved"` — keeping `/api/system/status` at its exact 5-key contract) whenever any RTSP row lacks `enc:v1:` or has unresolved credential repair state; quarantine unresolved cameras in `run_all_pipelines.py`.
  4. Add `sentinelctl cameras verify-credentials [--repair]`.
- **Verification:** `pytest tests/test_camera_credential_migration_007.py`.

### Rank 21 — Incident VLM triage (Baseline: 4/10)
- **Suggestion:** Retrieve authorized retained frames, dispatch to a real local runner, record actual evaluated-frame count, and never cache failure/no-op as a completed triage.
- **Files:** `sentinel/config.py`, `sentinel/services/edge_vlm.py`, `sentinel/services/incident_frames.py` (new shared tenant-scoped decrypting keyframe extractor), `sentinel/api/incidents.py`, `tests/test_edge_vlm_triage.py`.
- **Changes:**
  1. Fix **F-10**: add `VLMConfig(enabled=False, local_endpoint=None, max_frames=4, timeout_s=30.0, vram_budget_mb=2048)`.
  2. Create `sentinel/services/incident_frames.py` loading authorized retained incident snapshots/clips through tenant-scoped decrypting media paths and extracting up to `max_frames` face-masked keyframes.
  3. Replace hardcoded `"Local VLM sidecar dispatch ready"` in `edge_vlm.py:118` with a real bounded HTTP POST (`httpx.Client(trust_env=False, follow_redirects=False)`) to validated local VLM endpoint, passing all bounded frames and returning truthful `frames_evaluated`, `model_id`, and `status: completed | unavailable | skipped_vram_exclusive | failed`; require coordinator pause ack when `suspend_mode=True`.
  4. In `api/incidents.py`, ONLY cache `incident.vlm_summary_json` when `result["status"] == "completed"` (never serve `unavailable`/`failed` as cached triage).
- **Verification:** `pytest tests/test_edge_vlm_triage.py`.

### Rank 22 — Runtime metrics and operational observability (Baseline: 5/10)
- **Suggestion:** Instrument end-to-end capability states, GPU memory/process ownership, and deletion/migration failures with tenant-safe labels and actionable health thresholds.
- **Files:** `sentinel/metrics/exporter.py`, `sentinel/api/metrics.py`, `sentinel/services/live_metrics.py`, `tests/test_metrics_observability.py`.
- **Changes:**
  1. Fix Prometheus label value escaping (`\`, `"`, `\n`) in `exporter.py`.
  2. Replace hardcoded `0.0` GPU utilization/VRAM gauges in `sample_hardware_metrics` with real `probe_nvidia_gpu(0)` + Redis `INFERENCE_STATUS_KEY` / `VRAMLedger` snapshot fallback.
  3. Register and export `sentinel_capability_ready{capability}`, `sentinel_vram_slot_used_mb{slot}`, `sentinel_vram_drift_mb`, `sentinel_pad_attempts_total{tenant_id,outcome}` (zero/empty until Rank 32 wires live PAD producer), `sentinel_cleanup_outbox_pending`, `sentinel_cleanup_outbox_failed`, `sentinel_migration_unresolved_rows`, `sentinel_risk_drift_state` (zero/nominal until Rank 30 wires `RiskDriftMonitor`).
  4. Call `await sample_live_metrics()` in `/api/metrics/summary` as well and enforce tenant-safe label policy (no PII/unbounded labels).
- **Verification:** `pytest tests/test_metrics_observability.py`.

### Rank 23 — SDKs and client integration (Baseline: 5/10)
- **Suggestion:** Generate typed clients from an authoritative OpenAPI schema and run contract tests for auth refresh, streaming, pagination, errors, and version compatibility.
- **Files:** `sentinel/sdk/generator.py`, `sentinel/api/sdk.py`, `tests/test_sdk_contracts.py`.
- **Changes:**
  1. Pass `request.app.openapi()` into `SDKGenerator`, embed `openapi.json` + SHA-256 + `sentinel.version.__version__`, and generate Python, TypeScript, and Go models/clients directly from the authoritative OpenAPI spec (fixing mismatched `SystemStatus`, `Camera`, `Alert` schemas, adding cookie/Bearer auth refresh, pagination helpers, WebSocket/stream ticket helpers, and typed `SentinelAPIError`).
  2. Add `tests/test_sdk_contracts.py` dynamically loading the generated Python SDK against `httpx.AsyncClient(transport=ASGITransport(app=app))` for login/refresh, cameras, alerts pagination, system status, stream tickets, and 401/404/422 error parsing, plus syntax/schema verification for TS and Go outputs.
- **Verification:** `pytest tests/test_sdk_contracts.py`.

### Rank 24 — Frontend dashboard and live player (Baseline: 5/10)
- **Suggestion:** Wire a real configuration capability flow, gate WHEP on first decoded frame, implement complete ICE/trickle/timeout handling, and test on target browsers/networks.
- **Files:** `frontend/src/lib/api.ts`, `frontend/src/hooks/useStreamConfig.ts` (new), `frontend/src/components/live/AIVisionPlayer.tsx`, `frontend/src/pages/Dashboard.tsx`, `frontend/src/pages/LiveView.tsx`, `frontend/src/content/knowledgeMonitor.ts`, `frontend/src/components/live/__tests__/AIVisionPlayer.test.tsx`.
- **Changes:**
  1. Fix **F-16 (frontend)**: add `useStreamConfig()` fetching `GET /api/stream/config` and pass `whepEnabled`, `whepIceServers`, `whepPath` into ALL THREE `AIVisionPlayer` production call sites (`Dashboard.tsx:319`, `LiveView.tsx:317`, `LiveView.tsx:399`).
  2. Implement full WHEP playback in `AIVisionPlayer.tsx`: `new RTCPeerConnection({ iceServers })`, ICE gathering completion with bounded timeout + RFC 9725 trickle-ICE `PATCH` to `Location` + `DELETE` on unmount, `<video>` `ontrack` binding, **first-decoded-frame gate** (`requestVideoFrameCallback` / `loadeddata` + `videoWidth > 0`) before suppressing WS JPEG frames, automatic fallback to WS on ICE `failed`/`disconnected`/stall, and visible transport badge (`WebRTC` / `WS Fallback`).
  3. Update stale copy in `knowledgeMonitor.ts:98`, add Vitest unit/contract tests (`AIVisionPlayer.test.tsx`), and rebuild `frontend` so `sentinel/web/static/index.html` stays synced for `check_release.py`.
- **Verification:** `cd frontend && npm run lint && npm run test:run && npm run build`.
- **→ MILESTONE CUT: Bump version `4.2.0 → 4.3.0`, update `CHANGELOG.md`, run `check_release.py`, commit & tag `v4.3.0`.**

---

## Milestone 4: `v4.3.0 → v4.4.0` (Ranks 25–32 — Zero-Copy Decode, WHEP/NVENC, Privacy Redaction, Optical Tamper, ST-GCN, E-Process Drift, Sensor Fusion, PAD Eval)

### Rank 25 — GPU video decode and "zero-copy" pipeline (Baseline: 4/10)
- **Suggestion:** Keep frames in GPU/NVMM buffers through mask, detector, and encoder; instrument actual bytes copied and benchmark supported NVIDIA platforms.
- **Files:** `sentinel/inference/zero_copy_decode.py`, `scripts/run_all_pipelines.py`, `sentinel/config.py`, `tests/test_zero_copy_decode.py`.
- **Changes:**
  1. Fix **F-17**: make `CapturedGPUFrame` keep `frame=None` when GPU tensor consumers (`gpu_rgb_chw`) consume it directly, with lazy `ensure_cpu_bgr()` incrementing `d2h_bytes_copied` / `host_copies_count` ONLY when a CPU consumer explicitly requests host bytes.
  2. Implement `nvjpeg` (`torchvision.io.decode_jpeg(..., device="cuda")`) and `ffmpeg_pinned` in `_ensure_open`; explicitly qualify backends (`zero_copy_active: bool`, `decode_mode: "gpu_zero_copy" | "gpu_lazy_d2h" | "host_copy_fallback"`) and wire `inference.decode_backend` into `run_all_pipelines.py` + `sentinel:inference:status` telemetry (`d2h_bytes_copied`, `h2d_bytes_copied`).
  3. Add benchmark harness helper & unit/integration tests verifying `d2h_bytes_copied == 0` on GPU-only path and VRAM `SLOT_MEDIA_CODECS` cleanup.
- **Verification:** `pytest tests/test_zero_copy_decode.py`.

### Rank 26 — WHEP/NVENC/MediaMTX live transport (Baseline: 4/10)
- **Suggestion:** Complete signaling, ICE candidate exchange, port/firewall configuration, NVENC lifecycle, browser fallback, and a real camera-to-browser release test.
- **Files:** `nginx/mediamtx.yml`, `nginx/sentinel.conf`, `docker-compose.yml`, `sentinel/api/stream.py`, `sentinel/inference/live_nvenc.py`, `scripts/run_all_pipelines.py`, `tests/test_whep_transport_contracts.py`.
- **Changes:**
  1. Fix **F-16 (backend/infra)**: change `nginx/mediamtx.yml` `rtspAddress` from `127.0.0.1:8554` to `:8554` (internal `transient` network), add `MTX_WEBRTCADDITIONALHOSTS` + `${SENTINEL_WEBRTC_UDP_PORT:-8189}:8189/udp` in `docker-compose.yml`, proxy `/whep/` in `nginx/sentinel.conf` preserving `Location` header for `PATCH`/`DELETE`, and require a shared publish secret in `/api/internal/mediamtx/auth` (no longer blindly trusting any RFC1918 IP).
  2. Implement `LiveEncoderManager` in `sentinel/inference/live_nvenc.py` managing demand-gated per-camera `LiveNVENCStreamer` start/stop + `SLOT_MEDIA_CODECS` release, wired into `scripts/run_all_pipelines.py` when `config.streaming.whep_enabled and config.streaming.live_nvenc_enabled`; honestly track SEI muxing status (`sei_embedded: bool`) rather than discarding `sei_nal` silently.
  3. Add `tests/test_whep_transport_contracts.py` verifying compose/nginx/mediamtx config contracts, publish auth secret enforcement, demand-gated NVENC lifecycle, and single-use WHEP ticket consumption.
- **Verification:** `pytest tests/test_whep_transport_contracts.py`.

### Rank 27 — Privacy redaction and disclosure exports (Baseline: 6/10)
- **Suggestion:** Add verifiable redaction manifests, failure-safe export states, and pixel-level test fixtures proving sensitive regions cannot leak in exported media.
- **Files:** `sentinel/inference/privacy_redactor.py`, `sentinel/api/privacy.py`, `tests/test_privacy_disclosure_export.py`.
- **Changes:**
  1. Fix critical stub in `sentinel/api/privacy.py:295`: remove `np.zeros((64, 64, 3))` dummy frame! Load actual tenant-scoped retained incident frames via `sentinel/services/incident_frames.py` (or fail closed with `status="failed"` if no retained frames or redaction boxes/detector are available).
  2. Make `DisclosurePack` lifecycle failure-safe (`pending -> completed | failed`), write ZIP atomically (`.tmp` + `os.replace`), and add owner-only `GET /api/privacy/disclosure-packs/{pack_id}/download` and `/verify` endpoints.
  3. Upgrade `privacy_redactor.py`: record per-frame `redaction_method`, `pixel_block`, `redacted_region_count` in `manifest.json`; add `verify_disclosure_pack_zip(zip_path, public_key_pem)` checking all PNG hashes + Ed25519 signature; fix `_boxes_overlap` to subtract exempt regions at pixel-mask level so bystander pixels sticking outside an exempt box can NEVER leak!
  4. Add pixel-level leak proof tests (high-frequency checkerboard inside redact region must collapse to uniform block color with zero residual leakage; tampered PNG/manifest rejected) and update `tests/test_privacy_redactor.py` to seed a retained frame + add fail-closed frameless incident test.
- **Verification:** `pytest tests/test_privacy_disclosure_export.py`.

### Rank 28 — Optical tamper forensics (Baseline: 4/10)
- **Suggestion:** Wire it into the production stage graph with explicit thresholds, bounded latency, GPU/CPU fallback policy, and replay-based camera-tamper validation.
- **Files:** `sentinel/config.py`, `sentinel/inference/tamper_cuda.py`, `scripts/run_all_pipelines.py`, `tests/test_tamper_forensics_pipeline.py`.
- **Changes:**
  1. Fix **F-18 (tamper)**: add `TamperConfig(enabled=True, check_hz=1.0, hold_s=2.0, cooldown_s=120.0, laplacian_blur_threshold=18.0, entropy_blackout_threshold=1.6, ssim_redirect_threshold=0.35, device="auto")` in `config.py`.
  2. Upgrade `TamperForensicsStage`: add per-camera cadence throttle (`check_hz`), explicit GPU/CPU placement policy + `device_used`/`latency_ms` fields, `reset_reference(camera_id)` hook for PTZ slew / IR transitions, and `status()` snapshot.
  3. Wire into `scripts/run_all_pipelines.py`, emitting confirmed `camera_tamper` alerts to `sentinel:alerts` and publishing tamper health into `sentinel:inference:status`.
  4. Add replay tests covering blackout, occlusion, blur/spray, redirect, gradual day->night non-alarm, PTZ reset, and end-to-end alert queue emission.
- **Verification:** `pytest tests/test_tamper_forensics_pipeline.py`.

### Rank 29 — Early-warning patterns and causal ST-GCN (Baseline: 4/10)
- **Suggestion:** Train on versioned, consented/labeled data with a reproducible pipeline; sign and load model artifacts, calibrate outputs, and evaluate causal performance before enabling alerts.
- **Files:** `sentinel/patterns/manifest.py`, `sentinel/patterns/stgcn.py`, `sentinel/patterns/stage.py`, `scripts/train_stgcn_precursors.py`, `tests/test_stgcn_manifest_signing_and_status.py`.
- **Changes:**
  1. Building on Items 1–5 already landed in `.worktrees/sentinel-4.5`: add Ed25519 `signature_b64`, `signer_fingerprint`, `dataset_version`, `dataset_kind`, and held-out `eval_metrics` (`val_pr_auc`, `val_ece`, `lead_time_s`, `shadow_fpr`) to `STGCNManifest` and verify signature when signing pubkey is configured.
  2. Default `CausalSTGCNForecaster(..., allow_untrained=False)` so production code can NEVER instantiate random/untrained weights silently (update `tests/test_stgcn_causal.py:81,119` to explicitly opt in with `allow_untrained=True`).
  3. Expose full `"stgcn"` provenance/calibration/active-reason status inside `PatternStage.status()` (`GET /api/patterns/status`), plus shadow-mode gating before enabling live ST-GCN alert fusion.
- **Verification:** `pytest tests/test_stgcn_manifest_signing_and_status.py tests/test_stgcn_training_and_load.py`.

### Rank 30 — E-process and conformal risk scoring (Baseline: 6/10)
- **Suggestion:** Publish calibration datasets and drift monitors; add replay tests for false-alarm control, missing observations, and distribution shifts.
- **Files:** `sentinel/risk/drift.py` (new), `sentinel/risk/manifest.py`, `sentinel/patterns/stage.py`, `sentinel/api/risk.py`, `tests/fixtures/risk_calibration_replay.json` (new), `tests/test_risk_calibration_replay.py`.
- **Changes:**
  1. Implement `RiskDriftMonitor` (`sentinel/risk/drift.py`) tracking per-`(camera_id, pattern)` rolling OOD abstention rate, `alpha_t` floor pressure (`alpha_t <= 0.25 * alpha_target`), and two-window Page-Hinkley / KS drift on `eta_eff`; wire into `PatternStage`, `GET /api/patterns/risk/status`, and Prometheus `sentinel_risk_drift_state`.
  2. Add optional Ed25519 `signature_b64`, `calibration_dataset_sha256`, and `calibration_summary` to `ENetManifest`.
  3. Publish deterministic versioned calibration replay fixture + suite verifying null FPR control (`<= alpha + margin`), missing-observation gap resets (`> max_gap_s`), regime shift ACI recovery, and OOD abstention + drift alerting.
- **Verification:** `pytest tests/test_risk_calibration_replay.py tests/test_enet_v45_fusion.py`.

### Rank 31 — Multi-modal sensor fusion (radar, thermal, acoustic) (Baseline: 4/10)
- **Suggestion:** Add timestamped hardware-in-loop fixtures, calibration workflows, per-sensor health, and fail-safe degraded-mode behavior with measured fusion quality.
- **Files:** `sentinel/sensors/fusion.py` (new), `sentinel/api/sensors.py`, `sentinel/api/acoustic.py`, `tests/test_multimodal_sensor_fusion.py`.
- **Changes:**
  1. Implement `MultiModalFusionEngine` (`sentinel/sensors/fusion.py`) with monotonic timestamp alignment (`max_skew_s`), tenant-scoped `(tenant_id, sensor_id)` state, per-sensor health (`online | stale | uncalibrated | offline`), and fail-safe degraded-mode operation (`active_modalities`, `degraded_modalities`, `radar_only_privacy` respected).
  2. Fix tenant scoping of in-memory radar/thermal/acoustic adapters in `api/sensors.py` & `api/acoustic.py`; persist `AcousticArrayStage` per `(tenant_id, camera_id)` instead of recreating per request; allow homography matrix upload & validation in `ThermalConfigCreate`; add `GET /api/sensors/health`; honestly label scalar-only thermal probes as `synthetic_probe=True`.
  3. Add timestamped HIL replay fixtures measuring cross-modal fusion quality, clock-skew rejection, sensor-drop degraded fallback, and tenant isolation.
- **Verification:** `pytest tests/test_multimodal_sensor_fusion.py`.

### Rank 32 — Face PAD evaluation and biometric telemetry (Baseline: 3/10)
- **Suggestion:** Thread tenant/model context through calls and separate operational telemetry from labeled, independently benchmarked evaluation with confidence intervals.
- **Files:** `sentinel/faces/pad.py`, `sentinel/faces/live.py`, `sentinel/api/faces.py`, `tests/test_face_pad_telemetry_and_eval.py`.
- **Changes:**
  1. Fix **F-22**: thread `tenant_id` from camera gate context through `LiveFaceStage` -> `MiniFASNetPAD.check_liveness(..., tenant_id=...)` -> `PADOperationalTelemetry` (recording per-tenant unlabeled operational counts: `attempts`, `live_pass`, `spoof_reject`, `ir_abstain`, `error_blocked`, `model_version`, `model_sha256`).
  2. Implement `evaluate_labeled_pad_dataset(samples)` computing ISO/IEC 30107-3 APCER, BPCER, ACER with 95% Wilson score confidence intervals, strictly separated from operational live traffic.
  3. Expose tenant-scoped `GET /api/faces/pad/telemetry` (explicitly marked `not_certification_evidence: true`) and owner/admin `POST /api/faces/pad/evaluate` (labeled benchmark evaluation).
- **Verification:** `pytest tests/test_face_pad_telemetry_and_eval.py`.
- **→ MILESTONE CUT: Bump version `4.3.0 → 4.4.0`, update `CHANGELOG.md`, run `check_release.py`, commit & tag `v4.4.0`.**

---

## Milestone 5: `v4.4.0 → v4.5.0` (Ranks 33–40 — Federated Privacy, Consensus Mesh, Signed OTA, Sandboxed Plugins, KeyVault, Admin CLI, Readiness, Failure-Path Suite & Release)

### Rank 33 — Federated DP-FedAvg (Baseline: 3/10)
- **Suggestion:** Persist a transactional privacy accountant, authenticate each site, reject duplicate/forged participants, and add restart/concurrency budget-exhaustion tests.
- **Files:** `sentinel/models/fleet.py`, `sentinel/migrations/runner.py` (Migration `028`), `sentinel/federated/dp_fedavg.py`, `sentinel/api/federated.py`, `tests/test_federated_dp.py`.
- **Changes:**
  1. Fix **F-14**: add `DPPrivacyAccountant` and `FederatedSiteKey` ORM models + Migration `028` (with unique `(round_id, site_id)`).
  2. Require Ed25519 signature per `SiteGradientUpdate` bound to `(tenant_id, round_nonce, pattern, model_id, scorer_version, site_id, canonical_delta)`, verified against enrolled `FederatedSiteKey`s; reject duplicate `site_id`s and nonce replays.
  3. Remove process-local `_tenant_coordinators` budget state; perform round admission + epsilon budget check + debit inside a single serialized DB transaction so restarts preserve budget and concurrent requests cannot overspend.
  4. Add owner-only site-key enrollment endpoint and tests for restart durability, concurrent budget exhaustion, duplicate site rejection, and forged/replayed signature rejection.
- **Verification:** `pytest tests/test_federated_dp.py`.

### Rank 34 — Mesh orchestration / claimed Raft behavior (Baseline: 2/10)
- **Suggestion:** Implement a vetted consensus protocol or remove the Raft claim; prove leader changes, fencing, split-brain safety, and workload handoff under partition tests.
- **Files:** `sentinel/mesh/orchestrator.py`, `sentinel/api/mesh.py`, `sentinel/models/mesh.py`, `sentinel/migrations/runner.py` (Migration `029`), `tests/test_mesh_failover_and_fencing.py`, `tests/test_mesh_cluster.py`, `tests/test_mesh_api.py`.
- **Changes:**
  1. Fix **F-20**: remove inaccurate "Raft consensus" claims everywhere; replace with an honest **Quorum-Fenced Leader Lease & Two-Phase Stream Handoff Protocol**:
     - Track total configured cluster membership (`total_nodes`, NOT just currently healthy peers) so an isolated minority partition (`votes < floor(total_nodes/2) + 1`) can NEVER elect itself leader.
     - Persist durable `term` (`fencing_token`) and `voted_for` per election; require explicit `RequestVote` peer responses or atomic DB/Redis CAS leader lease with strict monotonic fencing token rejection of stale leaders.
     - Fix `sentinel/api/mesh.py:301` bug (`orch.peers`, not `_nodes`).
     - In `failover_node`: use two-phase stream handoff (`pending_handoff -> active | handoff_failed`) with fencing token and bounded target-node ACK handshake (never claiming evacuated streams if the target peer does not ACK).
- **Verification:** `pytest tests/test_mesh_failover_and_fencing.py`.

### Rank 35 — OTA / fleet update (Baseline: 2/10)
- **Suggestion:** Implement a complete signed update pipeline with artifact hash verification, staged install, health-gated activation, rollback, and anti-rollback persistence.
- **Files:** `sentinel/fleet/ota.py`, `sentinel/api/fleet.py`, `sentinel/models/fleet.py`, `sentinel/migrations/runner.py` (Migration `030`), `tests/test_fleet_ota.py`.
- **Changes:**
  1. Fix **F-21**: recompute and verify `manifest_sha256 == sha256(canonical_manifest)` inside `verify_ota_manifest`; verify Ed25519 signatures against a dedicated release-authority public key (refusing self-signed local appliance vault key in production).
  2. Add durable `OTAAntiRollbackState` (persisted monotonic `applied_sequence` that never regresses even if bundle rows are pruned) and full `OTAStateMachine`: `manifest_staged -> artifact_verified -> installed_staged -> canary_active -> rolled_out | rolled_back`.
  3. Add artifact upload/streaming SHA-256 verification (`POST /api/fleet/ota/bundles/{bundle_id}/artifact`), health-gated activation (requires verified artifact + passing health check before `canary_active`/`rolled_out`), and auditable rollback with Merkle log entry.
- **Verification:** `pytest tests/test_fleet_ota.py`.

### Rank 36 — Plugin execution and isolation (Baseline: 2/10)
- **Suggestion:** Define a stable plugin protocol and either execute signed plugins in a resource-limited sandbox with capability grants or clearly expose registration-only status.
- **Files:** `sentinel/plugins/registry.py`, `sentinel/plugins/sandbox.py` (new), `sentinel/api/plugins.py`, `tests/test_plugins_sandbox.py`, `tests/test_plugin_api.py`, `tests/test_plugin_registry.py`.
- **Changes:**
  1. Fix **F-19**: delete `GenericVisionDetector` hardcoded synthetic bounding box stub from `sentinel/plugins/registry.py:517-533`.
  2. Define a strict declarative plugin protocol:
     - Metadata-only registrations persist as `execution_mode="metadata_only"`, `is_active=False`, reserve **0 MB** in `VRAMLedger`, and `/execute` returns `501` (`plugin_not_executable_metadata_only`) rather than fake detections.
     - Executable plugins must provide a signed ONNX detector bundle (`manifest.json` + Ed25519 signature + `model.onnx` SHA-256 + explicit capability grants) executed inside an isolated `multiprocessing` spawn worker (`sentinel/plugins/sandbox.py`) enforcing `RLIMIT_AS`, `RLIMIT_CPU`, stripped environment, read-only model path, and strict timeout kill.
- **Verification:** `pytest tests/test_plugins_sandbox.py`.

### Rank 37 — KeyVault / hardware-backed key custody (Baseline: 4/10)
- **Suggestion:** Use TPM-sealed key material or an external KMS, separate wrapping secrets from host identifiers, and test boot/restore/rotation/recovery paths.
- **Files:** `sentinel/provenance/key_vault.py`, `docker-compose.yml`, `tests/test_key_vault_custody.py`.
- **Changes:**
  1. Fix **F-13**: introduce `VaultWrapProvider` abstraction with 3 backends:
     - `TPM2WrapProvider` (`tpm2_pytss` ESAPI PCR `(0,7)` seal/unseal when `/dev/tpmrm0` + `tpm2_pytss` are present, truthful status otherwise).
     - `ExternalSecretWrapProvider` reading an operator/KMS wrap secret outside `sentinel-data` (`SENTINEL_VAULT_WRAP_KEY_FILE`, e.g. `/run/secrets/vault_wrap_key`) combined via HKDF so copying `sentinel-data` + `/etc/machine-id` cannot unseal the vault.
     - `HostBoundSoftwareWrapProvider` explicitly labeled `backend_type="host_bound_software_ratchet"`, `custody_assurance="host_bound_only"` emitting production startup/readiness warnings.
  2. Implement `rewrap_sealed_state(new_provider)` for live wrap-key rotation + recovery verification helper; add optional secret mount in `docker-compose.yml`.
- **Verification:** `pytest tests/test_key_vault_custody.py`.

### Rank 38 — CLI and administration workflows (Baseline: 6/10)
- **Suggestion:** Add dry-run previews, idempotent execution IDs, explicit postcondition checks, and audit-linked operator outcomes for destructive commands.
- **Files:** `sentinel/cli/sentinelctl.py`, `sentinel/api/admin.py`, `scripts/restore_backup.py`, `tests/test_cli_sentinelctl.py`, `tests/test_admin.py`.
- **Changes:**
  1. Make `sentinelctl` truthful: `cmd_version` reads real `capability_manifest(load_config())` & `KeyVault` status (no hardcoded `[✓]` claims for Raft/TPM/DeepStream); `cmd_camera_test` runs real bounded TCP/RTSP/file probe and exits non-zero on failure (deleting `"Synthetic probe mock"`); `cmd_benchmark` honestly labels resize microbenchmark unless `--model` is supplied; `cmd_doctor` probes DB migrations, Redis, GPU, models, KeyVault custody, and disk thresholds (`--json`).
  2. Add `--dry-run`, `--execution-id`, postcondition verification, and audit logging to mutating CLI/admin paths (`POST /api/admin/config/push`, `DELETE /api/admin/users/{id}`, `scripts/restore_backup.py`) with `Idempotency-Key` replay safety.
- **Verification:** `pytest tests/test_cli_sentinelctl.py tests/test_admin.py`.

### Rank 39 — Watchdog and health monitoring (Baseline: 6/10)
- **Suggestion:** Make readiness probe real camera/GPU/model/storage/queue dependencies and expose degradation rather than allowing placeholder modules to look healthy.
- **Files:** `sentinel/api/system.py`, `sentinel/main.py`, `sentinel/watchdog/health.py`, `sentinel/watchdog/runner.py`, `sentinel/capabilities.py`, `tests/test_watchdog_and_readiness.py`.
- **Changes:**
  1. Upgrade `/api/ready` and `/api/system/readiness` (while preserving `GET /api/system/status`'s exact 5-key contract checked by `test_system_api.py:252-254`) to check real dependencies: DB, primary Redis, `redis-transient`, migration/credential postconditions, cleanup outbox dead-letters, storage mount existence & threshold, required YOLO/face/PAD models, KeyVault custody mode, MediaMTX readiness when `whep_enabled=true`, and active worker heartbeats. Return HTTP `503` with explicit `degraded_reasons` on `/api/ready` when required dependencies fail.
  2. Fix `sentinel/watchdog/health.py:99-102` (never mask missing `data_dir` mount as `disk_percent=0.0` — report `mount_missing=True`, `status="critical"`) and wire `ProcessMonitor` into `sentinel/watchdog/runner.py` (removing hardcoded `"safe_mode": False`).
- **Verification:** `pytest tests/test_watchdog_and_readiness.py`.

### Rank 40 — Test architecture and failure-path coverage (Baseline: 6/10)
- **Suggestion:** Add deterministic hardware abstractions plus required integration suites for migrations, stream revocation, GPU pause/resume, evidence tamper, privacy deletion, and browser media.
- **Files:** `tests/fixtures/hardware_abstractions.py` (new), `tests/test_failure_path_integration_suite.py` (new), `pyproject.toml` (pytest markers), `.github/workflows/ci.yml`.
- **Changes:**
  1. Consolidate deterministic hardware abstractions (mocked NVML GPU, CUDA/ORT runner, camera stream source, TPM2/external KMS wrapper, HIL multi-modal sensors, local VLM sidecar) in `tests/fixtures/hardware_abstractions.py`.
  2. Add `tests/test_failure_path_integration_suite.py` marked `@pytest.mark.integration_hardening` validating end-to-end failure recovery across all 6 critical axes: (1) legacy migration + credential gate, (2) active stream revocation under DB drop, (3) multi-owner GPU lease expiry & worker pause/resume, (4) Merkle & clip evidence tamper detection, (5) biometric privacy deletion outbox & pixel-leak redaction, (6) WHEP config/ticket/fallback contract.
  3. Wire this suite as a required CI gate in `.github/workflows/ci.yml` and verify coverage exceeds floor with zero failures.
- **Verification:** Full CI local run (`ruff`, `compileall`, `check_release.py`, `pytest --cov=sentinel --cov-fail-under=55`, `frontend` lint/test/build, `web` lint/test/build, `shellcheck`, `docker compose config` across all overlays).
- **→ FINAL MILESTONE CUT: Bump version `4.4.0 → 4.5.0`, update `CHANGELOG.md`, run full CI verification, deploy verified `v4.5.0` to `homeserv`, and push to GitHub (fixing/verifying CI).**
