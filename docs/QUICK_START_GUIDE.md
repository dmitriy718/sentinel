# Sentinel 3.0 Quick Start Guide

This guide walks through an end-to-end Sentinel 3.0 deployment: installing the GPU stack, activating a host-bound license, connecting cameras via the First-Run Camera Wizard (direct RTSP/ONVIF, local USB, or a networked PC running `camera_bridge.py`), configuring site jurisdiction compliance gates, setting up consented face recognition, and running a 7-day Early Warning shadow pilot.

---

## 1. Fresh install and model provisioning

### Prerequisites
- **Hardware:** An x86-64 Linux server with an NVIDIA GPU (NVIDIA driver `580+` and NVIDIA Container Toolkit) or an ARM64 NVIDIA Jetson Orin running JetPack `6.1` (see [ARM64 & Jetson Deployment](ARM64_JETSON_DEPLOYMENT.md)). **Sentinel never runs AI inference on the CPU.**
- **Docker:** Docker Engine `26+` (required for read-only footage volume subpaths) and Docker Compose v2. By default, Docker manages persistent data inside the named volume `sentinel_sentinel-data` (`SENTINEL_DATA_VOLUME`). If you mount a dedicated NVMe SSD at `/mnt/sentinel-data`, bind-back the named volume once before `docker compose up data-init` (`docker volume create --driver local --opt type=none --opt o=bind --opt device=/mnt/sentinel-data --label com.docker.compose.project=sentinel --label com.docker.compose.volume=sentinel-data sentinel_sentinel-data`).
- **TLS:** Place `sentinel.crt` and `sentinel.key` in `nginx/ssl/` (or bootstrap a self-signed appliance certificate below before starting Nginx).

### Build, bootstrap, and provision offline models

```bash
cp -n config/sentinel.yaml.example config/sentinel.yaml

# Bootstrap a local TLS certificate if you do not have an enterprise cert yet:
install -d -m 0700 nginx/ssl
if [ ! -s nginx/ssl/sentinel.crt ] || [ ! -s nginx/ssl/sentinel.key ]; then
  openssl req -x509 -nodes -days 825 -newkey rsa:3072 \
    -keyout nginx/ssl/sentinel.key \
    -out nginx/ssl/sentinel.crt \
    -subj "/O=Sentinel/CN=sentinel.local" \
    -addext "subjectAltName=DNS:sentinel.local,DNS:localhost,IP:127.0.0.1"
  chmod 0600 nginx/ssl/sentinel.key
fi

docker compose build
docker compose up data-init

# Create the initial system administrator without putting the password in argv or shell history:
read -rsp "Bootstrap administrator password: " SENTINEL_BOOTSTRAP_PASSWORD && echo
printf '%s' "$SENTINEL_BOOTSTRAP_PASSWORD" | \
  docker compose run --rm --no-deps -T api python scripts/init_db.py --password-stdin
unset SENTINEL_BOOTSTRAP_PASSWORD
```

Bootstrap passwords must be 12–72 UTF-8 bytes containing uppercase, lowercase, a digit, and a symbol, with no whitespace.

 Sentinel never downloads models implicitly at startup. Provision the hardware-recommended YOLO detector, the pinned face models (`YuNet` + `SFace`), and the pinned Early Warning pose model (`RTMPose-t`) into `/mnt/sentinel-data/models` before starting `inference` and `faces` (`--no-deps` runs the download job directly without starting `redis` or `api` prematurely):

```bash
docker compose run --rm --no-deps inference python scripts/download_models.py --recommended --camera-count 2 --apply
docker compose run --rm --no-deps inference python scripts/download_models.py --face
docker compose run --rm --no-deps inference python scripts/download_models.py --pose
```

> **Air-gapped sites:** Copy the verified model files along with their `.sha256` and `.provenance.json` sidecars into `/mnt/sentinel-data/models/` (`face/` and `pose/` subdirectories for ONNX artifacts). Runtime loaders verify code-pinned byte sizes and SHA-256 digests offline.

Start the stack:

```bash
docker compose up -d
docker compose ps
```

Open `https://<appliance-ip>:8443`, sign in as `admin@sentinel.com` (or the email passed to `init_db.py`), and complete the mandatory first-login password rotation. For customer deployments, create or promote at least two **Tenant Owner** (`role="owner"`) accounts so dual-owner footage and biometric approvals operate with two independent owners.

---

## 2. Per-host `/etc/machine-id` licensing

In production (`SENTINEL_ENVIRONMENT=production`), Sentinel validates an Ed25519-signed license at `/opt/sentinel/config/license.key` (`./config/license.key` on the host) against `/opt/sentinel/config/keys/license_verify.pub`.

### Why container rebuilds never break your license
`docker-compose.yml` mounts the host's `/etc/machine-id` read-only at `/host/machine-id:ro` and sets `SENTINEL_HOST_MACHINE_ID_FILE=/host/machine-id`. `sentinel.license.get_device_id()` hashes `sentinel-device:<host_machine_id>` to derive a stable 16-character uppercase hex **Device ID** that survives container upgrades and recreations.

1. Read the appliance's Device ID from **Settings > System** (`GET /api/system/license`) or from the CLI:

   ```bash
   docker compose exec -T api python -c "from sentinel.license import get_device_id; print(get_device_id())"
   ```

2. On your offline licensing machine (where `license_sign.key` is stored), issue the license:

   ```bash
   python scripts/generate_license.py \
     --customer "Acme Logistics" \
     --device-id 0123456789ABCDEF \
     --expiry 2027-12-31 \
     --cameras 4 \
     --output license.key
   ```

3. Copy `license_verify.pub` to `./config/keys/license_verify.pub` and `license.key` to `./config/license.key` on the Sentinel host. Confirm **Settings > System** shows `License valid` and your licensed `max_cameras` count.

---

## 3. First-Run Camera Wizard (`/setup`)

On first sign-in as a tenant owner (or at `/setup` via `/api/onboarding`), Sentinel launches the guided setup wizard. Choose how your cameras connect:

### Option A: Direct networked IP cameras (ONVIF / RTSP)
1. Choose **Networked > IP / ONVIF camera**.
2. Scan the local subnet via ONVIF discovery or paste the camera's `rtsp://` URL and credentials.
3. Sentinel validates the stream, encrypts the RTSP credentials at rest (`migration 007` camera source protection), and verifies the first live frame in the commissioning card.

### Option B: USB cameras on another computer (`camera_bridge.py`)
When USB webcams are plugged into a desktop or thin client near an entrance while Sentinel runs on a GPU server elsewhere on your LAN or Tailscale network (`100.64.0.0/10`):

1. In the wizard, choose **Networked > Cameras on another computer** and download `camera_bridge.py` (`GET /api/camera-bridge/script`).
2. On the Linux computer with the USB cameras (`ffmpeg` and Python 3.10+ required):

   ```bash
   python3 camera_bridge.py list                                   # verify V4L2 video capture nodes
   python3 camera_bridge.py run --api-bind 0.0.0.0:9997            # or: python3 camera_bridge.py install --api-bind 0.0.0.0:9997
   ```

   (`camera_bridge.py` binds MediaMTX's control API to `127.0.0.1:9997` by default; pass `--api-bind <lan-or-tailscale-ip>:9997` or `0.0.0.0:9997` on a private LAN/Tailscale host so Sentinel's wizard can query `/v3/paths/list`.)

   On first run, `camera_bridge.py` downloads MediaMTX `v1.22.1`, verifies its pinned SHA-256 digest, generates random credentials in `~/.config/sentinel-bridge/bridge.json` (`0600`), and prints the bridge IP address, username (`sentinel`), and password (`python3 camera_bridge.py show` reprints them anytime).
3. Enter the address, `sentinel`, and password in the wizard and click **Find cameras** (`POST /api/camera-bridge/discover`). Select the discovered `cam1`, `cam2`, … streams to add them (`POST /api/camera-bridge/add`). See [Camera Bridge](CAMERA_BRIDGE.md) for firewall and tuning details.

### Option C: Direct USB camera plugged into the Sentinel host
Pass the V4L2 device node into `api` and `inference` using `docker-compose.camera.yml`:

```bash
SENTINEL_VIDEO_DEVICE=/dev/video0 \
  docker compose -f docker-compose.yml -f docker-compose.camera.yml up -d
```

Then open **Settings > Cameras > Scan for cameras** and add the detected device.

### Verify AI Vision Live View
Open **Live View**. You should see smooth source-rate video over `/ws/live/{camera_id}`, the top-left `AI VISION ● LIVE` HUD (defaulting to calm **Guard** mode), lock-on person reticles, and real-time detector/tracker lines streaming in the right-hand **Model Trace** panel.

---

## 4. Site jurisdiction onboarding

Both Face Recognition and Early Warning fail closed until the site's legal jurisdiction and each camera's audience are declared.

1. Open **People > Onboarding** (or `PUT /api/faces/onboarding/site` as a tenant **Owner**) and set:
   - **Site name**, **Country** (ISO-2, e.g., `US`, `DE`, `GB`), **State / Region** (required for US sites, e.g., `TX`, `IL`, `NY`, `CA`), and **Site type** (`retail`, `warehouse`, `office`, `k12_school`, `consented_facility`, `other`).
2. Assign each camera's **Audience** (`PATCH /api/faces/cameras/{id}`):
   - `public_facing` — entrances, retail floors, parking lots (face recognition stays closed and produces **zero crops**).
   - `employee_only` — back-of-house or staff-only areas (gated by employee-monitoring notice laws in configured states such as `CT`, `NY`, `DE`, `CA`).
   - `consented_population` — access-controlled areas where every person entering has signed a biometric release (and no public window/doorway is unmasked).
   - `residential` — private residential spaces (auto-enrollment prohibited).
3. Review and acknowledge the current **Biometric Policy** (`POST /api/faces/onboarding/acknowledge`). Whenever policy terms change, the SHA-256 hash updates and requires fresh owner acknowledgement.

> **EU / EEA / UK sites:** Enabling any Early Warning pattern or calibration feature sampling requires an owner to upload the site's completed PDF Data Protection Impact Assessment (`POST /api/patterns/sites/{site_id}/dpia`, `<= 10 MB`). Confrontation patterns (`rapid_approach`, `contact_impulse`, `multi_person_rapid_movement`) are permanently disabled at EU/EEA/UK workplace, school, and unclassified sites.

---

## 5. Consented face recognition setup

See [Face Recognition & Privacy](FACE_RECOGNITION_AND_PRIVACY.md) for complete legal and privacy governance.

1. **Verify GPU service health:** Check **Settings > System** (Readiness Center `faces` check) or `GET /api/faces/status` to confirm `ready: true` and `service: "ready"` (`SFace` running on ONNX Runtime CUDA EP).
2. **Populate the Signed Release Roster:** Under **People -> Release Roster** (`POST /api/faces/releases`), record each participant's signed release (`signer_name`, `signed_at`, `term_end` `<= 3` years, `release_doc_sha256`, `covers_auto_enrollment`, optional `covers_suppression`, and `parental_release` if `is_minor` is true).
3. **Enable a consented camera:** Enable `face_recognition_enabled` on your `consented_population` camera. Widening biometric coverage creates a dual-control change request (`GET /api/footage/changes`); if your tenant has 2+ owners, a second owner approves it (`POST /api/footage/changes/{id}/approve`). Keep at least one `public_facing` camera closed as a zero-crop control if desired.
4. **Optional automatic enrollment (US consented sites only):** Submit `POST /api/faces/auto-enroll` with the owner attestation confirming signed releases and no unmasked public view, then complete dual-owner approval.
5. **Link provisional identities in People:** Newly auto-enrolled visitors appear as `Visitor N` (`auto-enrolled · unverified`, **provisional**) and expire automatically after **7 days** (re-sighting never extends this window). Link each provisional identity to its roster entry (`POST /api/faces/identities/{id}/link`) before renaming it. Identity names are shown only to `owner`/`admin` users in **Analyst** mode; **Guard** and **Cinematic** modes display `"Known"` / `"New"`.

---

## 6. Run a 7-day Early Warning shadow pilot

Before letting physical-event patterns page guards or staff on a new site, run a **7-day shadow pilot** to validate camera angles, exclusion zones, and site noise without generating live alerts. See [Early Warning: Physical Events](EARLY_WARNING.md) for full details.

1. **Verify the pose engine:** Check `GET /api/patterns/status` (or open `/early-warning`) to confirm `inference.running: true`, `provider: "CUDAExecutionProvider"`, and `breaker.state: "closed"`.
2. **Acknowledge notices if required:** If a US camera has audience `employee_only` in a notice state (`CT`, `NY`, `DE`, `CA`), have a tenant owner acknowledge the employee-monitoring notice (`POST /api/patterns/cameras/{id}/notice-ack`) after delivering written notice to staff.
3. **Draw exclusion zones first:** In the camera zone editor, add `pattern_exclusion` polygons over benches, beds, break-room couches (for `person_down`), or gym/sport/play areas (for `contact_impulse` and `multi_person_rapid_movement`) so expected movement is not scored.
4. **Enable Shadow Mode (`shadow: true`):** On `/early-warning`, enable Early Warning on your pilot cameras with **Shadow mode** switched **ON** (`PUT /api/patterns/cameras/{id}/settings` with `{"enabled": true, "shadow": true}`). In shadow mode:
   - `PatternStage` runs `InteractionGate`, `BurstScheduler`, and `RTMPose-t` on the GPU and records `PatternEvent` rows (`shadow=true`, capped at 60/camera-hour) plus review clips (`pattern_event_clips`, 30-day max retention).
   - **Zero `Alert` rows and zero outbound notifications** are created, and `viewer` accounts cannot see shadow events or live risk meters.
5. **Customize site SOP playbooks:** Edit the plain-text response instructions for each stage (`early_warning`, `alert`, `critical`, `welfare`) under **Early Warning > SOPs** (`PUT /api/patterns/sites/{site_id}/sop`). Every SOP card displays the permanent reminder: *"No action is taken against an individual on this alert alone."*
6. **Review and label for 7 days:** Have `owner` or `admin` reviewers watch daily shadow event clips on `/early-warning` and record structured feedback (`true_escalated`, `true_resolved`, `false_benign`, or `unsure` plus a reason code such as `play`, `hug`, `sport`, `staff`, `dance`, `person_ok`, or `exclusion_zone_missed`).
7. **Calibrate and go live:**
   - Check **Early Warning > Calibration** (`GET /api/patterns/calibration`) for per-camera precision, noisy-camera flags (`precision < 30%` over 7 days), and Poisson alert-rate fairness across cameras.
   - Once a pattern accumulates at least **30 distinct labeled events** (`>= 10` confirmed positives), propose a site calibration (`POST /api/patterns/calibration/propose`) and have a tenant owner approve it (`POST /api/patterns/calibration/{id}/approve`).
   - Switch `shadow: false` on validated cameras to transition from shadow pilot to live Early Warning operations.
