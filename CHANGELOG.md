# Changelog

All notable changes to Sentinel by Horizon are documented here.

Format: [Semantic Versioning](https://semver.org/). Dates in YYYY-MM-DD.

---

## [4.5.0] - 2026-12-19

### Summary

Sentinel **4.5.0** completes Milestone 5 (Ranks 33–40) AND the full 10-item Behavioral Pattern & Fast Face Cataloging upgrade, concluding the 40-subsystem production hardening arc (`v4.0.0 → v4.1.0 → v4.2.0 → v4.3.0 → v4.4.0 → v4.5.0`) and closing all 22 audit findings (`F-01`–`F-22`): transactional site-signed DP-FedAvg (Migration `028`), quorum-fenced mesh leader lease & two-phase stream handoff replacing Raft claims (Migration `029`), signed streaming OTA with durable anti-rollback & Merkle-audited rollback (Migration `030`), signed ONNX subprocess plugin sandbox & honest `metadata_only` mode, TPM2/external-KEK `KeyVault` wrap custody & live rewrap rotation, truthful `sentinelctl` & dry-run/idempotent audited admin workflows, 11-dependency `/api/ready` & watchdog `ProcessMonitor` integration, and consolidated hardware test abstractions + 6-axis `integration_hardening` failure-path CI suite.

### Added & Hardened

- **Behavioral Pattern & Fast Face Cataloging Core (Items 1–10):**
  - Clean-room biomechanical skeleton & feature corpus (`scripts/datasets_patterns.py`), 3 new observable patterns (`concealment_egress`, `tailgating_bypass`, `evasive_shielding`) + 7 new allowlisted features (`25` total, `10` patterns), dual-stream 8-class causal ST-GCN (`solo` + `pair_scene`) with CUDA trainer (`scripts/train_stgcn_precursors.py`), 25-feature FP16 E-Net v2 + tilt-centered ST-GCN fusion, multi-cue `PrecursorChainTracker`, and `export_false_positives.py --format training-json`.
  - Tiered face auto-enrollment gate (Tier A 2-sample fast / Tier B 3-sample desk-distance) + quality-weighted mean, pairwise-verified cross-track `NovelFaceClusterQueue`, sliding-window `uncertain` hysteresis without duplicate visitors, seated head geometry (`upper=0.58`, `head_y=0.22*ph`), 8-sample multi-angle growth, `ProvisionalMap` multi-sample sync (`0.5s` polling), Migration `023` DB thresholds, main-Redis per-camera funnel telemetry, and tenant-isolated diagnostics/tuning API (`GET /api/faces/auto-enroll/diagnostics`, `PATCH /api/faces/settings/auto-enroll`).
- **Federated Privacy, Quorum Mesh, Signed OTA & Sandboxed Plugins (Ranks 33–36):** Transactional `DPPrivacyAccountant` & `FederatedSiteKey` (Migration `028`, F-14) with Ed25519 site-signed quorum & cross-engine concurrency exhaustion tests; honest `quorum_fenced_lease` mesh replacing Raft claims (Migration `029`, F-20) with total-cluster quorum, monotonic fencing, fixed `mesh.py:301`, two-phase ACKed handoff, and 3/5-node partition tests; canonical `manifest_sha256` + release-authority Ed25519 + streaming `O_NOFOLLOW` artifact verification + `OTAAntiRollbackState` (Migration `030`, F-21) + health-gated activation & rollback; deleted `GenericVisionDetector` stub (F-19) in favor of honest `metadata_only` (`501`, `0 MB` VRAM) and Ed25519 + TOCTOU-verified ONNX `multiprocessing("spawn")` sandbox with `RLIMIT` & timeout kill.
- **KeyVault Custody, Audited CLI/Admin, Dependency Readiness & Failure-Path Suite (Ranks 37–40):** `VaultWrapProvider` (`TPM2WrapProvider`, `ExternalSecretWrapProvider`, `HostBoundSoftwareWrapProvider`, F-13) + atomic `rewrap_sealed_state` & `verify_recovery`; truthful `sentinelctl` (`version`, real TCP/RTSP `camera probe`, honest `benchmark`, live `doctor`) + `--dry-run`, `Idempotency-Key`, postconditions & audit links on `config/push`, `DELETE /users`, and `restore_backup.py`; fixed missing-mount masking in `watchdog/health.py`, wired `ProcessMonitor` `safe_mode` in `watchdog/runner.py`, and upgraded `/api/ready` (`200`/`503`) & `/api/system/readiness` across all 11 real dependencies; consolidated `tests/fixtures/hardware_abstractions.py` & 6-axis `@pytest.mark.integration_hardening` CI suite (`1,730` backend + `176` frontend tests green).

---

## [4.4.0] - 2026-12-19

### Summary

Sentinel **4.4.0** completes Milestone 4 (Ranks 25–32) of the 40-subsystem production hardening progression: lazy D2H copy instrumentation & honest zero-copy GPU decode wiring (F-17), end-to-end MediaMTX/Nginx/Compose WHEP transport & demand-gated `LiveEncoderManager` (F-16), verifiable schema-2.0 privacy redaction & pixel-level bystander leak elimination, production-wired optical tamper forensics with `TamperConfig` & replay validation (F-18), Ed25519-signed causal ST-GCN manifests with shadow-mode gating & fail-closed default `allow_untrained=False`, online streaming `RiskDriftMonitor` & 500-trajectory conformal calibration replay, timestamped `MultiModalFusionEngine` with 4-point OpenCV thermal calibration & HIL fixtures, and tenant-attributed operational PAD telemetry strictly separated from ISO/IEC 30107-3 labeled evaluation with 95% Wilson CIs (F-22).

### Added & Hardened

- **Zero-Copy Decode, WHEP Transport, Privacy Redaction & Tamper Forensics (Ranks 25–28):** Lazy `CapturedGPUFrame.ensure_cpu_bgr()` & `DecodeTransferStats` (`d2h_bytes_copied == 0` GPU passthrough) + `benchmark_decode_pipeline` (F-17); `mediamtx.yml` `:8554`/`:8189`, Nginx `/whep/` RFC 9725 proxy + `Location`/`ETag`, Compose `0400` publish secret enforced in `mediamtx_http_auth`, and demand-gated `LiveEncoderManager` in `run_all_pipelines.py` (F-16); removed `64×64` black stub in `api/privacy.py`, pixel-level exempt-mask subtraction eliminating bystander overlap leaks, atomic signed v2.0 ZIP manifests + `/verify` & `/download`; `TamperConfig`, valid-interior Laplacian, day→night EMA, `check_hz` throttle, PTZ/reconnect `reset_reference`, and production `camera_tamper` alerts (F-18).
- **Signed ST-GCN, Conformal Drift, Multi-Modal Fusion & PAD Eval (Ranks 29–32):** Ed25519 signing + eval metrics on `STGCNManifest`, fail-closed `allow_untrained=False`, shadow-mode gating, and `/api/patterns/status` `stgcn` block; `sentinel/risk/drift.py` (`RiskDriftMonitor`), Ed25519 `ENetManifest` signing, and `tests/fixtures/risk_calibration_replay.json`; `sentinel/sensors/fusion.py` (`MultiModalFusionEngine`), tenant-scoped radar/thermal/acoustic adapters, 4-point homography calibration, honest `synthetic_probe`, and 16-trial HIL replay; tenant/model-threaded `PADOperationalTelemetry` (`not_certification_evidence=True`) + ISO/IEC 30107-3 `evaluate_labeled_pad_dataset` with 95% Wilson CIs (F-22).

---

## [4.3.0] - 2026-12-19

### Summary

Sentinel **4.3.0** completes Milestone 3 (Ranks 17–24) of the 40-subsystem production hardening progression: atomic footage dual-owner outbox state machine (closing F-12 & F-03 end-to-end), standardized stream ticket claim binding & WHEP DB revalidation, fail-closed pinned PAD policy & IR abstention blocking (Migration `026`, F-04), atomic fail-closed camera credential Migration `007`/`027` & `/api/ready` `503` readiness gate (F-05), retained-frame local HTTP Incident VLM triage with no-cache-on-failure (F-10), Prometheus 0.0.4 label-escaped NVML/outbox/migration observability, live OpenAPI-driven typed Python/TS/Go SDKs with ASGI contract tests, and frontend `/api/stream/config` + first-decoded-frame-gated RFC 9725 WHEP playback.

### Added & Hardened

- **Destructive Action Custody, Stream Tickets, PAD & Credential Gate (Ranks 17–20):** Atomic `EXECUTED_PENDING_FINALIZATION -> EXECUTED` outbox state machine requiring verified idempotent Merkle block + all cleanup items (`202 Accepted` on partial completion, stuck-`EXECUTING` detection); full claim binding (`audience`, `session_exp`, `exp`, `role`, `sid`) across all 4 ticket purposes + symmetric prod Redis `503` policy + fail-closed WHEP/preview DB revalidation; dedicated `PAD_MODELS` registry, Migration `026` (`pad_policy="required"`, `pad_ir_policy="abstain_block"`), startup `health_check()`, fail-closed IR abstention, and `docs/FACE_PAD_EVALUATION.md` (F-04); atomic fail-closed Migration `007`, legacy-catch Migration `027`, `/api/ready` `503` gate, camera quarantine in `run_all_pipelines.py`, and `sentinelctl cameras verify-credentials [--repair]` (F-05).
- **VLM Triage, Observability, OpenAPI SDKs & Frontend WHEP (Ranks 21–24):** `VLMConfig`, shared tenant-scoped `sentinel/services/incident_frames.py`, real loopback HTTP VLM dispatch deleting synthetic stub, exact `frames_evaluated`, coordinator `suspend_for_exclusive`, and no-cache-on-failure (F-10); Prometheus 0.0.4 label escaping & PII stripping + real NVML/Redis GPU, VRAM ownership/drift, capability, outbox, migration, and `health_thresholds` metrics; live `app.openapi()`-driven Python/TS/Go SDKs + ASGI contract tests + strict `tsc --noEmit`; frontend `useStreamConfig()` wired across all 3 `AIVisionPlayer` call sites with RFC 9725 trickle ICE, first-decoded-frame gate, automatic WS fallback, and rebuilt static bundle.

---

## [4.2.0] - 2026-12-19

### Summary

Sentinel **4.2.0** completes Milestone 2 (Ranks 9–16) of the 40-subsystem production hardening progression: single-lookup DNS-pinned outbound HTTP/SMTP SSRF protection (F-06), ordered face consent decision traces & match-time expiry enforcement, deterministic frame-to-client alert pipeline E2E replay fixtures, durable per-object media cleanup outbox fixing F-03, versioned 128/512-D face embedding metadata (Migration `025`, F-09) with reversible gallery migration, independent per-owner GPU Redis lease expirations & process-aware pause/resume coordinator with NVML reconciliation (F-07 & F-08), unified fail-closed MJPEG/WS stream revalidation (F-02), and full Merkle proof hash/range/root verification with offline evidence bundle verifier (F-01).

### Added & Hardened

- **Outbound SSRF, Consent Traces & Replay Pipeline (Ranks 9–11):** `PinnedPublicAsyncTransport` & pinned-IP SMTP across `webhook`, `slack`, `email`, `s3_archive`, `sso`, and `remote` blocking IPv4-mapped/6to4/Teredo/NAT64/CGNAT/3xx bypasses (F-06); ordered 15-reason `PolicyDecisionStep` traces, `Identity.expires_at` match-time cutoff, `docs/legal/JURISDICTION_POLICY_MATRIX.md`, and concurrent withdrawal race tests; injectable `AlertEngine(clock=...)` + deterministic frame-to-client E2E replay suite.
- **Durable Cleanup Outbox, Biometric Model Versioning & GPU Coordinator (Ranks 12–14):** Fixed F-03 (`camera.purge_deleted` import & error swallowing) and built `sentinel/storage/cleanup_outbox.py` + 60s `maintenance.py` reconciliation + strict prod clip scoping; `EMBEDDING_MODELS` registry, Migration `025` (`embedding_dim`, `encryption_version`), versioned `v1`/`v2` AAD, mixed-model suppression grouping, and reversible `GalleryModelMigration` (F-09); independent `:exp`/`:owners` Redis GPU leases (F-08), `GPUWorkerCoordinator` worker pause/drain/ACK/resume wired into inference & faces loops (F-07), and `reconcile_with_nvml`.
- **Fail-Closed Live Streams & Cryptographic Evidence Verification (Ranks 15–16):** Unified fail-closed `sentinel/api/stream_auth.py` across MJPEG & WebSocket with explicit `4503` DB-outage close (F-02); `MerkleAuditEngine.verify_inclusion_proof` recomputing every block hash, validating contiguous ranges, and binding computed root to signed epoch seal (F-01), plus offline `sentinel/provenance/verifier.py` and `sentinelctl evidence verify`.

---

## [4.1.0] - 2026-12-19

### Summary

Sentinel **4.1.0** completes Milestone 1 (Ranks 1–8) of the 40-subsystem production hardening progression: cross-worker session revocation & MJPEG stream wakeup, centralized tenant-scope enforcement & platform-admin telemetry gating, pinned Compose attack-surface auditing & secret/volume rotation, hardened CI/release automation with CycloneDX SBOM & Ed25519 manifest signing, fail-closed startup configuration validation, executable capability-contract documentation gates, shared API operation contracts & durable outbox tables (Migration `024`), and resumable Migration `006` backfills with database postcondition verification & repair CLI.

### Added & Hardened

- **Auth, Session & Tenant Isolation (Ranks 1–2):** `SessionRevocationHub` cross-worker Redis pub/sub broadcast, bulk-SQL revocation notifications in tenant wipe/admin routes, refresh-token rotation replay session revocation, immediate MJPEG wakeup, centralized `sentinel/utils/tenant_scope.py` across 12 core routers/services, platform-admin gating on `/metrics`, `/api/metrics/summary`, and `/api/system/gpu/nvml`, plus full adversarial auth & two-tenant mutation suites.
- **Deployment, CI & Release Automation (Ranks 3–4):** Verified `@sha256:` image pinning (`mediamtx`, `postgres`), PostgreSQL secret-file injection (`postgres-init` + `DatabaseConfig.password_file`), `scripts/audit_deployment_surface.py`, `scripts/rotate_secrets.py` (Redis/JWT/device-key DB re-encryption & SHA-256 volume swap/rollback), atomic `scripts/bump_version.py`, `scripts/generate_release_manifest.py`, `.github/workflows/release.yml`, and hardened `ci.yml` integration/GPU lanes.
- **Startup Validation, Docs Contract, API Outbox & DB Resilience (Ranks 5–8):** `sentinel/startup_validation.py` wired into `main.py` lifespan and `/api/ready` (`503` gate), 33-entry `sentinel/capability_contract.py` enforced by `scripts/check_release.py`, versioned 7-domain `docs/TROUBLESHOOTING_RUNBOOK.md`, `sentinel/api/contracts.py`, Migration `024` (`outbox_jobs`, `cleanup_outbox_items`, `migration_checkpoints`, `VARCHAR(40)` `footage_change_requests.status`), honest `POST /api/s3-archive/test-connection`, tenant-scoped `/api/system/jobs`, resumable dialect-safe Migration `006` backfill, `sentinel/migrations/postconditions.py`, and `sentinelctl db verify/repair`.

---

## [4.0.0] - 2026-12-17

### Summary

Sentinel **4.0.0** delivers 20 major subsystems (`F4.01`–`F4.20`) spanning zero-copy DLPack decode/NVENC WHEP streaming, optical tamper forensics, clean-room COCO RTMPose-t commercial model transition, causal ST-GCN precursor forecasting, metric 3D volumetric zones, co-resident-safe Edge VLM triage, cross-camera handover prediction, mmWave radar & thermal LWIR + real ONVIF SOAP PTZ arbitration, MiniFASNet PAD anti-spoofing, GPU GCC-PHAT acoustic DOA, C2PA 2.1 JUMBF + RFC 3161 TSA, hybrid post-quantum signatures & `TPM2_Quote`, DP-FedAvg federated priors, zero-knowledge E2EE GF(256) Shamir relay, signed OTA canary rollbacks, GPU `PrivacyRedactor` DisclosurePacks, 3D Digital Twin + Replay Wall, PostgreSQL 17 HA pooling (`docker-compose.postgres.yml`), and database migrations `017`–`022`. See `docs/releases/4.0.0.md`.

### Added

- **Media & GPU Pipeline (`F4.01`–`F4.03`):**
  - `sentinel/inference/zero_copy_decode.py` & `GPURoiTensorBus.ingest_dlpack`: NVDEC / GStreamer NVMM / nvJPEG zero-copy decode with BT.709 NV12/RGBA GPU conversion, pre-inference GPU polygon privacy masks, and `SLOT_MEDIA_CODECS` VRAM budgeting (`config.inference.decode_backend`, `nvdec_max_surfaces`).
  - `sentinel/inference/live_nvenc.py`, `nginx/mediamtx.yml`, `/api/internal/mediamtx/auth`: demand-gated NVENC RTSP -> MediaMTX WHEP gateway with RBSP-escaped SEI monotonic PTS UUID sync (`resolveSeiPtsSync`) and seamless WebSocket fallback.
  - `sentinel/inference/tamper_cuda.py` & `sentinel/services/quiet_coalescer.py`: P3 GPU Laplacian/entropy/SSIM tamper forensics gated by `QuietCoalescer` hysteresis (`>= 2.0 s`) to eliminate transient glitches.
- **Core Intelligence & Clean-Room Models (`F4.04`–`F4.08`):**
  - `scripts/train_coco_rtmpose.py` & `scripts/verify_clean_embedder.py`: Apache-2.0 COCO-2017 RTMPose-t exporter refusing non-commercial datasets plus dual-model partitioned `Gallery` with legacy `FaceSuppressionTemplate` shadow retention.
  - `sentinel/patterns/stgcn.py`: Strictly left-padded causal ST-GCN precursor forecaster on COCO-17 skeletons with zero future leakage and zero face imports.
  - `sentinel/inference/depth_stage.py`, `point_in_3d_zone`, & `/api/digital-twin/calibrate-depth`: affine metric depth calibration and `solvePnP` 3D deprojection.
  - `sentinel/services/edge_vlm.py` & `POST /api/incidents/{id}/vlm-triage`: co-resident-safe offline Edge VLM triage enforcing `<= 8 GB` exclusivity, face-box masking, and `BANNED_WORDS` redaction.
  - `sentinel/services/crosscam_predictor.py` & `POST /api/reid/predict-handover`: exit-boundary kinematic handover forecasting.
- **Sensors, Liveness, Trust & Platform (`F4.09`–`F4.20`):**
  - `sentinel/sensors/radar_mmwave.py`, `sentinel/sensors/thermal_lwir.py`, `sentinel/services/onvif_ptz.py`, `sentinel/faces/pad.py`, `sentinel/sensors/acoustic_doa.py`: mmWave radar (`radar_only_privacy`), LWIR thermal radiometry + WS-Security ONVIF PTZ slew arbitrator, MiniFASNet P2 PAD liveness gate (`p2_minifasnet_80` zeroization), and PyTorch GPU GCC-PHAT acoustic DOA (`/api/acoustic/doa`).
  - `sentinel/provenance/c2pa_tsa.py`, `sentinel/security/pq_tpm_quote.py`, `sentinel/federated/dp_fedavg.py`, `sentinel/security/e2ee_relay.py`, `frontend/src/lib/crypto/shamirE2ee.ts`, `sentinel/fleet/ota.py`, `sentinel/inference/privacy_redactor.py`, `DigitalTwin3DCanvas.tsx`, `IncidentReplayWall.tsx`, `docker-compose.postgres.yml`, migrations `017`–`022`, and `4.0.0` SDKs.

---

## [3.0.0] - 2026-12-15

### Summary

Major architecture, intelligence, and evidence-governance release. Sentinel 3.0.0 transitions all AI execution (`YOLO`, `YuNet`, `SFace`, `RTMPose-t`) to a strict GPU-only CUDA 13.0 / JetPack 6.1 runtime on Python 3.12, replaces inference-coupled MJPEG polling with a sub-100 ms source-rate AI Vision WebSocket live plane backed by an isolated non-persistent `redis-transient` broker, introduces compliance-gated Front-Line Face Recognition and identity-isolated Early Warning: Physical Events, and consolidates pre-roll tenant isolation, read-only footage immutability, and two-owner dual control. See `docs/releases/3.0.0.md` and `docs/releases/3.0.0-upgrade-and-rollback.md`.

### Added

- **First-Run Camera Setup Wizard & USB-to-RTSP Camera Bridge**:
  - Guided `/setup` onboarding flow (`/api/onboarding`) for direct RTSP/ONVIF IP cameras, local V4L2 USB devices (`docker-compose.camera.yml`), and cameras attached to a remote computer over LAN or Tailscale (`100.64.0.0/10`).
  - `scripts/camera_bridge.py` (`GET /api/camera-bridge/script`, `POST /api/camera-bridge/discover`, `POST /api/camera-bridge/add`): provisions SHA-256-verified MediaMTX `v1.22.1`, generates `0600` credentials, and streams V4L2/MJPEG cameras over authenticated RTSP-over-TCP with 1400-byte RTP packets.
- **AI Vision Live View & Live Model Trace**:
  - Dedicated per-camera `CaptureReader` threads read at source frame rate and overwrite a lock-protected latest-frame `(frame, seq, capture_ts)` slot (sub-100 ms reader-to-relay handoff), ensuring inference never processes stale queued frames and viewers receive smooth source-rate video.
  - Multiplexed `/ws/live/{camera_id}` WebSocket transport streaming binary JPEG frames (16-byte `seq` + `capture_ts` header) alongside JSON perception packets (tracks, boxes, uncalibrated detector scores, velocity vectors, zone hits, focus, GPU latency, AI fps) and instant alert/face events.
  - Frame-synchronized HTML5 canvas HUD overlay with an adaptive jitter buffer (`<= 200 ms`), dashed motion-extrapolated predictions with confidence decay, `"AI PAUSED – video only"` state when detections pause, GPU latency sparkline, AI heartbeat, and 5-minute timeline ribbon.
  - **Guard** (calm default, persisted per user via `GET/PUT /api/live/preferences`), **Analyst** (`owner` and `admin` only), and **Cinematic** overlay modes; `prefers-reduced-motion` forces Guard without animation.
  - Receiver-driven adaptive quality degradation: lowers JPEG quality first (`72 -> 55 -> 40`), then caps frame rate (`15 -> 10 -> 5` fps), and skips live JPEG encoding entirely when no viewer demand key is active.
  - Terminal-style **Live Model Trace** panel (`GET /api/inference/trace/{camera_id}` with optional `mode`) streaming real-time metadata-only detector, tracker, rule, suppression, alert, face, and pattern decisions from a capped Redis stream (`EX 3600`), bidirectionally linked with overlay track colors and hover highlighting.
  - Non-persistent `redis-transient` Compose service and `systemd/sentinel-redis-transient.service` (`--appendonly no --save ""`, `allkeys-lru`, bounded pub/sub buffers), `sentinel/utils/transient_redis.py`, and live-plane Prometheus metrics (`sentinel_live_*`, `sentinel_transient_redis_*`).
- **Front-Line Face Recognition** (`sentinel/faces/`, migration `012`):
  - Enabled by default (`faces.enabled: true` acts as an instant config kill switch), but fail-closed per camera behind a multi-site compliance gate: versioned biometric policy acknowledgement (`BIOMETRIC_POLICY_TEXT` SHA-256), site country/region jurisdiction rules (`sentinel/compliance/jurisdictions.py`), per-camera `face_recognition_enabled`, and camera `audience` (`public_facing`, `employee_only`, `consented_population`, `residential`). Closed-gate and `public_facing` cameras produce **zero crops**; the model trace states why the gate is closed and what unlocks it.
  - GPU-only face engine on ONNX Runtime `CUDAExecutionProvider` (`onnxruntime-gpu==1.32.0`, CUDA 13, CPU fallback disabled): `LiveFaceStage` runs pinned `YuNet` (`face_detection_yunet_2026may.onnx`) on tracked head regions in `inference`, and the dedicated GPU `faces` service (`scripts/run_faces_service.py`) computes 128-d `SFace` (`face_recognition_sface_2021dec.onnx`) embeddings and matches tenant galleries in memory.
  - Purpose-separated HKDF-SHA256 encryption and signing from `<secret_dir>/encryption.key`: AES-256-GCM transient head crops (`face-crop-v1` over `redis-transient`, `<= 2 s` freshness, immediate `XACK` + `XDEL`), stored templates (`face-embedding-v1` with row-bound AAD), encrypted face media (`face-media-v1` under `/mnt/sentinel-data/faces`), encrypted enrollment job blobs (`face-job-v1`), HMAC-SHA256 replay-protected worker events (`face-event-v1`) and heartbeats (`face-heartbeat-v1`), and pseudonymous Merkle chain references (`audit-subject-v1`).
  - Matching bands: recognized at cosine `>= 0.42` (`>= 0.50` watchlist floor) with `>= 0.05` top-1/top-2 identity margin and **2-of-3** frame agreement; uncertain from `0.30` to `< 0.42`; novel below `0.30`.
  - Automatic enrollment at US `consented_population` sites after owner attestation and dual-control approval (single-owner tenants require an `admin` co-approver or 24-hour cooling-off re-confirmation): requires 3 sharp frontal samples `>= 1 s` apart (`IOD >= 40 px`, `|yaw| <= 15°`), enforces a daily per-camera cap (default `50`) and server-side dedup, supports release-backed nameless do-not-re-enroll suppression templates, and creates **7-day provisional** `Visitor N` (`auto-enrolled · unverified`) identities unless linked to a Signed Release Roster record (stores the document's SHA-256 hash, expiring at the earliest of release end, withdrawal, 90 days unseen, or 3 years).
  - **People** page (`/people`) and rewritten `/api/faces/*` surface covering site onboarding, release roster, identity linking/renaming/merging, dual-control erasure, audited reads of names and face media (`owner`/`admin` only), **owner-only** 30-day sightings (10-minute visit deduplication), and owner-only subject/tenant privacy export.

### Early Warning: Physical Events

- **Two-stage `ByteTrack` tracker** (`sentinel/inference/bytetrack.py`):
  - Constant-velocity Kalman filter in `(x, y, a, h)` state space driven by capture timestamps (`dt`), with exact numpy Munkres (Hungarian) IoU assignment per connected component (and deterministic greedy fallback above 64 boxes).
  - YOLO executes at `inference.tracker_low_threshold` (`0.1`) so stage-2 association (`0.1` to `< 0.5`) bridges partial occlusions and motion blur without fragmenting track IDs; new tracks initialize only at `>= confidence_threshold` (`0.5`) and require 2 hits before confirmation.
  - Detections are re-filtered at `confidence_threshold` (`0.5`) before zone rules, people counting, `AlertEngine`, perception boxes, trace `detect` lines, and `LiveFaceStage`.
  - **Documented occlusion behavior change:** A person temporarily partially occluded (detector score `0.1..0.49`) retains their original track ID across the occlusion rather than receiving a new track ID on re-emergence, reducing duplicate re-entry counts while preserving identical outputs on unoccluded scenes. Set `inference.tracker: centroid` to revert immediately to legacy `CentroidTracker` with no database change.
- **Gated GPU pose pipeline** (`sentinel/patterns/`):
  - Box-and-Kalman **`InteractionGate`** runs every frame at zero pose GPU cost when idle, opening only on close proximity (`< 1.2` mean box heights), rapid closing speed (`> 1.5 h/s` within `2.5 h`), corroborated knife-like/tool objects near a person box, rapid vertical drop / aspect change (`person_down` candidate), or `>= 6` settled tracks (`crowd_convergence` on `venue_crowd` cameras).
  - **`BurstScheduler`** allocates pose bursts up to `15` fps per camera within global `patterns.pose_budget_per_s` (`60` crops/s default) and `patterns.max_burst_cameras` (`1` default), prioritizing `person_down` welfare and critical-capable candidates via `BURST_PRIORITY`, shedding bursts on watchdog thermal `throttle`/`pause` or when main-loop p95 exceeds `120 ms` (with 10 s / 30 s hysteresis), and marking patterns `inactive_low_fps` whenever effective posed frame rate falls below `min_fps`.
  - Off-loop **`PoseWorker`** and **`PoseEngine`** run pinned **`RTMPose-t`** (`rtmpose-t_body7_end2end.onnx`, `rtmpose-t-body7@a6c2f6a3`, SimCC `192×256` RGB, fixed batch buckets `1/2/4/8/16`, `512 MiB` ORT arena limit) exclusively on ONNX Runtime `CUDAExecutionProvider`, guarded by a 5-error/60 s exponential `CircuitBreaker` (`30 s` to `600 s` backoff).
- **Kinematics, standardized priors, SOP playbooks & welfare check**:
  - Per-track **`KeypointHistory`** applies **One-Euro smoothing** before differentiation, enforces per-pattern `max_gap_s = max(0.2, 2.0 / min_fps) * 1.1` continuity windows and Kalman Mahalanobis swap resets, and feeds **`FeatureExtractor`** (strict 18-scalar torso-normalized `FEATURE_ALLOWLIST` plus per-camera hourly `MotionBaseline` z-score clipped to `±5`).
  - Regularized logistic-regression scoring with documented standardized **priors** (`priors-2026-12-15`), always labeled **uncalibrated** until an owner approves a site calibration (no percentage signs on uncalibrated scores; zero accuracy or lead-time claims).
  - Seven observable physical-event patterns: `rapid_approach` (`early_warning`, timeline-only until calibrated), `contact_impulse` (`alert`, suppressed by sustained low-velocity overlap), `multi_person_rapid_movement` (`critical`, `1500 ms` persistence), `person_down` (`welfare` — **welfare check** playbook, distinct non-red UX, bypasses hourly notification budget up to 10/camera-hour, excluded from fairness rate alerts), `weapon_near_hand` (`knife` on by default, `scissors` and `baseball bat` opt-in at `0.25` in 2-of-3 frames; escalates to `critical` only with raised-arm + proximity corroboration within 3 s), opt-in `crowd_convergence` (tracked-person velocity divergence), and opt-in `extended_dwell` (owner `pattern_dwell` zones, events list only).
  - Editable, versioned per-stage **SOP playbooks** (`/early-warning`) with the permanent non-editable footer *"No action is taken against an individual on this alert alone."* plus `pattern_exclusion` polygons for benches, beds, gyms, and play areas.
- **Shadow mode, Platt/IRLS site calibration, DPIA gate & strict identity isolation** (migration `013`):
  - Per-camera **shadow mode** (`shadow: true`, capped at 60 events/camera-hour) records `PatternEvent` rows and 30-day review clips (`pattern_event_clips`) while creating zero `Alert` rows and zero notifications, and hides shadow events/risk meters from `viewer` accounts.
  - Structured operator feedback (fixed enum labels and reason codes, no free text) drives owner-approved per-pattern site **calibration** (`platt` scale+bias refit at `N >= 30` distinct events with `>= 10` positives; `full` L2-regularized numpy IRLS refit toward priors at `>= 100` positives and `>= 300` negatives, with optional 30-day scalar-only non-alert window sampling, noisy-camera flags, and Poisson camera-rate fairness monitoring).
  - Fail-closed jurisdiction & **DPIA gate**: US `employee_only` cameras in `patterns.employee_notice_states` (`CT`, `NY`, `DE`, `CA`) stay disabled until owner notice acknowledgement; EU/EEA/UK sites default off, require an owner-uploaded PDF DPIA (`<= 10 MB`, SHA-256 audited) before enabling any pattern or feature sampling, and permanently block confrontation patterns at workplace, school, or unclassified sites.
  - **Strict identity isolation & single-transaction persistence**: `sentinel.patterns` imports zero face or identity modules, omits track IDs from live `pt` skeleton/halo packets and `pattern` trace lines, persists `alerts.bbox = NULL` (using transient 4×4 `dedupe_cell` grid memory only), blocks face search (`403`), ReID ingest, and NL-search embedding on `pattern:*` clips, spools unsigned events during Redis outages (`logs/pattern-spool/`, `0600`), signs `sentinel:patterns` envelopes with `pattern-event-v1` (`max_age=900 s`), and writes `PatternEvent` + `Alert` + notification outbox rows in one atomic database transaction before `XACK`.

### Changed

- **GPU-only CUDA 13.0 / JetPack 6.1 inference (breaking)**: Sentinel no longer runs AI inference on the CPU. `Dockerfile.inference` targets `linux/amd64` with PyTorch CUDA 13.0 (`cu130`) and `onnxruntime-gpu==1.32.0` (requiring NVIDIA driver `580+`); Jetson Orin uses `Dockerfile.jetson` + `docker-compose.jetson.yml` on JetPack `6.1`. Hosts without a working CUDA GPU report `gpu_unavailable` in Readiness Center while keeping the dashboard and stored evidence accessible.
- **Python 3.12 runtime baseline (breaking)**: Upgraded container images, hash-locked `requirements-*.lock` manifests (including `requirements-jetson.lock` matching NVIDIA's Python 3.12 base image), and CI workflows from EOL Python 3.10 to **Python 3.12** (and GitHub Actions to Node 24 releases).
- **Per-host `/etc/machine-id` hardware licensing (breaking for 2.x Docker licenses)**: `docker-compose.yml` mounts `/etc/machine-id:/host/machine-id:ro` (`SENTINEL_HOST_MACHINE_ID_FILE=/host/machine-id`), deriving a stable 16-character Device ID (`SHA-256("sentinel-device:<host_machine_id>")[:16]`) that survives container rebuilds. Existing 2.x Docker production deployments must re-issue `config/license.key` for the new host-bound Device ID (7-day grace period applies).
- **Live streaming configuration & WebRTC/InsightFace removal (breaking)**:
  - Removed the non-functional WebRTC/WHEP stub (`POST/DELETE /api/stream/{id}/whep`, `WebRTCManager`, synthesized SDP) and the legacy InsightFace upload endpoints.
  - Removed `inference.capture_workers`; new `streaming.live_*` settings replace `streaming.webrtc_*` and `streaming.mjpeg_fallback_enabled` (legacy keys are ignored).
  - Live View and Dashboard previews no longer burn detection boxes into JPEGs; setup previews (zone editor, camera setup, setup wizard) read clean stills from `redis-transient` (5 fps while open, 1 fps idle). `GET /api/stream/config` describes the WebSocket live plane and viewer caps.
- **Database migrations `011`–`013` (one-way additive)**: Upgrade from 2.x applies dual-control and per-tenant Merkle triggers (`011`, if upgrading from `< 2.4.0`), Face Recognition 3.0 tables plus `PRAGMA secure_delete=ON` zeroing of legacy plaintext 512-d embeddings and deferred `maintenance_flags` `VACUUM` (`012`, marking legacy rows `legacy_unverified` with 30-day watchlist expiry and Reporting `"pending vacuum"` in readiness until `alert_worker` completes the `2×`-free-space `VACUUM`), and Early Warning tables (`013`). **Mandatory backup required before upgrading:** 2.x binaries cannot read 3.0 face/pattern schemas.

### Security

- **Pre-roll tenant isolation & read-only buffer**: Enforced strict tenant ownership checks across pre-roll buffer reads and telemetry (`fix/preroll-tenant-isolation`) and removed `POST /api/preroll/cameras/{id}/push` and `/clear`.
- **Footage immutability, owner dual control & hardened retention** (consolidated across `2.4.0`–`3.0.0`, migration `011`):
  - Finalized clips and thumbnails are locked read-only (`0440`) with SHA-256 sealed in append-only per-tenant `merkle_audit_blocks`; `api` mounts `clips` and `timelapses` read-only (`volume.subpath` on Docker Engine 26+, `ReadOnlyPaths` in `systemd`).
  - Destructive footage operations, retention reductions, coverage-reducing camera/zone/profile/schedule mutations, owner management, and biometric privacy relaxations require `owner` privilege with two-owner approval (`202` `/api/footage/changes`, 72-hour expiry).
  - Hardened retention enforces a 7-day minimum floor, 7-day delay after approval before shorter retention takes effect, symlink refusal, dual `mtime` + `YYYY-MM-DD` folder age checks, and permanent protection for escalated or incident-linked evidence (`alerts.evidence_protected_at`).
- **AI Vision WebSocket hardening**:
  - Single-use `live` stream tickets consumed via atomic Redis `GETDEL` (refused when Redis is down; setup preview fallback tickets remain bounded and TTL-enforced).
  - Strict browser `Origin` check (`Host` match or `streaming.live_allowed_origins`), 60 s continuous re-validation of user active state, role, `token_version`, `AuthSession`, and camera tenant, plus immediate socket revocation on sign-out, password rotation, role change, or deactivation across API workers.
  - Hard viewer caps (`4` per camera, `12` per API process, `6` sockets per user; WebSocket close code `4429`), seamless access-token rollover up to a 12-hour session ceiling, and `live.connect` / `live.disconnect` audit events.
  - Video frames never touch persistent `redis`; identity names never transit Redis and are resolved per socket from a strict packet whitelist only for `owner`/`admin` sessions in Analyst mode.
- **Dual-Redis authentication, 3-tier network split & Compose hardening**:
  - `data-init` provisions 32-byte random secret files in `/mnt/sentinel-data/redis-secrets/{redis,redis-transient}.password` (`0440`); both Redis services enforce `requirepass` without putting secrets in environment variables or `ps` argv (`redis-transient` writes a `0600` tmpfs config).
  - Split Compose networks into `frontend` (`nginx` + `api` only), `backend`, and internal-only `transient` so `nginx` has no network path to either Redis broker or GPU containers.
  - Removed host bind-mounts of `sentinel/`, `scripts/`, and `/dev` from production `docker-compose.yml` (moved to `docker-compose.camera.yml` and `docker-compose.jetson.yml`).
- **Owner-only tenant export & honest capability reporting**:
  - Restricted tenant data export to `owner` accounts (previously callable by any authenticated user including `viewer`).
  - Removed `SENTINEL_ENV` (`development`, `demo`, `e2e`) fail-open shortcuts so optional capabilities (ALPR, parking, face recognition, early warning) never report ready without verified runtime artifacts; fixture mode exists only inside `pytest`.
- **Zero-vulnerability dependency baseline**:
  - Upgraded `PyJWT` `2.13.0 -> 2.15.0` (13 advisories), `urllib3` `2.7.0 -> 2.8.0`, `Pillow` `12.3.0 -> 13.0.0` (12 CVEs), `setuptools -> 84.2.1`, dashboard `axios` `1.18.1 -> 1.22.0` and `react-router-dom -> 7.18.7` (plus Vite, Vitest, PostCSS, `typescript-eslint`), and marketing `react-router-dom` and toolchain. `npm audit` reports **0 vulnerabilities** across both `frontend/` and `web/`.

### Fixed

- Eliminated ~7.5 fps live-video stutter, 0.27 s frame gaps, and drifting latency caused by publishing live frames from inside the inference loop.
- Fixed Face Recognition `sighting_count` to count 10-minute deduplicated logged visits rather than raw recognition frames, fixed FastAPI WebSocket `HTTPConnection` database session resolution, removed full-quality live token-bucket throttling so catch-up bursts deliver cleanly (`14.0–14.4` of `15` fps, p95 `78–117 ms` measured on RTX 5060 host), and improved bottom-clipped close-up face attribution.
- Fixed Smart Search local-day UTC timestamp comparisons so CI passes across timezones.
- Repaired CI across all jobs: added PyTorch `cu130` wheel index with `--no-deps` in backend validation, freed runner disk space prior to multi-GB CUDA image builds, fixed alert clip preview lint issue, tracked `.env.example` in `.gitignore`, and deduplicated the `video` group in `docker-compose.camera.yml`.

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
