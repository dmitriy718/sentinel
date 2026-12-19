# Face Presentation-Attack Detection (PAD) Evaluation & Policy Protocol

Sentinel enforces **fail-closed face Presentation-Attack Detection (PAD)** inside `LiveFaceStage` before any face crop is sealed and forwarded for identity matching or enrollment.

## 1. Model Artifact & Output-Class Convention

PAD models live in the dedicated `PAD_MODELS` registry in [`sentinel/faces/model_manifest.py`](../sentinel/faces/model_manifest.py) (separate from `FACE_MODELS`, which pins `yunet-2026may`, `yunet-2023mar`, and `sface-2021dec`):

| Field | Value |
| --- | --- |
| Model ID (`PAD_MODEL`) | `minifasnet-v2-80` |
| Artifact filename | `minifasnet_v2_80x80.onnx` |
| Upstream source | `minivision-ai/Silent-Face-Anti-Spoofing` (`resources/anti_spoof_models/2.7_80x80_MiniFASNetV2.pth` ONNX export) |
| License (SPDX) | `Apache-2.0` |
| Input tensor | `1 x 3 x 80 x 80` float32 RGB normalized to `[0, 1]` |
| Output-class convention | 3-class softmax logits: `live_index = 1`, `spoof_indices = [0, 2]` |
| Runtime execution provider | `CUDAExecutionProvider` only (`disable_cpu_ep_fallback = "1"`, `SLOT_FACE_ORT_P2` VRAM budget + `p2_minifasnet_80` zeroization on gate close) |
| Integrity pinning | Operator-pinned SHA-256 required in production (`faces.pad_model_sha256` / `SENTINEL_FACES__PAD_MODEL_SHA256` or pinned `PAD_MODELS` digest) |

### Provisioning & Verification

Because upstream `Silent-Face-Anti-Spoofing` distributes PyTorch `.pth` weights rather than a pre-hosted ONNX binary, Sentinel never fabricates or trusts an unverified digest:

1. Export or provision `minifasnet_v2_80x80.onnx` into `<models_dir>/face/` (or `storage.face_models_dir`).
2. Record its SHA-256 digest in `faces.pad_model_sha256` (or `SENTINEL_FACES__PAD_MODEL_SHA256`).
3. Verify offline and write provenance metadata:
   ```bash
   python scripts/download_models.py --pad
   ```
   Running `python scripts/download_models.py --face` also reports PAD verification status without touching the network for PAD.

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

### B. Operator GPU Benchmark with Real Pinned ONNX Weights

> **Honesty boundary:** CI synthetic fixtures verify policy enforcement, preprocessing, class-index mapping, IR abstention, and fail-closed gating without GPU hardware or external datasets. Real biometric spoof-detection accuracy (`APCER` / `BPCER` / `ACER`) MUST be measured on target CUDA hardware using the operator's pinned `minifasnet_v2_80x80.onnx` weights before production commissioning.

Recommended site commissioning benchmark steps:
1. Provision and SHA-256-pin `minifasnet_v2_80x80.onnx` (`python scripts/download_models.py --pad`).
2. Assemble an authorized benchmark corpus covering bona-fide RGB captures from target site cameras plus print, screen-replay, 3D-mask, and night-IR captures (or licensed academic benchmarks such as OULU-NPU, Replay-Attack, or CelebA-Spoof).
3. Run `MiniFASNetPAD.from_models_dir(...)` over the corpus at the target `liveness_threshold` (default `0.75`), recording per-PAI `APCER`, `BPCER`, `ACER`, and p95 CUDA latency.
4. Confirm `APCER <= 0.05` across print/replay PAIs, `BPCER <= 0.05` on bona-fide site RGB captures, and `100%` IR abstention blocking under `pad_ir_policy="abstain_block"` before opening live compliance gates.
