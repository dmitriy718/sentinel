# Sentinel Development Guide

## Supported toolchains

- Python 3.10+
- Node.js 20+
- Docker Engine with BuildKit
- Windows x86-64, Linux x86-64, and Linux ARM64

Keep runtime code free of architecture-specific assumptions. Isolate Jetson
CUDA/TensorRT behavior behind the Jetson image and runtime capability checks.

## Dependency changes

Direct dependencies are pinned in `requirements-*.txt`. Regenerate universal,
hashed production locks with `uv` and verify both AMD64 and ARM64 resolution.
Do not copy a host-generated lock that silently omits another Python version's
marker dependencies.

Core services must not acquire inference packages. Linux inference uses
headless OpenCV. Measure image-size changes and justify large additions.

## Required checks

```powershell
.\.venv\Scripts\python.exe -m ruff check sentinel scripts tests
.\.venv\Scripts\python.exe -m pytest -q
```

```powershell
cd frontend
npm ci
npm run lint
npm run test:run
npm run build
npm audit
```

```powershell
cd web
npm ci
npm run lint
npm test
npm run build
npm audit
```

```bash
docker compose config --quiet
docker compose -f docker-compose.yml -f docker-compose.jetson.yml config --quiet
docker build -t sentinel-core:test -f Dockerfile .
docker build -t sentinel-inference:test -f Dockerfile.inference .
```

Run deployment shell scripts through `bash -n`. Perform the Jetson runtime
check on ARM64 hardware.

## Change discipline

- Add a failing regression test before or with every bug fix.
- Keep database migrations additive and idempotent.
- Preserve tenant boundaries in queries and storage paths.
- Bound queues, buffers, subprocess time, network reads, and retries.
- Do not add silent network downloads to startup paths.
- Update `CHANGELOG.md`, the release note, user/operator docs, and tests.
- Use Semantic Versioning from `sentinel/version.py`; synchronize dashboard and
  marketing package versions when they are part of the same release.

