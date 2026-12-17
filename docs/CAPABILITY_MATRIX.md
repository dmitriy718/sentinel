# Sentinel 4.0.0 Capability Matrix

"Supported" means a tested code path and operational procedure exist; it does not guarantee a camera count, frame rate, or detection probability on unmeasured site footage. Commission every site against its exact hardware and workload.

| Capability | Sentinel 4.0.0 | Dependency, runtime, or compliance condition |
|---|---|---|
| Authenticated dashboard, SPA & REST API | Yes (`amd64` + `arm64`) | Control plane (`Dockerfile`) is torch-free; PostgreSQL 17 HA or SQLite WAL (`secure_delete=ON`) |
| Zero-copy decode & GPU privacy masks (`F4.01`) | Yes (NVDEC / NVMM / nvJPEG) | Automatic fallback to pinned host staging on unaccelerated USB inputs; Jetson uses `gstreamer_nvmm_dlpack` |
| Opt-in NVENC WHEP & SEI PTS sync (`F4.02`) | Yes (`--profile whep`) | Ticket-gated `/whep/` + `/api/internal/mediamtx/auth`; instant WebSocket Live Engine fallback |
| Optical tamper forensics & `QuietCoalescer` (`F4.03`) | Yes (P3 stream) | Hysteresis-gated (`>= 2.0 s`) blackout, spray-blur, and redirect detection |
| Clean-room COCO RTMPose-t & dual gallery (`F4.04`) | Yes (Apache-2.0) | Partitioned embeddings + legacy suppression shadow retention |
| Causal ST-GCN precursor forecasting (`F4.05`) | Yes (GPU tensor) | Strictly left-padded temporal convolutions; zero future leakage & zero face identity linkage |
| Metric monocular depth & 3D zones (`F4.06`) | Yes (`CUDAExecutionProvider`) | Affine least-squares scale + `solvePnP`; uncalibrated cameras fall back calmly to 2D polygons |
| Edge VLM post-incident triage (`F4.07`) | Co-residency gated | Blocked on `<= 8 GB` GPUs while live YOLO/Pose run (suspend mode or `>= 14 GB` SKU only); local-only |
| CrossCamPredictor exit handover (`F4.08`) | Yes | Topology-constrained exit-boundary ranking with empirical transit EMA |
| 60 GHz mmWave radar & LWIR thermal + ONVIF SOAP PTZ (`F4.09`–`F4.10`) | Yes | SSRF-restricted local/RFC1918 sensors; `radar_only_privacy` strips all optical captures |
| MiniFASNet P2 PAD & GPU GCC-PHAT acoustic DOA (`F4.11`–`F4.12`) | Yes (CUDA) | Fail-closed P2 gate + `p2_minifasnet_80` zeroization receipt; PyTorch FFT correlation |
| C2PA 2.1 JUMBF, RFC 3161 TSA, PQ + TPM2_Quote (`F4.13`–`F4.14`) | Yes | Ed25519 + optional ML-DSA-65 (`pqcrypto`); honest unattested software disclosure without `/dev/tpmrm0` |
| DP-FedAvg, E2EE GF(256) Shamir & TUF OTA (`F4.15`–`F4.17`) | Yes | Strict epsilon budget & allowlist enforcement; zero plaintext server custody |
| GPU PrivacyRedactor, 3D Twin & PG 17 HA (`F4.18`–`F4.20`) | Yes | Owner-only DisclosurePacks, React Three Fiber v9 GLB/PNG viewer, Replay Wall & pooled `asyncpg` |
|---|---|---|
| Authenticated dashboard, SPA & REST API | Yes (`amd64` + `arm64`) | Control plane (`Dockerfile`) is torch-free; PostgreSQL or SQLite WAL |
| Camera scan, First-Run Wizard & Bridge | Yes | ONVIF/RTSP, USB/V4L2, `scripts/camera_bridge.py`, or `virtual://` simulator |
| Object detection (`YOLO11`, legacy `yolov8*`) | GPU only | Verified CUDA GPU (`torch.cuda`, driver `580+` / JetPack `6.1`); zero CPU fallback |
| Two-stage multi-object tracker (`ByteTrack`) | Yes (default) | Instant no-DB rollback to `CentroidTracker` via `inference.tracker: centroid` |
| TensorRT engine export (`FP16` / `INT8`) | GPU / Jetson host | Built on target host only; `INT8` requires calibrated dataset + `--workspace-mb` |
| AI Vision Live View & Model Trace | Yes (`< 100 ms` target relay) | Single-use `GETDEL` WS ticket over `redis-transient`; legacy WebRTC stub removed |
| Front-Line Face Recognition | On by default (`YuNet` + `SFace` GPU) | Fail-closed per camera via jurisdiction/consent gates; encrypted crops & templates |
| Early Warning: Physical Events | On by default (`RTMPose-t` GPU bursts) | Fail-closed per jurisdiction/DPIA gate; 7-day shadow mode; zero identity linkage |
| E-Process Conformal Risk & CUDA VoI Bus | Yes (GPU runtime) | Zero-copy `GpuTensorBus`, contextual bandit VoI routing, calibrated risk bounds |
| Lossless GOP Provenance & Merkle Audit | Yes (`worker` / `api`) | Read-only clip mounts in `api`, `0440` finalized clips, owner key quorum |
| Two-Owner Dual-Control Footage Governance | Yes (mandatory) | Retention reductions (`>= 7d` floor + 7d delay), purges & owner changes gated (`011`) |
| Alerts, zones, profiles, active learning | Yes | Inference running; `pattern_exclusion` polygons enforce cumulative area `< 80%` |
| Natural-language search | Optional | OpenCV + vision embedding model/memory headroom; blocks `pattern:*` clips |
| Email / Telegram / SMS / WhatsApp / HA | Optional | Provider configuration & egress allowlist |
| Host-bound Ed25519 license enforcement | Production | Valid license signed to host `/etc/machine-id` (16-char Device ID) |
| Generic ARM64 CPU inference | Not supported | Sentinel 3.0 refuses CPU-only inference (`Dockerfile.inference` rejects `arm64`) |
| NVIDIA Jetson Orin edge container | Yes (`arm64`) | JetPack `6.1` (`L4T 36.4`, `Dockerfile.jetson` + `docker-compose.jetson.yml`) |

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
