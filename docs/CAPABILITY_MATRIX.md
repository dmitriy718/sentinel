# Sentinel 4.4.0 Capability Matrix

Every capability listed below is bound to `sentinel/capability_contract.py` and verified automatically by `python scripts/check_release.py`. "Supported" means a tested code path and operational procedure exist; it does not guarantee a camera count, frame rate, or detection probability on unmeasured site footage. Commission every site against its exact hardware and workload.

## Maturity tiers

- **`production_ready`**: Live-wired, tenant-isolated, and backed by automated regression and security gates on supported NVIDIA hosts.
- **`hardware_gated`**: Verified code path requiring specific host hardware, optional accelerator runtimes, or offline model/TPM provisioning (automatically fails closed when absent).
- **`experimental`**: Tested modules and APIs with explicit co-residency, calibration, or live-pipeline hardening still in progress; do not treat as un-gated production defaults.
- **`contract_only`**: API, schema, cryptographic, or parser contracts verified in automated tests; physical adapters or live runtime executors are not yet wired for production traffic.

## Capability contract table

| Capability | Sentinel 4.4.0 | Capability ID | Maturity Tier | Verification Gate | Dependency, runtime, or compliance condition |
|---|---|---|---|---|---|
| Authenticated dashboard, SPA & REST API | Yes (`amd64` + `arm64`) | `control_plane_api` | `production_ready` | `tests/test_auth_adversarial_integration.py` | Control plane (`Dockerfile`) is torch-free; strict tenant scoping, session revocation, and SQLite WAL (`secure_delete=ON`) or PostgreSQL |
| Camera scan, First-Run Wizard & Bridge | Yes | `camera_onboarding_bridge` | `production_ready` | `tests/test_gpu_and_camera_bridge.py` | ONVIF/RTSP, USB/V4L2, `scripts/camera_bridge.py`, or `virtual://` simulator |
| Object detection (`YOLO11`, legacy `yolov8*`) & `ByteTrack` | GPU only | `core_detection` | `production_ready` | `tests/test_bytetrack.py` | Verified CUDA GPU (`torch.cuda`, driver `580+` / JetPack `6.1`); zero CPU fallback; instant rollback to `CentroidTracker` via `inference.tracker: centroid` |
| AI Vision Live View & Model Trace | Yes (`< 100 ms` target relay) | `ai_live_view` | `production_ready` | `tests/test_live_ws.py` | Single-use `GETDEL` WS ticket over `redis-transient`; legacy WebRTC stub removed |
| Alerts, zones, profiles & analytics | Yes | `alerts_zones_analytics` | `production_ready` | `tests/test_alert_worker.py` | Inference running; `pattern_exclusion` polygons enforce cumulative area `< 80%` |
| Activity heatmaps, digests & profile schedules | Yes | `heatmaps_digests_schedules` | `production_ready` | `tests/test_heatmap_service.py` | Scheduled maintenance jobs and structured event query endpoints |
| Front-Line Face Recognition | On by default (`YuNet` + `SFace` GPU) | `face_recognition` | `production_ready` | `tests/test_faces_live.py` | Fail-closed per camera via jurisdiction/consent gates; encrypted crops & templates; main-Redis funnel diagnostics |
| Early Warning: Physical Events | On by default (`RTMPose-t` GPU bursts) | `early_warning_patterns` | `production_ready` | `tests/test_patterns_engine.py` | Fail-closed per jurisdiction/DPIA gate; 7-day shadow mode; zero face identity linkage |
| E-Process Conformal Risk, VRAM Ledger & CUDA VoI Bus | Yes (GPU runtime) | `eprocess_risk_voi_bus` | `production_ready` | `tests/test_gpu_runtime_ledger_and_voi.py` | Deterministic 8 GB VRAM slot ledger, zero-copy `GpuTensorBus`, contextual bandit VoI routing, calibrated risk bounds |
| Two-Owner Dual-Control Footage Governance | Yes (mandatory) | `footage_quorum` | `production_ready` | `tests/test_footage_integrity.py` | Read-only clip mounts in `api`, `0440` finalized clips, retention reductions (`>= 7d` floor + 7d delay), purges & owner changes gated |
| Lossless GOP Provenance & Merkle Audit Chain | Yes (`worker` / `api`) | `merkle_audit` | `production_ready` | `tests/test_merkle_audit.py` | Per-tenant append-only Merkle chain with Ed25519 epoch seals and clip provenance receipts |
| Outbound notifications (Email / Telegram / SMS / WhatsApp / Slack / HA) | Optional | `outbound_notifications` | `production_ready` | `tests/test_notifications.py` | Provider configuration & egress SSRF allowlist |
| Host-bound Ed25519 license enforcement | Production | `host_license_enforcement` | `production_ready` | `tests/test_license_device_id.py` | Valid license signed to host `/etc/machine-id` (16-char Device ID) |
| Watchdog process monitor & dependency-aware readiness (`/api/ready`) | Yes | `watchdog_readiness` | `production_ready` | `tests/test_watchdog_and_readiness.py` | Real bounded probes for DB, primary/transient Redis, credential migration, cleanup outbox dead-letters, storage mount, models/PAD, KeyVault custody, MediaMTX WHEP, and worker heartbeats; `ProcessMonitor` safe-mode tracking |
| Optical tamper forensics & `QuietCoalescer` (`F4.03`) | Enabled by default | `optical_tamper` | `production_ready` | `tests/test_tamper_forensics_pipeline.py` | Hysteresis-gated (`>= 2.0 s`) blackout, spray-blur, and redirect detector wired into the live inference stage graph via `TamperConfig` |
| TensorRT engine export (`FP16` / `INT8`) | GPU / Jetson host | `tensorrt_export` | `hardware_gated` | `tests/test_tensorrt_builder.py` | Built on target host only; `INT8` requires calibrated dataset + `--workspace-mb` |
| NVIDIA Jetson Orin edge container | Yes (`arm64`) | `jetson_orin_edge` | `hardware_gated` | `tests/test_deepstream_pipeline.py` | JetPack `6.1` (`L4T 36.4`, `Dockerfile.jetson` + `docker-compose.jetson.yml`); generic ARM64 CPU-only inference is refused |
| Zero-copy decode & GPU privacy masks (`F4.01`) | Hardware gated (NVDEC / NVMM / nvJPEG) | `zero_copy_decode` | `hardware_gated` | `tests/test_zero_copy_decode.py` | Requires NVIDIA NVDEC/NVMM hardware; falls back to pinned/CPU staging on unaccelerated USB inputs with D2H telemetry |
| Opt-in NVENC WHEP & SEI PTS sync (`F4.02`) | Opt-in (`--profile whep`) | `whep_live` | `hardware_gated` | `tests/test_whep_nvenc_gateway.py` | Requires `streaming.whep_enabled=true`, `streaming.live_nvenc_enabled=true`, MediaMTX reachability, and hardware NVENC; instant WebSocket Live Engine fallback |
| Natural-language video search | Optional | `nl_search` | `hardware_gated` | `tests/test_nl_search_api.py` | Requires `cv2`, `numpy`, `torch`, `open_clip`, and offline SigLIP/CLIP weights (`SENTINEL_SIGLIP_WEIGHTS` / `SENTINEL_CLIP_WEIGHTS`); blocks `pattern:*` clips |
| C2PA 2.1 JUMBF, RFC 3161 TSA, PQ + TPM2_Quote & KeyVault (`F4.13`–`F4.14`) | Hardware gated | `c2pa_pq_tpm_provenance` | `hardware_gated` | `tests/test_pq_tpm_quote.py` | Ed25519 software receipts + KeyVault (`TPM2` / `SENTINEL_VAULT_WRAP_KEY_FILE` / honest `host_bound_only` ratchet); ML-DSA-65 requires `pqcrypto` and hardware attestation requires `/dev/tpmrm0` |
| MiniFASNet-V2 Face PAD (`F4.11`) | Fail-closed (`pad_policy=required`) | `face_pad` | `hardware_gated` | `tests/test_face_pad_policy.py` | Requires provisioned `minifasnet_v2_80x80.onnx` with pinned SHA-256 and `p2_minifasnet_80` zeroization receipt; ISO 30107-3 telemetry & fail-closed enforcement active |
| GPU PrivacyRedactor & 3D Digital Twin (`F4.18`–`F4.19`) | Hardware gated | `privacy_redactor_3d_twin` | `hardware_gated` | `tests/test_privacy_redactor.py` | Owner-only DisclosurePacks with verifiable redaction manifests & pixel-leak proofs, React Three Fiber v9 GLB/PNG viewer, and Replay Wall |
| PostgreSQL 17 HA backend (`F4.20`) | Opt-in overlay | `postgres_ha` | `experimental` | `tests/test_pg_ha_and_sdk_v4.py` | Requires `asyncpg` and `docker-compose.postgres.yml` with secret-file password injection; migration backfill & HA soak hardening in progress |
| Causal ST-GCN precursor forecasting (`F4.05`) | Experimental (GPU tensor) | `stgcn_causal_forecasting` | `experimental` | `tests/test_stgcn_causal.py` | Strictly left-padded temporal convolutions with Ed25519 manifest signing, default `allow_untrained=False`, shadow mode, and zero face identity linkage |
| Metric monocular depth & 3D zones (`F4.06`) | Experimental (`CUDAExecutionProvider`) | `depth_3d_zones` | `experimental` | `tests/test_depth_3d_zones.py` | Affine least-squares scale + `solvePnP`; uncalibrated cameras fall back cleanly to 2D polygons |
| CrossCamPredictor exit handover (`F4.08`) | Experimental | `crosscam_handover` | `experimental` | `tests/test_crosscam_predictor.py` | Topology-constrained exit-boundary ranking with empirical transit EMA; requires site camera-topology calibration |
| Edge VLM post-incident triage (`F4.07`) | Co-residency gated | `vlm_triage` | `experimental` | `tests/test_edge_vlm_triage.py` | Blocked on `<= 8 GB` GPUs while live YOLO/Pose run (suspend mode or `>= 14 GB` SKU only); requires configured local VLM sidecar endpoint |
| Multi-modal sensors (60 GHz mmWave radar, LWIR thermal, acoustic DOA & ONVIF PTZ, `F4.09`–`F4.12`) | Contract only | `multi_modal_sensors` | `contract_only` | `tests/test_radar_mmwave.py` | SSRF-restricted local/RFC1918 sensor contracts, `MultiModalFusionEngine`, thermal calibration, and PyTorch FFT DOA verified; no calibrated physical sensor adapters live-wired |
| DP-FedAvg & E2EE GF(256) Shamir relay (`F4.15`–`F4.16`) | Contract only | `federated_dp` | `contract_only` | `tests/test_federated_dp.py` | Transactional DB DP privacy accountant (Migration 028), Ed25519 site-signed quorum, and Shamir secret-sharing contracts verified; live multi-site federation pending |
| Multi-node mesh clustering | Contract only | `mesh_orchestration` | `contract_only` | `tests/test_mesh_cluster.py` | Single-node mode active by default; quorum-fenced leader lease and two-phase stream handoff (Migration 029) verified when `SENTINEL_MESH_PEERS` is configured |
| Signed TUF OTA fleet updates (`F4.17`) | Contract only | `fleet_ota` | `contract_only` | `tests/test_fleet_ota.py` | Requires `SENTINEL_OTA_PUBLIC_KEY_FILE`; TUF metadata verification, staged health-gated activation, and anti-rollback (Migration 030) verified |
| Sandboxed vision plugins | Contract only | `plugins` | `contract_only` | `tests/test_plugin_registry.py` | Metadata registry API by default; signed ONNX subprocess sandbox activates only when `onnxruntime` and `SENTINEL_PLUGIN_SIGNING_KEY_FILE` are provisioned |
| Specialist camera profiles (Parking, ALPR, Weapons, Smoke/Fire, Queue, Anti-Theft) | Explicitly gated | `parking_alpr_specialists` | `contract_only` | `tests/test_optional_capability_gates.py` | Returns unavailable until an approved specialist model and pipeline module are provisioned |

> **Unsupported architecture policy:** Sentinel refuses CPU-only neural inference across all releases (`Dockerfile.inference` rejects `arm64`, and `sentinel.inference.gpu.require_gpu` fails closed when no verified CUDA GPU is visible). Use `Dockerfile.jetson` + `docker-compose.jetson.yml` on ARM64 NVIDIA Jetson Orin hosts.

## Camera profile visibility

Camera Setup always exposes the complete eleven-template catalog. Availability is reported independently from visibility:

| Status | User experience | Contract |
| --- | --- | --- |
| Ready | Normal selectable card | Creation is accepted |
| Upgrade Available | Subdued disabled card with recommendation | Creation remains blocked until the verified upgrade is active |
| Hardware Limited | Subdued disabled card with measured hardware reason | Creation remains blocked on the current host |
| Module Required | Subdued disabled card with dependency or policy reason | Creation remains blocked until that specialist module is installed and enabled |

Foot Traffic, Restricted Area, and Property Boundary use supported classes from the verified general detector. Merchandise Watch, Parking, Anti-Theft, Weapons Scan, Queue Monitor, Smoke & Fire, License Plate Reader, and Face Recognition retain explicit specialist-module or policy gates.

A larger YOLO detector can improve supported-object detection. It never becomes an ALPR recognizer, face embedding system, calibrated fire detector, checkout-loss pipeline, parking-state model, or queue analytics module simply because GPU memory is available.
