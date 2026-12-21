# Face Presentation-Attack Detection (PAD) Evaluation & Policy Protocol

Sentinel enforces **fail-closed face Presentation-Attack Detection (PAD)** inside `LiveFaceStage` before any face crop is sealed and forwarded for identity matching or enrollment.

## 1. Model Artifact & Output-Class Convention

PAD models live in the dedicated `PAD_MODELS` registry in [`sentinel/faces/model_manifest.py`](../sentinel/faces/model_manifest.py) (separate from `FACE_MODELS`, which pins `yunet-2026may`, `yunet-2023mar`, and `sface-2021dec`):

| Field | Value |
| --- | --- |
| Model ID (`PAD_MODEL`) | `minifasnet-v2-80` |
| Artifact filename | `minifasnet_v2_80x80.onnx` |
| Upstream source | `minivision-ai/Silent-Face-Anti-Spoofing` (`2.7_80x80_MiniFASNetV2.pth`, opset 17 ONNX release via `yakhyo/face-anti-spoofing`) |
| License (SPDX) | `Apache-2.0` |
| Pinned SHA-256 (`PAD_MODELS`) | `b32929adc2d9c34b9486f8c4c7bc97c1b69bc0ea9befefc380e4faae4e463907` (`1,743,581` bytes) |
| Input tensor | `1 x 3 x 80 x 80` float32 `BGR [0..255]` (`NCHW`), extracted via `2.7x` full-frame context crop (`extract_pad_crop(..., scale=2.7)`) |
| Output-class convention | 3-class softmax logits: `live_index = 1`, `spoof_indices = [0, 2]` |
| Runtime execution provider | `CUDAExecutionProvider` only (`disable_cpu_ep_fallback = "1"`, `SLOT_FACE_ORT_P2` VRAM budget + `p2_minifasnet_80` zeroization on gate close) |
| Integrity pinning | Code-pinned SHA-256 in `PAD_MODELS` (`b32929adc2d9c34b9486f8c4c7bc97c1b69bc0ea9befefc380e4faae4e463907`); operators may override with a site-exported digest via `faces.pad_model_sha256` / `SENTINEL_FACES__PAD_MODEL_SHA256` |

### Provisioning & Verification

`PAD_MODELS["minifasnet-v2-80"]` in [`sentinel/faces/model_manifest.py`](../sentinel/faces/model_manifest.py) pins the immutable opset-17 ONNX release (`minifasnet_v2_80x80.onnx`, `1,743,581` bytes, SHA-256 `b32929adc2d9c34b9486f8c4c7bc97c1b69bc0ea9befefc380e4faae4e463907`), and Sentinel refuses unverified or tampered weights at runtime:

1. Download, verify against the code-pinned SHA-256, and write provenance metadata into `<models_dir>/face/` (or `storage.face_models_dir`):
   ```bash
   python scripts/download_models.py --pad
   ```
   Running `python scripts/download_models.py --face` also downloads and verifies YuNet, SFace, and `minifasnet_v2_80x80.onnx` together.
2. For air-gapped or site-exported ONNX weights, place `minifasnet_v2_80x80.onnx` in `<models_dir>/face/`, set `faces.pad_model_sha256` (or `SENTINEL_FACES__PAD_MODEL_SHA256`) to its 64-hex SHA-256 digest, and run `python scripts/download_models.py --pad` to verify offline and write provenance metadata.

---

## 2. Fail-Closed Policy Matrix

Policy settings live in `FacesConfig` (`sentinel/config.py`) and per-tenant `FaceSettings` (`sentinel/models/face.py`, Migration `026`):

- **`pad_policy`** (default: `"required"`):
  - `"required"`: Blocks face crop forwarding (`pad_ok = False`) whenever the PAD model is missing, fails SHA-256 verification, fails startup `health_check()`, raises an ORT runtime error, detects a spoof, or abstains on monochrome/IR frames under `pad_ir_policy = "abstain_block"`.
  - `"advisory"`: Runs PAD when available and records funnel/trace telemetry without blocking matching when PAD is unavailable or flags a crop.
  - `"disabled"`: Explicitly skips PAD (surfaced in startup validation warnings and `GET /api/system/capabilities` with `face_pad.ready = false`).

- **`pad_ir_policy`** (default: `"abstain_block"`):
  - `"abstain_block"`: Monochrome / near-IR crops (`is_ir_monochrome`, where both the mean and 95th percentile of `max(|B-G|, |G-R|, |B-R|) <= 4.0`) immediately return `PADResult(is_live=False, is_ir_abstain=True, status="ir_abstain", reason="pad_ir_abstain")` without invoking RGB-trained PAD weights. Under `pad_policy = "required"`, abstention **always blocks matching** (`skip_pad_ir_abstain`).
  - `"allow_ir_exempt"`: Explicit operator opt-in for controlled IR-only deployments; still tags `is_ir_abstain=True, status="ir_abstain", reason="pad_ir_exempt"`.

### Startup Health Check & Degraded Reporting

- `MiniFASNetPAD.health_check()` runs a deterministic non-monochrome `80x80` RGB self-test at startup (verifying finite logits, expected class arity `>= 2`, and valid softmax probabilities) and records `healthy` / `last_health_error`.
- `LiveFaceStage.publish_status()` publishes truthful PAD state (`pad_policy`, `pad_ir_policy`, `pad_status` in `{ready, unavailable, unhealthy, disabled}`, `pad_degraded`, and `pad_reason`) alongside per-camera funnel counters:
  - `pad_passed`
  - `skip_pad_unavailable`
  - `skip_pad_ir_abstain`
  - `skip_pad_spoof`
  - `skip_pad_error`

---

## 3. ISO/IEC 30107-3 Attack Categories & Metrics

PAD evaluation follows **ISO/IEC 30107-3** terminology:

| Category | Presentation Attack Instrument (PAI) | Expected Sentinel Outcome |
| --- | --- | --- |
| Bona-fide RGB | Live human face under visible RGB illumination | `status="live"`, `is_live=True`, forwarded to face matcher |
| Print attack (PAI-1) | High-resolution matte/glossy printed photograph or paper cutout | `status="spoof"`, `is_live=False`, blocked (`skip_pad_spoof`) |
| Screen replay (PAI-2) | Smartphone, tablet, or monitor photo/video playback | `status="spoof"`, `is_live=False`, blocked (`skip_pad_spoof`) |
| 3D mask (PAI-3) | Rigid resin, paper, or silicone 3D face mask | `status="spoof"`, `is_live=False`, blocked (`skip_pad_spoof`) |
| Monochrome / IR feed | Night-vision IR or desaturated grayscale camera stream | `status="ir_abstain"`, `is_ir_abstain=True`, `is_live=False`, blocked (`skip_pad_ir_abstain`) under default `abstain_block` |

### Metrics

- **$\text{APCER}_{\text{PAI}}$** (Attack Presentation Classification Error Rate per PAI species): proportion of attack presentations of species $p$ incorrectly classified as bona-fide (`is_live=True`).
- **$\text{APCER}$**: $\max_{p \in \text{PAI}} \text{APCER}_p$ (worst-case attack species error rate, per ISO/IEC 30107-3).
- **$\text{BPCER}$** (Bona Fide Presentation Classification Error Rate): proportion of bona-fide RGB presentations incorrectly rejected (`is_live=False`).
- **$\text{ACER}$** (Average Classification Error Rate): $(\text{APCER} + \text{BPCER}) / 2$.
- **IR Abstention Block Rate**: proportion of monochrome/IR frames blocked before identity matching (must be `1.0` under `pad_ir_policy="abstain_block"`).

---

## 4. Reproducible Validation Workflow

### A. CI Deterministic Synthetic Attack-Fixture Gate

Every PR and release runs [`tests/test_face_pad_policy.py`](../tests/test_face_pad_policy.py) and [`tests/test_face_pad.py`](../tests/test_face_pad.py):

```bash
SENTINEL_ENV=test SENTINEL_KEY_VAULT_DIR=/tmp/kv_rank19 \
  pytest tests/test_face_pad_policy.py tests/test_face_pad.py tests/test_faces_live.py -q
```

This validates:
1. Manifest SHA-256 pinning, unpinned-production refusal, and `FACE_MODELS` non-regression.
2. Migration `026` additive column creation and fail-closed backfill (`pad_policy='required'`, `pad_ir_policy='abstain_block'`).
3. Startup `health_check()` failure blocking, missing-model blocking (`skip_pad_unavailable`), and degraded status publishing.
4. Runtime ORT inference error fail-closed blocking (`status="error"`, `skip_pad_error`).
5. Deterministic synthetic attack-dataset evaluation across bona-fide RGB, print attack, screen replay, 3D mask, and monochrome/IR fixtures through both `MiniFASNetPAD` and `LiveFaceStage`.

### B. Live RTX 5060 Operational Commissioning Observation (Unlabeled — NOT ISO/IEC 30107-3 Certification)

> **Strict evidence boundary:** Operational commissioning telemetry (`telemetry_kind="operational_unlabeled"`, `not_certification_evidence=True`) confirms end-to-end CUDA runtime execution, preprocessing parity (`BGR [0..255]`, `2.7x` full-frame context crop), and fail-closed gating stability on live camera feeds. Because live traffic lacks ground-truth bona-fide/attack labels across print, screen-replay, and 3D-mask PAIs, this observation is **operational commissioning evidence only** and MUST NOT be interpreted as ISO/IEC 30107-3 `APCER` / `BPCER` / `ACER` or biometric spoof-certification evidence.

| Commissioning Field | Observed Value |
| --- | --- |
| Hardware / Runtime | NVIDIA GeForce RTX 5060 (`CUDAExecutionProvider`, `disable_cpu_ep_fallback = "1"`) |
| Pinned Artifact | `minifasnet_v2_80x80.onnx` (`SHA-256: b32929adc2d9c34b9486f8c4c7bc97c1b69bc0ea9befefc380e4faae4e463907`) |
| Preprocessing | `80x80` float32 `BGR [0..255]`, `2.7x` full-frame context crop (`extract_pad_crop`) |
| Policy Configuration | `pad_policy="required"`, `pad_ir_policy="abstain_block"` |
| Observed Live Pass Rate | `83 / 90` (`92.2%`) live pass under `pad_policy="required"` |
| Runtime PAD Errors | `0` (`skip_pad_error = 0`) |
| Evidence Classification | Unlabeled operational commissioning evidence (`not_certification_evidence=True`; distinct from labeled ISO/IEC 30107-3 attack benchmarks) |

### C. Operator GPU Benchmark with Real Pinned ONNX Weights (Labeled ISO/IEC 30107-3 Evaluation)

> **Honesty boundary:** CI synthetic fixtures verify policy enforcement, preprocessing, class-index mapping, IR abstention, and fail-closed gating without GPU hardware or external datasets, and live RTX 5060 commissioning counters verify operational runtime health only. True biometric spoof-detection accuracy (`APCER`, `BPCER`, `ACER`, and exact 95% Wilson confidence intervals) MUST be measured on target CUDA hardware against a ground-truth labeled corpus using `evaluate_labeled_pad_dataset(...)` with the pinned `minifasnet_v2_80x80.onnx` weights before making site-level ISO/IEC 30107-3 accuracy claims.

Recommended site commissioning benchmark steps:
1. Provision and verify the pinned `minifasnet_v2_80x80.onnx` artifact (`python scripts/download_models.py --pad`, SHA-256 `b32929adc2d9c34b9486f8c4c7bc97c1b69bc0ea9befefc380e4faae4e463907`).
2. Assemble an authorized ground-truth labeled benchmark corpus covering bona-fide RGB captures from target site cameras plus print (PAI-1), screen-replay (PAI-2), 3D-mask (PAI-3), and night-IR captures (or licensed academic benchmarks such as OULU-NPU, Replay-Attack, or CelebA-Spoof).
3. Run `evaluate_labeled_pad_dataset(...)` with `MiniFASNetPAD.from_models_dir(...)` over `2.7x` full-frame BGR context crops at the target `liveness_threshold` (default `0.75`), recording per-PAI `APCER`, `BPCER`, `ACER`, 95% Wilson CIs, and p95 CUDA latency.
4. Confirm `APCER <= 0.05` across print/replay PAIs, `BPCER <= 0.05` on bona-fide site RGB captures, and `100%` IR abstention blocking under `pad_ir_policy="abstain_block"` before opening live compliance gates.
