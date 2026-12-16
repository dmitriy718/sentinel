# ARM64 and NVIDIA Jetson Deployment (Sentinel 3.0)

## 1. Supported Jetson target

Sentinel 3.0 runs a native `linux/arm64` Python 3.12 control plane (`Dockerfile`) alongside an accelerated Jetson GPU image (`Dockerfile.jetson` + `docker-compose.jetson.yml`) targeting **NVIDIA Jetson Orin on JetPack 6.1 / Jetson Linux (L4T) 36.4**.

- **Base image:** `nvcr.io/nvidia/pytorch:24.12-py3-igpu` (pinned by SHA-256 digest), NVIDIA's Python 3.12 iGPU container matched to JetPack 6.1.
- **Strict GPU-only rule:** There is no generic ARM64 CPU inference image (`Dockerfile.inference` exits with code `2` on `arm64`). Every AI stage — YOLO detection, `YuNet` / `SFace` face recognition, and `RTMPose-t` Early Warning pose estimation — requires CUDA acceleration and refuses CPU execution.
- **Shared image for `inference` and `faces`:** In `docker-compose.jetson.yml`, both `inference` and `faces` run `sentinel-inference-jetson:3.0.0-jp61` (`platform: linux/arm64`) with `runtime: nvidia` and L4T `nvhost`/`nvmap` device cgroup rules.

CI validates the `linux/arm64` `sentinel-core` image under QEMU emulation and lints `docker-compose.jetson.yml`, but GPU kernels cannot be emulated; always execute the on-device validation checklist (§7) on physical Orin hardware before shipping a release.

---

## 2. Host prerequisites

- NVIDIA Jetson Orin (Orin Nano 8 GB, Orin NX 8/16 GB, or AGX Orin) flashed with **JetPack 6.1 (L4T 36.4)**
- Working `nvidia-container-runtime` verified with NVIDIA's `l4t` / `pytorch:24.12-py3-igpu` container
- **Docker Engine 26+** and Docker Compose v2 (`volume.subpath` support is required by `docker-compose.yml` for read-only `clips` and `timelapses` mounts in `api`)
- NVMe SSD (strongly recommended over microSD) mounted at `/mnt/sentinel-data` and bound to the `sentinel_sentinel-data` Docker named volume (`SENTINEL_DATA_VOLUME`, configured automatically by `scripts/provision.sh` and `scripts/deploy-new-jetson.sh` so Docker Engine `26+` `volume.subpath` read-only mounts remain enforced on `clips`, `timelapses`, and `redis-secrets`)
- Active cooling fan profile and verified `nvpmodel` power mode
- Synchronized system clock (UTC / NTP) and intact `/etc/machine-id` (mounted read-only at `/host/machine-id:ro` for stable host-bound licensing)
- TLS certificate and key in `nginx/ssl/sentinel.crt` and `nginx/ssl/sentinel.key` (generated automatically by `scripts/provision.sh`, or manually via `openssl req -x509` before `docker compose up -d`)

---

## 3. Build, bootstrap, and model provisioning

```bash
cp -n config/sentinel.yaml.example config/sentinel.yaml

# Optional: bind-back the named volume to an NVMe SSD mounted at /mnt/sentinel-data:
sudo install -d -o 10001 -g 10001 -m 0750 /mnt/sentinel-data
if ! docker volume inspect "${SENTINEL_DATA_VOLUME:-sentinel_sentinel-data}" >/dev/null 2>&1; then
  docker volume create --driver local --opt type=none --opt o=bind \
    --opt device=/mnt/sentinel-data \
    --label com.docker.compose.project=sentinel \
    --label com.docker.compose.volume=sentinel-data \
    "${SENTINEL_DATA_VOLUME:-sentinel_sentinel-data}"
fi

# Bootstrap a local TLS certificate if not already provisioned:
install -d -m 0700 nginx/ssl
if [ ! -s nginx/ssl/sentinel.crt ] || [ ! -s nginx/ssl/sentinel.key ]; then
  openssl req -x509 -nodes -days 825 -newkey rsa:3072 \
    -keyout nginx/ssl/sentinel.key \
    -out nginx/ssl/sentinel.crt \
    -subj "/O=Sentinel/CN=sentinel.local" \
    -addext "subjectAltName=DNS:sentinel.local,DNS:localhost,IP:127.0.0.1"
  chmod 0600 nginx/ssl/sentinel.key
fi

docker compose -f docker-compose.yml -f docker-compose.jetson.yml build
docker compose -f docker-compose.yml -f docker-compose.jetson.yml up data-init
```

Bootstrap the database, migrations (`002`–`013`), and initial administrator via `--password-stdin`:

```bash
read -rsp "Administrator password: " SENTINEL_BOOTSTRAP_PASSWORD && echo
printf '%s' "$SENTINEL_BOOTSTRAP_PASSWORD" | \
  docker compose -f docker-compose.yml -f docker-compose.jetson.yml \
  run --rm --no-deps -T api python scripts/init_db.py --password-stdin
unset SENTINEL_BOOTSTRAP_PASSWORD
```

Provision verified offline models into `/mnt/sentinel-data/models` (pass your actual planned camera count so `recommend_detector` accounts for Jetson shared memory; `--no-deps` runs the download container without prematurely starting `redis` or `api`):

```bash
# 1. Hardware-aware YOLO detector recommendation:
docker compose -f docker-compose.yml -f docker-compose.jetson.yml \
  run --rm --no-deps inference python scripts/download_models.py \
  --recommended --camera-count 2 --apply

# 2. Optional pinned face (YuNet + SFace) and Early Warning pose (RTMPose-t) ONNX models:
docker compose -f docker-compose.yml -f docker-compose.jetson.yml \
  run --rm --no-deps inference python scripts/download_models.py --face

docker compose -f docker-compose.yml -f docker-compose.jetson.yml \
  run --rm --no-deps inference python scripts/download_models.py --pose
```

Start the stack (append `-f docker-compose.camera.yml` with `SENTINEL_VIDEO_DEVICE=/dev/video0` if a USB V4L2 camera is plugged directly into the Jetson; networked RTSP cameras and remote `camera_bridge.py` hosts need no camera overlay):

```bash
docker compose -f docker-compose.yml -f docker-compose.jetson.yml up -d
docker compose -f docker-compose.yml -f docker-compose.jetson.yml ps
```

---

## 4. Python 3.12 dependency boundary & ONNX Runtime CUDA on Jetson

### `Dockerfile.jetson` and `requirements-jetson.lock`
`Dockerfile.jetson` creates `/opt/sentinel/venv` with `python3 -m venv --system-site-packages` on Python 3.12 (the system Python inside `nvcr.io/nvidia/pytorch:24.12-py3-igpu`) and installs `requirements-jetson.lock` using `--no-deps --require-hashes`.

- **Preserved vendor ABI packages:** `requirements-jetson.lock` intentionally omits `torch`, `torchvision`, `numpy`, `opencv-python`, and PyPI `nvidia-*` CUDA/Triton packages so NVIDIA's JetPack-matched iGPU builds remain untouched. **Never** run `pip install --upgrade torch numpy opencv-python` inside the Jetson container.
- **ONNX Runtime (`CUDAExecutionProvider`) for Face Recognition & Early Warning:** Standard PyPI `onnxruntime-gpu` publishes `x86_64` wheels only and is therefore excluded from `requirements-jetson.lock`.
  - To enable GPU `faces` (`YuNet` + `SFace`) and Early Warning pose bursts (`RTMPose-t`) on Jetson Orin, install NVIDIA's JetPack 6.1-matched `onnxruntime_gpu` ARM64 wheel (from NVIDIA's Jetson AI Lab / JetPack 6 wheel index, verified by SHA-256) into `/opt/sentinel/venv`.
  - Because `create_cuda_session` strictly enforces `CUDAExecutionProvider` with CPU fallback disabled, if `onnxruntime_gpu` is not installed on a Jetson appliance, `LiveFaceStage` and `PatternStage` fail closed (`not_running` in `/api/faces/status` and `/api/patterns/status`) while **YOLO detection, ByteTrack, alerts, clips, and AI Vision Live View operate normally**. On 8 GB Orin Nano sites that do not use faces or pose, set `faces.enabled: false` and `patterns.enabled: false` in `config/sentinel.yaml`.

---

## 5. TensorRT engine compilation on target hardware

TensorRT `.engine` files are tied to the exact Orin SoC, JetPack/L4T release, TensorRT version, precision, and input resolution. Compile them **on the target Jetson** (never copy `.engine` files across different GPU models or JetPack versions):

```bash
# Compile during provisioning:
docker compose -f docker-compose.yml -f docker-compose.jetson.yml \
  run --rm --no-deps inference python scripts/download_models.py \
  --model yolo11n --build-engine --precision fp16

# Or convert the currently configured detector in sentinel.yaml:
docker compose -f docker-compose.yml -f docker-compose.jetson.yml \
  exec -T inference python scripts/convert_model.py
```

Platform administrators can also trigger asynchronous compilation via `POST /api/system/models/build-engine` and poll `GET /api/system/models/build-status/{job_id}`. Rebuild engines after any JetPack, container base, model, `precision`, or `input_size` change.

---

## 6. Unified-memory & thermal sizing (Orin Nano 8 GB vs. Orin NX / AGX)

Jetson Orin shares physical DRAM between the Linux kernel, container processes, CPU decode buffers, and CUDA/TensorRT allocations (`mem_limit` ceilings in `docker-compose.yml` are safeguards, not reservations).

Recommended starting baseline for **Jetson Orin Nano 8 GB**:
- `inference.batch_size: 1`, compact TensorRT FP16 detector (`yolo11n` or `yolo11s`), `inference.resource_mode: balanced` (or `efficiency` in warm enclosures; note that `contact_impulse` and `multi_person_rapid_movement` require `>= 12` posed FPS during bursts).
- `720p` (`1280×720`) 15 fps camera feeds (hardware `nvv4l2` decode preserved by `CaptureReader`).
- `patterns.pose_gpu_mem_limit_mb: 512` (caps the ONNX Runtime CUDA arena with `kSameAsRequested`), `patterns.max_burst_cameras: 1`, and `patterns.pose_budget_per_s: 30`–`60` validated by an on-device soak test.
- Watchdog reads `/sys/devices/virtual/thermal/thermal_zone{1,2}/temp` and writes `sentinel:control:throttle`:
  - `> 80°C` -> `reduce` (`1.5×` loop interval)
  - `> 85°C` -> `throttle` (`2.0×` loop interval; **`PatternStage` sheds all pose bursts** with `inactive_reason: "thermal"`)
  - `> 90°C` -> `pause` (pauses `CaptureReader` and inference until cooled)

---

## 7. On-device 3.0 release validation checklist

Execute and record on the physical Jetson Orin appliance:

```bash
uname -m
cat /etc/nv_tegra_release
docker compose -f docker-compose.yml -f docker-compose.jetson.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.jetson.yml exec -T inference python -c "
import torch, cv2
from sentinel.inference.gpu import require_gpu
print('Torch:', torch.__version__, 'CUDA:', torch.cuda.is_available(), 'OpenCV:', cv2.__version__)
print('Verified GPU:', require_gpu(0))
"
```

Verify all of the following before production sign-off:
- [ ] `GET /api/system/info` reports `aarch64`, the Jetson device model, and unified RAM capacity.
- [ ] `GET /api/system/readiness` reports `ready: true` across `database` (no stuck `pending vacuum`), `redis`, `model`, `gpu`, `faces` (if enabled), `cameras`, and `storage`.
- [ ] `GET /api/system/license` shows the stable `/etc/machine-id`-derived Device ID persisting across `docker compose up -d --force-recreate`.
- [ ] If ONNX Runtime CUDA is installed for faces/pose, `SENTINEL_FACE_MODELS_DIR=/mnt/sentinel-data/models/face SENTINEL_REQUIRE_REAL_MODEL=1 python -m pytest -m real_model --noconftest` passes on-device and `GET /api/patterns/status` shows `provider: "CUDAExecutionProvider"` and `breaker.state: "closed"`.
- [ ] AI Vision Live View (`/ws/live/{camera_id}`) delivers smooth video without growing memory in `redis-transient`, and main `redis` contains zero JPEG frames.
- [ ] A 60-minute multi-camera soak test stays below the `85°C` thermal throttle ceiling, keeps `loop_p95_ms < 120 ms`, drains `sentinel:alerts` and `sentinel:patterns` lag to `0`, and survives a host reboot cleanly.
