# Sentinel by Horizon

Sentinel is a local-first AI camera operations, physical-event early warning, and consented identity platform for Linux servers, Windows workstations, and ARM64 NVIDIA Jetson edge appliances. Every frame, perception packet, biometric template, and evidence clip stays on your hardware under cryptographic audit and dual-owner control.

Current release: **4.0.0**

## What's in Sentinel 4.0

- **All 20 Sentinel 4.0 Enhancements (`F4.01`–`F4.20`):** Zero-copy DLPack GPU decode with pre-inference privacy masking, opt-in NVENC + MediaMTX WHEP live streaming with SEI PTS sync and WebSocket fallback, P3 optical tamper forensics under calm hysteresis, clean-room COCO RTMPose-t exporter & dual-model face gallery transition, causal ST-GCN precursor forecasting, affine metric depth + PnP 3D volumetric zones, co-resident-safe post-incident Edge VLM triage, `CrossCamPredictor` exit handover forecasting, 60 GHz mmWave radar with `radar_only_privacy`, radiometric LWIR thermal + WS-Security ONVIF PTZ slew arbitration, MiniFASNet P2 anti-spoofing PAD gate, PyTorch GPU GCC-PHAT acoustic DOA, C2PA 2.1 JUMBF + async RFC 3161 TSA, hybrid Ed25519/ML-DSA-65 + `TPM2_Quote`, differentially private DP-FedAvg kinematics calibration, zero-knowledge E2EE GF(256) Shamir relay, signed TUF OTA canary rollbacks, selective GPU `PrivacyRedactor` DisclosurePacks, React Three Fiber 3D Digital Twin + synchronized Incident Replay Wall, and PostgreSQL 17 HA pooling + `4.0.0` SDKs. See [Sentinel 4.0.0 Release Notes](docs/releases/4.0.0.md).

### Baseline Architecture (carried forward and hardened in 4.0.0)

- **Strict GPU-only inference policy:** Detection, face recognition, and pose estimation run exclusively on NVIDIA GPUs — CUDA 13.0 PyTorch wheels + ONNX Runtime `CUDAExecutionProvider` on x86-64 (driver 580+, Turing through Blackwell / RTX 50-series), or JetPack 6.1 CUDA/TensorRT on Jetson Orin. **Sentinel never runs AI inference on the CPU.** If no usable CUDA GPU is proven at startup (`require_gpu`), `inference` and `faces` remain idle and publish `gpu_unavailable` while the dashboard, recorded footage, and administration stay online.
- **First-Run Camera Wizard & Camera Bridge:** Guided onboarding (`/setup`) discovers ONVIF/RTSP IP cameras, local USB/V4L2 or DirectShow webcams, and USB cameras plugged into another computer on your LAN or Tailscale network via the zero-dependency `scripts/camera_bridge.py` helper (pinned, SHA-256-verified MediaMTX RTSP publisher).
- **AI Vision Live View:** Sub-100 ms single-socket live streaming (`/ws/live/{camera_id}`) combining demand-encoded raw video from a dedicated per-camera capture reader with decoupled JSON perception packets, velocity-interpolated HUD overlays (**Guard**, **Analyst**, and **Cinematic** modes), and a synchronized live model trace terminal (`GET /api/inference/trace/{camera_id}`). All live video frames and face crops flow exclusively through a non-persistent, password-protected `redis-transient` broker — persistent Redis never holds JPEGs.
- **Front-Line Face Recognition:** Default-on behind per-site jurisdiction and consent compliance gates (`sentinel/compliance/`). Head-region `YuNet` detection in the inference loop forwards AES-256-GCM encrypted crops over `redis-transient` to the dedicated GPU `faces` service (`SFace` 128-d embeddings on ONNX Runtime CUDA EP). Supports the **People** directory, signed-release rosters, US consented-population provisional auto-enrollment (7-day unlinked expiry), subject erasure, optional consented do-not-re-enroll suppression templates, and role-filtered identity display.
- **Early Warning — Physical Events:** Observable physical-event pattern detection powered by two-stage `ByteTrack` multi-object tracking and an off-loop `RTMPose-t` (`rtmpose-t-body7`) GPU pose worker under a global burst scheduler. Detects observable physical patterns (`rapid_approach`, `contact_impulse`, `multi_person_rapid_movement`, `person_down` welfare check, `weapon_near_hand`, opt-in `crowd_convergence`, and `extended_dwell`), pairs each stage with editable site SOP playbooks, supports 7-day shadow pilots and site-specific Platt/IRLS calibration, and enforces **zero identity linkage** (no face imports, no persisted bounding boxes or track IDs, and `pattern:*` clips blocked from face/ReID/NL search).
- **Dual-Owner Footage Integrity & Merkle Audit Chains:** The `api` container mounts `clips` and `timelapses` **read-only** via Docker volume subpaths. Retention reductions, footage purges, owner role changes, and biometric scope expansions require dual-owner approval (`/api/footage/changes`) with a 7-day retention floor and cooling-off safeguards. Finalized clips are locked read-only (`0440`) and SHA-256-sealed into each tenant's append-only SQLite Merkle audit chain (`/api/audit/chain`).

## Supported deployment profiles

| Profile | Architecture | Stack & GPU Runtime | Intended use |
|---|---|---|---|
| Linux server with NVIDIA GPU | `x86_64` (`amd64`) | Python 3.12 · CUDA 13.0 PyTorch + `onnxruntime-gpu` (`CUDAExecutionProvider`, driver 580+) | Production servers and live appliances |
| Jetson Orin | `aarch64` (`arm64`) | Python 3.12 · JetPack 6.1 / L4T 36.4 (`nvcr.io/nvidia/pytorch:24.12-py3-igpu`) | Production edge appliances |
| Windows / Linux workstation with NVIDIA GPU | `x86_64` | Python 3.12 + Node.js 22 · Native CUDA PyTorch + `onnxruntime-gpu` | Local development and testing |

The control-plane image (`Dockerfile`, used by `api`, `worker`, `watchdog`, and `data-init`) stays compact and portable across `linux/amd64` and `linux/arm64` without GPU libraries. The GPU runtime image (`Dockerfile.inference` or `Dockerfile.jetson`, shared by `inference` and `faces`) loads one shared detector and pose session across all licensed cameras while keeping per-camera state machines isolated.

## Container deployment (Linux + NVIDIA GPU)

Prerequisites: Docker Engine 26+ (required for read-only volume subpaths) with Compose v2, NVIDIA driver 580+, and the NVIDIA Container Toolkit.

1. Copy `config/sentinel.yaml.example` to `config/sentinel.yaml`, place TLS certificate and key files in `nginx/ssl/sentinel.crt` and `nginx/ssl/sentinel.key`, and build the images:

   ```bash
   cp config/sentinel.yaml.example config/sentinel.yaml
   docker compose build
   ```

2. Bootstrap the database and initial administrator (passwords are read from TTY or `--password-stdin`, never CLI arguments) and provision verified offline model artifacts:

   ```bash
   read -rsp "Administrator password: " SENTINEL_BOOTSTRAP_PASSWORD && echo
   printf '%s' "$SENTINEL_BOOTSTRAP_PASSWORD" | \
     docker compose run --rm -T api python scripts/init_db.py --password-stdin
   unset SENTINEL_BOOTSTRAP_PASSWORD

   docker compose run --rm inference python scripts/download_models.py --recommended --camera-count 2 --apply
   docker compose run --rm inference python scripts/download_models.py --face
   docker compose run --rm inference python scripts/download_models.py --pose
   ```

   Model provisioning verifies code-pinned sizes and SHA-256 digests and writes `.sha256` and `.provenance.json` records. Runtime services never download models at startup.

3. Start the stack:

   ```bash
   # Networked RTSP/ONVIF cameras or remote camera_bridge.py streams:
   docker compose up -d

   # Direct host USB/V4L2 webcam attached to the Sentinel server:
   SENTINEL_VIDEO_DEVICE=/dev/video0 docker compose -f docker-compose.yml -f docker-compose.camera.yml up -d

   # High-Availability PostgreSQL 17 backend:
   docker compose -f docker-compose.yml -f docker-compose.postgres.yml up -d

   # Optional low-latency MediaMTX WHEP streaming gateway:
   docker compose --profile whep up -d
   ```

4. For **NVIDIA Jetson Orin (JetPack 6.1)**:

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.jetson.yml build
   docker compose -f docker-compose.yml -f docker-compose.jetson.yml up -d
   ```

Open `https://<appliance-ip>:8443` to complete the mandatory first-login password rotation and launch the First-Run Camera Wizard (`/setup`).

## Local workstation setup (Python 3.12 + Node.js 22)

Prerequisites: Python 3.12, Node.js 22, an NVIDIA GPU with CUDA drivers, and Redis (two local instances: persistent on `6379` and transient on `6380`).

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes -r requirements-core.lock
python -m pip install --require-hashes --no-deps \
  --extra-index-url https://download.pytorch.org/whl/cu130 \
  -r requirements-inference-amd64.lock

cd frontend
npm ci
npm run build   # outputs SPA bundle into ../sentinel/web/static
cd ..
```

Configure local storage directories, provision models, initialize the database, and start the services:

```bash
mkdir -p .sentinel-data/{analytics,models,clips,logs,backups,exports,faces,secrets}
export SENTINEL_ENVIRONMENT=development
export SENTINEL_DATABASE__URL="sqlite+aiosqlite:///$(pwd)/.sentinel-data/analytics/sentinel.db"
export SENTINEL_STORAGE__MODELS_DIR="$(pwd)/.sentinel-data/models"
export SENTINEL_STORAGE__CLIPS_DIR="$(pwd)/.sentinel-data/clips"
export SENTINEL_STORAGE__LOGS_DIR="$(pwd)/.sentinel-data/logs"
export SENTINEL_STORAGE__BACKUPS_DIR="$(pwd)/.sentinel-data/backups"
export SENTINEL_STORAGE__EXPORTS_DIR="$(pwd)/.sentinel-data/exports"
export SENTINEL_STORAGE__FACES_DIR="$(pwd)/.sentinel-data/faces"
export SENTINEL_SECURITY__SECRET_DIR="$(pwd)/.sentinel-data/secrets"
export SENTINEL_REDIS__URL="redis://127.0.0.1:6379/0"
export SENTINEL_REDIS__TRANSIENT_URL="redis://127.0.0.1:6380/0"

python scripts/download_models.py --recommended --camera-count 1 --apply
python scripts/download_models.py --face
python scripts/download_models.py --pose
python scripts/init_db.py
```

Run in separate terminals:

```bash
redis-server --port 6379 --appendonly yes
redis-server --port 6380 --appendonly no --save "" --maxmemory 64mb --maxmemory-policy allkeys-lru
python scripts/start_api.py
python scripts/run_all_pipelines.py
python scripts/run_faces_service.py
python -m sentinel.alert_worker
```

Open `http://127.0.0.1:8000` (or run `cd frontend && npm run dev` on `http://localhost:5173`, which proxies `/api`, `/ws`, and `/clips` to `localhost:8000`).

## Documentation

### Core setup & operations
- [Quick Start Guide](docs/QUICK_START_GUIDE.md) — Fresh install, `/etc/machine-id` licensing, First-Run Camera Wizard, jurisdiction onboarding, consented face setup, and 7-day Early Warning shadow pilot
- [Camera Bridge](docs/CAMERA_BRIDGE.md) — Sharing USB/V4L2 cameras from another computer over LAN or Tailscale (`scripts/camera_bridge.py`)
- [Edge Operations](docs/EDGE_OPERATIONS.md) — Readiness Center checks, GPU & circuit-breaker diagnostics, thermal throttling, disk spools, and `pending_vacuum` maintenance
- [ARM64 & Jetson Deployment](docs/ARM64_JETSON_DEPLOYMENT.md) — JetPack 6.1 (`24.12-py3-igpu`, Python 3.12), TensorRT compilation, and unified-memory sizing
- [Troubleshooting Runbook](docs/TROUBLESHOOTING_RUNBOOK.md) — Step-by-step diagnostics for GPU availability, AI Vision WebSockets, pose/face circuit breakers, spool recovery, and backup restore
- [Sentinel 3.0.0 Upgrade & Rollback](docs/releases/3.0.0-upgrade-and-rollback.md) — Pre-upgrade backup, migrations `011`–`013`, deferred `VACUUM`, and rollback switches (`inference.tracker`, `faces.enabled`, `patterns.enabled`)

### Feature, privacy & security references
- [Capability Matrix](docs/CAPABILITY_MATRIX.md) — Sentinel 3.0.0 feature contracts, GPU-only baseline, and camera profile visibility rules
- [Packaging & Mass Distribution](docs/DISTRIBUTION.md) — Reproducible Python wheels/sdists, sanitized `sentinel-deploy` tarballs, OCI image labels, `SHA256SUMS`, and commercial release gates
- [Technical Reference](docs/TECHNICAL_REFERENCE.md) — Container & network topology, GPU pipeline, ByteTrack + RTMPose-t + YuNet/SFace architecture, HKDF stream signing, migrations, and full 3.0 API surface
- [Face Recognition & Privacy](docs/FACE_RECOGNITION_AND_PRIVACY.md) — Jurisdiction gates, release rosters, provisional auto-enrollment, encryption at rest/in transit, retention, and erasure
- [Early Warning: Physical Events](docs/EARLY_WARNING.md) — Observable physical-event catalog, SOP playbooks, welfare checks, shadow pilots, site calibration, DPIA workflow, and identity-isolation guarantees
- [Evidence Integrity](docs/EVIDENCE_INTEGRITY.md) — Dual-owner footage controls, clip finalization receipts, and per-tenant Merkle audit chains
- [Security](docs/SECURITY.md) & [Outbound Data](docs/OUTBOUND_DATA.md) — Security architecture, container hardening, and external egress controls
- [Development Guide](docs/DEVELOPMENT.md) — Hash-locked environments, `real_model` GPU tests, frontend build pipeline, and CI checks
- [Knowledge Base](docs/knowledge-base/README.md) — Operator handbook (also searchable in-app at `/knowledge-base`)

## Engineering & packaging checks

```bash
python -m ruff check sentinel scripts tests
python scripts/check_release.py
python scripts/package_release.py --out-dir dist/release-4.0.0
SENTINEL_ENV=test python -m pytest -m "not real_model"

# On a CUDA GPU host with provisioned face and pose models:
SENTINEL_FACE_MODELS_DIR=/mnt/sentinel-data/models/face \
  SENTINEL_REQUIRE_REAL_MODEL=1 \
  python -m pytest -m real_model --noconftest

cd frontend && npm run lint && npm run test:run && npm run build && npm audit --audit-level=high
cd ../web && npm run lint && npm test && npm run build && npm audit --audit-level=high
```

## License

This repository is distributed under AGPL-3.0-or-later to remain compatible with the Ultralytics runtime and model weights. Closed-source or otherwise incompatible commercial distribution requires separately documented compatible commercial rights and recorded model provenance sign-off. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
