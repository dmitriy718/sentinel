# Horizon Services Sentinel — Internal Engineering & Support Manual

Applies to **Sentinel 3.0** deployments running on **Python 3.12** across:

- **x86_64 (`linux/amd64`) GPU hosts**: `Dockerfile` (control plane) + `Dockerfile.inference` (CUDA 13.0 wheels, Turing through Blackwell / RTX 50-series, NVIDIA Linux driver `580+`).
- **NVIDIA Jetson Orin (`linux/arm64`) edge hosts**: `Dockerfile` (control plane) + `Dockerfile.jetson` with `docker-compose.jetson.yml` on **JetPack 6.1** (Jetson Linux 36.4).

> **Sentinel 3.0 GPU-Only Baseline:** Sentinel 3.0 never executes neural inference on the CPU. Object detection (`YOLO`), face detection/embedding (`YuNet` + `SFace`), and pose estimation (`RTMPose-t`) all require NVIDIA CUDA (`torch.cuda` and ONNX Runtime `CUDAExecutionProvider`). When CUDA is unavailable, the control plane and stored evidence remain accessible while Readiness Center reports `gpu_unavailable`.

## Internal runbook index

| Runbook | Scope |
|---|---|
| [`01-system-architecture.md`](01-system-architecture.md) | 3-network Compose split, dual authenticated Redis brokers, GPU-only services, `/etc/machine-id` licensing, and read-only API evidence mounts |
| [`02-common-issues.md`](02-common-issues.md) | Ticket requirements, GPU/Redis/Bridge/`sentinel-faces`/Pattern stage troubleshooting, and deferred SQLite `VACUUM` (`vacuum_after_012`) |
| [`03-deployment-guide.md`](03-deployment-guide.md) | Docker Engine 26+ prerequisites, offline model provisioning, 2.x → 3.0 upgrade safety, verification checklist, and rollback switches |
| [`04-customer-config.md`](04-customer-config.md) | Owner/admin provisioning, host-bound licenses, Camera Bridge onboarding, dual-owner change requests, and biometric/pattern compliance gates |
| [`05-escalation-procedures.md`](05-escalation-procedures.md) | S0–S3 severity definitions, dual-owner change request & lockout escalations, erasure/legal-hold handling, and handoff rules |
| [`profile-system.md`](profile-system.md) | 11 camera profile templates, capability gating, Redis zone hot-reload, and two-owner coverage change gating |
| [`marketing-vps-deploy.md`](marketing-vps-deploy.md) | Public marketing website VPS deployment procedure (non-appliance) |

## Canonical product references

| Need | Document |
|---|---|
| First-run setup and camera wizard | [`../QUICK_START_GUIDE.md`](../QUICK_START_GUIDE.md) |
| USB-to-RTSP Camera Bridge setup | [`../CAMERA_BRIDGE.md`](../CAMERA_BRIDGE.md) |
| Full runtime, API, and schema architecture | [`../TECHNICAL_REFERENCE.md`](../TECHNICAL_REFERENCE.md) |
| Field diagnosis commands | [`../TROUBLESHOOTING_RUNBOOK.md`](../TROUBLESHOOTING_RUNBOOK.md) |
| Jetson Orin ARM64 commissioning | [`../ARM64_JETSON_DEPLOYMENT.md`](../ARM64_JETSON_DEPLOYMENT.md) |
| Custom weights, pose parity, and site calibration | [`../MODEL_RETRAINING_GUIDE.md`](../MODEL_RETRAINING_GUIDE.md) |
| Evidence sealing and Merkle audit chain | [`../EVIDENCE_INTEGRITY.md`](../EVIDENCE_INTEGRITY.md) |
| Security boundary and threat controls | [`../SECURITY.md`](../SECURITY.md) |
| Release dossier & 3.0 upgrade/rollback runbook | [`../releases/3.0.0.md`](../releases/3.0.0.md), [`../releases/3.0.0-upgrade-and-rollback.md`](../releases/3.0.0-upgrade-and-rollback.md) |
| Release certification gate | [`../RELEASE_CHECKLIST.md`](../RELEASE_CHECKLIST.md) |
| Feature availability matrix | [`../CAPABILITY_MATRIX.md`](../CAPABILITY_MATRIX.md) |

## Support boundaries

The runbooks in this directory define staff troubleshooting, commissioning, and escalation procedures. They **never** authorize:

- bypassing authentication, TLS, tenant isolation, model SHA-256 verification, hardware license checks, or biometric/DPIA compliance gates;
- directly rewriting password hashes, user roles, or `footage_change_requests` rows in SQLite to circumvent **two-owner dual control**;
- copying customer video clips, face crops, embeddings, camera credentials, or secret keys into support tickets, chat channels, or email.

Always verify the actual host hardware, driver, GPU provider, and host-bound Device ID through `GET /api/system/info` (or `scripts/sentinel-diagnose.py`) before acting—never assume a host's architecture or state from its site label or historical ticket notes.
