# Model & Training-Dataset Provenance Ledger (Hard Release Gate)

> **HARD RELEASE GATE — LEGAL SIGN-OFF REQUIRED BEFORE COMMERCIAL DISTRIBUTION**
>
> Permissive open-source licenses on model inference code or export scripts (`MIT`, `Apache-2.0`) **do not** automatically confer unrestricted commercial rights over neural network weights trained on academic or research-only datasets.
>
> Until qualified legal counsel records formal written sign-off in Section 5 of this ledger (or the fallback replacement procedure in Section 6 is completed), Sentinel exposes `"provenance": "pending_signoff"` on `GET /api/patterns/status` and **must not** be marketed or distributed under claims that its face or pose weights are `"commercial-safe"`.

---

## 1. Pinned Model Artifact Ledger

Every model loaded by Sentinel 3.0 is verified at startup against code-pinned byte counts and 64-character SHA-256 digests (`hmac.compare_digest`). Runtime services never trust `.sha256` sidecars for face or pose artifacts and never download weights over the network.

### 1.1 Face Detection & Recognition Artifacts (`sentinel/faces/model_manifest.py`)

Upstream repository: `https://github.com/opencv/opencv_zoo`
Pinned commit: `48b10fa505aeb51fbd127fc60a5c660040e823b7`

| Manifest Key | Installed Filename | Exact Size (Bytes) | Code SPDX | Full 64-Character SHA-256 Digest | Runtime Role |
|---|---|---:|---|---|---|
| `yunet-2026may` | `face_detection_yunet_2026may.onnx` | `229,738` | `MIT` | `ebafce4e3c118d6554634be5c27ab333b4c047a9a8c3faf1d7cf93101c22f0f0` | Default GPU face & 5-landmark detector (`160×160` dynamic-shape re-export of `2023mar`) |
| `yunet-2023mar` | `face_detection_yunet_2023mar.onnx` | `232,589` | `MIT` | `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` | Fixed `640×640` detector retained for decoder parity tests and mosaic fallback |
| `sface-2021dec` | `face_recognition_sface_2021dec.onnx` | `38,696,353` | `Apache-2.0` | `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79` | Default GPU 128-d L2-normalized face embedder (`112×112` Umeyama-aligned RGB input) |

**Pinned Download URLs:**
- `yunet-2026may`: `https://github.com/opencv/opencv_zoo/raw/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_detection_yunet/face_detection_yunet_2026may.onnx`
- `yunet-2023mar`: `https://github.com/opencv/opencv_zoo/raw/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_detection_yunet/face_detection_yunet_2023mar.onnx`
- `sface-2021dec`: `https://github.com/opencv/opencv_zoo/raw/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_recognition_sface/face_recognition_sface_2021dec.onnx`

---

### 1.2 Pose Estimation Artifact (`sentinel/patterns/manifest.py`)

Upstream project: OpenMMLab MMPose / RTMPose (`https://github.com/open-mmlab/mmpose/tree/main/projects/rtmpose`)
Checkpoint stem: `rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504`
Running `catalog.MODEL_ID`: `rtmpose-t-body7@a6c2f6a3`

| Artifact Stage | Filename / Zip Member | Exact Size (Bytes) | Code SPDX | Full 64-Character SHA-256 Digest |
|---|---|---:|---|---|
| OpenMMLab SDK Archive (`.zip`) | `rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504.zip` | `12,547,710` | `Apache-2.0` | `937003a70832d9cc34ea16927f504792f3133e92dda1b9c626236bbbe9e805cb` |
| Extracted Runtime ONNX (`end2end.onnx`) | `rtmpose-t_body7_end2end.onnx` (member: `20230831/rtmpose_onnx/rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504/end2end.onnx`) | `13,350,364` | `Apache-2.0` | `a6c2f6a3896a4d51131d14d7a80a3d08b50f559af5a58a45d5b098aef510a70f` |

**Pinned Archive URL:**
- `https://download.openmmlab.com/mmpose/v1/projects/rtmposev1/onnx_sdk/rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504.zip`

---

### 1.3 Primary Object Detectors (`sentinel/inference/recommendation.py`)

Upstream release: `https://github.com/ultralytics/assets/releases/download/v8.3.0/` (Code & weights license: **`AGPL-3.0`**; see [../../THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md)):
- `yolo11n.pt` (`5,613,764` B): `0ebbc80d4a7680d14987a577cd21342b65ecfd94632bd9a8da63ae6417644ee1`
- `yolo11s.pt` (`19,313,732` B): `85a76fe86dd8afe384648546b56a7a78580c7cb7b404fc595f97969322d502d5`
- `yolo11m.pt` (`40,684,120` B): `d5ffc1a674953a08e11a8d21e022781b1b23a19b730afc309290bd9fb5305b95`
- `yolo11l.pt` (`51,387,343` B): `9ebd0e09d59811db4b1d61e2bc6730649608b1ac47f8dd01e2da6bca7c20023f`
- `yolo11x.pt` (`114,636,239` B): `7bc158aa95c0ebfdd87f70f01653c1131b93e92522dbe15c228bcd742e773a24`

---

## 2. Face Model Training-Data Provenance (YuNet & SFace)

### 2.1 YuNet (`yunet-2026may` / `yunet-2023mar`)
- **Model Code License:** MIT (`opencv/opencv_zoo`, Shiqi Yu / Libfacedetection contributors). `yunet-2026may` carries identical learned parameters to `yunet-2023mar`, re-exported with symbolic spatial input dimensions so ONNX Runtime executes `160×160` head crops natively.
- **Training Dataset:** **WIDER FACE** (Yang et al., CVPR 2016) with 5-point facial landmark annotations (RetinaFace / WIDER FACE training split).
- **Commercial-Use Considerations:** WIDER FACE images were collected from public search engines and distributed by CUHK for academic research and benchmarking without individual model releases. Counsel must confirm whether distributing pre-trained face-box/landmark detector weights trained on WIDER FACE is acceptable for the intended commercial deployment model.

### 2.2 SFace (`sface-2021dec`)
- **Model Code & Architecture License:** Apache-2.0 (`opencv/opencv_zoo`, MobileFaceNet backbone trained with Sigmoid-Constrained Hypersphere Loss; Zhong et al., *IEEE Transactions on Image Processing*, 2021).
- **Training Dataset:** **MS-Celeb-1M (MS1MV2 / ArcFace cleaned split, ~5.8M images of ~85K celebrity identities)**; benchmarked upstream on LFW, CALFW, CPLFW, AgeDB-30, and IJB-C.
- **Commercial-Use Restrictions & Legal Risk:**
  1. **Research-only upstream dataset terms:** Microsoft originally published MS-Celeb-1M under a research-only license prohibiting commercial use and subsequently retired the official distribution in 2019; derived academic mirrors (MS1MV2 / InsightFace) likewise carry **non-commercial research-only** notices.
  2. **Biometric & publicity rights:** Images of identifiable public figures were scraped without BIPA/GDPR biometric consent releases (though the trained ONNX weights contain learned convolutional filters rather than raw photographs or celebrity templates).
- **Mitigation & Replacement Hook:** `FaceEmbedder` tags every stored `KnownFaceSample.embedding_model` (`"sface-2021dec"`). If counsel declines MS1MV2-trained weights for commercial shipment, Sentinel can swap in a commercially licensed or synthetic-trained 128-d/512-d ONNX embedder (e.g., trained purely on synthetic identities such as DigiFace-1M / DCFace or licensed datasets) and re-embed stored enrollment images on-device without breaking AAD-bound encryption.

---

## 3. RTMPose-t `body7` Constituent Dataset Provenance

OpenMMLab publishes `rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504.zip` under Apache-2.0 code terms, pre-trained (`pt-body7`) and fine-tuned (`simcc-body7`) across OpenMMLab's multi-dataset human-pose benchmark mix. OpenMMLab does **not** publish a COCO-only ONNX SDK archive for `rtmpose-t` (upstream `coco` and `aic-coco` ONNX SDK URLs return HTTP 404, and upstream `.pth` COCO checkpoints initialize from `aic-coco` pretraining).

> **Note on `body7` vs. `body8` dataset naming:** In MMPose's RTMPose configuration tree, the 7-dataset `body7` training mix recorded in `sentinel/patterns/manifest.py` (`RTMPOSE_T_BODY7.datasets`) consists of `COCO`, `AI Challenger (AIC)`, `CrowdPose`, `MPII`, `sub-JHMDB`, `Halpe`, and `PoseTrack18`, while MMPose's `body8` family and model-card summaries also include **`OCHuman`**. Every dataset across both lists is audited below so counsel has complete coverage.

### Constituent Dataset License & Commercial-Restriction Matrix

| Dataset | Role in RTMPose Lineage | Annotation / Repo License | Underlying Image Source | Commercial-Use Restriction Status |
|---|---|---|---|---|
| **COCO (MS COCO 2017 Keypoints)** | Core `body7` / `body8` training split | **CC BY 4.0** (COCO Consortium annotations) | Flickr public uploads (governed by Flickr Terms of Use; individual photo Creative Commons licenses vary, including `CC BY-NC` / `CC BY-ND`) | **Permissive annotations (`CC BY 4.0`)**; underlying images are not redistributed in Sentinel, though counsel routinely reviews Flickr NC image training policies. |
| **AI Challenger (`AIC` 2017 Human Keypoints)** | Core `body7` / `body8` & upstream `aic-coco` pretrain | **AI Challenger Competition Dataset Agreement** | Internet-sourced human activity images (~300K images) | **RESTRICTED — Non-commercial / academic research & competition use only.** Explicit commercial prohibition in dataset terms. |
| **MPII Human Pose** | Core `body7` / `body8` training split | Simplified BSD on annotations/evaluation code; **MPII Academic Use Notice** | Frames extracted from YouTube videos (Max Planck Institute for Informatics, Andriluka et al., CVPR 2014) | **RESTRICTED — Academic / non-commercial scientific research notice** plus YouTube Terms of Service constraints on underlying frames. |
| **CrowdPose** | Core `body7` / `body8` crowded-scene split | Academic repository release (Shanghai Jiao Tong Univ., Li et al., CVPR 2019) | Sampled directly from **MS COCO, MPII, and AI Challenger** (`30,000` images) | **RESTRICTED — Inherits MPII and AI Challenger non-commercial restrictions** on constituent source subsets. |
| **Halpe-FullBody** | Core `body7` / `body8` keypoint split | **Academic / Non-Commercial Research Only** (AlphaPose / MVIG-SJTU, Fang et al.) | Built on **HICO-DET** (Flickr) and MS COCO images | **RESTRICTED — Explicitly limited to non-commercial academic research.** |
| **OCHuman (Occluded Human)** | MMPose `body8` / RTMPose occluded benchmark & config family | Academic research release (Tsinghua Univ., Zhang et al., CVPR 2019) | Curated heavily occluded multi-person images (`4,731` images, `8,110` instances) | **RESTRICTED — Academic / non-commercial research release** without commercial sublicensing grants. |
| **PoseTrack18** | Core `body7` / `body8` video-pose split | **PoseTrack Terms of Use** (Andriluka et al., CVPR 2018) | Extended MPII / YouTube multi-frame video sequences | **RESTRICTED — Strictly non-commercial research and educational purposes only.** |
| **sub-JHMDB** | Recorded in `RTMPOSE_T_BODY7.datasets` (MMPose `body7` config) | Academic research release (Jhuang et al., ICCV 2013) | 2D puppet-flow joint subset of HMDB51 action clips (movies, public web videos) | **RESTRICTED — Academic research benchmark** over copyrighted third-party video clips. |

**Legal Summary:** Six of the seven `body7` datasets (plus `OCHuman` in `body8`) carry explicit **academic / non-commercial research-only** terms on the training datasets. Whether neural network floating-point weights trained by a third party (OpenMMLab) and published under Apache-2.0 constitute a derivative work encumbered by upstream dataset browsewrap/clickwrap terms—or require replacement before commercial sale—is a legal determination reserved strictly for counsel.

---

## 4. Runtime Provenance Status Exposure (`/api/patterns/status`)

Until legal sign-off is committed, Sentinel enforces transparent status reporting in code:
- `sentinel/patterns/manifest.py` sets `RTMPOSE_T_BODY7.provenance = "pending_signoff"`.
- `PatternStage.publish_status()` writes `"provenance": "pending_signoff"` and `"model_sha256": "a6c2f6a3896a4d51131d14d7a80a3d08b50f559af5a58a45d5b098aef510a70f"` to `sentinel:patterns:status`.
- `GET /api/patterns/status` (`sentinel/api/patterns.py`) returns:
  ```json
  {
    "provenance": "pending_signoff",
    "model_id": "rtmpose-t-body7@a6c2f6a3",
    "scorer_version": "priors-2026-12-15"
  }
  ```
- `scripts/download_models.py --pose` writes `.provenance.json` adjacent to `rtmpose-t_body7_end2end.onnx` recording `Apache-2.0 (datasets: COCO, AI Challenger (AIC), CrowdPose, MPII, sub-JHMDB, Halpe, PoseTrack18; pending_signoff)`.

---

## 5. Formal Release-Gate Sign-Off Ledger

Tagging `v3.0.0` for commercial customer distribution is **blocked** until every row below is marked `APPROVED` by authorized legal counsel (or replaced by a `REPLACED_CLEAN` artifact under Section 6):

| Subsystem | Artifact Key | Pinned SHA-256 (First 16…Last 8) | Reviewing Counsel / Authority | Status | Sign-Off Date | Matter / Memo Reference |
|---|---|---|---|---|---|---|
| Face Detector | `yunet-2026may` | `ebafce4e3c118d65…1c22f0f0` | *Pending assignment* | **`PENDING_SIGNOFF`** | — | — |
| Face Detector (Parity) | `yunet-2023mar` | `8f2383e4dd3cfbb4…d2552fa4` | *Pending assignment* | **`PENDING_SIGNOFF`** | — | — |
| Face Embedder | `sface-2021dec` | `0ba9fbfa01b5270c…87c34e79` | *Pending assignment* | **`PENDING_SIGNOFF`** | — | — |
| Pose Estimator | `rtmpose-t-body7` | `a6c2f6a3896a4d51…aef510a70f` | *Pending assignment* | **`PENDING_SIGNOFF`** | — | — |
| Jurisdiction Table | `RULES_VERSION 2026-12-14` & `EMPLOYEE_NOTICE_CITES` | `sentinel/compliance/jurisdictions.py` & `sentinel/patterns/policy.py` | *Pending assignment* | **`PENDING_SIGNOFF`** | — | — |

Once counsel approves an artifact (or approves its clean replacement), update the row above, update `RTMPOSE_T_BODY7.provenance` (or replacement spec) to `"signed_off"`, and record the commit SHA in [../RELEASE_CHECKLIST.md](../RELEASE_CHECKLIST.md).

---

## 6. Fallback Procedure: In-House COCO-Only Export / Clean-Room Retraining

If legal counsel declines commercial distribution of `rtmpose-t-body7` due to the non-commercial terms on `AIC`, `MPII`, `CrowdPose`, `Halpe`, `OCHuman`, `PoseTrack18`, or `sub-JHMDB`, execute the following clean-room replacement procedure. **No runtime architecture or database migration is required.**

### Crucial Warning on Upstream MMPose `.pth` Checkpoints
Do **not** blindly export OpenMMLab's published `rtmpose-t_8xb256-420e_coco-256x192` `.pth` file without inspecting its training config: several upstream MMPose `"coco"` configs set `load_from` to an **`aic-coco` pretrained checkpoint**, which still inherits **AI Challenger** training weights. Verify the full `load_from` chain first.

### Step-by-Step Clean Replacement
1. **Clean-room training (`COCO-2017` or commercially licensed pose data only):**
   - Start from `projects/rtmpose/rtmpose/body_2d_keypoint/rtmpose-t_8xb256-420e_coco-256x192.py` in OpenMMLab MMPose (`Apache-2.0`).
   - Set backbone initialization to random weights (`init_cfg=None`, `load_from=None`) or an audited `Apache-2.0`/`MIT` ImageNet-1K CSPNeXt-t backbone checkpoint containing **zero** AIC/MPII/Halpe/PoseTrack pretraining.
   - Train solely on `COCO 2017` train2017 person keypoints (or a commercially licensed / synthetic pose dataset cleared by counsel) for 420 epochs at `256×192` (`H×W`) with `SimCCHead` (`simcc_split_ratio = 2.0`, 17 COCO keypoints).
2. **End-to-end SimCC ONNX export:**
   - Export with MMDeploy (`onnxruntime` target, dynamic batch axis `N`, static spatial dimensions `(N, 3, 256, 192)`, RGB ImageNet normalization `mean=[123.675, 116.28, 103.53]`, `std=[58.395, 57.12, 57.375]`).
   - Confirm the exported ONNX graph exposes two SimCC output tensors of shape `(N, 17, 384)` (`simcc_x`) and `(N, 17, 512)` (`simcc_y`), matching `PoseEngine._check_outputs()` in `sentinel/patterns/pose.py`.
3. **Pin cryptographic manifest & model ID:**
   - Compute exact byte size (`stat -c%s`) and 64-char SHA-256 (`sha256sum`) of the archive and `end2end.onnx`.
   - Update `POSE_MODEL` in `sentinel/patterns/manifest.py` with the new URL, `zip_sha256`, `zip_size_bytes`, `sha256`, `size_bytes`, `datasets=("COCO",)`, and `provenance="signed_off"` (after counsel sign-off).
   - Update `MODEL_ID` in `sentinel/patterns/catalog.py` to `"rtmpose-t-coco@<first-8-hex-of-sha256>"` (enforced at import time by `manifest.py`).
4. **Regenerate golden fixtures & run GPU release verification:**
   - Run `python scripts/generate_pose_golden.py` on the CUDA reference host against the committed synthetic person fixture (no real person images) to update `tests/fixtures/pose/golden.json` and `golden_simcc.npz`.
   - Run `SENTINEL_REQUIRE_REAL_MODEL=1 pytest -m real_model` and verify SimCC decode parity (`mean <= 0.1 px`, `max <= 0.5 px`) and throughput under `patterns.pose_budget_per_s`.
5. **Automatic downstream calibration safety:**
   - Because `PatternCalibration` binds each site refit to `catalog.MODEL_ID`, changing `MODEL_ID` causes `invalidate_stale_calibrations()` (`sentinel/patterns/calibration.py`) to mark existing site calibrations `stale` automatically on upgrade, safely reverting cameras to documented priors until site owners review and approve a fresh calibration.
