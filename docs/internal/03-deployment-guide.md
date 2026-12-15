# Internal Deployment & Upgrade Guide (Sentinel 3.0)

For detailed 2.x → 3.0 migration notes and runtime kill switches, pair this runbook with [`../releases/3.0.0-upgrade-and-rollback.md`](../releases/3.0.0-upgrade-and-rollback.md).

## 1. Host & runtime prerequisites

Verify every requirement **before** scheduling a customer deployment or upgrade window:

1. **Docker Engine `26.0` or newer** + Compose v2 (`docker --version`, `docker compose version`). Docker 26+ is mandatory because `docker-compose.yml` uses `volume.subpath` to mount `/mnt/sentinel-data/clips` and `/mnt/sentinel-data/timelapses` read-only into `api` and `/mnt/sentinel-data/redis-secrets` read-only into `redis` and `redis-transient`.
2. **Supported GPU hardware (CPU-only inference is unsupported)**:
   - **`linux/amd64` GPU server/workstation**: NVIDIA Turing through Blackwell / RTX 50-series GPU, **NVIDIA Linux driver `580+`** (required for CUDA 13.0 `cu130` wheels in `Dockerfile.inference`), and `nvidia-container-toolkit` (`runtime: nvidia`).
   - **NVIDIA Jetson Orin (`linux/arm64`)**: **JetPack 6.1** / Jetson Linux 36.4 (`/etc/nv_tegra_release` R36.4) using `Dockerfile.jetson` + `docker-compose.jetson.yml`.
3. **Stable `/etc/machine-id`**: Confirm `/etc/machine-id` exists and is non-empty on the Linux host. Sentinel 3.0 binds hardware licenses to `/etc/machine-id:/host/machine-id:ro` (`SENTINEL_HOST_MACHINE_ID_FILE=/host/machine-id`).
4. **Disk headroom**: Confirm free storage covers clip retention plus at least **2× the current size of `sentinel.db`** on `/mnt/sentinel-data` so `alert_worker` can complete the deferred post-migration `VACUUM` (`vacuum_after_012`).

## 2. Pre-change checklist (mandatory before 2.x → 3.0 upgrade)

1. Confirm maintenance window, target architecture, NVIDIA driver / JetPack version, and free disk space.
2. Record current version, running image digests, `config/sentinel.yaml` SHA-256, provisioned model SHA-256 digests, and `docker compose ps` state.
3. **Create and verify an offline backup** of:
   - `/mnt/sentinel-data/analytics/sentinel.db` (plus `-wal` / `-shm` after stopping writers or via verified online backup)
   - `/mnt/sentinel-data/secrets/` (especially `encryption.key` and any `encryption.key.previous`)
   - `/mnt/sentinel-data/redis-secrets/` (if already on 2.4+)
   - `./config/` (`sentinel.yaml`, `license.key`, `keys/license_verify.pub`)
   - model provenance sidecars in `/mnt/sentinel-data/models/`
   > **One-way schema notice:** Migrations `011` (dual-owner footage control & Merkle triggers), `012` (Face Recognition 3.0 + zeroing legacy plaintext 512-d embeddings), and `013` (Early Warning tables) are additive one-way migrations. **2.x binaries cannot run against a migrated 3.0 database**—downgrading to 2.x requires restoring the pre-upgrade backup.
4. **Pre-stage the 3.0 host-bound license**: If upgrading from `< 3.0` on Docker, compute or read the host-bound Device ID (`SHA-256("sentinel-device:" + /etc/machine-id.strip())[:16].upper()`) and have the re-issued Ed25519 `license.key` ready so notifications never lapse after the 7-day grace window.
5. Keep previous container image tags and config archive available locally for rollback.

## 3. Offline model provisioning

Sentinel runtime services **never** download weights on startup. Provision all required detector, face, and pose artifacts into `/mnt/sentinel-data/models` during commissioning while maintenance egress is permitted (or copy pre-verified artifacts into the volume):

```bash
docker compose up data-init

# 1. Recommended or explicit YOLO detector artifact (+ optional target-local TensorRT engine)
docker compose run --rm --no-deps inference python scripts/download_models.py --recommended --camera-count 4

# 2. Pinned Face Recognition ONNX artifacts (YuNet 2026may + SFace 2021dec -> models/face/)
docker compose run --rm --no-deps inference python scripts/download_models.py --face

# 3. Pinned Early Warning pose ONNX artifact (RTMPose-t -> models/pose/)
docker compose run --rm --no-deps inference python scripts/download_models.py --pose
```

## 4. Deploy commands

Always deploy from versioned Compose files and read-only site config (`./config:/opt/sentinel/config:ro`). Never edit files inside a running container.

### A. x86_64 (`amd64`) GPU server (networked IP or Camera Bridge cameras)

```bash
docker compose config --quiet
docker compose build
docker compose up -d
docker compose ps
```

### B. x86_64 (`amd64`) GPU server with local V4L2 USB cameras attached directly to the server

```bash
docker compose -f docker-compose.yml -f docker-compose.camera.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.camera.yml up -d
```

*(For multiple local `/dev/videoN` nodes, add each capture node in a site-local Compose override; remote USB hosts using `scripts/camera_bridge.py` do **not** use `docker-compose.camera.yml`.)*

### C. NVIDIA Jetson Orin (`arm64` JetPack 6.1)

```bash
docker compose -f docker-compose.yml -f docker-compose.jetson.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.jetson.yml build
docker compose -f docker-compose.yml -f docker-compose.jetson.yml up -d
docker compose -f docker-compose.yml -f docker-compose.jetson.yml ps
```

## 5. Post-deployment verification gate

Do not close a deployment window until every item below is confirmed:

- **Init & dual Redis**: `data-init` exited `0`; both `redis` and `redis-transient` report `healthy` in `docker compose ps`; `/mnt/sentinel-data/redis-secrets/{redis,redis-transient}.password` are `0440` (`10001:999`).
- **Network & mount boundaries**: `api` mounts `/mnt/sentinel-data/clips` and `/mnt/sentinel-data/timelapses` read-only; `nginx` (`8443`) serves HTTPS health (`/health`) and reaches `api` without any route to `redis`.
- **Control plane & hardware identity**: `GET /api/live` and `GET /api/ready` succeed; `GET /api/system/info` reports the expected GPU, driver/JetPack, valid host-bound `device_id`, and valid license state.
- **Auth & role isolation**: Sign-in, token refresh, logout, `owner` vs `admin` vs `viewer` boundaries, and 60-second live WebSocket session re-validation behave as expected.
- **Cameras & AI Vision Live View**: Cameras connect cleanly (ONVIF/RTSP, local V4L2, or Camera Bridge TCP `8554`/`9997`); `/ws/live/{camera_id}` streams smooth source-rate video with synchronized HUD overlay and active Live Model Trace (`GET /api/inference/trace/{camera_id}`).
- **GPU subsystems**:
  - `YOLO` + `ByteTrack` running on CUDA without `gpu_unavailable`.
  - `GET /api/faces/status` reports `models_verified: true`, fresh `sentinel-faces` heartbeat, and expected compliance gate states (upgrades stay fail-closed in `awaiting_confirmation` until the owner completes onboarding).
  - `GET /api/patterns/status` reports `provider: "CUDAExecutionProvider"`, `breaker.state: "closed"`, and expected jurisdiction/policy state.
- **Durability & post-migration hygiene**: Triggered test alert persists to SQLite, seals a `0440` clip + Merkle block, and dispatches with low consumer lag. On 2.x → 3.0 upgrades, confirm `alert_worker` logs `"Deferred post-migration VACUUM completed"` (clearing `vacuum_after_012`).
- **Soak & reboot recovery**: Verify VRAM, RAM, disk growth, and GPU/SoC thermals under representative multi-camera load, then test clean recovery across a host reboot.

## 6. Rollback procedures

- **Zero-downtime subsystem rollback (no DB restore required)**: To disable new 3.0 pipelines while staying on 3.0 binaries and preserving all 3.0 security fixes:
  - Set `faces.enabled: false` in `config/sentinel.yaml` to disable Face Recognition.
  - Set `patterns.enabled: false` in `config/sentinel.yaml` to disable Early Warning pose/pattern scoring.
  - Set `inference.tracker: centroid` in `config/sentinel.yaml` to revert `ByteTrack` occlusion tracking to legacy `CentroidTracker`.
  - Restart `inference`, `faces`, and `api` (`docker compose up -d`).
- **Full version rollback to 2.x**: Stop all 3.0 containers, restore the verified pre-upgrade backup of `sentinel.db`, `secrets/`, and `config/`, switch to the preserved 2.x image tags and Compose definition, and re-run the verification gate. Never run 2.x binaries against an un-restored 3.0 database.
