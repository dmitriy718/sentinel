<div align="center">

# Sentinel by Horizon

**GPU-Native Edge Vision, Privacy-Isolated Early Warning, Multi-Modal Sensor Fusion & Cryptographic Evidence Custody**

[![Version](https://img.shields.io/badge/release-v4.0.0-0ea5e9?style=flat-square)](docs/releases/4.0.0.md)
[![License](https://img.shields.io/badge/license-AGPL--3.0--or--later-22c55e?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12-3776ab?style=flat-square)](pyproject.toml)
[![CUDA](https://img.shields.io/badge/CUDA-13.0%20%7C%20JetPack%206.1-76b900?style=flat-square)](docs/ARM64_JETSON_DEPLOYMENT.md)
[![Tests](https://img.shields.io/badge/suite-1192%2B%20passing-10b981?style=flat-square)](docs/DEVELOPMENT.md)

[Quick Start](#quick-start-linux--nvidia-gpu) · [Evolution (`v0.1` → `v4.0`)](#from-v010-to-v400) · [Architecture](#architecture-at-a-glance) · [Capability Matrix](docs/CAPABILITY_MATRIX.md) · [Roadmap](ROADMAP.md) · [Contributing](CONTRIBUTING.md)

</div>

---

Sentinel is a **local-first, GPU-only security & physical-event platform** for Linux GPU workstations/servers (`x86_64`), Windows bridge setups, and NVIDIA Jetson Orin edge appliances (`arm64`). Every video frame, biometric template, sensor stream, and evidence clip stays on hardware you control—protected by strict **identity isolation**, **C2PA 2.1 hardware provenance**, **two-owner dual control**, and a **calm Guard-first UI**.

> **If you believe edge AI security should stay local, auditable, and mathematically honest, consider starring the repository!**

## Why Sentinel?

- **Zero CPU Inference Compromise:** Detection (`YOLO`), pose (`RTMPose-t`), face (`YuNet` + `SFace` + `MiniFASNet` PAD), depth, and causal `ST-GCN` run exclusively on NVIDIA GPUs under a deterministic [`VRAMLedger`](sentinel/gpu_runtime/vram_ledger.py) (`8 GiB` RTX & `2,784 MiB` Jetson Orin caps; VLM triage strictly barred from live `<= 8 GB` co-residency).
- **Sub-100 ms Live View & Zero-Copy Pipeline:** DLPack zero-copy decode (`NVDEC` / `NvBufSurface`), pre-inference GPU polygon privacy masks, opt-in `NVENC` + MediaMTX WHEP with RBSP-safe SEI PTS sync and automatic WebSocket Live Engine fallback.
- **Calm Multi-Modal Intelligence:** Fuses optical video with 60 GHz mmWave radar (`radar_only_privacy`), LWIR radiometric thermal + WS-Security ONVIF SOAP PTZ slewing, GPU PyTorch GCC-PHAT acoustic Direction of Arrival, metric PnP 3D volumetric zones, and causal ST-GCN kinematic precursors—coalesced through `QuietCoalescer` hysteresis so idle time stays silent.
- **Privacy by Architecture, Not Policy Slides:** Early-warning kinematics (`sentinel/patterns/`, `sentinel/risk/`, `sentinel/federated/`) cannot import `sentinel.faces.*`, persist raw track IDs, or retain biometric embeddings. Consented face pipelines gate behind country/state legal rules, P2 anti-spoofing liveness, and instant CUDA buffer zeroization receipts.
- **Courtroom-Ready Evidence Custody:** Dual-owner approval gates, read-only `clips` mounts in the API container, `0440` finalized clips, C2PA 2.1 JUMBF UUID embedding, async RFC 3161 TSA requests, hybrid Ed25519 + ML-DSA-65 / `TPM2_Quote`, zero-knowledge E2EE GF(256) Shamir relay, and FOIA/GDPR GPU-redacted `DisclosurePack` ZIPs.

---

## Architecture at a Glance

```mermaid
flowchart LR
    subgraph Ingest["Ingestion & Physical Sensors"]
      CAM["RTSP / USB / Camera Bridge"] --> ZC["Zero-Copy Decode (DLPack)"]
      RAD["60 GHz mmWave Radar"] --> QC["QuietCoalescer"]
      THM["LWIR Thermal + ONVIF PTZ"] --> QC
      MIC["Stereo/Array Mic (GCC-PHAT)"] --> QC
    end

    subgraph GPU["GPURoiTensorBus (CUDA Streams P0–P3)"]
      ZC -->|P0| MASK["GPU Privacy Mask & Ring"]
      MASK -->|P0| DET["YOLO Detector + ByteTrack"]
      MASK -->|P1| POSE["RTMPose-t + Causal ST-GCN + Depth"]
      MASK -->|P2| PAD["YuNet + MiniFASNet PAD + SFace"]
      MASK -->|P3| TMP["Optical Tamper Forensics"]
    end

    subgraph Custody["Control, Alerts & Evidence Custody"]
      DET --> PIPE["Pipeline + AlertEngine"]
      POSE --> QC --> PIPE
      TMP --> QC
      PIPE --> C2PA["C2PA 2.1 JUMBF + Merkle Chain + DisclosurePack"]
      PIPE --> LIVE["Live WS / Opt-In WHEP + Model Trace + 3D Digital Twin"]
    end
```

---

## From `v0.1.0` to `v4.0.0`

Sentinel has an uninterrupted, documented progression from initial commit through `4.0.0`. Full milestone graphs live in [`ROADMAP.md`](ROADMAP.md) and commit-by-commit details live in [`CHANGELOG.md`](CHANGELOG.md).

| Release | Theme | Key Capabilities Delivered | Details |
|---|---|---|---|
| **`v0.1.0`** | Foundation | Config engine, camera capture loop, core models, FastAPI control plane | [Changelog](CHANGELOG.md#010--2026-03-14) |
| **`v1.0.0 – v1.3.0`** | Edge Analytics Appliance | Multi-camera batching, polygon zones, people counting, parking spots, React dashboard, live MJPEG, systemd & diagnostics | [Changelog](CHANGELOG.md#100--2026-03-15) |
| **`v2.0.0 – v2.4.0`** | Multi-Tenant & Governance | Dual-owner footage immutability, immutable clip locks, Merkle audit chains, pre-roll isolation, Jetson deployment | [Changelog](CHANGELOG.md#240--2026-12-13) |
| **`v3.0.0`** | GPU-Only & Early Warning | CUDA 13.0 / JetPack 6.1 strict GPU runtime, sub-100 ms WS AI Vision + Trace, front-line compliance Face Recognition, identity-isolated `RTMPose-t` Early Warning + `ByteTrack` + E-Process Conformal Risk | [3.0.0 Release Notes](docs/releases/3.0.0.md) |
| **`v4.0.0`** | Autonomous Multi-Modal & Crypto Edge | Zero-copy DLPack & WHEP SEI sync, optical tamper, clean-room COCO `RTMPose-t` exporter, causal ST-GCN, metric 3D zones, co-resident-safe Edge VLM, `CrossCamPredictor`, mmWave radar, thermal + ONVIF PTZ, MiniFASNet PAD, GCC-PHAT DOA, C2PA + TSA + PQ/TPM2, DP-FedAvg, E2EE Shamir, TUF OTA, GPU `PrivacyRedactor`, 3D Twin & Replay Wall, PostgreSQL 17 HA & SDKs v4 | [4.0.0 Release Notes](docs/releases/4.0.0.md) |

---

## Quick Start (Linux + NVIDIA GPU)

Prerequisites: Docker Engine 26+ with Compose v2, NVIDIA Driver `580+`, and the NVIDIA Container Toolkit.

```bash
# 1. Configure & build 4.0.0 containers
cp config/sentinel.yaml.example config/sentinel.yaml
docker compose build

# 2. Bootstrap initial admin & verify offline models
read -rsp "Administrator password: " SENTINEL_BOOTSTRAP_PASSWORD && echo
printf '%s' "$SENTINEL_BOOTSTRAP_PASSWORD" | \
  docker compose run --rm -T api python scripts/init_db.py --password-stdin
unset SENTINEL_BOOTSTRAP_PASSWORD

docker compose run --rm inference python scripts/download_models.py --recommended --camera-count 2 --apply
docker compose run --rm inference python scripts/download_models.py --face
docker compose run --rm inference python scripts/download_models.py --pose

# 3. Launch default stack (or enable optional profiles)
docker compose up -d
```

Optional deployment overlays:
- **Direct USB/V4L2 webcam on server:** `SENTINEL_VIDEO_DEVICE=/dev/video0 docker compose -f docker-compose.yml -f docker-compose.camera.yml up -d`
- **PostgreSQL 17 High-Availability backend:** `docker compose -f docker-compose.yml -f docker-compose.postgres.yml up -d`
- **Low-latency MediaMTX WHEP gateway:** `docker compose --profile whep up -d`
- **NVIDIA Jetson Orin (JetPack 6.1 / L4T 36.4):** `docker compose -f docker-compose.yml -f docker-compose.jetson.yml up -d`

Open `https://<appliance-ip>:8443` to complete first-login password rotation and launch the First-Run Camera Wizard (`/setup`).

<details>
<summary>Local workstation developer setup (Python 3.12 + Node.js 22)</summary>

```bash
python3.12 -m venv .venv && source .venv/bin/activate
python -m pip install --require-hashes -r requirements-core.lock
python -m pip install --require-hashes --no-deps \
  --extra-index-url https://download.pytorch.org/whl/cu130 \
  -r requirements-inference-amd64.lock

cd frontend && npm ci && npm run build && cd ..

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

python scripts/init_db.py
```

</details>

---

## Documentation Hub

| Area | Guide |
|---|---|
| Onboarding & Edge Ops | [Quick Start](docs/QUICK_START_GUIDE.md) · [Camera Bridge](docs/CAMERA_BRIDGE.md) · [Edge Operations](docs/EDGE_OPERATIONS.md) · [Jetson ARM64](docs/ARM64_JETSON_DEPLOYMENT.md) · [Runbook](docs/TROUBLESHOOTING_RUNBOOK.md) |
| Architecture & Contracts | [Capability Matrix](docs/CAPABILITY_MATRIX.md) · [Technical Reference](docs/TECHNICAL_REFERENCE.md) · [Early Warning](docs/EARLY_WARNING.md) · [Face Recognition & Privacy](docs/FACE_RECOGNITION_AND_PRIVACY.md) |
| Security & Releases | [Security Policy](SECURITY.md) · [Evidence Integrity](docs/EVIDENCE_INTEGRITY.md) · [Outbound Data](docs/OUTBOUND_DATA.md) · [Distribution Guide](docs/DISTRIBUTION.md) · [4.0.0 Release Notes](docs/releases/4.0.0.md) |
| Contributor & Research | [Contributing](CONTRIBUTING.md) · [Development Guide](docs/DEVELOPMENT.md) · [Roadmap](ROADMAP.md) · [Code of Conduct](CODE_OF_CONDUCT.md) · [Citation (`CITATION.cff`)](CITATION.cff) |

---

## Verification & Packaging

```bash
python -m ruff check sentinel scripts tests
python scripts/check_release.py
python scripts/package_release.py --out-dir dist/release-4.0.0
SENTINEL_ENV=test python -m pytest -m "not real_model"

cd frontend && npm run lint && npm run test:run && npm run build && npm audit --audit-level=high
cd ../web && npm run lint && npm test && npm run build && npm audit --audit-level=high
```

## License & Commercial Use

Distributed under [`AGPL-3.0-or-later`](LICENSE). Commercial deployments requiring non-AGPL rights require separate compatible rights and signed model provenance; see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) and [`docs/legal/MODEL_PROVENANCE.md`](docs/legal/MODEL_PROVENANCE.md).
