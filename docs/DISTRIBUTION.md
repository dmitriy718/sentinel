# Sentinel 3.0.0 Packaging & Mass Distribution Guide

This guide covers building, verifying, and distributing Sentinel `3.0.0` (`AGPL-3.0-or-later`) as container images, an offline/appliance deployment bundle, and a standard Python package (`sentinelctl`).

---

## 1. Synchronized Release Manifests

Before building or publishing any artifact, run the release synchronization gate:

```bash
python scripts/check_release.py
```

`check_release.py` verifies parity across:

- `sentinel/version.py` (`__version__ = "3.0.0"`)
- `pyproject.toml` (dynamic `sentinel.version.__version__`, `requires-python = ">=3.12"`) and `setup.py`
- `frontend/package.json` (`3.0.0`) and compiled SPA entry `sentinel/web/static/index.html`
- `web/package.json` (`3.0.0`)
- `docker-compose.yml` (`sentinel-core:3.0.0`, `sentinel-inference:3.0.0`) and `docker-compose.jetson.yml` (`sentinel-inference-jetson:3.0.0-jp61`)
- `Dockerfile`, `Dockerfile.inference`, and `Dockerfile.jetson` (`ARG SENTINEL_VERSION=3.0.0` OCI labels)
- Mandatory legal notices (`LICENSE`, `THIRD_PARTY_NOTICES.md`, `MANIFEST.in`)

---

## 2. Building Verified Distribution Artifacts

Build the Python wheel, source archive (`sdist`), sanitized deployment bundle tarball, and cryptographic `SHA256SUMS` manifest in one command:

```bash
# Recompile the SPA first if frontend/ changed:
(cd frontend && npm ci && npm run build)

# Package wheel, sdist, sentinel-deploy-3.0.0.tar.gz, and SHA256SUMS:
python scripts/package_release.py --out-dir dist/release-3.0.0
(cd dist/release-3.0.0 && sha256sum -c sentinel-3.0.0-SHA256SUMS)
```

Contents produced:

| Artifact | Purpose |
|---|---|
| `sentinel-3.0.0-py3-none-any.whl` | Installable Python 3.12+ package exposing `sentinelctl`, migrations, and compiled `sentinel/web/static` SPA assets |
| `sentinel-3.0.0.tar.gz` | Complete source distribution matching `MANIFEST.in` (excluding `.env`, private keys, local DBs, and test artifacts) |
| `sentinel-deploy-3.0.0.tar.gz` | Curated host-deployment tarball (`docker-compose*.yml`, Dockerfiles, hash-pinned `requirements-*.lock`, `nginx/sentinel.conf`, `systemd/`, `scripts/`, public `docs/`, `config/*.example`) |
| `sentinel-3.0.0-SHA256SUMS` | 64-hex SHA-256 checksums for every artifact above |

Use `--deploy-only` when producing only the container/ops tarball without invoking PEP 517 Python builds.

---

## 3. Container Image & Air-Gapped Transfer Workflow

Production containers keep dependencies pinned by SHA-256 hash (`--require-hashes`) and carry standard OCI metadata (`org.opencontainers.image.*`):

```bash
# Linux x86_64 + NVIDIA CUDA 13.0 host:
docker compose build

# NVIDIA Jetson Orin (JetPack 6.1 / arm64):
docker compose -f docker-compose.yml -f docker-compose.jetson.yml build
```

For air-gapped or multi-site appliance rollouts:

1. Build `sentinel-core:3.0.0` and `sentinel-inference:3.0.0` (or `sentinel-inference-jetson:3.0.0-jp61`) and export via `docker save` alongside `sentinel-deploy-3.0.0.tar.gz`.
2. Pre-stage verified model weights (`scripts/download_models.py --recommended --camera-count <N> --apply`, `--face`, `--pose`, optional `--build-engine --precision fp16 --workspace-mb 2048` on the exact target GPU/Jetson hardware). Runtime containers **never** contact the internet to fetch weights.
3. On each target host, configure unique `.env` / `config/sentinel.yaml` secrets, TLS certificates under `nginx/ssl/`, initialize the database with an explicit tenant owner (`python scripts/init_db.py --role owner --no-platform-admin --password-stdin`), and verify `/etc/machine-id` licensing via `GET /api/system/info`.

---

## 4. Python Package / CLI Installation

For workstation or systemd deployments running Python 3.12+:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install sentinel-3.0.0-py3-none-any.whl
sentinelctl version
sentinelctl doctor
```

On NVIDIA GPU inference nodes, install the hash-pinned CUDA 13.0 lockfile explicitly rather than unresolved PyPI wheels:

```bash
pip install --require-hashes --no-deps \
  --extra-index-url https://download.pytorch.org/whl/cu130 \
  -r requirements-inference-amd64.lock
```

---

## 5. Mandatory Commercial Distribution Gate

Before public commercial redistribution:

1. **Model & dataset provenance sign-off:** Record counsel sign-off (or execute clean-room model replacement) in [legal/MODEL_PROVENANCE.md](legal/MODEL_PROVENANCE.md). Until signed off, `GET /api/patterns/status` reports `provenance: "pending_signoff"`.
2. **AGPL-3.0 compliance:** Preserve [LICENSE](../LICENSE) (`AGPL-3.0-or-later`) and [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) in every distributed archive or appliance image.
3. **Host verification:** Run the [Release Checklist](RELEASE_CHECKLIST.md) and confirm `sentinel/patterns` + `sentinel/faces` GPU parity on target hardware (`SENTINEL_REQUIRE_REAL_MODEL=1 pytest -m real_model --noconftest`).
