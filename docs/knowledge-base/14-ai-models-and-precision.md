# AI Models and Precision

Sentinel's AI controls balance supported-class accuracy, latency, memory,
camera density, heat, and power. They are not a collection of “quality”
sliders: model size, numeric precision, input resolution, confidence, and edge
resource mode each affect a different part of inference.

## YOLO11 detector tiers

| Model | Parameters | Pinned artifact | Starting posture |
|---|---:|---:|---|
| YOLO11 Nano | 2.6 million | about 5.4 MiB | CPU, constrained ARM, dense low-power edge |
| YOLO11 Small | 9.4 million | about 18.4 MiB | Lightweight GPU or Jetson |
| YOLO11 Medium | 20.1 million | about 38.8 MiB | Performance tier |
| YOLO11 Large | 25.3 million | about 49.0 MiB | High-memory GPU with camera headroom |
| YOLO11 Extra Large | 56.9 million | about 109.3 MiB | Maximum catalog detector accuracy on a high-end GPU with a small camera count |

Larger detectors can improve supported general object detection, but they cost
more compute and memory. They do not become plate OCR, face recognition,
weapon classification, smoke/fire detection, parking, queue, checkout, or
loitering modules.

## FP16 versus FP8

FP16 and FP8 are floating-point formats used to represent neural-network
values. FP16 uses 16 bits per represented value and is a mature NVIDIA
inference path. FP8 uses 8 bits and can reduce memory traffic or improve
throughput for suitable graphs on newer accelerators, but it retains less
numeric detail and range.

NVIDIA documents the TensorRT FP8 format as one sign bit, four exponent bits,
and three mantissa bits. Current TensorRT-RTX support matrices list FP8 for
Blackwell devices such as RTX 5090. Hardware support alone is not an
application implementation.

Sentinel 2.3 supports:

- **FP32** for broad compatibility and CPU paths;
- **FP16** as the recommended compatible NVIDIA GPU path; and
- **INT8** only through a compatible, calibrated target-specific TensorRT
  engine.

Sentinel 2.3 does **not** expose FP8. The current verified YOLO PyTorch path
must not be called FP8 merely because the GPU supports it. FP8 requires a
supported export/runtime path, graph quantization rules, artifact/provenance
contract, representative accuracy testing, and platform compatibility work.

## FP8 is not INT8

Both formats use eight bits, but their numeric behavior differs. FP8 is
floating point. INT8 is a signed integer representation interpreted using
quantization and dequantization scales. They have different range, operator,
calibration, engine, and accuracy requirements. Never rename an INT8 engine or
portable model to imply FP8 support.

## Other controls

- **Input Resolution** is the model's resized pixel input (320, 480, or 640),
  not the camera's configured recording resolution.
- **Confidence Threshold** decides how strong a supported-class match must be
  before downstream rules accept it. It is not a probability of truth.
- **Efficiency / Balanced / Detail** changes normal frame sampling. Thermal
  protection can always apply a more conservative rate.

## Commissioning method

1. Begin with Sentinel's model/precision/resource recommendation.
2. Test representative day, night, crowded, distant, partially occluded, and
   negative scenes.
3. Measure misses, false positives, median and tail latency, memory,
   temperature, and continuity backlog.
4. Run all intended cameras and optional modules together.
5. Select the smallest configuration that meets the requirement with
   sustained headroom.

The RTX 5090 laptop demonstration recommends YOLO11 Extra Large, FP16, 640
input, and Detail mode for one enabled camera. Its measured 12.88 ms median
detector call is an isolated single-frame result, not a guaranteed
end-to-end multi-camera frame rate.
