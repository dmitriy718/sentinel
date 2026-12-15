# Internal Customer Configuration Runbook (Sentinel 3.0)

Prefer the authenticated Sentinel web UI (`/setup`, Settings, People, Patterns, and Footage Changes) for all tenant-level changes so audit blocks and dual-owner quorums are recorded automatically. Use `config/sentinel.yaml` or Compose environment overrides only for host/infrastructure settings, and log **who changed what, UTC timestamp, ticket ID, previous value, new value, and verification output**.

## 1. Sensitive material handling

Never commit, log, echo on CLI arguments, or paste into tickets:

- `/mnt/sentinel-data/secrets/encryption.key` and `encryption.key.previous` (root device keys from which HKDF-SHA256 derives purpose-bound AES-256-GCM and HMAC keys for camera URIs, `face-crop-v1`, `face-embedding-v1`, `face-media-v1`, `face-event-v1`, `pattern-event-v1`, and `audit-subject-v1`)
- `/mnt/sentinel-data/redis-secrets/redis.password` and `redis-transient.password` (`0440`, `10001:999`)
- `/opt/sentinel/config/license.key` and private Ed25519 signing keys (`license_sign.key` never leaves the offline Horizon licensing machine; appliances hold only `keys/license_verify.pub`)
- RTSP URLs containing embedded usernames/passwords, `~/.config/sentinel-bridge/bridge.json`, SMTP/Telegram/Twilio/webhook tokens, or bootstrap passwords

## 2. Tenant roles & initial provisioning

Bootstrap a **new** database installation once:

```bash
docker compose up data-init
docker compose run --rm --no-deps -T api python scripts/init_db.py --password-stdin < /run/secrets/bootstrap_pw
```

Re-running `init_db.py` will not overwrite an existing account password. Never rewrite password hashes or `role` columns directly in SQLite.

Understand the strict 3.0 role hierarchy before advising customers:

| Role | Capabilities & Restrictions |
|---|---|
| **`owner`** | Sole role permitted to request/approve/reject footage & coverage change requests (`/api/footage/changes`), upload DPIAs, acknowledge biometric/employee-notice policies, approve/rollback Early Warning site calibrations, view 30-day Face Recognition sightings (`/api/faces/sightings`), and export/wipe tenant privacy archives (`/api/privacy/*`). |
| **`admin`** | Configures non-coverage operational settings, labels Early Warning events, proposes calibrations, views enrolled People gallery (`owner`/`admin` audited), and may act as the second approver **only** for privacy-expanding face settings when a tenant has a single active owner. Cannot delete footage or approve coverage reductions. |
| **`viewer`** | Views live feeds (`Guard` / `Cinematic` HUD only; `Analyst` mode blocked), authorized non-shadow alerts, and clips. Cannot see Early Warning shadow-mode scores/events (`404`) or manage settings. |

## 3. Host-bound licensing (`SENTINEL_HOST_MACHINE_ID_FILE`)

1. Retrieve the appliance's 16-character hex `device_id` from `GET /api/system/info` (derived from `/etc/machine-id` mounted at `/host/machine-id:ro`).
2. Generate the signed `license.key` on the offline licensing machine (`scripts/generate_license.py`) specifying `customer_name`, `device_id`, `expiry_date`, `max_cameras`, and licensed `features`.
3. Install `config/license.key` (`0440` or `0644` inside read-only `./config`) and verify `config/keys/license_verify.pub` is present. Restart `api`, `inference`, and `worker`, then confirm `License valid` in `GET /api/system/info`.

## 4. Camera & Camera Bridge configuration

Guide customers through the **First-Run Camera Wizard** (`/setup`):

- **Direct IP / ONVIF cameras**: Validate static DHCP reservation or static IP, H.264 stream profile, TCP RTSP reachability from the `backend` container network, and measured resolution/FPS.
- **Direct USB / V4L2 cameras on the Sentinel GPU server**: Enable `docker-compose.camera.yml` (`SENTINEL_VIDEO_DEVICE=/dev/video0`) and use **Scan for cameras**.
- **USB cameras on a separate computer (`Camera Bridge`)**: Follow [`../CAMERA_BRIDGE.md`](../CAMERA_BRIDGE.md). Download `camera_bridge.py` from `/setup` (`GET /api/camera-bridge/script`), run `python3 camera_bridge.py list` and `python3 camera_bridge.py install --width 1280 --height 720 --fps 15` (plus `loginctl enable-linger`) on the camera workstation, open TCP `8554` and `9997` purely to the Sentinel GPU server's LAN/Tailscale IP, and discover/add the streams in `/setup` using username `sentinel` and `python3 camera_bridge.py show`.

## 5. Two-owner dual control (`/api/footage/changes`)

When a tenant has **2 or more active `owner` accounts**, requests that reduce evidence retention, delete footage, narrow camera coverage, change owners, or expand biometric capture return **`HTTP 202 Accepted`** (`status: "pending_approval"`) instead of mutating state immediately:

- **Quorum & TTL**: Requires `2` distinct active owners (`1` when the tenant has only `1` active owner, except for privacy-sensitive face actions below). Pending requests expire automatically after **72 hours** (`PENDING_REQUEST_TTL`). Any active owner can stop an unexecuted request immediately via `POST /api/footage/changes/{id}/reject`.
- **Mandatory 7-day cooling delays**:
  - `retention.decrease` (enforced 7-day minimum floor up to 365 days): waits **7 days** after quorum approval before `alert_worker` prunes clips, and only one retention decrease request may be open at a time.
  - `owner.remove`: executes immediately **only** if the owner being removed consents by approving; without their consent, remaining owners must reach quorum and wait **7 days** (during which any owner, including the target, can reject it, triggering a 7-day re-filing cooldown).
- **Coverage-gated inline actions**: Zone updates/deletes, camera profile updates/activations/applies/zone-replacements/deletes, profile schedules, hotkey switches, `detect_all.disable`, `motion.update_config`, and `camera.delete` replay atomically upon second-owner approval.
- **Privacy-expanding biometric actions (`privacy_sensitive=True`)**: `faces.auto_enroll.enable`, `faces.camera.audience` (reclassifying to `consented_population` or `employee_only`), and `faces.camera.enable`. Even on a **single-owner tenant**, one owner cannot activate these alone in one click: either an active `admin` must second the request, or the sole owner must re-confirm after a **24-hour cooling-off period**.

## 6. Face Recognition & Early Warning compliance configuration

Both 3.0 intelligence pipelines are **fail-closed** until site governance is configured:

- **Site & Face Recognition onboarding (`/people` / `/api/faces/onboarding`)**:
  1. Set site `country`, `region`, `city`, and `site_type`.
  2. Have the tenant `owner` review and acknowledge the current `BIOMETRIC_POLICY_TEXT` SHA-256 digest.
  3. Set each camera's `audience` truthfully (`public_facing` cameras never run live face capture; `consented_population` auto-enrollment is restricted to US sites with dual-control owner attestation and a daily cap `1..500`, default `50`).
- **Early Warning Physical Events (`/patterns` / `/api/patterns/*`)**:
  1. **US employee-notice states (`CT`, `NY`, `DE`, `CA`)**: `employee_only` cameras remain disabled until an `owner` records notice acknowledgement (`POST /api/patterns/cameras/{id}/notice-ack`).
  2. **EU / EEA / UK sites**: Default all patterns off; require an `owner`-uploaded PDF DPIA (`POST /api/patterns/sites/{id}/dpia`, `<= 10 MB`, `%PDF` validated) before enabling any pattern or 30-day scalar feature sampling; permanently block confrontation patterns (`rapid_approach`, `contact_impulse`, `multi_person_rapid_movement`) on workplace, education, or unclassified sites.
  3. **Commissioning best practice**: Enable **Shadow Mode** (`shadow: true`) first during site commissioning, draw `pattern_exclusion` polygons over areas with expected rapid/horizontal movement (gyms, benches, beds, play zones), customize plain-text stage SOPs (`PUT /api/patterns/sites/{id}/sop`, `<= 2048` chars above the permanent non-action footer), and collect labeled feedback before proposing Platt or IRLS site calibration (see [`../MODEL_RETRAINING_GUIDE.md`](../MODEL_RETRAINING_GUIDE.md)).

## 7. GPU performance tuning rules

Change only **one variable at a time** (`inference.model_name`, `precision`, `input_size`, camera FPS/resolution, `patterns.pose_budget_per_s`, `patterns.max_burst_cameras`, or `faces.enabled` / `patterns.enabled`) and measure p95 loop latency, VRAM, and GPU temperature on the actual customer host. TensorRT `.engine` files are tied to the exact GPU SM architecture, TensorRT/CUDA version, and input shape—never copy an `.engine` file between different machines.
