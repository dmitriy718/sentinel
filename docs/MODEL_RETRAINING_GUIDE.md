# Sentinel 3.0 Custom Model, Pose Checkpoint & Site Calibration Guide

Model retraining, ONNX export, and site-specific score calibration are separate, audited workflows. Sentinel **never** retrains neural weights automatically when an operator labels an event, and Sentinel runtime containers **never** download model files from the network at startup.

Every Sentinel 3.0 neural pipeline executes **exclusively on NVIDIA CUDA GPUs** (`torch.cuda` for `YOLO`; ONNX Runtime `CUDAExecutionProvider` with CPU fallback disabled for `RTMPose-t`, `YuNet`, and `SFace`):

- **`linux/amd64` GPU hosts**: Python 3.12 + CUDA 13.0 (`cu130`, NVIDIA driver `580+`, `Dockerfile.inference`).
- **NVIDIA Jetson Orin (`linux/arm64`)**: Python 3.12 on JetPack 6.1 / Jetson Linux 36.4 (`Dockerfile.jetson` + `docker-compose.jetson.yml`).

---

## 1. Governance & data hygiene baseline

Before training, exporting, or calibrating any model:

1. **Define the written acceptance gate**: target classes, lighting/weather/placement envelope, minimum per-class precision/recall, latency distribution (p50/p95/p99), VRAM ceiling, target hardware SKU, legal dataset provenance, and rollback criteria.
2. **Prepare data lawfully**:
   - Export only explicitly approved samples under documented site authority or written subject consent.
   - Strip credentials, unrelated personal data, and tenant identifiers.
   - Split train, validation, and held-out test partitions **by scene and subject** (never split adjacent frames of the same video across train and test).
   - Version dataset manifests, class mappings, and license/provenance terms.
   - Never commit customer video or real-person biometric imagery to this repository, and never send customer footage over unencrypted email or standard ticket attachments.
3. **Train outside production images**: Run training and ONNX export inside an isolated, hash-locked GPU workstation environment—never install training frameworks (`mmpose`, `mmcv`, `mmdeploy`, full training toolchains) into `sentinel-core` or `sentinel-inference`.

---

## 2. Fine-tuning & validating custom YOLO weights on GPU

### 2.1 Class compatibility with downstream 3.0 stages

Sentinel's primary detector feeds `ByteTrack` (`sentinel/inference/bytetrack.py`), `AlertEngine`, `LiveFaceStage`, and `PatternStage`. When fine-tuning custom Ultralytics YOLO weights:

- **Preserve `person` at class index `0`** if the site uses People Counting, Anti-Theft, Queue Monitor, Front-Line Face Recognition, or Early Warning Physical Events (`ByteTrack` and crop stages index `person` tracks directly).
- **Preserve weapon-like object class names** (`knife`, `scissors`, `baseball bat`) if the site relies on Early Warning `weapon_near_hand` corroboration (`sentinel/patterns/catalog.py:WEAPON_CLASSES`, evaluated at `0.25` in 2-of-3 frames).
- remember `ByteTrack` runs YOLO at `inference.tracker_low_threshold` (`0.1`) so Stage 2 Kalman IoU association can bridge brief partial occlusions (`0.1..0.49`), while new track initialization and downstream zone/alert/face filters enforce `inference.confidence_threshold` (`0.5`). Evaluate candidate weights across **both** the `0.5` high-confidence operating point and the `0.1..0.49` low-score continuation band so background clutter does not cause false track persistence.

### 2.2 Reproducible GPU fine-tuning

Run fine-tuning on a dedicated Python 3.12 + CUDA GPU workstation from a hash-verified base checkpoint:

```bash
python -m venv .venv-train && source .venv-train/bin/activate
pip install --extra-index-url https://download.pytorch.org/whl/cu130 torch torchvision ultralytics

# Verify GPU execution before starting
python -c "import torch; assert torch.cuda.is_available(), 'CUDA GPU required'; print(torch.cuda.get_device_name(0))"

yolo detect train \
  model=yolo11s.pt \
  data=/secure-datasets/site_v3/data.yaml \
  imgsz=640 \
  epochs=80 \
  batch=16 \
  device=0 \
  seed=42 \
  deterministic=True \
  project=/secure-artifacts/runs \
  name=site_v3_yolo11s
```

Archive the exact CLI command, `pip freeze` lock, random seed, dataset revision digest, training curves, and output `.pt` SHA-256.

### 2.3 Held-out GPU validation gate

Benchmark the candidate `.pt` (and target `.engine`, if used) against the currently deployed model on an **unchanged** held-out test set on representative target GPU hardware:

- Per-class precision, recall, F1, and confusion matrix at `conf=0.50` and low-threshold track continuity (`0.10..0.49`).
- False-alarm count per camera-hour across day/night transitions, specular glare, headlights, rain/snow, and crowded doorway scenes.
- Small and partially occluded object recall.
- GPU latency distribution (`p50`, `p95`, `p99` ms/frame—never average FPS alone), peak CUDA VRAM (`nvidia-smi`), and sustained 60-minute GPU/SoC thermal behavior under multi-camera burst load (including concurrent `YuNet`/`SFace` and `RTMPose-t` sessions).

Reject any candidate that improves a narrow class metric while regressing `person` recall, spiking p95 main-loop latency above `120 ms` (which triggers `BurstScheduler` pose shedding), or exceeding the `3g` `inference` container memory ceiling.

### 2.4 Offline staging, provenance sidecars & target-local TensorRT export

Copy the validated `.pt` artifact into `<models_dir>` and register its cryptographic checksum and provenance sidecar via `scripts/download_models.py`:

```bash
python scripts/download_models.py \
  --model yolo11s \
  --trust-existing \
  --source-url https://models.internal.horizonsvc.example/releases/site_v3/yolo11s.pt
```

If TensorRT acceleration is required, compile the `.engine` **on the exact target GPU / Jetson Orin host** (never distribute an `.engine` across different GPU SM architectures, CUDA/TensorRT versions, or JetPack releases):

```bash
python scripts/download_models.py \
  --model yolo11s \
  --build-engine \
  --precision fp16 \
  --workspace-mb 2048
```

*(INT8 TensorRT compilation additionally requires a representative site calibration image set and explicit post-quantization recall verification.)* Keep the previous artifact and provenance sidecars intact so rollback is a single config switch + container restart.

---

## 3. Exporting & pinning a COCO-only `RTMPose-t` ONNX checkpoint

### 3.1 Provenance background (`body7` vs COCO-only)

Sentinel 3.0's Early Warning pose worker (`sentinel/patterns/pose.py`) runs `RTMPose-t`. Upstream OpenMMLab's published ONNX release (`rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504`, `end2end.onnx` SHA-256 `a6c2f6a3896a4d51131d14d7a80a3d08b50f559af5a58a45d5b098aef510a70f`) uses `Apache-2.0` code, but its `body7` training mix (`COCO`, `AI Challenger`, `CrowdPose`, `MPII`, `sub-JHMDB`, `Halpe`, `PoseTrack18`) includes academic/non-commercial datasets. Until written legal sign-off is recorded in `docs/legal/MODEL_PROVENANCE.md`—or `body7` is replaced by an **in-house COCO-only `RTMPose-t` checkpoint**—`GET /api/patterns/status` reports `provenance: "pending_signoff"`.

### 3.2 Mandatory ONNX input, normalization & SimCC output contract

`PoseEngine` (`sentinel/patterns/pose.py`) enforces an exact binary/tensor contract at load time and refuses to start Early Warning if any parameter diverges:

| Parameter | Required Value in `sentinel/patterns/pose.py` |
|---|---|
| **Architecture** | Top-down 17-keypoint COCO `RTMPose-t` (SimCC head, **no** embedded NMS/detector) |
| **Input tensor shape** | `(N, 3, 256, 192)` `float32` (`NCHW`: `H = 256`, `W = 192`; `POSE_MODEL.input_size = (192, 256)` in `(W, H)`) |
| **Dynamic batch axis `N`** | Symbolic batch dimension `N` supporting fixed runtime batch buckets `(1, 2, 4, 8, 16)` |
| **Crop geometry** | Person box → `center, scale` with `BBOX_PADDING = 1.25` at fixed `192:256` aspect ratio; 3-point `cv2.warpAffine(..., (192, 256), flags=cv2.INTER_LINEAR)` |
| **Color order & normalization** | **RGB** (`frame_bgr[..., ::-1]`), normalized as `(rgb - MEAN) / STD` on `[0, 255]` with `MEAN = [123.675, 116.28, 103.53]` and `STD = [58.395, 57.12, 57.375]` |
| **SimCC split ratio** | `2.0` (`SIMCC_SPLIT = 2.0`) |
| **Output tensors (2 required)** | `simcc_x` of shape `(N, 17, 384)` (`192 × 2.0`) and `simcc_y` of shape `(N, 17, 512)` (`256 × 2.0`) |
| **Decode & mask rule** | `argmax / 2.0` per axis; keypoint confidence `min(max_x, max_y)` masked below `0.30`; inverse affine transform back to frame pixel coordinates |

### 3.3 Training & exporting COCO-only `RTMPose-t` to ONNX

1. Train `rtmpose-t_8xb256-420e_coco-256x192` in an isolated MMPose environment **exclusively on COCO2017 `person_keypoints`** (`17` keypoints, input `256×192`, `simcc_split_ratio=2.0`, ImageNet RGB mean/std, zero AIC/Halpe/CrowdPose pretraining checkpoints).
2. Export `end2end.onnx` with dynamic batch axis `0` (`input` → `(N, 3, 256, 192)`, `simcc_x` → `(N, 17, 384)`, `simcc_y` → `(N, 17, 512)`):

```bash
# Inside isolated export environment (outside production containers)
python - <<'PY'
import hashlib
from pathlib import Path
import numpy as np
import onnxruntime as ort

onnx_path = Path("/work/rtmpose-t_coco_end2end.onnx")
sess = ort.InferenceSession(str(onnx_path), providers=["CUDAExecutionProvider"])
assert sess.get_providers()[0] == "CUDAExecutionProvider"

in_name = sess.get_inputs()[0].name
out_names = [o.name for o in sess.get_outputs()][:2]

for batch in (1, 2, 4, 8, 16):
    probe = np.zeros((batch, 3, 256, 192), dtype=np.float32)
    sx, sy = sess.run(out_names, {in_name: probe})
    assert sx.shape == (batch, 17, 384), f"Unexpected simcc_x shape: {sx.shape}"
    assert sy.shape == (batch, 17, 512), f"Unexpected simcc_y shape: {sy.shape}"

sha256 = hashlib.sha256(onnx_path.read_bytes()).hexdigest()
print("Verified CUDA dynamic buckets 1..16")
print("size_bytes:", onnx_path.stat().st_size)
print("sha256:    ", sha256)
print("MODEL_ID:  ", f"rtmpose-t-coco@{sha256[:8]}")
PY
```

### 3.4 Pinning the SHA-256 in the code manifest

`resolve_pose_model()` (`sentinel/patterns/manifest.py`) verifies the ONNX file **strictly against code-pinned constants** (on-disk `.sha256` sidecars are deliberately ignored so a tampered file + tampered sidecar is still refused):

1. Update `sentinel/patterns/catalog.py`:
   - Set `MODEL_ID = "rtmpose-t-coco@<first-8-hex-of-sha256>"`.
   - Note: `manifest.py` enforces an import-time guard (`POSE_MODEL.model_id.endswith("@" + POSE_MODEL.sha256[:8])`), and changing `MODEL_ID` automatically transitions all previously active or proposed `PatternCalibration` rows in customer databases to `status = "stale"` (`invalidate_stale_calibrations()`), ensuring sites re-verify calibration under the new pose weights.
2. Update `PoseModelSpec` in `sentinel/patterns/manifest.py`:
   - Update `name`, `filename`, `sha256`, `size_bytes`, `datasets=("COCO",)`, `provenance="coco_only_verified"` (once signed off in `docs/legal/MODEL_PROVENANCE.md`), and archive `zip_url` / `zip_sha256` / `zip_size_bytes` / `member`.
   - Keep `input_size=(192, 256)`, `simcc_split_ratio=2.0`, and `output_shapes=((17, 384), (17, 512))`.

### 3.5 Regenerating & verifying the CUDA golden parity fixture

Sentinel verifies bit-accurate preprocessing (`crop_input`, `warp_matrix`, RGB order) and `decode_simcc` parity against `rtmlib` on synthetic AI-generated images (`tests/fixtures/pose/pose_{a,b,c}.jpg`—containing **zero real persons**).

1. **Regenerate the golden fixture on a CUDA GPU host** using [`scripts/generate_pose_golden.py`](../scripts/generate_pose_golden.py):
   - Stage the new ONNX checkpoint as `/work/end2end.onnx` alongside `tests/fixtures/pose/pose_{a,b,c}.jpg` in `/work/`.
   - Update `meta["model_sha256"]` in `scripts/generate_pose_golden.py` to the new 64-hex SHA-256 and execute:
     ```bash
     python scripts/generate_pose_golden.py
     cp /work/golden.json /work/golden_simcc.npz tests/fixtures/pose/
     ```
   - Inspect console output to confirm `bgr_mean_abs_diff_px` is non-trivial (proving RGB vs BGR channel sensitivity) and `golden.json` records the GPU, `onnxruntime`, and `rtmlib` versions.
2. **Run the mandatory real-model CUDA parity suite**:
   ```bash
   # Unit parity (warp matrix <= 1e-6, RGB input mean diff < 1e-3, BGR swap > 1.0, SimCC decode < 1e-2 px)
   pytest tests/test_pose_golden_and_engine.py

   # Release-gate CUDA execution parity (fails hard instead of skipping if model or CUDA is missing)
   SENTINEL_REQUIRE_REAL_MODEL=1 \
   SENTINEL_POSE_MODELS_DIR=/mnt/sentinel-data/models/pose \
   pytest -m real_model tests/test_pose_golden_and_engine.py
   ```
   `test_rtmpose_cuda_golden_parity` asserts `engine.provider == "CUDAExecutionProvider"`, `>= 12` confident keypoints (`score >= 0.3`) per synthetic subject, **mean keypoint L2 error `<= 0.15 px`**, and **max keypoint L2 error `<= 1.50 px`** (strictly inside the `2.0 px` golden tolerance).

---

## 4. Site-specific Early Warning calibration

### 4.1 Uncalibrated priors vs site-calibrated probabilities

Out of the box, Early Warning (`sentinel/patterns/catalog.py`) scores the 18 torso-normalized kinematic and trajectory scalars in `FEATURE_ALLOWLIST` using hand-set logistic-regression priors (`SCORER_VERSION = "priors-2026-12-15"`):

$$z_{\text{prior}}(x) = b_0 + \sum_{j} w_{0,j} \frac{x_j - \mu_j}{\sigma_j}, \qquad p_{\text{prior}}(x) = \frac{1}{1 + e^{-z_{\text{prior}}(x)}}$$

Until a site calibration is approved by a tenant `owner`:

- Scores are explicitly labeled **uncalibrated** in the API and UI (never displayed with `%`).
- `rapid_approach` (`early_warning` stage) records timeline events only and suppresses push notifications until `rapid_approach` has an active calibration at that site.
- Alert-only operator feedback calibrates **site precision** (positive predictive value on triggered windows), not scene-wide recall.

### 4.2 Structured operator feedback & multi-reviewer resolution

`owner` and `admin` reviewers label `PatternEvent` rows via `POST /api/patterns/events/{event_id}/feedback` (`sentinel/patterns/calibration.py`):

- **Positive labels (`y = 1`)**: `true_escalated`, `true_resolved`
- **Negative label (`y = 0`)**: `false_benign`
- **Excluded label**: `unsure`
- **Reason codes**: `play`, `hug`, `sport`, `staff`, `dance`, `other`, plus welfare codes `person_ok`, `assistance_given`, `exclusion_zone_missed`.
- **Conflict resolution (`resolve_label`)**: Each distinct `event_id` counts at most once toward `N`. If multiple reviewers label the same event, `owner` rank (`2`) overrides `admin` rank (`1`). If equal-rank reviewers disagree between a positive label and `false_benign`, the event resolves to `unsure` and is excluded from fitting. Both `owner` and `admin` resolved events carry sample weight `1.0`.

### 4.3 Two-tier calibration: Platt scaling vs L2-regularized IRLS refit

When an `owner` or `admin` calls `POST /api/patterns/calibration/propose` for `(tenant_id, site_id, pattern)`:

| Calibration Tier | Data Threshold (Distinct Labeled Events) | Fitted Parameters & Regularization |
|---|---|---|
| **Tier 1: Platt Scaling** (`kind = "platt"`) | `N >= 30` labeled events **and** `n_pos >= 10` confirmed positives | Fits global `scale` ($a$) and `bias` ($c$) on the frozen prior logit $z_{\text{prior}}$ via IRLS so $p = \sigma(a \cdot z_{\text{prior}} + c)$, with mild L2 pull ($0.01$) toward identity $(a=1, c=0)$ to prevent small-sample divergence. |
| **Tier 2: Full IRLS Refit** (`kind = "full"`) | `n_pos >= 100` confirmed positives **and** `total_neg >= 300` negatives (labeled negatives + optional sampled windows) | Fits per-feature weights $w$ on standardized features $\tilde{x}_j = (x_j - \mu_j)/\sigma_j$ plus intercept $b$ using 50-step Newton/IRLS logistic regression penalized toward the documented prior vector $w_0$: |

Specifically, Tier 2 minimizes the L2-regularized negative log-likelihood around the prior weights $w_0$ (`RIDGE_LAMBDA = 1.0`, intercept penalty $10^{-6}$):

$$\mathcal{L}(w, b) = -\sum_{i=1}^{M} s_i \Big[ y_i \log \sigma(\tilde{x}_i^\top w + b) + (1 - y_i)\log\big(1 - \sigma(\tilde{x}_i^\top w + b)\big) \Big] + \lambda \|w - w_0\|_2^2$$

Pulling $w$ toward $w_0$ with $\lambda = 1.0$ prevents collinear or rarely excited features at a single site from flipping sign unphysically while adapting decision boundaries to the site's camera geometry and normal motion cadence.

### 4.4 Opt-in 30-day scalar non-alert feature sampling

To supply negative background windows without storing video or tracking people (`sentinel/patterns/sampling.py`):

- **Opt-in & DPIA gate**: Disabled by default. Enabling `PUT /api/patterns/sites/{site_id}/sampling` requires tenant `owner` authority and, for EU/EEA/UK sites, an uploaded PDF DPIA (`POST /api/patterns/sites/{site_id}/dpia`).
- **Strict scalar-only minimization**: `PatternFeatureSample` stores **only** finite `float` scalars present in the 18-key `FEATURE_ALLOWLIST`—zero track IDs, bounding boxes, crops, embeddings, or person references.
- **Fitting role**: When `use_samples=True` is passed to `propose_calibration`, sampled rows enter Platt or full IRLS fitting as presumed negatives (`y = 0`, weight `1.0`), helping reach the `total_neg >= 300` Tier 2 threshold, but they **never count toward the minimum `N >= 30` labeled-event requirement**.
- **30-day TTL & automatic refit purge**: Samples older than **30 days** (`SAMPLE_MAX_AGE`) are deleted during daily retention (`purge_expired_samples`). Activating an approved calibration immediately purges all stored samples for that `(site_id, pattern)` (`purge_samples_for_refit`), and disabling site sampling purges all samples for the site (`purge_site_samples`).

### 4.5 Dual-owner calibration approval, staleness & camera fairness checks

1. **Owner approval (`POST /api/patterns/calibration/{id}/approve`)**: Only an active `owner` may activate, reject, or roll back a calibration. When a tenant has **2+ active owners**, the approving owner **must be different** from `proposed_by`. Single-owner tenants may self-approve, which sets `self_approved = True` in the audit record.
2. **Instant rollback & automatic staleness**: `POST /api/patterns/calibration/{id}/rollback` immediately restores documented priors (`status = "rolled_back"`). Any upgrade that changes `catalog.MODEL_ID` or `catalog.SCORER_VERSION` automatically marks active/proposed calibrations `stale`.
3. **7-day fairness & noisy-camera diagnostics (`camera_statistics`)**:
   - **Two-sided Poisson rate test**: Across cameras at a site with `>= 24.0` camera-hours of non-shadow exposure over 7 days (`STAGE_WELFARE` excluded), Sentinel flags cameras whose alert rate deviates significantly from the site mean ($p < 0.05$) so operators can inspect placement, glare, or missing `pattern_exclusion` zones.
   - **Noisy-camera suggestion**: Triggered automatically when a camera records `N >= 10` labeled non-welfare events over 7 days with `precision < 0.30`.

---

## 5. Face recognition threshold governance & demographic evaluation protocol

### 5.1 Code-pinned artifacts & CUDA parity gate

Face artifacts are pinned by filename, commit-pinned URL, byte size, and SHA-256 in [`sentinel/faces/model_manifest.py`](../sentinel/faces/model_manifest.py):

- **Detector (`yunet-2026may`)**: `face_detection_yunet_2026may.onnx` (`229,738` bytes, SHA-256 `ebafce4e3c118d6554634be5c27ab333b4c047a9a8c3faf1d7cf93101c22f0f0`), dynamic input run at `160×160` letterboxed on ORT CUDA EP.
- **Parity reference (`yunet-2023mar`)**: `face_detection_yunet_2023mar.onnx` (`232,589` bytes, SHA-256 `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4`), fixed `640×640` reference.
- **Embedder (`sface-2021dec`)**: `face_recognition_sface_2021dec.onnx` (`38,696,353` bytes, SHA-256 `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79`), `112×112` Umeyama-aligned RGB input → 128-d L2-normalized embedding on ORT CUDA EP.

Any change to ORT preprocessing, NMS, Umeyama alignment, or manifest versions must pass the strict CUDA golden-parity test suite:

```bash
SENTINEL_REAL_MODEL_STRICT=1 \
SENTINEL_FACE_MODELS_DIR=/mnt/sentinel-data/models/face \
SENTINEL_FACE_TEST_IMAGES=/path/to/synthetic_face_fixtures \
pytest -m real_model tests/real_model/test_faces_parity.py
```

### 5.2 Threshold governance (`sentinel/faces/matching.py`)

Cosine similarity on L2-normalized 128-d SFace vectors is an uncalibrated score—it is **never** formatted as a percentage and is surfaced to operators only as qualitative bands (`Strong` `>= 0.55`, `Possible` `0.42..0.54`, `Weak` `< 0.42`). Operating floors are governed in code rather than exposed as per-tenant sliders that could compromise false-match safety:

| Constant | Shipped Value | Operational Role |
|---|---|---|
| `UNCERTAIN_FLOOR` | `0.30` | Novelty ceiling: `< 0.30` is treated as novel; `0.30 .. < 0.42` is uncertain (neither matched nor auto-enrolled) |
| `RECOGNIZED` | `0.42` | Minimum top-1 cosine for standard recognition (watchlist alerts enforce a stricter `0.50` floor) |
| `MARGIN` | `0.05` | Minimum `top1 - top2` identity separation required alongside `>= RECOGNIZED` |
| Temporal agreement | `2` of `3` | Track is recognized only once at least 2 of its last 3 quality-passing decisions agree on `identity_id` |
| Auto-enroll gates | `IOD >= 40 px`, `\|yaw\| <= 15°`, `sharpness >= 60`, `score >= 0.90` | Requires 3 spaced samples (`>= 1.0 s` apart) with all pairwise cosines `>= 0.50` (`PAIRWISE_MIN`) and zero suppression-template hits (`>= 0.42`) |
| Gallery growth (`GROWTH_MIN`) | `0.55` + `> 10°` yaw delta | Attaches diversity poses up to `MAX_SAMPLES_PER_IDENTITY = 5` |

### 5.3 Demographic impostor-tail evaluation protocol

Before lowering any operating threshold, adopting a replacement embedder, or publishing empirical biometric accuracy figures, engineering must execute the demographic impostor-tail protocol:

1. **Zero score-based dataset selection (anti-cherry-picking rule)**:
   - While *functional unit-test* synthetic fixtures may regenerate renders that fail face detection, the **demographic-differential evaluation set** must be generated **once from fixed PRNG seeds recorded in its manifest, with zero score-based filtering or post-hoc regeneration** (or assembled from lawful, explicitly consented real-subject evaluation cohorts across balanced skin-tone, gender, and age strata).
2. **Open-set & verification benchmarks**:
   - Report open-set **FPIR** (False Positive Identification Rate) and **FNIR** (False Negative Identification Rate) at gallery sizes **`10`, `100`, and `1,000`**, plus verification **TAR @ FAR `1e-3`, `1e-4`, and `1e-5`**.
3. **Per-group impostor-tail metrics (`p99` & `p99.9`)**:
   - At achievable evaluation set sizes, raw FMR ratios (such as "2× FMR") are statistically noisy across extreme tails. Instead, enforce a documented minimum genuine and impostor pair count per demographic group and measure:
     - **Impostor-score `p99` and `p99.9`** per demographic group (and cross-group vs within-group impostor pairs);
     - **Genuine-score median (`p50`) and `p10`** per demographic group across degradation strata (`IOD 24/32/48 px`, JPEG `q30`, motion blur, `±20°/35°` yaw).
4. **Binding floor-adjustment rule**:
   - If **any** demographic group exhibits a materially higher `p99` or `p99.9` impostor tail approaching the active operating threshold, the global watchlist / recognition threshold floor **must be raised** so the worst-case group's impostor tail remains safely below the decision boundary (with `MARGIN >= 0.05` and 2-of-3 frame agreement intact).
5. **Truthful reporting**:
   - Synthetic demographic balance runs must always be labeled **indicative only**. Until evaluation is executed on lawful consented real-world cohorts—and written legal counsel sign-off on `SFace` training provenance is recorded—product documentation and model cards must explicitly state *"shipped operating points are conservative unmeasured floors; real-data demographic differential not yet measured."*
