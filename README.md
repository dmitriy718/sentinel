<div align="center">

<img src="docs/assets/social-preview.png" alt="Sentinel by Horizon — Local-First, GPU-Only AI Security & NVR" width="100%" />

# Sentinel

**Self-Hosted, NVIDIA GPU-Only NVR & Physical-Event Platform — YOLO, Pose, Face Anti-Spoofing (PAD), Optical Tamper Checks & Merkle/C2PA Custody**

[![Release](https://img.shields.io/badge/release-v4.5.0-0ea5e9?style=flat-square)](https://github.com/dmitriy718/sentinel/releases/tag/v4.5.0)
[![License](https://img.shields.io/badge/license-AGPL--3.0--or--later-22c55e?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12-3776ab?style=flat-square)](pyproject.toml)
[![CUDA](https://img.shields.io/badge/CUDA-13.0%20%7C%20JetPack%206.1-76b900?style=flat-square)](docs/ARM64_JETSON_DEPLOYMENT.md)
[![Tests](https://img.shields.io/badge/tests-1%2C978%20passing-10b981?style=flat-square)](docs/DEVELOPMENT.md)
[![Audit](https://img.shields.io/badge/40--subsystem%20audit-9.09%2F10-6366f1?style=flat-square)](docs/CAPABILITY_MATRIX.md)

[Quick Start (3 min)](#quick-start-linux--nvidia-gpu) · [Live Hardware Benchmarks](#verified-hardware-benchmarks) · [How Sentinel Compares](#how-sentinel-compares) · [Architecture](#architecture-at-a-glance) · [Evolution (`v0.1` → `v4.5`)](#from-v010-to-v450) · [Capability Matrix](docs/CAPABILITY_MATRIX.md) · [Contributing](CONTRIBUTING.md)

</div>

---

Built solo (with heavy AI coding assistance — that's why it already ships `1,978` tests). Sentinel is a **local-first, NVIDIA GPU-only security & physical-event platform** for Linux GPU workstations/servers (`x86_64`), USB camera bridges, and Jetson Orin (`arm64`). Video frames, biometric templates, sensor streams, and clips stay on hardware you control.

**License & weights upfront:** Distributed under **`AGPL-3.0-or-later`** because it links `ultralytics`. Commercial non-AGPL rights require a separate Ultralytics license. Included model weights **`SFace`** (MS-Celeb-1M / MS1MV2) and **`RTMPose-t` (`body7`)** carry non-commercial dataset restrictions not yet cleared for commercial distribution; see [`docs/legal/MODEL_PROVENANCE.md`](docs/legal/MODEL_PROVENANCE.md) and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

**Try it with zero cameras (synthetic RTSP demo, requires `ffmpeg` + MediaMTX):**

```bash
bash scripts/demo_rtsp_loop.sh
```

> **If you want low-watt CPU/Coral/OpenVINO detection for Home Assistant, run [Frigate](https://frigate.video/) (MIT) — it is better at that and Sentinel does not try to replace it.** Sentinel requires an NVIDIA GPU because it runs YOLO + pose + face anti-spoofing + optical tamper checks concurrently and writes Merkle/C2PA custody records for security operators.

---

## Why Sentinel?

- **Strict GPU-Only Multi-Model Pipeline (`1.36 GB` Total VRAM):** Object detection (`YOLOv8s`), 17-keypoint pose (`RTMPose-t`), face detection/embedding/anti-spoofing (`YuNet` + `SFace` + pinned `MiniFASNet-V2` PAD), optical tamper forensics, depth, and causal `ST-GCN` run exclusively on NVIDIA GPUs across synchronized CUDA streams (`P0`–`P3`) under a deterministic [`VRAMLedger`](sentinel/gpu_runtime/vram_ledger.py) (`8 GiB` RTX & `2,784 MiB` Jetson Orin caps; Edge VLM triage strictly barred from live `<= 8 GB` co-residency).
- **Sub-100 ms Live View & Zero-Copy Pipeline:** DLPack zero-copy decode (`NVDEC` / `NvBufSurface` / pinned H2D), pre-inference GPU polygon privacy masks, opt-in `NVENC` + MediaMTX WHEP with RBSP-safe SEI PTS sync, automatic WebSocket Live Engine fallback, and a side-by-side real-time AI Thought Trace stream.
- **Out-of-the-Box Fail-Closed Face Anti-Spoofing (PAD):** Pinned `MiniFASNet-V2` (`80×80` BGR `[0..255]`, full-frame `2.7×` context crop) runs on CUDA stream `P2` with automatic IR/monochrome abstention, ISO/IEC 30107-3 benchmark evaluation with 95% Wilson CIs, and instant CUDA buffer zeroization receipts.
- **Privacy by Architecture, Not Policy Slides:** Early-warning kinematics (`sentinel/patterns/`, `sentinel/risk/`, `sentinel/federated/`) are statically barred from importing `sentinel.faces.*`, persisting raw track IDs, or retaining biometric embeddings. Consented face pipelines enforce jurisdiction-aware compliance gates before opening `P2`.
- **Courtroom-Ready Evidence Custody:** Dual-owner approval outbox for any footage change, read-only `clips` mounts in the API container, `0440` finalized clips, verified Merkle audit chains with offline bundle verifier, C2PA 2.1 JUMBF embedding, async RFC 3161 TSA, hybrid Ed25519 + ML-DSA-65 / `TPM2_Quote`, zero-knowledge E2EE GF(256) Shamir relay, and FOIA/GDPR GPU-redacted `DisclosurePack` ZIPs.
- **Calm Multi-Modal Intelligence:** Fuses optical video with 60 GHz mmWave radar (`radar_only_privacy`), LWIR radiometric thermal + WS-Security ONVIF SOAP PTZ slewing, GPU PyTorch GCC-PHAT acoustic Direction of Arrival, metric PnP 3D volumetric zones, GPU optical tamper detection (`spray_blur` / `blackout` / `redirect`), and causal ST-GCN kinematic precursors—filtered through `QuietCoalescer` hysteresis so idle time stays silent.

---

## Verified Hardware Benchmarks & Soak Reality Table

Measured on an **8 GB `NVIDIA GeForce RTX 5060 Laptop GPU`** (`homeserv`, `v4.5.0`, 2 HD RTSP cameras `1280×720`):

| Check | Snapshot / Result | Honest Caveat |
|---|---|---|
| **Sentinel Container VRAM** | **`1,364 MiB`** (`1,110` inference + `254` faces) | `0.0 MiB` *Sentinel* ledger drift in the clean `35.05h` snapshot below |
| **Total Host GPU VRAM (NVML)** | **`7,069.8 MB` vs `2,872 MB` ledger** | Co-resident host GPU processes (`llama-server`, etc.) caused drift warnings |
| **Clean Soak Run (Dec 22 snapshot)** | **`35.05h` / `72.0h` target** (`140` probes, `0` fails) | **The 72-hour clock restarted multiple times** after real bugs; not an uninterrupted 85h single run |
| **`real_model` CUDA Gate (`cu130`)** | **`6 passed, 6 skipped` in `14.62s`** | 6 face-parity tests skipped pending local sample images |
| **Container & Crash Fixes Caught** | `fastapi` slim-image crash + PG17 trigger DDL | CPU unit tests and SQLite missed both before live Docker + PG17 smoke runs |
| **Live Anti-Spoofing (`MiniFASNet-V2`)** | **`83/90` live pass (`92.2%`)** | Spoof APCER/BPCER evaluation depends on your lighting/camera setup; not a legal certification |
| **API Health Latency** | **`3 – 11 ms`** (`6.79 ms` in Dec 22 snapshot) | `16/16` feature probes passed during the `35.05h` window |
| **Container RAM Footprint** | **`2.25 – 2.34 GiB`** inference · **`355 – 358 MiB`** faces · **`147 – 151 MiB`** api | Read-only root filesystems, `cap_drop: ALL` |

> See [`docs/CAPABILITY_MATRIX.md`](docs/CAPABILITY_MATRIX.md) for what is production-verified today versus hardware-optional/experimental.

---

## How Sentinel Compares

| Capability | **Sentinel `v4.5.0`** | **Frigate** | **Scrypted NVR** | **Cloud NVRs (Verkada / Ring)** |
|---|---|---|---|---|
| **100% Local / Zero Cloud Lock-in** | Yes (AGPL-3.0) | Yes (MIT) | Local NVR (paid license) | No (cloud subscription) |
| **Multi-Model CUDA Stream Bus (`P0`–`P3`)** | Native (`YOLO` + `RTMPose` + `YuNet`/`SFace` + `PAD` + `Tamper`) | Detector-first (Coral / ONNX / OpenVINO) | Plugin-based | Proprietary cloud |
| **Fail-Closed Face Anti-Spoofing (PAD)** | Built-in pinned `MiniFASNet-V2` + ISO 30107-3 eval | No | No | Rarely exposed / unaudited |
| **Kinematic Precursors & Optical Tamper** | Built-in (`RTMPose-t` + Causal ST-GCN + `2ms` CUDA Tamper) | Object/zone alerts | Motion/object alerts | Proprietary |
| **Cryptographic Evidence Custody** | Merkle chains + C2PA 2.1 + Dual-Owner locks + FOIA redaction | Standard recordings | Standard recordings | Vendor-controlled |
| **Smart-Home Ecosystem Maturity** | Growing (Webhooks, REST, Python/TS/Go SDKs, ONVIF) | Mature (Home Assistant gold standard) | Mature (HomeKit / HA / Alexa) | Proprietary apps |
| **Hardware Requirement** | NVIDIA GPU required (RTX / Jetson Orin) | Runs on Coral / Intel iGPU / CPU | Runs on Pi / mini-PC / GPU | Vendor cameras |

*Need ultra-lightweight CPU/Coral Home Assistant automation? Frigate is fantastic. Need a local, auditable, GPU-native security appliance with multi-model pose/face+PAD, tamper forensics, and courtroom-grade evidence custody? That's why we built Sentinel.*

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
      MASK -->|P2| PAD["YuNet + MiniFASNet-V2 PAD + SFace"]
      MASK -->|P3| TMP["Optical Tamper Forensics"]
    end

    subgraph Custody["Control, Alerts & Evidence Custody"]
      DET --> PIPE["Pipeline + AlertEngine"]
      POSE --> QC --> PIPE
      TMP --> QC
      PIPE --> C2PA["C2PA 2.1 JUMBF + Merkle Chain + DisclosurePack"]
      PIPE --> LIVE["Live WS / Opt-In WHEP + AI Thought Trace + 3D Twin"]
    end
```

---

## From `v0.1.0` to `v4.5.0`

Sentinel has an uninterrupted, documented progression from initial commit through `v4.5.0`. Full milestone graphs live in [`ROADMAP.md`](ROADMAP.md) and commit-by-commit details live in [`CHANGELOG.md`](CHANGELOG.md).

| Release | Theme | Key Capabilities Delivered | Details |
|---|---|---|---|
| **`v0.1.0`** | Foundation | Config engine, camera capture loop, core models, FastAPI control plane | [Changelog](CHANGELOG.md#010--2026-03-14) |
| **`v1.0.0 – v1.3.0`** | Edge Analytics Appliance | Multi-camera batching, polygon zones, people counting, parking spots, React dashboard, live MJPEG, systemd & diagnostics | [Changelog](CHANGELOG.md#100--2026-03-15) |
| **`v2.0.0 – v2.4.0`** | Multi-Tenant & Governance | Dual-owner footage immutability, immutable clip locks, Merkle audit chains, pre-roll isolation, Jetson deployment | [Changelog](CHANGELOG.md#240--2026-12-13) |
| **`v3.0.0`** | GPU-Only & Early Warning | CUDA 13.0 / JetPack 6.1 strict GPU runtime, sub-100 ms WS AI Vision + Thought Trace, front-line compliance Face Recognition, identity-isolated `RTMPose-t` Early Warning + `ByteTrack` + E-Process Conformal Risk | [3.0.0 Release Notes](docs/releases/3.0.0.md) |
| **`v4.0.0`** | Autonomous Multi-Modal & Crypto Edge | Zero-copy DLPack & WHEP SEI sync, optical tamper, clean-room COCO `RTMPose-t`, causal ST-GCN, metric 3D zones, co-resident-safe Edge VLM, `CrossCamPredictor`, mmWave radar, thermal + ONVIF PTZ, MiniFASNet PAD, GCC-PHAT DOA, C2PA + TSA + PQ/TPM2, DP-FedAvg, E2EE Shamir, TUF OTA, GPU `PrivacyRedactor`, 3D Twin & Replay Wall, PostgreSQL 17 HA & SDKs | [4.0.0 Release Notes](docs/releases/4.0.0.md) |
| **`v4.1.0 – v4.4.0`** | 40-Subsystem Audit Hardening (Phases 1–4) | Evenly paced `0.1.0` releases closing `F-01`–`F-18` & `F-22`: SSRF IP pinning, media cleanup outbox, versioned 128/512-D embeddings, NVML VRAM leases, fail-closed WS/MJPEG revalidation, offline Merkle verifier, dual-owner footage outbox, camera credential migration gates, real-frame VLM runner, live OpenAPI Python/TS/Go SDKs, lazy D2H instrumentation, verifiable v2.0 redaction, ISO 30107-3 PAD telemetry | [Changelog](CHANGELOG.md) |
| **`v4.5.0`** | Production Hardened & Pinned PAD | Closes all `23/23` findings (`F-01`–`F-25`, 40/40 subsystems audited `5.55 → 9.09/10`, `1,978` passing tests), Migrations `024`–`030`, transactional site-signed DP-FedAvg, quorum-fenced mesh handoff, signed streaming OTA, sandboxed ONNX plugins, TPM2/external-KEK `KeyVault`, 6-axis `integration_hardening` suite, out-of-the-box pinned `MiniFASNet-V2` PAD (`BGR [0..255]` + `2.7×` crop), synchronized CUDA `p0_stream` YOLO handoff, LIFO middleware & IP anti-spray auth hardening | [4.5.0 Release Notes](docs/releases/4.5.0.md) |

---

## Quick Start (Linux + NVIDIA GPU)

Prerequisites: Docker Engine 26+ with Compose v2, NVIDIA Driver `580+`, and the NVIDIA Container Toolkit.

```bash
# 1. Configure & pull pre-built 4.5.0 images from GHCR (or run `docker compose build` to build locally)
cp config/sentinel.yaml.example config/sentinel.yaml
docker compose pull

# 2. Bootstrap initial admin & download pinned offline models (Detector + YuNet + SFace + MiniFASNet-V2 PAD + RTMPose-t)
read -rsp "Administrator password: " SENTINEL_BOOTSTRAP_PASSWORD && echo
printf '%s' "$SENTINEL_BOOTSTRAP_PASSWORD" | \
  docker compose run --rm -T api python scripts/init_db.py --password-stdin
unset SENTINEL_BOOTSTRAP_PASSWORD

docker compose run --rm inference python scripts/download_models.py --recommended --camera-count 2 --apply
docker compose run --rm inference python scripts/download_models.py --face
docker compose run --rm inference python scripts/download_models.py --pose

# 3. Launch default stack
docker compose up -d
```

**No RTSP cameras handy yet?** Spin up a local synthetic test feed in one command (`scripts/demo_rtsp_loop.sh` requires `ffmpeg` + MediaMTX) and add `rtsp://127.0.0.1:8554/demo` in the First-Run Wizard (`/setup`):

```bash
bash scripts/demo_rtsp_loop.sh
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
| Security & Releases | [Security Policy](SECURITY.md) · [Evidence Integrity](docs/EVIDENCE_INTEGRITY.md) · [Outbound Data](docs/OUTBOUND_DATA.md) · [Distribution Guide](docs/DISTRIBUTION.md) · [4.5.0 Release Notes](docs/releases/4.5.0.md) |
| Contributor & Research | [Contributing](CONTRIBUTING.md) · [Development Guide](docs/DEVELOPMENT.md) · [Roadmap](ROADMAP.md) · [Code of Conduct](CODE_OF_CONDUCT.md) · [Citation (`CITATION.cff`)](CITATION.cff) |

---

## Verification & Packaging

```bash
python -m ruff check sentinel scripts tests
python scripts/check_release.py
python scripts/audit_deployment_surface.py --json
python scripts/package_release.py --out-dir dist/release-4.5.0
SENTINEL_ENV=test python -m pytest -m "not real_model"

cd frontend && npm run lint && npm run test:run && npm run build && npm audit --audit-level=high
cd ../web && npm run lint && npm test && npm run build && npm audit --audit-level=high
```

## License & Commercial Use

Distributed under [`AGPL-3.0-or-later`](LICENSE). Commercial deployments requiring non-AGPL rights require separate compatible rights and signed model provenance; see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) and [`docs/legal/MODEL_PROVENANCE.md`](docs/legal/MODEL_PROVENANCE.md).
