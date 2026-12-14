# Sentinel by Horizon

Sentinel is a local-first camera analytics application for Windows and Linux
workstations and ARM64 NVIDIA Jetson edge devices. It provides authenticated
camera management, live preview, shared-model inference, event clips, alerts,
analytics, operational health, and optional notification integrations.

Current release: **2.4.0**

## Supported deployment profiles

| Profile | Architecture | Inference path | Intended use |
|---|---|---|---|
| Linux server with NVIDIA GPU | x86-64 | Locked CUDA 13 container (driver 580+) | Production and live demos |
| Windows workstation with NVIDIA GPU | x86-64 | Native PyTorch/CUDA | Development |
| Jetson Orin | ARM64 | JetPack 6.1 NVIDIA container | Production edge acceleration |

Inference never runs on the CPU. Without a usable NVIDIA GPU the inference
service stays stopped and readiness reports `gpu_unavailable`; the dashboard,
recorded footage, and administration keep working.

The API and workers use an approximately 89 MB core image. The CUDA inference
image is several GB (PyTorch and the CUDA runtime libraries) and loads one model
for all enabled cameras.
Actual camera capacity depends on source resolution, decoding cost, model,
precision, thermal mode, and available memory; validate the intended camera mix
on its target device. Efficiency, Balanced, and Detail modes adjust sampling
while thermal protection retains final control.

## Run locally on Windows

Prerequisites: Python 3.12 or newer, Node.js 20 or newer, and Redis. A camera
must be allowed under Windows **Settings > Privacy & security > Camera**.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-core.txt -r requirements-inference.txt
cd frontend
npm ci
npm run build
cd ..
```

Set writable local paths:

```powershell
$data = (Resolve-Path .\.sentinel-data).Path
$env:SENTINEL_DATABASE__URL = "sqlite+aiosqlite:///$($data.Replace('\','/'))/analytics/sentinel.db"
$env:SENTINEL_STORAGE__MODELS_DIR = "$data\models"
$env:SENTINEL_STORAGE__CLIPS_DIR = "$data\clips"
$env:SENTINEL_STORAGE__LOGS_DIR = "$data\logs"
$env:SENTINEL_STORAGE__BACKUPS_DIR = "$data\backups"
$env:SENTINEL_STORAGE__EXPORTS_DIR = "$data\exports"
$env:SENTINEL_SECURITY__SECRET_DIR = "$data\secrets"
$env:SENTINEL_ENVIRONMENT = "development"
```

Provision the hardware recommendation explicitly, create an administrator,
then run the API:

```powershell
.\.venv\Scripts\python.exe scripts\download_models.py --recommended --camera-count 1 --apply
.\.venv\Scripts\python.exe scripts\init_db.py
.\.venv\Scripts\python.exe scripts\start_api.py
```

Provisioning creates both `.sha256` and `.provenance.json` sidecars. Runtime
inference is offline-only and refuses an artifact whose checksum, origin record,
or filename does not match.

Open `http://127.0.0.1:8000`. Start Redis, a transient Redis for live video
(`redis-server --port 6380 --appendonly no --save ""`), and
`scripts\run_all_pipelines.py` in separate terminals when running live
inference.

After signing in as a platform administrator, **Settings > System** shows the
same recommendation and can install it with one click. The recommendation
uses detected accelerator memory, architecture, system memory, and enabled
camera count; it does not imply that a general detector supplies specialist
ALPR, face, weapon, fire, checkout, parking, or queue models.

## Add a laptop or USB camera

Open **Settings > Cameras > Scan for cameras**. Sentinel probes native Windows
DirectShow indices or Linux video devices, reports working resolution and FPS,
and fills the add-camera form. Close Teams, Zoom, Windows Camera, or any other
process that may hold the device before scanning.

Windows Hello may use a separate infrared sensor that ordinary applications
cannot open as a color webcam. Select the color camera returned by the scan.
Phone-camera handoff is controlled by Windows; disable the phone device in
Windows camera settings if it is being selected instead of the integrated
camera.

After adding the camera, keep the commissioning card open until Broker,
Capture, and Live View are ready. This card reads inference-owned status and
does not compete with inference for the webcam.

## Container deployment

Copy `config/sentinel.yaml.example` to a site-specific file, supply TLS
certificate and key files under `nginx/ssl`, and set secrets out of source
control.

```bash
SENTINEL_CONFIG_FILE=./config/sentinel.yaml docker compose build
docker compose run --rm -T api python scripts/init_db.py --password-stdin
docker compose up -d
```

For JetPack 6.1 on ARM64:

```bash
docker compose -f docker-compose.yml -f docker-compose.jetson.yml build
docker compose -f docker-compose.yml -f docker-compose.jetson.yml up -d
```

See [Quick Start](docs/QUICK_START_GUIDE.md),
[Knowledge Base](docs/knowledge-base/README.md),
[ARM64 and Jetson deployment](docs/ARM64_JETSON_DEPLOYMENT.md),
[Edge Operations](docs/EDGE_OPERATIONS.md),
[Evidence Integrity](docs/EVIDENCE_INTEGRITY.md),
[Outbound Data](docs/OUTBOUND_DATA.md),
[Technical Reference](docs/TECHNICAL_REFERENCE.md),
[Security](docs/SECURITY.md), and
[Troubleshooting](docs/TROUBLESHOOTING_RUNBOOK.md).

Signed-in users can open the complete searchable guide at
`/knowledge-base`; its literal **Knowledge Base** link appears directly below
**Settings** in the dashboard's System navigation.

## License

This repository is distributed under AGPL-3.0-or-later to remain compatible
with the default Ultralytics runtime and model weights. Closed-source or
otherwise incompatible commercial distribution requires separately documented
compatible commercial rights. See [LICENSE](LICENSE) and
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Engineering checks

```powershell
.\.venv\Scripts\python.exe -m ruff check sentinel scripts tests
.\.venv\Scripts\python.exe -m pytest -q
cd frontend; npm run lint; npm run test:run; npm run build; npm audit
cd ..\web; npm run lint; npm test; npm run build; npm audit
```

Release changes are recorded in [CHANGELOG.md](CHANGELOG.md) and
`docs/releases/`. Review findings are immutable snapshots in
`sentinel/reviews/`.
