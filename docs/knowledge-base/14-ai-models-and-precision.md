# AI Models, GPU-Only Policy & Numeric Precision

Sentinel 3.0 runs a unified, **strictly GPU-only** computer-vision runtime on NVIDIA CUDA (`amd64` CUDA 13.0 with driver `580+`, or ARM64 NVIDIA Jetson Orin on JetPack `6.1`). Inference never silently falls back to the CPU: if CUDA is absent, Readiness Center reports `gpu_unavailable` and live video displays `AI PAUSED – video only` until the GPU is available.

## The Four Stage-Isolated Models & Trackers

| Stage | Component / Pinned Artifact | Runtime | Operational Role |
|---|---|---|---|
| **1. Object Detection** | `YOLO11` (`Nano` through `Extra Large`) | PyTorch CUDA (`FP16` / `FP32`) or calibrated TensorRT (`INT8`) | Detects supported general object classes across enabled cameras. |
| **2. Multi-Object Tracking** | `ByteTrack` (`sentinel/inference/bytetrack.py`) | Constant-velocity `(x, y, a, h)` Kalman + exact Hungarian IoU | Associates high-score (`>= 0.50`) and brief occluded low-score (`0.10–0.49`) boxes to preserve track IDs (`inference.tracker: centroid` available for instant rollback). |
| **3. Face Recognition** *(compliance-gated)* | `YuNet` (`160x160`) + `SFace` (`112x112`, 128-d L2) | ONNX Runtime `CUDAExecutionProvider` (dedicated `faces` service) | Detects heads at 2 Hz on open-gate cameras and matches encrypted embeddings with 2-of-3 frame agreement. |
| **4. Early Warning Pose** *(interaction-gated)* | `RTMPose-t` (`rtmpose-t_body7_end2end.onnx`, `192x256` SimCC) | ONNX Runtime `CUDAExecutionProvider` (`512 MiB` bounded worker) | Extracts 17 body keypoints during gated proximity/drop bursts for identity-free physical-event scoring. |

## YOLO11 Detector Tiers

| Model | Parameters | Pinned artifact | Typical NVIDIA GPU posture |
|---|---:|---:|---|
| YOLO11 Nano (`n`) | 2.6 million | about 5.4 MiB | Jetson Orin Nano with multiple cameras or tight thermal/VRAM budget |
| YOLO11 Small (`s`) | 9.4 million | about 18.4 MiB | Entry discrete NVIDIA GPU or Jetson Orin baseline |
| YOLO11 Medium (`m`) | 20.1 million | about 38.8 MiB | Balanced multi-camera workstation GPU tier |
| YOLO11 Large (`l`) | 25.3 million | about 49.0 MiB | High-VRAM GPU when camera count and specialist stages leave headroom |
| YOLO11 Extra Large (`x`) | 56.9 million | about 109.3 MiB | Maximum general detector capacity on high-end GPU with low camera count |

Moving to a larger YOLO11 tier can improve small or partially occluded general-object detection, **but never unlocks specialist pipelines** (ALPR plate OCR, YuNet/SFace biometrics, RTMPose-t Early Warning, smoke/fire, parking, or checkout workflows). Every downloaded artifact is size-checked, SHA-256-verified, and paired with `.provenance.json`.

## Numeric Precision: FP32, FP16, FP8 & INT8

| Format | Representation | Sentinel 3.0 CUDA Posture |
|---|---|---|
| **FP16** | 16-bit floating point | **Recommended default** for NVIDIA CUDA GPUs — strong throughput and VRAM efficiency with mature operator support. |
| **FP32** | 32-bit floating point | Supported on NVIDIA CUDA when full single-precision comparison is needed (highest VRAM and memory-bandwidth cost; **not** a CPU fallback in 3.0). |
| **INT8** | 8-bit signed integer + quantization scales | Supported **only** via a target-specific, calibrated TensorRT engine built for the exact host GPU and TensorRT runtime. |
| **FP8** | 8-bit floating point (e.g., E4M3) | **Not selectable or runtime-validated in Sentinel 3.0**, even on Ada/Blackwell GPUs that advertise FP8 Tensor Cores. |

### FP8 Is Not INT8
Both formats use 8 bits per value, but FP8 is floating-point while INT8 is scale-calibrated integer quantization. They require different export graphs, operator kernels, calibration datasets, and provenance checks. Never relabel an INT8 TensorRT engine or `.pt` checkpoint as FP8.

## Input Size, Confidence, Uncalibrated Scores & Thermal Headroom
- **Input Resolution (`320`, `480`, `640`)** — Resizes frames fed to YOLO11 without changing the camera's recorded clip resolution.
- **Detector Confidence vs. Uncalibrated Event Scores** — General detector confidence filters raw boxes (`0.50` default) and is shown in Live View Analyst mode as a 5-segment **`detector score (uncalibrated)`** bar rather than a probability percentage. Early Warning physical-event priors output an **`event score (uncalibrated)`** meter (never formatted with `%`) until an Owner approves a site-specific Platt or IRLS calibration.
- **Resource Mode & Thermal Shedding** — `Efficiency`, `Balanced`, and `Detail` adjust normal sampling, while thermal protection automatically sheds Early Warning pose bursts first (`inactive_low_fps`) to keep core GPU detection stable.
