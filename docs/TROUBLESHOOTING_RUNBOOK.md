# Sentinel 2.1 Troubleshooting Runbook

Use least-privilege diagnostics first. Do not paste passwords into a command
line, edit password hashes directly, disable authorization, or delete the
database to recover a site.

## First checks

Container installation:

```bash
docker compose ps
docker compose logs --tail=100 api inference worker watchdog redis
docker compose exec -T api python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/ready').read().decode())"
```

Native Windows installation:

```powershell
Get-NetTCPConnection -LocalPort 8000,6379 -State Listen -ErrorAction SilentlyContinue
Get-Process python,redis-server -ErrorAction SilentlyContinue
Invoke-RestMethod http://127.0.0.1:8000/api/ready
```

Record the timestamp, Sentinel version, hardware summary, service state, and
sanitized error. Never include tokens, passwords, camera credentials, secret
files, or full RTSP URLs in a support bundle.

## Camera not found

1. Close all other camera applications.
2. Confirm operating-system privacy permission for desktop applications.
3. Unplug/reconnect USB cameras and avoid an unpowered hub.
4. Run **Settings > Cameras > Scan for cameras** again.
5. Confirm the intended color camera is present in Device Manager or:

```bash
v4l2-ctl --list-devices
ls -l /dev/video*
```

On Windows, a linked phone can appear as a camera. Disable mobile-device camera
handoff in Windows if it is selected. Windows Hello IR is commonly a separate
sensor and may not be available as a normal webcam. A camera source held
exclusively by another application cannot be scanned reliably.

On Linux, make sure the Sentinel process is in the `video` group and the
container receives the intended device. Do not use permissive `chmod 777`.

## Camera appears but preview is blank

- Verify the camera is enabled and its source did not change after a reboot.
- Check inference logs for open/read retries.
- Test a lower resolution or FPS.
- Verify Redis is ready and has not reached its configured memory ceiling.
- Live frames come from `redis-transient`: check `docker compose ps
  redis-transient` (healthy) and `sentinel_transient_redis_up` on `/metrics`.
  Detection keeps working without it, but Live View shows "Live view
  unavailable" and setup previews stay blank.
- For RTSP, verify DNS, route, credentials, and codec outside Sentinel without
  exposing the URL in logs.

If only the browser fails, request a new preview/stream ticket and check browser
developer tools for 401, 403, codec, or TLS errors. Media routes require a valid
tenant-scoped authorization ticket.

## Live View is choppy, stuck, or shows a message

| What you see | Likely cause and action |
|---|---|
| "Viewer limit reached" (close 4429) | Four viewers already watch this camera, the server has twelve live views, or you have six open. Close a view; it retries in 15 s. Limits are `streaming.live_*`. |
| "Live view unavailable" | Main Redis is down (tickets are refused for live view) or redis-transient is down. Check both services. |
| "AI PAUSED – video only" | Video is fine but no detections arrive: inference restarting, thermal pause, or GPU unavailable. Check `/api/system/status`. |
| Low fps on a slow link | Expected: quality drops first (72 → 55 → 40), then fps (15 → 10 → 5). Check `sentinel_live_drops_total` and the browser's network panel. |
| Disconnects behind a proxy | The proxy must forward WebSocket upgrades on `/ws/` and the original `Host` (with port); a mismatched Origin is rejected with 4403. Add extra origins to `streaming.live_allowed_origins`. |
| Live view closes after sign-out or a role change | Intended: sessions are re-checked every 60 s and immediately on these changes. |

## Model is missing or rejected

Expected messages include “No model artifact is installed,” “checksum is
missing,” “provenance is missing,” or an integrity verification failure.

```bash
python scripts/download_models.py --model yolov8s
```

Use `--trust-existing` with `--source-url` only after independently verifying
the source of an already-present artifact. Never regenerate a checksum or
provenance record merely to silence an unexpected mismatch. Quarantine the
file and reprovision it.

TensorRT engine failures after moving an artifact between devices are expected:
engines depend on target GPU, TensorRT, CUDA, input shape, and precision.
Re-export and benchmark on the target Jetson.

## Inference is slow or memory constrained

Check:

- actual model and input size
- source resolution and codec
- camera count and capture retries
- CPU/GPU utilization, shared RAM, swap, disk, and temperature
- whether more than one inference process loaded the model

Actions, one at a time:

1. Reduce input size while preserving multiples of 32.
2. Reduce camera resolution or sampling FPS.
3. Use a smaller validated model.
4. Disable optional face or natural-language models.
5. Improve cooling or use the correct Jetson power mode.
6. Re-run a sustained workload test and record accuracy impact.

Do not hide resource exhaustion by removing container memory limits.

## Clips are absent or do not play

- Confirm the configured clips directory is writable by the Sentinel service.
- Check free disk and inode capacity.
- Check recorder logs for encode, writer, or callback errors.
- Confirm the alert belongs to the signed-in tenant.
- Install a trusted FFmpeg package if browser H.264 playback is required.

Without FFmpeg, Sentinel retains a valid MP4V clip. If FFmpeg fails after
creating a partial output, Sentinel discards the partial file and preserves the
raw clip.

## Login fails

- Use a complete email address such as `admin@sentinel.com`.
- Verify system time; token validation depends on accurate clocks.
- Wait for the bounded login lockout window after repeated failures.
- Confirm browser cookies/storage are permitted for the Sentinel origin.

Provisioning is idempotent and will not reset an existing password. Use the
supported administrator recovery process for that deployment. If no recovery
operator exists, restore a verified backup or escalate; do not run a direct
database password rewrite from a copied support snippet.

## API is live but not ready

`/api/health` proves the process is alive. `/api/ready` also checks required
dependencies. Inspect Redis and database accessibility, volume permissions,
migration logs, secret directory ownership, and production license state.

SQLite “database is locked” errors should be uncommon with WAL and the busy
timeout. Look for long transactions, duplicate processes using different
volume views, full disks, or network filesystems. SQLite must be on local
storage.

## Verify or restore a backup

Verification does not require stopping services:

```bash
python scripts/restore_backup.py /mnt/sentinel-data/backups/<timestamp>
```

If verification reports a checksum, manifest, member, size, or SQLite
integrity failure, do not restore that set or recreate its manifest. Preserve
it for investigation and select an older verified set.

For a restore, stop API, worker, inference, and watchdog together, retain a
separate copy of the current data volume, then run:

```bash
python scripts/restore_backup.py /path/to/verified/backup \
  --data-dir /mnt/sentinel-data --restore --confirm-services-stopped
```

The tool verifies the complete set before changing data, restores local key
files first, writes the database last, and records a pre-restore database copy
when one exists. It does not overwrite `sentinel.yaml`; compare the saved
configuration and apply intentional site changes manually. Restart services
and verify `/api/ready`, login, migrations, camera commissioning, and one
known evidence receipt.

## Notifications do not arrive

- Confirm the alert worker is healthy.
- Confirm Redis Streams consumer-group lag is decreasing.
- Test the configured channel from Settings.
- Verify credentials through the secret/configuration mechanism.
- Confirm egress DNS/TLS and provider status.
- Check per-user notification type preferences and quieting/deduplication.

Do not test by printing provider tokens. Rotate credentials if they enter logs.

## Safe escalation package

Include:

- Sentinel version and architecture
- redacted configuration keys (not values)
- `docker compose ps`
- a short, sanitized log window around the failure
- camera type, resolution, codec, and connection class
- reproduction steps and whether failure persists after a normal restart
- model filename and SHA-256, not the model itself

Exclude credentials, JWTs, license payloads, face images, customer video, and
database files unless an approved secure transfer and data-processing procedure
is in place.
