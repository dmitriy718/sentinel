# Sentinel 3.0 Development Guide

## 1. Supported toolchains

- **Python:** `3.12` (unified across `Dockerfile`, `Dockerfile.inference`, `Dockerfile.jetson`, and GitHub Actions CI)
- **Node.js:** `22` LTS (`frontend/` dashboard and `web/` marketing site)
- **Container engine:** Docker Engine `26+` with BuildKit and Compose v2 (`volume.subpath` support is required for the `api` container's read-only `clips` and `timelapses` mounts)
- **GPU runtime:**
  - **x86-64 (`amd64`):** NVIDIA GPU (Turing through Blackwell / RTX 50-series), NVIDIA driver `580+`, CUDA `13.0` wheel index, and NVIDIA Container Toolkit
  - **Jetson Orin (`arm64`):** JetPack `6.1` / Jetson Linux `36.4` (`nvcr.io/nvidia/pytorch:24.12-py3-igpu`)

Keep application code free of implicit CPU-inference fallbacks or host-architecture assumptions. All AI inference (`YOLO`, `YuNet`, `SFace`, `RTMPose-t`) runs exclusively on CUDA (`torch.cuda` and ONNX Runtime `CUDAExecutionProvider`).

---

## 2. Python environment and hash-locked dependencies

Direct dependencies are declared in `requirements-*.txt` and compiled into hash-pinned production lockfiles (`requirements-*.lock`):

| Input manifest | Locked output | Target & rules |
|---|---|---|
| `requirements-core.txt` | `requirements-core.lock` | Portable `linux/amd64` + `linux/arm64` control plane (`api`, `worker`, `watchdog`). **Must never** pull in PyTorch, ONNX Runtime, or OpenCV. |
| `requirements-inference.txt` | `requirements-inference-amd64.lock` | x86-64 GPU runtime (`inference`, `faces`). Resolved against `https://download.pytorch.org/whl/cu130` (CUDA 13.0 PyTorch), `onnxruntime-gpu`, and `opencv-python-headless` on Linux. Installed with `--no-deps --require-hashes`. |
| `requirements-jetson.txt` | `requirements-jetson.lock` | ARM64 JetPack 6.1 runtime (`Dockerfile.jetson`). Excludes Torch, TorchVision, NumPy, OpenCV, and PyPI CUDA/Triton wheels so NVIDIA's `24.12-py3-igpu` base image retains its ABI-matched stack. Installed with `--no-deps --require-hashes`. |
| `requirements-dev.txt` | — | Test and lint tooling (`pytest`, `pytest-asyncio`, `pytest-cov`, `fakeredis`, `ruff`, `black`, `pip-tools`). |

### Local virtual environment setup (Linux / WSL2 x86-64 with NVIDIA GPU)

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install --require-hashes -r requirements-core.lock
python -m pip install --require-hashes --no-deps \
  --extra-index-url https://download.pytorch.org/whl/cu130 \
  -r requirements-inference-amd64.lock
python -m pip install -r requirements-dev.txt
```

Verify CUDA PyTorch is active (matching the build-time assertion in `Dockerfile.inference`):

```bash
python -c "import torch; assert torch.version.cuda, 'CUDA PyTorch required'; print(torch.__version__, torch.version.cuda, torch.cuda.is_available())"
```

### Updating lockfiles

When changing any `requirements-*.txt` file:
1. Regenerate the matching `.lock` file with full SHA-256 `--generate-hashes` (using `uv pip compile --generate-hashes` or `pip-compile --generate-hashes` for Python 3.12).
2. For `requirements-inference-amd64.lock`, pass `--extra-index-url https://download.pytorch.org/whl/cu130` so `+cu130` wheels are locked rather than CPU-only PyPI wheels.
3. Verify `Dockerfile` builds on both `linux/amd64` and `linux/arm64`, and measure any image-size delta.

---

## 3. Running tests (`pytest` and `real_model` markers)

`pytest.ini` sets `asyncio_mode = auto` and `addopts = --strict-markers`, and registers the `real_model` marker for tests that execute actual ONNX/CUDA models on a physical NVIDIA GPU.

### Standard unit and integration suite (CI / no GPU required)

CI runners have no GPU. All pure-Python, database migration, FastAPI route, tenant-isolation, role-matrix, `ByteTrack`, HKDF/AES-GCM/HMAC envelope, policy-gate, and golden SimCC/affine numpy parity tests run with `-m "not real_model"`:

```bash
SENTINEL_ENV=test SENTINEL_REDIS_URL=redis://127.0.0.1:6379/0 \
  python -m pytest -m "not real_model" \
  --cov=sentinel --cov-report=term-missing --cov-fail-under=55
```

New 3.0 modules (`sentinel/patterns/*` and `sentinel/inference/bytetrack.py`) maintain a `>= 85%` line-coverage target.

### GPU `real_model` verification (release gate on CUDA hardware)

Tests marked `@pytest.mark.real_model` verify:
- ONNX Runtime `CUDAExecutionProvider` activation (and refusal of CPU-only sessions);
- `YuNet` and `SFace` CUDA output parity against the OpenCV reference oracle (`cosine >= 0.995`);
- `RTMPose-t` (`rtmpose-t_body7_end2end.onnx`) CUDA keypoint parity against the `rtmlib` golden fixture (`mean <= 0.1 px`, `max <= 0.5 px`) and throughput within the pose budget.

Provision the verified models first, then run with `SENTINEL_REQUIRE_REAL_MODEL=1` so any missing GPU, missing `CUDAExecutionProvider`, missing model artifact, or missing golden fixture **fails hard instead of skipping**:

```bash
python scripts/download_models.py --face
python scripts/download_models.py --pose

SENTINEL_FACE_MODELS_DIR=/mnt/sentinel-data/models/face \
  SENTINEL_REQUIRE_REAL_MODEL=1 \
  python -m pytest -m real_model --noconftest -v
```

---

## 4. Frontend and marketing workflows (Node.js 22)

### Dashboard (`frontend/`)

`frontend/vite.config.ts` compiles the React 19 + TypeScript + Tailwind SPA directly into `sentinel/web/static` (`emptyOutDir: true`), which is served by Nginx in containers and mounted by FastAPI (`sentinel/main.py`) in native workstation runs.

```bash
cd frontend
npm ci
npm run lint                        # ESLint 9 across src/
npm run test:run                    # Vitest 4 + Testing Library + axe-core accessibility checks
npm run build                       # tsc -b && vite build -> ../sentinel/web/static
npm audit --audit-level=high
```

For hot-reload UI development against a local API on port `8000` (proxies `/api`, `/ws`, and `/clips`):

```bash
cd frontend
npm run dev                         # http://localhost:5173
```

### Marketing site (`web/`)

```bash
cd web
npm ci
npm run lint
npm test
npm run build
npm audit --audit-level=high
```

---

## 5. Static, release, Compose, and container smoke checks

Run the full pre-PR verification gate (mirroring `.github/workflows/ci.yml`):

```bash
# 1. Syntax, ruff lint, and release version synchronization
python -m compileall -q sentinel scripts
python -m ruff check sentinel scripts tests
python scripts/check_release.py

# 2. Shell script validation
shellcheck scripts/*.sh
bash -n scripts/*.sh

# 3. Compose contract validation (base, direct USB camera overlay, Jetson overlay)
cp -n .env.example .env || true
docker compose config --quiet
docker compose -f docker-compose.yml -f docker-compose.camera.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.jetson.yml config --quiet

# 4. Container builds & read-only filesystem smoke imports
docker build -t sentinel-core:test -f Dockerfile .
docker build -t sentinel-inference:test -f Dockerfile.inference .

docker run --rm --read-only --tmpfs /tmp:size=64m sentinel-core:test \
  python -c "from sentinel.version import __version__; from sentinel.main import app; print(__version__, app.title)"

docker run --rm --read-only --tmpfs /tmp:size=64m sentinel-inference:test \
  python -c "import torch, cv2, ultralytics, onnxruntime; from sentinel.version import __version__; print(__version__, torch.__version__, torch.version.cuda, onnxruntime.__version__)"
# 5. Distribution packaging (wheel, sdist, sanitized deploy bundle, SHA256SUMS)
python scripts/package_release.py --out-dir dist/release-3.0.0
```

`scripts/check_release.py` asserts that `sentinel/version.py` (`__version__`), `pyproject.toml`, `setup.py`, `Dockerfile*` (`ARG SENTINEL_VERSION`), `frontend/package.json`, `web/package.json`, and the image tags in `docker-compose.yml` / `docker-compose.jetson.yml` are all synchronized, and that `LICENSE`, `THIRD_PARTY_NOTICES.md`, `MANIFEST.in`, and `sentinel/web/static/index.html` exist. See [docs/DISTRIBUTION.md](DISTRIBUTION.md).

---

## 6. Engineering change discipline

- **Test first:** Add a failing regression test for every bug fix, and include cross-tenant (`404`) and role-matrix (`viewer` / `admin` / strict `owner`) tests for every API endpoint.
- **Additive migrations:** Add schema updates to `sentinel/migrations/runner.py` idempotently. Never run `VACUUM` inside a transaction; use `maintenance_flags` + `sentinel/maintenance.py`.
- **Identity & copy boundaries:** Keep `sentinel/patterns/` completely free of face/identity imports, track IDs in outputs, persisted bounding boxes, percentages, and banned words (`sentinel.patterns.catalog.BANNED_WORDS`).
- **Bounded resources:** Cap every queue, Redis stream (`MAXLEN`), disk spool, HTTP read, subprocess timeout, and retry loop.
- **No startup downloads:** Model artifacts and external binaries (such as MediaMTX in `scripts/camera_bridge.py`) must always be SHA-256-verified against pinned digests; runtime services must start 100% offline.
- **Documentation parity:** Update `CHANGELOG.md`, `docs/releases/`, and every affected operator guide alongside code changes.
