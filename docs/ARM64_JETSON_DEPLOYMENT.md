# ARM64 and NVIDIA Jetson Deployment

## Support target

Sentinel 2.2 has an ARM64 control plane and architecture-specific inference
locks. The accelerated Jetson profile targets JetPack 6.1 with NVIDIA's
`24.12-py3-igpu` PyTorch container pinned by digest. That base publishes an
ARM64 image and supplies the CUDA-integrated Torch stack.

On 2026-07-20, the generic ARM64 core and inference images were built on an
AMD64 workstation and smoke-imported under Docker's ARM64 emulation. That
validates architecture-specific dependency resolution and the portable CPU
startup path, but it cannot execute or fully validate the Jetson iGPU image.
Complete the on-device checklist before calling a Jetson release
production-ready.

## Host prerequisites

- Jetson Orin device with JetPack 6.1
- NVIDIA Container Runtime working with a vendor sample container
- Docker Engine and Compose v2
- local SSD or high-endurance storage for the data volume
- adequate active cooling and a selected power mode
- UTC time synchronization
- supported USB, CSI, or RTSP cameras

## Build and provision

```bash
cp config/sentinel.yaml.example config/sentinel.yaml
export SENTINEL_CONFIG_FILE=./config/sentinel.yaml
docker compose -f docker-compose.yml -f docker-compose.jetson.yml build
```

Provision secrets and the administrator without exposing the password in process
arguments:

```bash
read -rsp "Administrator password: " SENTINEL_BOOTSTRAP_PASSWORD
printf '%s' "$SENTINEL_BOOTSTRAP_PASSWORD" |
  docker compose -f docker-compose.yml -f docker-compose.jetson.yml \
  run --rm -T api python scripts/init_db.py --password-stdin
unset SENTINEL_BOOTSTRAP_PASSWORD
```

Provision the portable model into the persistent volume before inference. For
an offline site, stage the model, verified `.sha256` sidecar, and
`.provenance.json` origin record together.

```bash
docker compose -f docker-compose.yml -f docker-compose.jetson.yml \
  run --rm inference python scripts/download_models.py \
  --recommended --camera-count 1 --apply
```

Use the planned enabled-camera count. An Orin Nano 8 GB recommendation is
deliberately more conservative than a discrete workstation GPU recommendation.
Do not override it with the largest artifact until the exact camera workload
passes the sustained on-device soak below.

Start services:

```bash
docker compose -f docker-compose.yml -f docker-compose.jetson.yml up -d
docker compose -f docker-compose.yml -f docker-compose.jetson.yml ps
```

## On-device release validation

Record all results:

```bash
uname -m
cat /etc/nv_tegra_release
docker compose -f docker-compose.yml -f docker-compose.jetson.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.jetson.yml exec -T inference \
  python -c "import torch, cv2; print(torch.__version__, torch.cuda.is_available(), cv2.__version__)"
```

Then verify:

- one model load, not one per camera
- CUDA is available and the selected artifact runs
- each camera reconnects after unplug/network interruption
- 60-minute sustained load does not exceed thermal or memory limits
- alert stream lag returns to zero after a burst
- clips survive FFmpeg absence/failure
- reboot returns the stack to healthy state
- database, secret, and model volumes persist
- authenticated media cannot be retrieved by another tenant
- storage retention and backup restore work
- Settings > System reports the expected `aarch64` architecture and hardware
- every readiness check and camera commissioning check is understood

## Resource guidance

An Orin Nano 8 GB shares memory between CPU and GPU. Start with:

- batch size 1
- one compact model
- Efficiency or Balanced resource mode
- optional biometric and natural-language features disabled
- 720p camera feeds unless detail requirements demand more
- a deliberately small camera count

Increase load only when a representative soak test demonstrates headroom.
Container limits are ceilings, not promised consumption. Avoid adding FFmpeg or
desktop GUI libraries to the base inference image unless the site requires
them; each package increases storage, update surface, and memory pressure.

## TensorRT

Export engines on the exact target software/hardware profile and retain their
metadata, checksum, and provenance:

```bash
docker compose -f docker-compose.yml -f docker-compose.jetson.yml exec -T inference \
  python scripts/export_model.py --model yolov8s --precision fp16 --imgsz 640
```

Rebuild after JetPack, CUDA, TensorRT, model, precision, or input-size changes.
Never copy an engine between unlike GPU/runtime profiles and assume validity.

## Dependency boundary

`requirements-jetson.lock` is resolved for Python 3.12 (the Python in the `nvcr.io/nvidia/pytorch:24.12-py3-igpu` base image) and ARM64 manylinux
wheels with hashes. It intentionally excludes Torch, TorchVision, NumPy,
OpenCV, and the transitive PyPI CUDA/Triton packages because NVIDIA's base
image owns those ABI-matched components. Ultralytics and its remaining
dependencies are hash-locked and installed with `--no-deps`.

Do not run a generic `pip install --upgrade torch numpy opencv` inside the
Jetson image. Rebuild against a documented NVIDIA base when JetPack changes.

## Existing model migration

Sentinel 2.2 requires provenance in addition to the checksum. After verifying
the existing artifact's source, create the record explicitly:

```bash
docker compose -f docker-compose.yml -f docker-compose.jetson.yml \
  run --rm inference python scripts/download_models.py \
  --model yolov8s --trust-existing \
  --source-url https://github.com/ultralytics/assets/releases
```

Do not use `--trust-existing` merely to silence a startup failure.
