# Sentinel 4.5 Troubleshooting & Operator Recovery Runbook

> **Runbook Version:** `4.5.0` · **Applies to:** Sentinel 4.5.x (SQLite WAL & PostgreSQL 17 HA)  
> **Ground rules:** Use least-privilege, read-only diagnostics first. Never pass passwords, JWTs, or Redis secrets on a command line, never weaken auth, tenant, or compliance gates to test a camera, and never delete `sentinel.db` or mutate `merkle_audit_blocks` to recover an appliance.

---

## 1. First checks & operational snapshots

Container deployment health:

```bash
docker compose ps
docker compose logs --tail=100 api inference faces worker watchdog redis redis-transient
docker compose exec -T api python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/ready', timeout=3).read().decode())"
```

Authenticated operational snapshots (replace `$TOKEN` with a valid owner/admin bearer token; host-level GPU ledger and `/metrics` require `is_platform_admin`):

```bash
curl -sk -H "Authorization: Bearer $TOKEN" https://127.0.0.1:8443/api/system/readiness | python3 -m json.tool
curl -sk -H "Authorization: Bearer $TOKEN" https://127.0.0.1:8443/api/system/capabilities | python3 -m json.tool
curl -sk -H "Authorization: Bearer $TOKEN" https://127.0.0.1:8443/api/faces/status | python3 -m json.tool
curl -sk -H "Authorization: Bearer $TOKEN" https://127.0.0.1:8443/api/faces/auto-enroll/diagnostics | python3 -m json.tool
curl -sk -H "Authorization: Bearer $TOKEN" https://127.0.0.1:8443/api/patterns/status | python3 -m json.tool
curl -sk -H "Authorization: Bearer $TOKEN" https://127.0.0.1:8443/api/system/continuity | python3 -m json.tool
```

Or download a sanitized ZIP diagnostic package (contains `readiness.json`, `continuity.json`, `outbound-map.json`, `safe-config.json`, and `hardware.json` — zero secrets, biometrics, or footage) from **Settings > System > Support bundle** (`GET /api/system/support-bundle`).

---

## 2. Startup validation refusal (`startup_validation` fatal errors / `/api/ready` 503)

### Observed failure signatures
- `GET /api/ready` returns **HTTP 503** with `{"status": "degraded", "startup_validation": {"ok": false, "error_count": N, "findings": [...]}}`.
- In `SENTINEL_ENV=production`, the `api` container refuses to accept traffic (or exits during lifespan startup) after logging fatal `startup_validation` findings.
- `RedisConfig._url_with_password` raises `RuntimeError` on startup when `SENTINEL_REDIS__PASSWORD_FILE` or `SENTINEL_REDIS__TRANSIENT_PASSWORD_FILE` is configured in production but missing/unreadable.

### Diagnostic commands

```bash
# Inspect live readiness payload (works without auth)
docker compose exec -T api python -c "
import urllib.request, urllib.error, json
try:
    body = urllib.request.urlopen('http://127.0.0.1:8000/api/ready', timeout=3).read().decode()
except urllib.error.HTTPError as e:
    body = e.read().decode()
print(json.dumps(json.loads(body), indent=2))
"

# Run startup validation offline against the container's active configuration
docker compose run --rm --no-deps api python -c "
import json
from sentinel.config import load_config
from sentinel.startup_validation import validate_startup_config
report = validate_startup_config(load_config(), role='api')
print(json.dumps(report.summary_dict(), indent=2))
"
```

### Recovery procedures by finding code

| Finding `code` | Cause | Verified recovery procedure |
|---|---|---|
| `PROD_DEBUG_ENABLED` | `debug: true` set in `production` | Set `SENTINEL_DEBUG=false` (or `debug: false` in `sentinel.yaml`) and restart `api`. |
| `CPU_INFERENCE_FORBIDDEN` | `inference.hardware_acceleration` set to `'cpu'` | Set `inference.hardware_acceleration: "auto"` (GPU-only invariant) and restart `inference` and `api`. |
| `RETENTION_DAYS_OUT_OF_BOUNDS` | Retention configured below `7` days or above policy ceiling | Restore `storage.retention_days` within `[7, 365]` (reductions on live systems require dual-owner approval). |
| `WHEP_WITHOUT_NVENC` / `WHEP_ICE_SERVERS_EMPTY` | `streaming.whep_enabled=true` without `live_nvenc_enabled=true` or ICE config | Either disable `streaming.whep_enabled=false` or enable `streaming.live_nvenc_enabled=true` and configure `streaming.whep_ice_servers`. |
| `PROD_WILDCARD_CORS` / `PROD_INSECURE_CORS_ORIGIN` | `*` or plain `http://` origin in `streaming.live_allowed_origins` / `SENTINEL_CORS_ALLOWED_ORIGINS` | Replace with explicit `https://<hostname>:8443` origins. |
| `DATABASE_WEAK_OR_MISSING_PASSWORD` | Placeholder or empty password on networked PostgreSQL URL | Inject a strong secret via `SENTINEL_DATABASE__PASSWORD_FILE` (`0440`, readable by UID `10001`), never a default placeholder. |
| `SECRET_DIR_NOT_WRITABLE` | `/mnt/sentinel-data/secrets` owned by root or mounted read-only | Re-run `docker compose up data-init` or fix ownership to `10001:10001` (`chmod 0700 /mnt/sentinel-data/secrets`). |
| `DETECTOR_MODEL_NOT_PROVISIONED` / `FACE_MODELS_NOT_PROVISIONED` / `POSE_MODEL_NOT_PROVISIONED` | Required pinned model weights or `.sha256`/`.provenance.json` missing | Provision explicitly offline: `docker compose run --rm --no-deps inference python scripts/download_models.py --face --pose`. |

After remediating, confirm `GET /api/ready` returns **HTTP 200** with `startup_validation.ok == true` and `error_count == 0`.

---

## 3. Database migration & credential repair (`006` incident backfill, `007` camera URI encryption)

### Observed failure signatures
- **Migration `006` (`incident_alerts` backfill):** Legacy incidents appear with empty linked alert lists after upgrading from pre-`006` SQLite or PostgreSQL databases, or logs show malformed JSON in `incidents.alert_ids` / `alerts`.
- **Migration `007` (camera URI encryption):** `cameras.source_uri` still contains plaintext `rtsp://user:pass@host` (missing the `enc:v1:` prefix), or inference fails with `InvalidToken` decrypting camera credentials after a key mismatch.
- **Post-`012` `pending_vacuum`:** Readiness Center reports `"pending vacuum"` for more than 2 hours (`'vacuum_after_012'` still in `maintenance_flags`).

### Step-by-step diagnostic & repair procedure

1. **Always take a verified backup before touching database state:**

   ```bash
   docker compose stop api worker inference faces watchdog
   cp -a /mnt/sentinel-data/analytics/sentinel.db /mnt/sentinel-data/analytics/sentinel.db.pre-repair.$(date -u +%Y%m%dT%H%M%SZ)
   ```

2. **Inspect applied migrations and unprotected camera URIs (never print raw URIs or passwords):**

   ```bash
   docker compose run --rm --no-deps api python -c "
   import asyncio
   from sqlalchemy import text
   from sentinel.config import load_config
   from sentinel.models.base import get_engine
   from sentinel.utils.camera_source import is_camera_uri_protected

   async def audit():
       engine = get_engine(load_config().database.url)
       async with engine.connect() as conn:
           migs = (await conn.execute(text('SELECT version, applied_at FROM schema_migrations ORDER BY version'))).fetchall()
           print('Applied migrations:', [m[0] for m in migs])
           cams = (await conn.execute(text('SELECT id, tenant_id, source_type, source_uri FROM cameras WHERE deleted_at IS NULL'))).fetchall()
           unprotected = [
               (cid, tid)
               for cid, tid, stype, uri in cams
               if uri and (stype or '').lower() == 'rtsp' and not is_camera_uri_protected(uri, stype)
           ]
           print('Unprotected RTSP camera IDs (id, tenant_id):', unprotected)
           inc_rows = (await conn.execute(text('SELECT COUNT(*) FROM incident_alerts'))).scalar()
           print('incident_alerts link rows:', inc_rows)

   asyncio.run(audit())
   "
   ```

3. **Repair unresolved plaintext `007` camera URIs cleanly using the active device key:**

   ```bash
   docker compose run --rm --no-deps api python -c "
   import asyncio
   from sqlalchemy import text
   from sentinel.config import load_config
   from sentinel.models.base import get_engine
   from sentinel.utils.camera_source import is_camera_uri_protected, protect_camera_uri, camera_source_fingerprint

   async def repair_007():
       engine = get_engine(load_config().database.url)
       repaired = 0
       async with engine.begin() as conn:
           cams = (await conn.execute(text('SELECT id, source_type, source_uri FROM cameras'))).fetchall()
           for cid, stype, uri in cams:
               if uri and (stype or '').lower() == 'rtsp' and not is_camera_uri_protected(uri, stype):
                   enc = protect_camera_uri(uri, stype)
                   fp = camera_source_fingerprint(uri, stype)
                   await conn.execute(
                       text('UPDATE cameras SET source_uri = :enc, source_fingerprint = :fp WHERE id = :cid'),
                       {'enc': enc, 'fp': fp, 'cid': cid},
                   )
                   repaired += 1
       print(f'Encrypted {repaired} unprotected camera URI row(s).')

   asyncio.run(repair_007())
   "
   ```

4. **Repair `006` incident-to-alert join links (tenant-checked, idempotent):**
   - Inspect any legacy incident rows whose JSON `alert_ids` column contains non-empty IDs missing from `incident_alerts`.
   - Re-insert only pairs where `alert.tenant_id == incident.tenant_id` (`INSERT OR IGNORE` / `ON CONFLICT DO NOTHING`) and log any malformed JSON row IDs for manual review instead of silently discarding them.

5. **Clear stalled `vacuum_after_012`:**
   - Check `docker compose logs worker | grep -i vacuum`.
   - If you see `"Deferred VACUUM postponed: less than 2x the database size is free"`, free disk space on `/mnt/sentinel-data` until free space exceeds **`2×` the size of `sentinel.db`**. The worker executes `PRAGMA secure_delete=ON; VACUUM; PRAGMA wal_checkpoint(TRUNCATE)` automatically on its next hourly tick.

6. **Restart services and verify:**

   ```bash
   docker compose up -d
   docker compose exec -T api python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/ready', timeout=3).read().decode())"
   ```

---

## 4. Cleanup outbox / biometric purge failures & dead-letter replay

### Observed failure signatures
- Dual-owner `camera.purge`, `faces.identity.erase`, biometric retention sweep, or tenant wipe logs file-unlink or Redis-purge errors in `docker compose logs worker` or `api`.
- A `FootageChangeRequest` remains stuck in `EXECUTING` or `APPROVED` past its scheduled execution time, or encrypted face crops / clips remain on disk after the DB rows were purged.
- `cleanup_outbox_items` (when active) reports rows in `failed` or `dead_letter` state with a non-empty `last_error`.

### Diagnostic commands

```bash
# Inspect pending, executing, or failed footage governance requests
docker compose exec -T api python -c "
import asyncio
from sqlalchemy import text
from sentinel.config import load_config
from sentinel.models.base import get_engine

async def check():
    engine = get_engine(load_config().database.url)
    async with engine.connect() as conn:
        rows = (await conn.execute(text(
            'SELECT id, tenant_id, action, status, created_at, execute_after, executed_at '
            'FROM footage_change_requests ORDER BY id DESC LIMIT 20'
        ))).fetchall()
        for r in rows:
            print(dict(r._mapping))

asyncio.run(check())
"

# Inspect worker logs for purge / cleanup / outbox failures
docker compose logs --tail=200 worker | grep -iE 'purge|erase|cleanup|outbox|dead_letter|footage_change'
```

### Recovery & dead-letter replay procedure

1. **Verify filesystem permissions & mount modes first:**
   - Remember: `api` intentionally mounts `/mnt/sentinel-data/clips` and `/mnt/sentinel-data/timelapses` **read-only**. Only `worker` and `inference` delete clip files. Never change `api`'s clip mount to `:rw`.
   - Confirm `worker` is running (`docker compose ps worker`) and owns `/mnt/sentinel-data/clips` and `/mnt/sentinel-data/faces` as UID `10001`.
2. **Resolve the underlying cause before replaying:**
   - Transient disk/NFS error, read-only filesystem remount, or `redis` / `redis-transient` outage must be resolved first.
3. **Replay failed cleanup / due footage-change actions through the worker executor (never ad-hoc `rm -rf`):**

   ```bash
   docker compose exec -T worker python -c "
   import asyncio
   from sqlalchemy.ext.asyncio import async_sessionmaker
   from sentinel.config import load_config
   from sentinel.models.base import get_engine
   from sentinel.footage.executor import run_due_footage_changes
   from sentinel.faces.persist import apply_face_retention

   async def replay():
       config = load_config()
       engine = get_engine(config.database.url)
       executed = await run_due_footage_changes(engine, config)
       print('Processed due footage change requests:', executed)
       session_factory = async_sessionmaker(engine, expire_on_commit=False)
       async with session_factory() as session:
           purged = await apply_face_retention(session, config.storage.faces_dir)
           print('Face retention reconciliation result:', purged)

   asyncio.run(replay())
   "
   ```

4. **Verify completion:**
   - Confirm no `FootageChangeRequest` remains stuck in `EXECUTING`.
   - Confirm `GET /api/audit/chain/verify` still returns `valid: true` for the affected tenant.

---

## 5. Merkle audit append / chain verification failures

### Observed failure signatures
- `GET /api/audit/chain/verify` returns `{"valid": false, ...}` or reports a sequence gap, `prev_hash` discontinuity, `block_hash` mismatch, or epoch seal signature verification failure (`sentinel-merkle-epoch-v2`).
- `api` or `worker` logs `"Merkle audit append failed"` or SQLite/PostgreSQL trigger errors on `merkle_audit_blocks`.
- Clip provenance verification (`GET /api/alerts/{id}/receipt`) fails signature or inclusion checks.

### Diagnostic commands

```bash
# 1. Verify per-tenant Merkle chain through the API
curl -sk -H "Authorization: Bearer $TOKEN" \
  https://127.0.0.1:8443/api/audit/chain/verify | python3 -m json.tool

# 2. Check signing key presence and permissions (never print key bytes!)
ls -la /mnt/sentinel-data/secrets/

# 3. Inspect sequence continuity and epoch seals read-only
docker compose exec -T api python -c "
import asyncio
from sqlalchemy import text
from sentinel.config import load_config
from sentinel.models.base import get_engine

async def inspect_chain():
    engine = get_engine(load_config().database.url)
    async with engine.connect() as conn:
        blocks = (await conn.execute(text(
            'SELECT tenant_id, COUNT(*), MIN(sequence_number), MAX(sequence_number) '
            'FROM merkle_audit_blocks GROUP BY tenant_id'
        ))).fetchall()
        print('Blocks by tenant (tenant_id, count, min_seq, max_seq):', blocks)
        seals = (await conn.execute(text(
            'SELECT tenant_id, epoch_index, start_sequence, end_sequence '
            'FROM merkle_epoch_seals ORDER BY tenant_id, epoch_index DESC LIMIT 10'
        ))).fetchall()
        print('Recent epoch seals:', seals)

asyncio.run(inspect_chain())
"
```

### Recovery procedure

1. **Distinguish signing-key mismatch from chain tampering:**
   - If a backup was restored without its matching `/mnt/sentinel-data/secrets/` directory, epoch seal verification fails even though `prev_hash`/`block_hash` links are intact. Restore the matching `secrets/` directory from the same backup snapshot via `scripts/restore_backup.py`.
2. **Never `UPDATE` or `DELETE` rows in `merkle_audit_blocks`:**
   - Append-only database triggers intentionally block mutation. Bypassing triggers destroys evidentiary integrity.
3. **If `merkle_audit_blocks` append fails under write contention (SQLite `database is locked`):**
   - Confirm WAL mode (`PRAGMA journal_mode` == `wal`) and verify no runaway process holds a long-lived write transaction.
   - Restart `worker` and re-run `GET /api/audit/chain/verify`.
4. **If genuine tampering or corruption is detected (`block_hash` or `prev_hash` mismatch):**
   - Preserve the current database and logs as a forensic copy immediately.
   - Verify the latest clean backup (`python scripts/restore_backup.py /mnt/sentinel-data/backups/<timestamp>`), perform an offline atomic restore (Section 12), and record an operator incident.

---

## 6. Stale GPU VRAM leases, `faces-1` memory spikes & `sentinel-camera-bridge` USB recovery

### 6a. Stale GPU VRAM leases (`VRAMAllocationError`)

#### Observed failure signatures
- `inference` or `faces` logs `VRAMAllocationError: Cross-process VRAM ledger slot '...' exhausted` or `Global cross-process VRAM budget exhausted` after an unclean container crash (`SIGKILL` / OOM).
- `GET /api/system/gpu/ledger` (platform admin) shows allocated MB in a slot (`yolo_pytorch`, `rtmpose_ort`, `face_ort_p2`, `risk_forensic_ort`, `media_codecs`, `plugin_sandbox`) that does not match running workers.

#### Diagnostic & recovery steps

```bash
# 1. Check live GPU memory vs. Sentinel VRAM ledger (requires platform-admin token)
nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv
curl -sk -H "Authorization: Bearer $PLATFORM_ADMIN_TOKEN" \
  https://127.0.0.1:8443/api/system/gpu/ledger | python3 -m json.tool

# 2. Inspect Redis VRAM ledger keys and TTLs (leases use 60 s TTL by default)
docker compose exec -T api python -c "
import redis
from sentinel.config import load_config
r = redis.Redis.from_url(load_config().redis.url, decode_responses=True)
for key in sorted(r.scan_iter('sentinel:gpu:ledger:*')):
    print(key, 'ttl=', r.ttl(key), 'fields=', r.hgetall(key))
"
```

- **Normal recovery:** Wait for the `SENTINEL_GPU_LEASE_TTL_S` code constant (`60 s`, defined in `sentinel/gpu_runtime/vram_ledger.py` — not a runtime environment variable) after a crashed worker stops renewing its heartbeat; expired leases clear automatically.
- **Immediate recovery after confirming no live worker holds the stale field:** Stop the crashed service (`docker compose stop inference faces`), remove only the dead lease hash (`sentinel:gpu:ledger:<gpu_uuid>`), and restart `docker compose up -d inference faces`.

### 6b. `faces-1` memory spikes & `scripts/faces_mem_watcher.py`

#### Observed failure signatures
- `docker inspect --format '{{.State.OOMKilled}} {{.RestartCount}}' sentinel-faces-1` reports `true` or rising restarts.
- `docker stats --no-stream` shows `faces-1` exceeding `92%` of its cgroup `mem_limit` (default `1024m`) during dense multi-camera face bursts.

#### Diagnostic & recovery steps

```bash
# Check current memory usage, cgroup limit, and OOM state
docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}'
docker inspect --format 'OOMKilled={{.State.OOMKilled}} RestartCount={{.RestartCount}} MemLimit={{.HostConfig.Memory}}' sentinel-faces-1

# Check host-side memory watcher status (escalates in 512 MB steps up to 3072 MB after 3 alerts in 15 min)
python3 scripts/faces_mem_watcher.py --help
```

- If `faces-1` repeatedly crosses `92%` RAM under legitimate multi-camera gallery growth, run `scripts/faces_mem_watcher.py` (which raises the live cgroup limit via `docker update` without restarting and persists `mem_limit` into the compose override) or increase `mem_limit` in your compose override (up to `3072m` on 16+ GB hosts).
- Confirm `redis-transient` is healthy and not backlogged (`XLEN sentinel:faces:crops`), and check `GET /api/faces/status` for fresh `sentinel:faces:heartbeat`.

### 6c. `sentinel-camera-bridge` USB enumeration recovery

#### Observed failure signatures
- `scripts/camera_bridge.py` logs `"No USB/V4L2 cameras detected. Check that they are plugged in (lsusb, ls /dev/video*)."`
- `POST /api/camera-bridge/discover` returns HTTP 502 (`"Could not reach the camera bridge"`) or cameras swap streams after a USB hub reset re-indexes `/dev/video*`.
- `Bridges must be on your local network or a private network such as Tailscale` (HTTP 400 — SSRF guard rejecting public/loopback/link-local IPs).

#### Diagnostic & recovery steps (on the USB camera host)

```bash
lsusb
ls -la /dev/video*
v4l2-ctl --list-devices 2>/dev/null || true
systemctl --user status sentinel-camera-bridge --no-pager
python3 scripts/camera_bridge.py list
```

1. Verify the user running `camera_bridge.py` belongs to the `video` group (`id | grep video`) and no stale `ffmpeg` process holds `/dev/video*` open (`fuser /dev/video*`).
2. Confirm MediaMTX TCP ports `9997` (API) and `8554` (RTSP) are reachable from the Sentinel server over the LAN or Tailscale IP (never `127.0.0.1`).
3. Restart the bridge cleanly: `systemctl --user restart sentinel-camera-bridge` (or `python3 scripts/camera_bridge.py run`), then verify credentials with `python3 scripts/camera_bridge.py show`.

---

## 7. PAD model degradation & face catalog funnel stall diagnostics

### Observed failure signatures
- `GET /api/system/capabilities` reports `face_pad.ready: false` with `"MiniFASNet-V2 PAD model (minifasnet_v2_80x80.onnx) is not provisioned"`.
- Night-vision IR cameras produce monochrome frames causing elevated PAD abstentions or spoof rejections.
- Face catalog stops creating new provisional identities or matching known people even though people are visible on camera (`crops_sent > 0`, `enroll_proposed == 0`, `active_clusters == 0`).

### Diagnostic commands

```bash
# 1. Inspect per-camera live & service funnel counters and top skip reasons (main Redis)
curl -sk -H "Authorization: Bearer $TOKEN" \
  https://127.0.0.1:8443/api/faces/auto-enroll/diagnostics | python3 -m json.tool

# 2. Check onboarding & per-camera compliance gates
curl -sk -H "Authorization: Bearer $TOKEN" \
  https://127.0.0.1:8443/api/faces/onboarding | python3 -m json.tool

# 3. Verify pinned face & PAD model files on disk
ls -lh /mnt/sentinel-data/models/face/
```

### Recovery procedures

| Diagnostic observation | Root cause | Verified recovery |
|---|---|---|
| `models_ready: false` or `minifasnet_v2_80x80.onnx` missing | Face or PAD ONNX weights not provisioned or corrupted | Run `docker compose run --rm --no-deps inference python scripts/download_models.py --face` and restart `inference` and `faces`. Never bypass SHA-256 checks. |
| `gate.open: false` (`onboarding_incomplete`, `public_facing_blocked`, `jurisdiction_blocked`) | Fail-closed compliance gate closed | Complete site country/state onboarding and acknowledge `BIOMETRIC_POLICY_TEXT`. `public_facing` cameras intentionally emit zero crops; change audience only via dual-owner `FootageChangeRequest` (`faces.camera.audience`). |
| `auto_enroll_allowed: false` | Auto-enroll disabled or awaiting second-owner approval | Check `GET /api/footage/changes` for pending `faces.auto_enroll.enable` request and complete owner approval. |
| `crops_sent > 0`, `crops_consumed == 0` | `faces` service stopped or `redis-transient` consumer group stalled | Check `docker compose ps faces redis-transient` and `docker compose logs --tail=100 faces`. |
| High `skip_small_face`, `skip_blur`, `skip_pose`, or `skip_low_det_conf` in `top_skip_reasons` | Camera mounting angle, backlight, or distance below face quality floor | Improve camera placement/lighting or tune per-tenant auto-enroll thresholds on **`/people`** (persisted via migration `023` DB threshold columns). |
| High PAD rejection / IR abstention at night | Monochrome IR lighting triggers PAD abstention | Add visible illumination at entryways or review camera IR mode; never disable PAD globally across high-security entrances without documenting the risk. |

---

## 8. Secret & encrypted volume rotation (`scripts/rotate_secrets.py`) and rollback

### Pre-flight rules
- Always run `--dry-run --json` first and take a verified backup before rotating keys or volumes.
- Stop writer services (`api`, `worker`, `inference`, `faces`, `watchdog`) before rotating `encryption.key` with live DB re-encryption or swapping an evidence volume.

### Step-by-step rotation commands

1. **Dry-run preview (zero disk or DB mutations):**

   ```bash
   docker compose run --rm --no-deps api python scripts/rotate_secrets.py \
     --secrets-dir /mnt/sentinel-data/secrets \
     --redis-secrets-dir /mnt/sentinel-data/redis-secrets \
     --db-url "$SENTINEL_DATABASE__URL" \
     --redis --jwt --device-key --dry-run --json
   ```

2. **Rotate Redis passwords (`redis.password`, `redis-transient.password`, mode `0440`) and JWT signing secret (`jwt-signing.key`, mode `0600`):**

   ```bash
   docker compose stop api worker inference faces watchdog redis redis-transient
   docker compose run --rm --no-deps api python scripts/rotate_secrets.py \
     --secrets-dir /mnt/sentinel-data/secrets \
     --redis-secrets-dir /mnt/sentinel-data/redis-secrets \
     --redis --jwt --json
   docker compose up -d
   ```

   *(All active browser/API JWT sessions are invalidated cleanly and must re-authenticate.)*

3. **Rotate device encryption key (`encryption.key` -> `encryption.key.previous`) with live DB re-encryption:**

   ```bash
   docker compose stop api worker inference faces watchdog
   docker compose run --rm --no-deps api python scripts/rotate_secrets.py \
     --secrets-dir /mnt/sentinel-data/secrets \
     --db-url "$SENTINEL_DATABASE__URL" \
     --device-key --json
   docker compose up -d
   ```

   `rotate_secrets.py` atomically preserves the prior key in `encryption.key.previous`, decrypts and re-encrypts camera URIs, webhook secrets, S3 credentials, face embeddings, SSO/HA secrets, and user notification preferences in a transaction, verifies every re-encrypted row against the new key, and rolls back on any error.

4. **Rotate and SHA-256-verify an evidence/media volume:**

   ```bash
   docker compose stop api worker inference faces watchdog
   docker compose run --rm --no-deps api python scripts/rotate_secrets.py \
     --volume \
     --source-dir /mnt/sentinel-data-new/clips \
     --target-dir /mnt/sentinel-data/clips \
     --json
   docker compose up -d
   ```

### Verified rollback procedures

- **Evidence volume rollback** (restores `<target_dir>.prev` atomically if post-swap inspection finds an issue):

  ```bash
  docker compose stop api worker inference faces watchdog
  docker compose run --rm --no-deps api python -c "
  import json
  from scripts.rotate_secrets import rollback_volume
  print(json.dumps(rollback_volume('/mnt/sentinel-data/clips'), indent=2))
  "
  docker compose up -d
  ```

- **Device encryption key rollback** (only if a DB restore reverted `sentinel.db` to a pre-rotation snapshot):
  1. Stop all Sentinel services (`docker compose stop api worker inference faces watchdog`).
  2. Restore the matching pre-rotation `encryption.key` (from `encryption.key.previous` or the verified backup via `scripts/restore_backup.py`).
  3. Restart services and verify `GET /api/ready`, `GET /api/audit/chain/verify`, and camera stream connectivity.

---

## 9. GPU unavailable or CUDA provider errors (`gpu_unavailable` / `not_running`)

Sentinel **never falls back to CPU neural inference**. If `GET /api/system/readiness` shows `gpu.ready: false` (`gpu_unavailable` or `"Inference service is not reporting"`):

1. **Verify host NVIDIA driver and container runtime:**

   ```bash
   # x86-64 Linux host (requires NVIDIA driver 580+ for CUDA 13.0 wheels):
   nvidia-smi

   # Jetson Orin host (requires JetPack 6.1 / L4T 36.4):
   cat /etc/nv_tegra_release
   ```

2. **Test PyTorch CUDA and ONNX Runtime `CUDAExecutionProvider` inside the container:**

   ```bash
   docker compose exec -T inference python -c "
   from sentinel.inference.gpu import require_gpu
   import onnxruntime as ort
   print('GPU:', require_gpu(0))
   print('ORT providers:', ort.get_available_providers())
   "
   ```

3. **Common causes and fixes:**
   - `no CUDA device is visible` / `nvidia-container-cli` error: Install/configure `nvidia-container-toolkit` (`sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker`) and confirm `runtime: nvidia` is active.
   - `GPU architecture sm_XX is not supported` or driver mismatch on x86-64: Upgrade the host NVIDIA driver to `580` or newer.
   - `CUDAExecutionProvider` missing from `ort.get_available_providers()`: On x86-64, ensure `onnxruntime-gpu` from `requirements-inference-amd64.lock` is installed (not CPU `onnxruntime`).

---

## 10. Early Warning (`RTMPose-t`) circuit breaker or `inactive_low_fps`

Inspect `GET /api/patterns/status` and `/early-warning`:

| `GET /api/patterns/status` observation | Meaning and remediation |
|---|---|
| `kill_switch: true` | `patterns.enabled` is `false` in `sentinel.yaml` or `SENTINEL_PATTERNS__ENABLED=false`. Set `true` and restart/reconcile. |
| `inference.running: false`, reason `Pose model rtmpose-t-body7 is missing` or `SHA-256 mismatch` | Provision the pinned artifact: `docker compose run --rm --no-deps inference python scripts/download_models.py --pose`. Never edit manifest hashes to bypass a mismatch. |
| `inference.breaker.state: "open"` (`opened > 0`, `retry_in_s`) | `PoseWorker` recorded **5 ORT/CUDA errors within 60 s** and tripped the circuit breaker (30 s initial backoff, doubling up to 600 s, then `half_open` probe). Check `inference.last_error` and `docker compose logs inference` for GPU OOM. Lower `patterns.pose_budget_per_s`, keep `patterns.max_burst_cameras: 1`, or tune `patterns.pose_gpu_mem_limit_mb` (default `512`). |
| `inactive_reason: "thermal"` | Watchdog set `sentinel:control:throttle` to `throttle` (`>85°C`) or `pause` (`>90°C`). Pose bursts shed until GPU drops `<= 85°C`. |
| `inactive_reason: "load"` | Main detection loop p95 exceeded `patterns.loop_p95_target_ms` (`120 ms`) for 10 s; bursts shed to protect core alerts and restore after 30 s below `96 ms`. |
| `inactive_reason: "budget"` | Global `pose_budget_per_s` (`60` default) or `max_burst_cameras` (`1` default) cannot supply the pattern's `min_fps`. |
| `inactive_reason: "low_fps"` | Camera source FPS or `resource_mode` (`efficiency` ~10 FPS) is below the pattern's `min_fps`. Raise source FPS to `>= 15` and use `balanced` or `detail` mode. |
| `disabled_by_policy` (`site_unknown`, `location_incomplete`, `dpia_required`, `employee_notice_required`, `eu_uk_restricted_site`) | Expected fail-closed policy gate. Complete site onboarding (`/api/faces/onboarding/site`), upload PDF DPIA (EU/EEA/UK), or have an owner acknowledge employee notice (`POST /api/patterns/cameras/{id}/notice-ack`). |

---

## 11. Alert/pattern disk spools & AI Vision Live View (`/ws/live/{camera_id}`)

### Disk spools (`logs/alert-spool`, `logs/pattern-spool`)
During a main `redis` outage, `inference` writes unsent events to `/mnt/sentinel-data/logs/alert-spool/camera-<id>.jsonl` (64 MiB cap) and `/mnt/sentinel-data/logs/pattern-spool/camera-<id>.jsonl` (`0600`, 10,000-line cap; entries older than 15 minutes are dropped at drain time).

1. **Do not manually edit or copy spool files into Redis** — both spools drain automatically once `redis` recovers.
2. Check backlog:

   ```bash
   docker compose exec -T inference sh -c 'ls -lh /mnt/sentinel-data/logs/alert-spool /mnt/sentinel-data/logs/pattern-spool 2>/dev/null || true'
   ```

3. If spools do not drain after `redis` recovers, verify `redis` has not hit `maxmemory 192mb` (`noeviction`) and that `worker` is running (`docker compose ps worker`).

### AI Vision Live View WebSocket close codes
| Symptom / WebSocket close code | Cause & fix |
|---|---|
| `"Viewer limit reached"` (`4429`) | Caps are `4` viewers/camera, `12`/API process, `6`/user (`streaming.live_*`). Close unused tabs. |
| Immediate disconnect (`4403`) behind reverse proxy | Proxy must pass `Upgrade`, `Connection "upgrade"`, and `Host $http_host` on `/ws/`, or add the external origin to `streaming.live_allowed_origins`. |
| `"Live view unavailable"` (`4503` or blank preview) | Check both `redis` (single-use `live` tickets) and `redis-transient` (`sentinel:live:*`, `sentinel:frame:*`). |
| `"AI PAUSED – video only"` banner | Video frames are arriving, but perception packets paused (`>1 s` stale): check `sentinel:control:throttle` (`pause` above `90°C`) or `inference` logs. |
| Live overlay shows `"Known"` instead of names | By design: identity names are sent only to `owner` and `admin` sockets in **Analyst** mode (`PUT /api/live/preferences` `{"mode": "analyst"}`) for identities linked to an active signed release. |

---

## 12. Verify or restore a backup

Read-only integrity check (safe while services are running):

```bash
docker compose exec -T api python scripts/restore_backup.py /mnt/sentinel-data/backups/<timestamp>
```

Full offline atomic restore (stop `api`, `worker`, `inference`, `faces`, and `watchdog` first):

```bash
docker compose stop api worker inference faces watchdog
docker compose run --rm --no-deps api python scripts/restore_backup.py \
  /mnt/sentinel-data/backups/<timestamp> \
  --data-dir /mnt/sentinel-data --restore --confirm-services-stopped
docker compose up -d
```

`restore_backup.py` verifies `manifest.json` SHA-256 digests and SQLite integrity before writing, restores `secrets/` keys before `sentinel.db`, saves a pre-restore database snapshot, and leaves `sentinel.yaml` untouched for manual review. After restarting, verify `/api/ready`, `/api/audit/chain/verify`, and `/api/alerts/{id}/receipt` on a known clip.
