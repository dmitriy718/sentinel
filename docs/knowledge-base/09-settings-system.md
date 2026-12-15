# Settings: System, GPU Readiness & Footage Governance

The **System** tab (`Settings > System`) brings together the Readiness Center, hardware-aware AI configuration, pipeline toggles, detector sensitivity, clip retention, tenant timezone, continuity metrics, **Footage Changes** dual-owner sign-off queue, and privacy/support exports.

## Readiness Center (Strict GPU-Only Runtime)
Readiness checks every runtime dependency before you declare a site commissioned:
- **NVIDIA GPU (`gpu`)** — Sentinel 3.0 enforces a **strict GPU-only inference policy**. PyTorch CUDA (`torch.cuda`) and ONNX Runtime `CUDAExecutionProvider` are mandatory for `YOLO11`, `ByteTrack` pipeline execution, `YuNet`/`SFace` face recognition, and `RTMPose-t` Early Warning pose estimation (`amd64` CUDA 13.0 / driver 580+, or Jetson Orin on JetPack 6.1). Inference never falls back to CPU; if no CUDA GPU is available, Readiness reports `gpu_unavailable` with remediation steps while keeping the web UI, camera wizard, and existing clips accessible.
- **Database & Dual Redis Brokers** — Verifies SQLite integrity, persistent `redis` (events, tickets, outboxes, durable streams), and isolated non-persistent `redis-transient` (`64 MiB` in-memory broker for live WebSocket video frames and encrypted face crops).
- **Model Provenance, Camera Heartbeats & Storage Headroom** — Verifies pinned artifact sizes, `.sha256` checksums, `.provenance.json` manifests, per-camera capture reader heartbeats, and physical/quota disk runway.
- **Installer & Support Exports** — Download a **Commissioning Report** (JSON) or **Sanitized Support Bundle** (ZIP excluding footage, credentials, plate reads, and biometric data).

## Hardware-Aware AI & Safe Tuning
Platform administrators can review the host GPU, VRAM, system memory, and enabled camera count, then click **Install & Apply** to verify and load the recommended pinned YOLO11 tier cleanly.
- **Confidence Threshold** — Controls how strong a supported object-class detection must be (`0.50` default) before downstream zone rules, counting, live boxes, and face crops accept it. (`ByteTrack` tracks down to `0.10` internally solely to bridge brief partial occlusions.)
- **Precision** — **FP16** is the recommended NVIDIA CUDA default; **FP32** is supported on CUDA for full-precision comparison; **INT8** requires a target-specific calibrated TensorRT engine; **FP8** is not selectable or runtime-validated in Sentinel 3.0. See [Models and Precision](14-ai-models-and-precision.md).
- **Input Size & Edge Resource Mode** — Choose `320`, `480`, or `640` resized detector input and `Efficiency`, `Balanced`, or `Detail` mode. GPU thermal protection always overrides user mode, shedding Early Warning pose bursts first (`inactive_low_fps`) before throttling core detection.
- **Clip Retention** — Enforces a **7-day minimum floor** (`7`–`365` days). Lengthening retention applies immediately; shortening retention enters dual-owner review and waits 7 days after approval.

## Footage Changes & Owner Dual Control
Finalized clips are locked read-only (`0440`) on disk, mounted read-only in the API container, and sealed into the tenant's Merkle audit chain. Only active tenant **owners** can approve destructive or coverage-reducing changes (`admin`, `viewer`, and `platform_admin` accounts cannot alter or delete tenant footage). When a tenant has **two or more active owners**, **two distinct owners** must approve (`HTTP 202 Accepted`, 72-hour request expiry):

| Action | Post-Approval Behavior |
|---|---|
| **Shorten clip retention** (`>= 7` days) | Waits **7 days** after quorum approval before taking effect |
| **Turn off Save Alert Clips / Detect All** | Applied by `alert_worker` once quorum is satisfied |
| **Delete an Incident** | Releases permanent hold on the incident's clips |
| **Narrow or delete zones, profiles, schedules, or cameras** | Gated as a coverage-reducing change (`gate_coverage_change`) |
| **Reclaim S3-archived local clips / purge deleted cameras** | Removes eligible local copies (`>= 7` days old) or soft-deleted rows |
| **Promote or remove a tenant owner** | Requires owner quorum; unconsented owner removal waits **7 days** |
| **Delete all tenant data (`DELETE /api/privacy/delete-all`)** | Wipes footage and operational tables while preserving the Merkle audit chain |

Any active owner can **Reject** a pending request or **Stop** an approved delayed change before execution. **Owner-only Privacy Export** (`GET /api/privacy/export`) streams a redacted JSON metadata export exclusively to active tenant owners (`403` for admins and viewers). For full workflow details, see [Footage Integrity and Dual Control](18-footage-integrity-and-dual-control.md).

## Troubleshooting

| Issue | Action |
|---|---|
| Readiness reports `gpu_unavailable` | Confirm an NVIDIA GPU, driver (`580+` on `amd64` CUDA 13, or JetPack `6.1` on Jetson Orin), and NVIDIA Container Toolkit are active. Sentinel 3.0 does not run CPU inference. |
| Retention or zone deletion returns `"Awaiting approval"` (`202`) | Open **Settings > System > Footage Changes** and have a second active tenant owner approve (or wait out the mandatory 7-day retention reduction timer). |
| Privacy export returns `403 Forbidden` | Tenant-wide data exports (`GET /api/privacy/export`) are restricted strictly to active tenant **Owners**. |
| INT8 selection is rejected | Provision a calibrated TensorRT engine built specifically for the host GPU architecture and TensorRT version, or use **FP16**. |
