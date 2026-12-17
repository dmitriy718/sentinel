# Sentinel Architecture Evolution & Roadmap (`v0.1.0` → `v4.0.0`)

Sentinel has progressed across five distinct architectural eras—from a single-camera detection prototype into an enterprise, GPU-only, privacy-isolated, cryptographically attested security platform.

```mermaid
flowchart LR
    V0["v0.1.0<br/>Foundation Pipeline"] --> V1["v1.0.0 – v1.3.0<br/>Counting, Zones & Hardening"]
    V1 --> V2["v2.0.0 – v2.4.0<br/>Multi-Tenant, Evidence Vault & HA"]
    V2 --> V3["v3.0.0<br/>GPU-Only, AI Vision, Faces & Early Warning"]
    V3 --> V4["v4.0.0<br/>Zero-Copy, Sensors, C2PA/PQ/E2EE & 3D Twin"]
    V4 --> V4X["v4.1+<br/>Clean-Room Weights & Hardware Burn-In"]
```

## Version-by-Version Lineage (`v0.1.0` → `v4.0.0`)

| Version | Era | Architectural Milestones | Changelog / Notes |
|---|---|---|---|
| **v0.1.0** | Foundation Prototype | Initial YAML config loader, camera ingestion loop, SQLite storage, FastAPI skeleton | [CHANGELOG](CHANGELOG.md#010--2026-03-14) |
| **v1.0.0 – v1.3.0** | Edge Analytics Appliance | Multi-camera batching, polygon zones, people counting, parking verification, systemd services, React dashboard, live MJPEG, `sentinel-diagnose`, security headers | [CHANGELOG](CHANGELOG.md#100--2026-03-15) |
| **v2.0.0 – v2.4.0** | Hardened Multi-Tenant & Forensics | Tenant isolation, Redis-backed rate limits, dual-owner footage governance, immutable read-only `clips` mount, Merkle audit chains, pre-roll isolation, Jetson L4T packaging | [CHANGELOG](CHANGELOG.md#240--2026-12-13) |
| **v3.0.0** | AI Vision, Compliance Faces & Early Warning | Strict GPU-only CUDA 13.0 / JetPack 6.1 policy, sub-100 ms WebSocket AI Vision + Live Model Trace over `redis-transient`, compliance-gated YuNet/SFace Face Recognition, identity-isolated `RTMPose-t` Early Warning + `ByteTrack`, E-Process Conformal Risk, GPU Tensor Bus & Contextual Bandit VoI routing | [3.0.0 Release Notes](docs/releases/3.0.0.md) |
| **v4.0.0** | Autonomous Multi-Modal & Cryptographic Edge | Zero-copy DLPack decode + GPU privacy masking (`F4.01`), opt-in NVENC MediaMTX WHEP + SEI PTS sync (`F4.02`), P3 optical tamper + `QuietCoalescer` (`F4.03`), clean-room COCO `RTMPose-t` exporter & dual-model face gallery (`F4.04`), causal ST-GCN precursor forecaster (`F4.05`), affine metric depth & 3D volumetric zones (`F4.06`), co-residency-safe Edge VLM triage (`F4.07`), `CrossCamPredictor` (`F4.08`), 60 GHz mmWave radar & LWIR thermal + WS-Security ONVIF SOAP PTZ (`F4.09`–`F4.10`), MiniFASNet P2 PAD gate (`F4.11`), GPU GCC-PHAT acoustic DOA (`F4.12`), C2PA 2.1 JUMBF + RFC 3161 TSA (`F4.13`), hybrid PQ + `TPM2_Quote` (`F4.14`), DP-FedAvg kinematics (`F4.15`), zero-knowledge E2EE GF(256) Shamir (`F4.16`), signed TUF OTA rollbacks (`F4.17`), GPU `PrivacyRedactor` DisclosurePacks (`F4.18`), React Three Fiber 3D Twin & Replay Wall (`F4.19`), PostgreSQL 17 HA pooling & `4.0.0` SDKs (`F4.20`) | [4.0.0 Release Notes](docs/releases/4.0.0.md) |

## Upcoming Post-`4.0.0` Focus (`v4.1+`)

- Pre-trained Apache-2.0 clean-room COCO `RTMPose-t` and `edgeface-clean-v1` weights published with signed `.provenance.json` manifests
- Hardware-in-the-loop Jetson Orin NX / AGX TensorRT INT8 calibration profiles
- Multi-node federated control-plane clustering using `docker-compose.postgres.yml` and `DPFedAvgCoordinator`
