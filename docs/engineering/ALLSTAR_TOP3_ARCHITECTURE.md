# All-Star Panel Top-3 Architecture Advances (`3.0.0+`)

This document specifies the three coupled production subsystems implemented from the 14-specialist All-Star AI & Systems Architecture Panel:

1. **Rank #1 (`E2` — `sentinel/risk/`):** Anytime-Valid Log-Supermartingale E-Process Sequential Risk, Online Adaptive Conformal Inference, Laplace Epistemic Variance & Horvitz-Thompson Debiased Calibration.
2. **Rank #2 (`E8` — `sentinel/gpu_runtime/`):** Zero-Copy CUDA `grid_sample` -> ONNX Runtime `IOBinding` Tensor Bus, Deterministic 8 GB `VRAMLedger` (with `P2` Biometric Zeroization), and Dual-Ascent Lagrangian Value-of-Information (VoI) + 1 Hz NVML PID Thermal Governor.
3. **Rank #3 (`E4` — `sentinel/provenance/`):** Lossless IDR-Aligned Annex-B GOP Ring-Recorder, ORT-CUDA 8x8 DCT Splice Forensics, Capability-Probed TPM 2.0 / Forward-Ratcheted `KeyVault`, GOP-Chained SEI Watermarks, Detached Ed25519/WebAuthn Quorum Signatures, TensorRT Cache HMACs, and O(1) Tenant HKDF Crypto-Shredding.

---

## 1. Non-Negotiable System Invariants

- **100% GPU-Only Neural Execution:** Every neural session (`ENetSession`, `PoseEngine` `IOBinding`, `VoiBanditSession`, `GOPForensicsCUDA`) enforces `require_gpu()` and ONNX Runtime `CUDAExecutionProvider` with `session.disable_cpu_ep_fallback = "1"`. Neural inference never falls back to CPU.
- **Unbreakable Biometric Air-Gap:** `sentinel/risk/`, `sentinel/gpu_runtime/`, and `sentinel/provenance/` import zero symbols from `sentinel.faces.*`, persist zero track IDs or biometric templates, and operate strictly over `sentinel.patterns.catalog.FEATURE_ALLOWLIST` anonymous kinematics or compressed bitstream metadata. When a camera's consent gate closes, `VRAMLedger` immediately zeroizes `P2` biometric scratch arenas via on-device `cudaMemsetAsync` (`tensor.zero_()`) and schedules `p2_face_kernels = 0`.
- **Zero-Transcode Evidentiary Custody:** RTSP / Annex-B H.264 and HEVC camera streams are captured at IDR GOP boundaries and remuxed losslessly (`ffmpeg -c:v copy -movflags +faststart`) with chained SEI NAL units, preserving 100% untouched camera macroblocks and quantization histories.

---

## 2. Subsystem Architecture & APIs

### 2.1 `sentinel/risk/` — Anytime-Valid Sequential Risk & Debiased Calibration (`E2`)

- **Variance-Propagated Probit Attenuation (`sentinel/risk/conformal.py`):** Contractions on `cuda:0` propagate ByteTrack Kalman innovation ratios and RTMPose-t SimCC keypoint variance ($\sigma_{\text{ale}}^2 = w^\top \Sigma_{\text{obs}} w$) together with the persisted IRLS inverse Hessian ($\sigma_{\text{epi}}^2 = \tilde{z}^\top H^{-1} \tilde{z}$) into attenuated logits and 4-regime online Adaptive Conformal Inference (`{low_crowd, dense_crowd} x {day, night_low_fps}`), auto-abstaining under high epistemic out-of-distribution spikes.
- **Continuous-Time Reflected Log-Supermartingale (`sentinel/risk/eprocess.py`):** Integrates variable inter-frame $\Delta t_s$ steps ($\ell_t = \max(0, \ell_{t-1} + \log e_t)$) with excursion-discounted predictable betting fractions and Empirical-Bernstein log-MGF tilt-centered `ENetSession` (`enet_fp16.onnx`, `12 MB` static CUDA arena) density-ratio residuals, guaranteeing Ville's finite-sample false-alarm bound $P_{H_0}(\exists t : \exp(\ell_t) \ge 1/\alpha) \le \alpha$.
- **Horvitz-Thompson IRLS & Multi-Camera BH-FDR (`sentinel/risk/debiased_calibrator.py`):** Weights opt-in `PatternFeatureSample` windows by inverse inclusion probability $1/\pi_i$, shrinks camera intercepts via DerSimonian-Laird / James-Stein pooling, and audits multi-camera false-discovery rates with Benjamini-Hochberg step-up control ($q_{\text{FDR}} = 0.05$) and Empirical-Bernstein precision intervals.
- **Database Migration `014` & Endpoints (`sentinel/api/risk.py`):**
  - `GET /api/patterns/risk/status`
  - `GET /api/patterns/risk/fairness`
  - `GET /api/patterns/risk/export-training-windows` (owner-only, pixel-free, identity-free)
- **Custom CUDA Training CLI:**
  ```bash
  python scripts/train_enet_conformal.py --input-json windows.json --out /mnt/sentinel-data/models/risk
  # Or cold-start prior distillation on CUDA:
  python scripts/train_enet_conformal.py --synthetic-bootstrap --out /mnt/sentinel-data/models/risk
  ```

### 2.2 `sentinel/gpu_runtime/` — Zero-Copy Tensor Bus, 8 GB `VRAMLedger` & VoI Scheduler (`E8`)

- **Deterministic 8,192 MB `VRAMLedger` (`sentinel/gpu_runtime/vram_ledger.py`):** Enforces static memory budgets (`yolo_pytorch=2800 MB`, `rtmpose_ort=512 MB`, `face_ort_p2=384 MB`, `risk_forensic_ort=512 MB`, `plugin_sandbox=1024 MB`, plus `>= 2400 MB` CUDA context guard with `kSameAsRequested`), eliminating periodic `torch.cuda.empty_cache()` synchronization stalls and circuit-breaking plugins that breach VRAM/latency SLAs or lack `CUDAExecutionProvider` pinning.
- **Zero-Copy `GPURoiTensorBus` (`sentinel/gpu_runtime/tensor_bus.py`):** Uploads frames once via pinned DMA memory to GPU, executes batched `192x256` pose and consent-gated `160x160`/`112x112` face affine warps via `torch.nn.functional.grid_sample` (`align_corners=False` pixel-center mapping matching OpenCV `cv2.INTER_LINEAR`), binds raw CUDA pointers directly to ORT `session.io_binding()` across prioritized CUDA streams (`P0..P3`), and decodes SimCC keypoints on GPU.
- **Dual-Ascent Lagrangian VoI & 1 Hz NVML PID Governor (`voi_scheduler.py`, `nvml_governor.py`):** Maximizes per-camera marginal Value-of-Information (`kinematic_entropy + epistemic_sd + zone_risk - lambda * cost_ms`) while pinning active emergency feeds (`M_pin = 1e4`) at full frame rate and smoothly shedding idle cameras around `T_set = 82.0 C` via direct `pynvml` / `libnvidia-ml.so.1` telemetry.
- **Endpoints (`sentinel/api/gpu_runtime.py`):**
  - `GET /api/system/gpu/ledger`
  - `GET /api/system/gpu/voi-schedule`
  - `GET /api/system/gpu/nvml`
  - `GET /api/system/gpu/export-voi-trajectories` (owner-only)
- **Custom CUDA Training CLI:**
  ```bash
  python scripts/train_voi_bandit_router.py --synthetic-bootstrap --out /mnt/sentinel-data/models/gpu_runtime
  ```

### 2.3 `sentinel/provenance/` — Lossless GOP Custody, ORT-CUDA DCT Forensics & Forward-Secure RoT (`E4`)

- **Lossless Annex-B `GOPRingBuffer` & Non-Dropping `ClipRecorder` (`gop_ring.py`, `sentinel/inference/recorder.py`):** Indexes compressed H.264/HEVC GOPs at IDR boundaries, injects SHA-256 chained SEI NAL units (`prev_gop_hash || camera_id || monotonic_pts_ns || dHash64 || nal_sha256`), and remuxes pre/post-roll clips losslessly via a bounded 2-worker queue (`maxlen=8`) so concurrent alert bursts never drop clips.
- **ORT-CUDA 8x8 DCT Splice Forensics (`gop_forensics_cuda.py`):** Computes 64-bit perceptual `dHash64` and batched orthonormal $8\times8$ 2D DCT (`torch.matmul` on `P3` CUDA stream) subband quantization-comb energies, Benford first-digit divergence histograms, quadrant splice divergence, $\Delta\text{QP}$, and `CLOCK_MONOTONIC_RAW` PTS jitter (`1x96`), scored by `gop_forensics_fp16.onnx` (`25 MB` static CUDA arena, `< 0.25 ms/GOP`).
- **Forward-Secure `KeyVault`, Detached Quorum Signatures & O(1) Crypto-Shredding (`key_vault.py`, `quorum_sig.py`):**
  - Seals signing material via TPM 2.0 (`/dev/tpmrm0`) when available or a forward-secure HMAC-SHA256 epoch ratchet ($S_{e+1} = \text{HMAC}(S_e, \text{"sentinel-epoch-next-v1"})$) with immediate `ctypes.memset` zeroization of past epoch keys and automatic migration/shredding of legacy plaintext PEM keys.
  - Binds TensorRT `.engine` binaries to pre-deserialization HKDF-HMAC sidecars (`tensorrt_builder.py`).
  - Verifies detached owner Ed25519 / WebAuthn-ES256 signatures and vault quorum MACs (`DetachedApprovalSignature`) in `footage/executor.py` before executing any `FootageChangeRequest`, defeating direct SQLite row-injection tampering.
  - Rotates and zeroes per-tenant HKDF KEK salts (`TenantKeyEpoch`) in O(1) time during `tenant.wipe_footage` while preserving `MerkleAuditBlock` hash chains.
- **Endpoints (`sentinel/api/provenance.py`):**
  - `GET /api/trust/provenance/receipts/{alert_id}`
  - `POST /api/trust/provenance/verify-clip`
  - `GET /api/trust/provenance/epochs`
  - `POST /api/trust/provenance/epochs/rotate` (owner-only)
  - `POST /api/trust/provenance/owner-keys` (owner-only)
  - `POST /api/trust/provenance/ws-ticket` & `POST /api/trust/provenance/ws-ticket/consume` (atomic single-use Redis `SET NX EX=15` / `GETDEL`)
- **Custom CUDA Training CLI:**
  ```bash
  python scripts/train_gop_forensics.py --synthetic-bootstrap --out /mnt/sentinel-data/models/provenance
  ```
