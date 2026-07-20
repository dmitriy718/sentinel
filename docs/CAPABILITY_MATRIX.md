# Sentinel 2.1 Capability Matrix

| Capability | Core | Optional dependency or condition |
|---|---:|---|
| Authenticated dashboard and API | Yes | None |
| Camera scan and manual setup | Yes | OS camera access |
| USB/V4L2/DirectShow capture | Yes | Supported camera driver |
| RTSP capture | Yes | Reachable, policy-approved source |
| Object detection | Yes | Provisioned verified model |
| TensorRT acceleration | Jetson | Compatible on-device engine/runtime |
| CUDA PyTorch | Native workstation/Jetson | Compatible NVIDIA runtime |
| Event clips and thumbnails | Yes | Writable storage |
| Browser-optimized H.264 clips | Optional | Trusted FFmpeg executable |
| Alerts, zones, profiles, search | Yes | Inference running |
| Email/Telegram/SMS/WhatsApp | Optional | Provider configuration and egress |
| Face recognition | Disabled by default | Explicit model provisioning and policy |
| Natural-language search | Optional | CLIP dependency/model and memory budget |
| License enforcement | Production | Valid signed deployment license |
| Generic ARM64 CPU container | Yes | Architecture-specific lock |
| Jetson GPU container | Yes | JetPack 6.1 and NVIDIA runtime |

“Supported” means a code path and operational procedure exist; it does not
guarantee a camera count, frame rate, or detection accuracy for every site.
Commission against the exact workload.
