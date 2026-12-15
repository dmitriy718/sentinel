# Third-Party Notices

Sentinel 3.0 incorporates third-party open-source software and pre-trained machine learning model artifacts. This document summarizes the primary runtime components, license obligations, and model provenance checkpoints; it supplements (and does not replace) the upstream license files installed inside each Python virtual environment, container image, and frontend bundle.

---

## 1. Python 3.12 Runtime

- **Component:** CPython 3.12 (`python:3.12-slim-bookworm`, digest `sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64` in `Dockerfile` and `Dockerfile.inference`)
- **License:** Python Software Foundation License Version 2 (`PSF-2.0`)
- **Upstream:** https://www.python.org/downloads/release/python-3120/ and https://docs.python.org/3.12/license.html

---

## 2. FastAPI & Backend Core Stack

- **FastAPI** (`fastapi==0.139.2`), **Starlette**, **Pydantic** (`pydantic==2.13.4`, `pydantic-settings==2.14.2`) — **MIT License** (https://github.com/fastapi/fastapi)
- **Uvicorn** (`uvicorn==0.51.0`) — **BSD-3-Clause License** (https://github.com/encode/uvicorn)
- **SQLAlchemy** (`SQLAlchemy==2.0.51`) & **aiosqlite** (`aiosqlite==0.22.1`) — **MIT License**
- **PyCA Cryptography** (`cryptography==49.0.0`) — **Apache-2.0 OR BSD-3-Clause**
- **NumPy** (`numpy==2.4.4`) — **BSD-3-Clause License**
- **ONNX Runtime GPU** (`onnxruntime-gpu==1.32.0`) — **MIT License** (https://github.com/microsoft/onnxruntime)

---

## 3. React & Web Dashboard Stack

- **React** (`react@19.2.7`, `react-dom@19.2.7`) — **MIT License**, Copyright (c) Meta Platforms, Inc. and affiliates (https://github.com/facebook/react)
- **React Router** (`react-router-dom@7.18.7`), **Tailwind CSS** (`tailwindcss@3.4.19`), **Konva / React-Konva** (`konva@10.3.0`, `react-konva@19.2.5`), **Framer Motion** (`framer-motion@12.42.2`), **Recharts** (`recharts@3.9.2`), **Radix UI Slot** (`@radix-ui/react-slot@1.3.0`) — **MIT License**
- **Lucide Icons** (`lucide-react@0.577.0`) — **ISC License**

---

## 4. Ultralytics YOLO Runtime & Detector Weights

- **Component:** `ultralytics==8.4.102` and default YOLO11 / YOLOv8 detector weights (`yolo11n.pt` through `yolo11x.pt`)
- **License:** **GNU Affero General Public License v3.0 (`AGPL-3.0`)**
- **Upstream:** https://github.com/ultralytics/ultralytics · https://github.com/ultralytics/assets/releases · https://www.ultralytics.com/license

Because Sentinel links and distributes the AGPL-3.0 Ultralytics runtime and default detector weights, Sentinel is distributed under **AGPL-3.0-or-later** in this repository. Any organization seeking to distribute Sentinel as closed-source or under commercial terms incompatible with AGPL-3.0 must obtain a separate commercial license from Ultralytics (or replace the detector stack and weights) and document those rights prior to distribution.

---

## 5. OpenCV Zoo Face Detection & Recognition Models (YuNet & SFace)

Pinned upstream commit: `https://github.com/opencv/opencv_zoo/tree/48b10fa505aeb51fbd127fc60a5c660040e823b7` (`sentinel/faces/model_manifest.py`).

### YuNet Face Detector (`MIT`)
- **Artifacts:** `face_detection_yunet_2026may.onnx` (`ebafce4e3c118d6554634be5c27ab333b4c047a9a8c3faf1d7cf93101c22f0f0`) and `face_detection_yunet_2023mar.onnx` (`8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4`)
- **Model Code & Architecture License:** **MIT License** (`opencv_zoo/models/face_detection_yunet/LICENSE`)

### SFace Face Recognizer (`Apache-2.0` Code; Training Dataset Provenance Gate)
- **Artifact:** `face_recognition_sface_2021dec.onnx` (`0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79`)
- **Model Code & Export License:** **Apache License 2.0 (`Apache-2.0`)** (`opencv_zoo/models/face_recognition_sface/LICENSE`)
- **Dataset Terms & Commercial Release Gate:** SFace weights were trained on academic face recognition datasets (MS-Celeb-1M / MS1MV2 lineage) that carry non-commercial / research-only provenance constraints. **Review [docs/legal/MODEL_PROVENANCE.md](docs/legal/MODEL_PROVENANCE.md) before any commercial distribution.**

---

## 6. OpenMMLab MMPose / RTMPose-t Pose Estimation Model

Pinned upstream artifact: `rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504` (`end2end.onnx` SHA-256 `a6c2f6a3896a4d51131d14d7a80a3d08b50f559af5a58a45d5b098aef510a70f`, `sentinel/patterns/manifest.py`).

- **Upstream Project:** OpenMMLab MMPose / RTMPose (https://github.com/open-mmlab/mmpose/tree/main/projects/rtmpose)
- **Code & Architecture License:** **Apache License 2.0 (`Apache-2.0`)** (note: Sentinel implements its own clean NumPy/OpenCV SimCC preprocessing and decoding in `sentinel/patterns/pose.py` without bundling `mmpose` or `mmcv` runtime packages).
- **Training Dataset Terms & Mandatory Release Gate:** The upstream `body7` checkpoint was trained on a multi-dataset human pose mix (`COCO`, `AI Challenger`, `CrowdPose`, `MPII`, `sub-JHMDB`, `Halpe`, `PoseTrack18`; related `body8` configs also reference `OCHuman`), several of whose constituent datasets restrict commercial use. Until legal counsel records formal sign-off (or an in-house COCO-only checkpoint is exported), Sentinel reports `"provenance": "pending_signoff"` on `GET /api/patterns/status`. **See [docs/legal/MODEL_PROVENANCE.md](docs/legal/MODEL_PROVENANCE.md) for the complete dataset license ledger and the COCO-only export/retraining fallback procedure.**

---

## 7. NVIDIA CUDA, TensorRT & Jetson Runtime

- **AMD64 GPU Inference (`Dockerfile.inference`):** Uses PyTorch (`BSD-3-Clause`) and NVIDIA CUDA 13.0 / cuDNN wheel redistributables subject to the NVIDIA Software License Agreement and CUDA Supplement.
- **ARM64 Jetson Inference (`Dockerfile.jetson`):** Uses NVIDIA's JetPack-matched container base image and is governed by NVIDIA Container, CUDA, TensorRT, and JetPack SDK license terms. Operators deploying on NVIDIA hardware are responsible for accepting the applicable NVIDIA end-user terms.

---

## 8. Infrastructure & Lockfile Inventory

- **Nginx** (`nginx:1.28.2-alpine`) — **BSD-2-Clause License**
- **Redis** (`redis:7.4.7-alpine`) — Distributed under Redis Source Available License 2.0 (RSALv2) / Server Side Public License v1 (SSPLv1) / three-clause BSD components as packaged by upstream Alpine Linux.
- **Complete Dependency Manifests:** Exact package versions, cryptographic wheel hashes, and installed upstream `LICENSE` / `METADATA` files are recorded in `requirements-core.lock`, `requirements-inference-amd64.lock`, `requirements-jetson.lock`, and `frontend/package-lock.json`. Release operators must execute the dependency, vulnerability, and provenance checklist in [docs/RELEASE_CHECKLIST.md](docs/RELEASE_CHECKLIST.md) and [docs/legal/MODEL_PROVENANCE.md](docs/legal/MODEL_PROVENANCE.md) before distributing any build.
