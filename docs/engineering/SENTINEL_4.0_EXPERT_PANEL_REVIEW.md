# Sentinel 4.0.0 Expert Panel Review & Unanimous Approval Dossier

**Reviewed Documents:**
- Architecture & Research Specification: [2026-12-16-sentinel-4.0-architecture.md](../superpowers/specs/2026-12-16-sentinel-4.0-architecture.md)
- Detailed TDD Implementation Plan (24 Tasks, 20 New Features): [2026-12-16-sentinel-4.0-implementation-plan.md](../superpowers/plans/2026-12-16-sentinel-4.0-implementation-plan.md)

---

## 1. Panel Composition & Methodology

Three specialized review teams audited the proposed Sentinel `4.0.0` roadmap against live Sentinel `3.0.0` source code (`sentinel/`), container/Compose topologies (`Dockerfile*`, `docker-compose*.yml`, `nginx/sentinel.conf`), lockfiles (`requirements-*.lock`), and existing test invariants (`tests/`):

1. **AI/ML Reasoning, Computer Vision, Edge VLM & Mathematics Panel** (`F4.04`–`F4.08`, `F4.11`, `F4.15`, `VRAMLedger`)
2. **Video Systems, CUDA/NVDEC/NVENC/TensorRT & Multi-Modal Sensor Hardware Panel** (`F4.01`–`F4.03`, `F4.09`–`F4.10`, `F4.12`, `RTX 5060 8 GB` vs `Jetson Orin JetPack 6.1`)
3. **Cryptography, Security, Compliance, Database & Distributed Fleet Panel** (`F4.13`–`F4.20`, migrations `017`–`022`, `KeyVault`, `PrivacyRedactor`, PostgreSQL HA)
4. **Expert Panel Chair (Round-2 Verification):** Re-audited finished spec and plan documents line-by-line against codebase contracts.

---

## 2. Critical Findings Caught & Resolved During Review

| # | Severity | Finding in Initial Draft | Resolution Applied in Final Spec & Plan |
|---|---|---|---|
| **R1** | **Blocking** | Migrations assumed `015+`, colliding with Sentinel `3.0.0` migrations `015` & `016` already in `sentinel/migrations/runner.py`. | Shifted all 4.0 DDL to **`017`–`022`**; added `test_migration_runner.py` and `test_migration_012.py` to Task 2. |
| **R2** | **Blocking** | Co-resident Edge VLM (`F4.07`, ~4.8–6.5 GB) + uncoordinated dual-process CUDA contexts would OOM 8 GB RTX 5060 / Jetson Orin. | Added Redis-coordinated cross-process `VRAMLedger`, `SLOT_MEDIA_CODECS` (`384 MB`), explicit `JETSON_8GB_SLOT_CAPS_MB` (`2,784 MB`), lowered `pose_gpu_mem_limit_mb` to `448 MB`, and forbade concurrent VLM on `<= 8,192 MiB` GPUs (requiring `>= 14 GB` SKU or Incident Triage Suspend Mode). |
| **R3** | **Blocking** | `PyNvVideoCodec` is unsupported on Jetson Orin (L4T 36.4), Jetson Orin Nano has `0` hardware NVENC engines, and MediaMTX does not relay WebRTC `RTCDataChannel` across WHIP->WHEP. | Split `F4.01` decode (`PyNvVideoCodec` on x86_64 RTSP, `nvv4l2decoder` + `NvBufSurface` DLPack on Jetson, `nvJPEG`/DMA on USB); added Orin Nano NVENC detection & passthrough/WS fallback in `F4.02`; kept `/ws/live/{camera_id}` synced via Unregistered H.264 SEI + `requestVideoFrameCallback`, adding `mediamtx` service on `frontend`+`backend`. |
| **R4** | **Blocking** | Overlapping causal ST-GCN windows broke Ville's supermartingale invariant and exported ONNX ops (`Shape`/`Gather`/`ScatterND`) rejected by `disable_cpu_ep_fallback="1"`. | Enforced pure static-op ONNX graph (`MatMul`/`Add`/`Relu`/`Tanh`/`Mul`, `V=13` body-only joints) and injected delayed causal output $\hat{q}_{t-1}$ as an $\mathcal{F}_{t-1}$-predictable betting multiplier (`eprocess.py`). |
| **R5** | **Blocking** | `MiniFASNet` PAD (`F4.11`) fails on tight `112×112` ArcFace crops; `FaceSuppressionTemplate` (`F4.04`) stores no photos and would silently re-enroll erased subjects across model swap. | Warped uncompressed `2.7×` `80×80` crops inside `LiveFaceStage` (`p2_minifasnet_80` registered for `cudaMemsetAsync` zeroization); preserved legacy `sface-2021dec` shadow checks on photo-less suppression templates until TTL expiry. |
| **R6** | **Blocking** | Monocular `Depth Anything V2` exhibits 2×–5× focal-length scale drift; `ONVIFPTZController` in `3.0.0` is an in-memory mock; `DP-FedAvg` averaging $H^{-1}$ violates PSD. | Added per-camera intrinsics/extrinsics Huber scale-shift solver $(a_c, b_c)$ (`F4.06`), replaced mock PTZ with real SOAP `PTZService` + `PTZSlewArbitrator` (`F4.10`), and switched `DP-FedAvg` to clipped Fisher precision matrices $H_s$ with eigen-clamping & $M \ge 25$ quorum (`F4.15`). |
| **R7** | **Blocking** | `RatchetEpochPublicKey.public_key_b64` / `MerkleEpochSeal.signature_base64` (`String(128)`), `api/provenance.py` (`max_length=2048`), and `sei_watermark.py` (no RBSP escaping + `8192` byte cap) would truncate/corrupt `ML-DSA-65` hybrid keys & C2PA payloads. | Widened DB columns to `Text` (`017`) and API validation to `16384`; fixed RBSP emulation prevention (`0x00 0x00 0x03`) & raised extraction buffer to `65536`; split compact Ed25519 per-GOP from Hybrid `Ed25519 || ML-DSA-65` at clip/receipt/seal level; added `TPM2_PolicyAuthorize` + Two-Owner recovery escrow. |
| **R8** | **Blocking** | `api` (`:ro` clips, torch-free) and `worker` (torch-free) cannot execute CUDA pixel redaction; `PRAGMA secure_delete=ON` was missing from `base.py`; PostgreSQL `JSONB` mutates canonical audit payloads. | Routed `PrivacyRedactor` GPU work exclusively to `inference` (`F4.18`); enforced `PRAGMA secure_delete=ON` in `_configure_sqlite`; preserved bit-exact raw `JSON`/`Text` audit custody, `TIMESTAMPTZ`, `BYTEA` embeddings, `SERIAL` `setval`, and PL/pgSQL `APPEND_ONLY_TRIGGERS` (`F4.20`). |
| **R9** | **Round-2 Catch** | `risk_forensic_ort` (`768 MB` RTX / `384 MB` Jetson) arithmetic overflowed when `Acoustic` was `96 MB` and optional `mmWave Micro-Doppler` (`64 MB`) was uncounted; 6 existing unit test files would break without explicit update tasks. | Tightened `Acoustic` to `<= 64 MB`, `DAv2-vits` to `<= 384 MB` (`392×392` TRT static), budgeted `mmWave` (`64 MB` on radar sites -> `749 MB <= 768 MB` RTX, `DAv2` off on 8 GB Jetson -> `365 MB <= 384 MB`), and added all 6 existing impacted test files (`test_gpu_runtime_ledger_and_voi.py`, `test_migration_runner.py`, `test_migration_012.py`, `test_live_tickets_and_config.py`, `test_patterns_policy_worker_api.py`, `test_constants.py`, `test_digital_twin_api.py`) + missing `Files:` entries to the Plan. |

---

## 3. Research & Standards Bibliography

- **Video Hardware & Zero-Copy:** NVIDIA `PyNvVideoCodec` SDK & DLPack CUDA Array Interface (x86_64 RTSP H.264/HEVC/AV1); NVIDIA Jetson L4T `36.4` / JetPack `6.1` `nvv4l2decoder` + `NvBufSurface` + VIC + VPI OFA; MediaMTX WHIP (`RFC 9725`) / WHEP (`h264_nvenc -preset p1 -tune ll -zerolatency 1 -bf 0`).
- **Spatial, Causal Pose & Compact VLM Reasoning:** Spatial-Temporal Graph Convolutional Networks + Causal Temporal Transformers (`ST-GCN`); *Depth Anything V2* (`vits` FP16 TensorRT metric 3D projection); *Qwen2.5-VL* / *InternVL2-2B* W4A16 AWQ edge deployment under bounded KV-cache constraints.
- **Multi-Modal Physical Security & Biometrics:** 60 GHz FMCW mmWave micro-Doppler radar point-cloud fusion; radiometric LWIR (`Y16`) thermal calibration; multi-mic GCC-PHAT acoustic DOA; `MiniFASNet` Presentation Attack Detection governed by **ISO/IEC 30107-3** (`APCER`, `BPCER`, `ACER`).
- **Provenance, Post-Quantum Crypto & Privacy:** Coalition for Content Provenance and Authenticity (**C2PA v2.1** live fragmented MP4 JUMBF); **RFC 3161** Time-Stamp Protocol (`TimeStampToken` LTV verification); NIST **FIPS 204** (`ML-DSA-65`) + `Ed25519` hybrid signatures; Trusted Computing Group **TPM 2.0** (`TPM2_Quote`, `TPM2_PolicyAuthorize`); `Noise_XX` / WebCrypto (`X25519`, WebAuthn PRF); Rényi Differential Privacy (`DP-FedAvg`) with Fisher precision aggregation.

---

## 4. Formal Expert Panel Sign-Off

| Panel Seat | Outcome | Conditions / Invariants Bound |
|---|---|---|
| **AI/ML Reasoning & Math Panel** | **APPROVED** | Strictly `<= 2B` VLM excluded from 8 GB live detection; static-op causal `ST-GCN` with $\mathcal{F}_{t-1}$-betting bound; PSD precision pooling (`DP-FedAvg`). |
| **Video, CUDA & Multi-Modal Hardware Panel** | **APPROVED** | x86_64 `PyNvVideoCodec` vs Jetson `NvBufSurface` split; Orin Nano no-NVENC fallback; `SLOT_MEDIA_CODECS` enforced; real ONVIF SOAP `PTZService`. |
| **Security, Crypto, DB & Fleet Panel** | **APPROVED** | Migrations start at `017`; `PRAGMA secure_delete=ON` in `base.py`; RBSP SEI + widened `Text` PQ columns; `PrivacyRedactor` in `inference`; PG bit-exact audit parity. |
| **Expert Panel Chair (Round-2 Audit)** | **UNANIMOUS APPROVAL** | All 5 Round-2 catches reconciled in Spec & Plan; ready for Wave 1 implementation upon user authorization. |
