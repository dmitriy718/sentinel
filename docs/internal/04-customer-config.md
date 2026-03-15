# Customer Configuration

How to modify customer settings, change subscription tiers, reset passwords, and manage configuration on a deployed Jetson.

## Configuration File

The main configuration file is at:

```
/opt/sentinel/config/sentinel.yaml
```

After any change to this file, the relevant service must be restarted for the change to take effect.

### Full Config Reference

```yaml
database:
  url: "sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db"
  echo: false                          # SQL query logging (true for debugging)

server:
  host: "127.0.0.1"                   # API listen address (always localhost — NGINX proxies)
  port: 8000                           # API listen port
  workers: 1                           # Uvicorn workers (keep at 1 on Orin Nano)

redis:
  url: "redis://127.0.0.1:6379/0"     # Redis connection URL

storage:
  clips_dir: "/mnt/sentinel-data/clips"
  models_dir: "/mnt/sentinel-data/models"
  logs_dir: "/mnt/sentinel-data/logs"
  backups_dir: "/mnt/sentinel-data/backups"
  exports_dir: "/mnt/sentinel-data/exports"
  retention_days: 30                   # How long to keep alert clips

camera_defaults:
  resolution_width: 1920              # Default camera resolution
  resolution_height: 1080
  fps: 30                              # Target FPS

inference:
  model_name: "yolov8s"               # YOLO variant: yolov8n, yolov8s, yolov8m
  precision: "fp16"                    # fp16 (default), fp32, int8
  confidence_threshold: 0.5           # 0.0-1.0 — higher = fewer detections
  input_size: 640                      # Model input resolution
  batch_size: 1                        # Keep at 1 for single-camera

security:
  jwt_algorithm: "HS256"
  access_token_expire_minutes: 15     # How long before login session expires
  refresh_token_expire_days: 7        # How long refresh tokens last
  bcrypt_rounds: 12                    # Password hashing rounds

remote:
  admin_url: null                      # Fleet management server URL (optional)
  api_key: null                        # API key for remote management
  heartbeat_interval_s: 300           # Heartbeat interval in seconds

debug: false                           # Enable debug logging
```

### How to Edit

```bash
ssh jetson
sudo -u sentinel vi /opt/sentinel/config/sentinel.yaml
# Or use nano:
sudo -u sentinel nano /opt/sentinel/config/sentinel.yaml
```

After editing, restart the affected service:

```bash
# Config changes affecting the API (server, security, database):
sudo systemctl restart sentinel-api

# Config changes affecting inference (inference, camera_defaults):
sudo systemctl restart sentinel-inference

# Config changes affecting storage (storage, retention):
sudo systemctl restart sentinel-watchdog

# When in doubt, restart everything:
sudo systemctl restart sentinel-api sentinel-worker sentinel-inference sentinel-watchdog
```

## Environment Variable Overrides

Any config value can be overridden with an environment variable without editing the YAML file. Environment variables take highest precedence.

**Naming convention:** `SENTINEL_<SECTION>_<KEY>`

Examples:

| Config Path | Environment Variable | Example Value |
|-------------|---------------------|---------------|
| `server.port` | `SENTINEL_SERVER_PORT` | `9000` |
| `inference.confidence_threshold` | `SENTINEL_INFERENCE_CONFIDENCE_THRESHOLD` | `0.7` |
| `inference.model_name` | `SENTINEL_INFERENCE_MODEL_NAME` | `yolov8n` |
| `storage.retention_days` | `SENTINEL_STORAGE_RETENTION_DAYS` | `14` |
| `security.access_token_expire_minutes` | `SENTINEL_SECURITY_ACCESS_TOKEN_EXPIRE_MINUTES` | `30` |
| `debug` | `SENTINEL_DEBUG` | `true` |

### Setting Env Vars for a Service

Use systemd drop-in overrides:

```bash
# Example: raise confidence threshold without editing sentinel.yaml
sudo systemctl edit sentinel-inference
```

This opens an editor. Add:

```ini
[Service]
Environment=SENTINEL_INFERENCE_CONFIDENCE_THRESHOLD=0.7
```

Save and restart:

```bash
sudo systemctl restart sentinel-inference
```

### Setting Env Vars Temporarily (For Testing)

```bash
sudo systemctl stop sentinel-inference
sudo -u sentinel SENTINEL_INFERENCE_CONFIDENCE_THRESHOLD=0.7 \
  /opt/sentinel/venv/bin/python scripts/run_pipeline.py --camera-id 1 --source /dev/video0 --source-type usb
# Press Ctrl+C to stop, then restart the service normally
```

## Common Config Changes

### Adjusting Confidence Threshold

Lower threshold = more detections (more false positives). Higher threshold = fewer detections (may miss real events).

```bash
# Edit sentinel.yaml
sudo -u sentinel sed -i 's/confidence_threshold: .*/confidence_threshold: 0.7/' \
  /opt/sentinel/config/sentinel.yaml
sudo systemctl restart sentinel-inference
```

### Changing Clip Retention Period

```bash
# Edit sentinel.yaml
sudo -u sentinel sed -i 's/retention_days: .*/retention_days: 14/' \
  /opt/sentinel/config/sentinel.yaml
# Watchdog will use the new value on next cleanup cycle
sudo systemctl restart sentinel-watchdog
```

### Switching YOLO Model Variant

| Model | Speed | Accuracy | Use Case |
|-------|-------|----------|----------|
| `yolov8n` | Fastest (~45 FPS) | Lower | Multiple cameras, GPU-constrained |
| `yolov8s` | Default (~32 FPS) | Good | Single camera, best balance |
| `yolov8m` | Slower (~18 FPS) | Higher | When accuracy matters more |

```bash
sudo -u sentinel sed -i 's/model_name: .*/model_name: "yolov8n"/' \
  /opt/sentinel/config/sentinel.yaml

# If a TensorRT engine for the new model does not exist, it will be built on first start
# (this takes 5-15 minutes)
sudo systemctl restart sentinel-inference
# Monitor build progress:
sudo journalctl -u sentinel-inference -f
```

### Enabling Debug Logging

```bash
sudo -u sentinel sed -i 's/debug: false/debug: true/' \
  /opt/sentinel/config/sentinel.yaml
sudo systemctl restart sentinel-api sentinel-worker sentinel-inference sentinel-watchdog
# Remember to disable after debugging:
sudo -u sentinel sed -i 's/debug: true/debug: false/' \
  /opt/sentinel/config/sentinel.yaml
```

## Subscription Tier Management

Subscription tiers are controlled by the license key and affect available features. Tier limits are enforced by the license.

### Tier Feature Matrix

| Feature | Basic ($149/mo) | Standard ($299/mo) | Premium ($499/mo) |
|---------|:---:|:---:|:---:|
| Max cameras | 1 | 2 | 4 |
| Detection types | Person, vehicle | + Theft, loitering | + Fighting, vandalism |
| People counting | No | Yes | Yes |
| Parking management | No | No | Yes |
| Notifications | Telegram only | All channels | All channels + priority |
| Clip retention | 7 days | 30 days | 90 days |
| Support level | Email | Phone + email | Dedicated + remote |

### Changing Subscription Tier

Tier changes require generating a new license key:

```bash
# On your admin/office machine:
python scripts/generate_license.py \
  --customer "Customer Name" \
  --device-id <DEVICE_ID> \
  --expiry 2027-03-15 \
  --cameras 4 \
  --tier premium \
  --output new_license.key

# Get the device ID from the Jetson:
ssh jetson 'cat /etc/machine-id'

# Deploy the new license:
scp new_license.key jetson:/opt/sentinel/config/license.key
ssh jetson 'sudo chown sentinel:sentinel /opt/sentinel/config/license.key'
# No restart needed — license is checked on each API call
```

After upgrading the tier, also update the retention config if needed:

```bash
ssh jetson << 'REMOTE'
# Update retention to match new tier
sudo -u sentinel sed -i 's/retention_days: .*/retention_days: 90/' \
  /opt/sentinel/config/sentinel.yaml
sudo systemctl restart sentinel-watchdog
REMOTE
```

### Verifying License Status

```bash
ssh jetson << 'REMOTE'
TOKEN=$(curl -s -k https://localhost:8443/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@sentinel.local","password":"PASSWORD"}' | python3 -c 'import sys,json; print(json.load(sys.stdin).get("access_token","FAILED"))')
curl -s -k https://localhost:8443/api/system/license \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
REMOTE
```

## Password Management

### Resetting a Customer's Password via CLI

```bash
ssh jetson << 'REMOTE'
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
import asyncio
from sentinel.models.base import get_engine, get_session
from sentinel.models.user import User
from sentinel.utils.security import hash_password
from sqlalchemy import select

async def reset():
    engine = get_engine('sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db')
    async for s in get_session(engine):
        r = await s.execute(select(User).where(User.email == 'admin@sentinel.local'))
        user = r.scalar_one_or_none()
        if user:
            user.password_hash = hash_password('ChangeMe_Example_99!')
            await s.commit()
            print('Password reset successfully')
            print('New password: ChangeMe_Example_99!')
            print('Tell the customer to change it after logging in')
        else:
            print('User not found')
    await engine.dispose()

asyncio.run(reset())
"
REMOTE
```

### Resetting Password for a Specific Email

Replace `admin@sentinel.local` with the target email:

```bash
ssh jetson << 'REMOTE'
TARGET_EMAIL="user@example.com"
NEW_PASSWORD="ChangeMe_Example_99!"

sudo -u sentinel /opt/sentinel/venv/bin/python -c "
import asyncio
from sentinel.models.base import get_engine, get_session
from sentinel.models.user import User
from sentinel.utils.security import hash_password
from sqlalchemy import select

async def reset():
    engine = get_engine('sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db')
    async for s in get_session(engine):
        r = await s.execute(select(User).where(User.email == '$TARGET_EMAIL'))
        user = r.scalar_one_or_none()
        if user:
            user.password_hash = hash_password('$NEW_PASSWORD')
            await s.commit()
            print(f'Password for {user.email} reset successfully')
        else:
            print(f'No user found with email: $TARGET_EMAIL')
    await engine.dispose()

asyncio.run(reset())
"
REMOTE
```

### Listing All Users

```bash
ssh jetson << 'REMOTE'
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
import asyncio
from sentinel.models.base import get_engine, get_session
from sentinel.models.user import User
from sqlalchemy import select

async def list_users():
    engine = get_engine('sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db')
    async for s in get_session(engine):
        r = await s.execute(select(User))
        for u in r.scalars().all():
            prefs = u.notification_prefs or {}
            channels = [k for k, v in prefs.items() if isinstance(v, dict) and v.get('enabled')]
            print(f'  {u.email:<35} role={u.role:<8} active={u.is_active}  notifications={channels}')
    await engine.dispose()

asyncio.run(list_users())
"
REMOTE
```

## Notification Configuration

### Updating Telegram Credentials

```bash
ssh jetson << 'REMOTE'
BOT_TOKEN="123456:ABC-DEF-NEW-TOKEN"
CHAT_ID="987654321"

sudo -u sentinel /opt/sentinel/venv/bin/python -c "
import asyncio, json
from sentinel.models.base import get_engine, get_session
from sentinel.models.user import User
from sqlalchemy import select

async def update():
    engine = get_engine('sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db')
    async for s in get_session(engine):
        r = await s.execute(select(User).where(User.email == 'admin@sentinel.local'))
        user = r.scalar_one_or_none()
        if user:
            prefs = user.notification_prefs or {}
            prefs['telegram'] = {
                'enabled': True,
                'bot_token': '$BOT_TOKEN',
                'chat_id': '$CHAT_ID'
            }
            user.notification_prefs = prefs
            await s.commit()
            print('Telegram credentials updated')
            print(json.dumps(prefs, indent=2))
    await engine.dispose()

asyncio.run(update())
"
REMOTE
```

### Updating Email (SMTP) Credentials

```bash
ssh jetson << 'REMOTE'
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
import asyncio, json
from sentinel.models.base import get_engine, get_session
from sentinel.models.user import User
from sqlalchemy import select

async def update():
    engine = get_engine('sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db')
    async for s in get_session(engine):
        r = await s.execute(select(User).where(User.email == 'admin@sentinel.local'))
        user = r.scalar_one_or_none()
        if user:
            prefs = user.notification_prefs or {}
            prefs['email'] = {
                'enabled': True,
                'to_email': 'customer@example.com',
                'smtp_host': 'smtp.gmail.com',
                'smtp_port': 587,
                'smtp_user': 'alerts@example.com',
                'smtp_password': 'app-password-here'
            }
            user.notification_prefs = prefs
            await s.commit()
            print('Email credentials updated')
    await engine.dispose()

asyncio.run(update())
"
REMOTE
```

### Updating SMS/WhatsApp (Twilio) Credentials

```bash
ssh jetson << 'REMOTE'
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
import asyncio, json
from sentinel.models.base import get_engine, get_session
from sentinel.models.user import User
from sqlalchemy import select

async def update():
    engine = get_engine('sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db')
    async for s in get_session(engine):
        r = await s.execute(select(User).where(User.email == 'admin@sentinel.local'))
        user = r.scalar_one_or_none()
        if user:
            prefs = user.notification_prefs or {}
            prefs['sms'] = {
                'enabled': True,
                'to_number': '+1234567890',
                'from_number': '+0987654321',
                'account_sid': 'ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx',
                'auth_token': 'your_auth_token'
            }
            prefs['whatsapp'] = {
                'enabled': True,
                'to_number': '+1234567890',
                'from_number': 'whatsapp:+14155238886',
                'account_sid': 'ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx',
                'auth_token': 'your_auth_token'
            }
            user.notification_prefs = prefs
            await s.commit()
            print('SMS and WhatsApp credentials updated')
    await engine.dispose()

asyncio.run(update())
"
REMOTE
```

### Disabling a Notification Channel

```bash
ssh jetson << 'REMOTE'
CHANNEL="sms"   # telegram, email, sms, or whatsapp

sudo -u sentinel /opt/sentinel/venv/bin/python -c "
import asyncio, json
from sentinel.models.base import get_engine, get_session
from sentinel.models.user import User
from sqlalchemy import select

async def disable():
    engine = get_engine('sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db')
    async for s in get_session(engine):
        r = await s.execute(select(User).where(User.email == 'admin@sentinel.local'))
        user = r.scalar_one_or_none()
        if user:
            prefs = user.notification_prefs or {}
            if '$CHANNEL' in prefs:
                prefs['$CHANNEL']['enabled'] = False
                user.notification_prefs = prefs
                await s.commit()
                print(f'$CHANNEL disabled')
            else:
                print(f'$CHANNEL not configured')
    await engine.dispose()

asyncio.run(disable())
"
REMOTE
```

## Camera Management

### Adding a Camera via CLI

```bash
ssh jetson << 'REMOTE'
TOKEN=$(curl -s -k https://localhost:8443/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@sentinel.local","password":"PASSWORD"}' | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')

curl -s -k https://localhost:8443/api/cameras \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"Back Door","source_type":"usb","source_uri":"/dev/video1"}' | python3 -m json.tool
REMOTE
```

### Listing Cameras

```bash
ssh jetson << 'REMOTE'
TOKEN=$(curl -s -k https://localhost:8443/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@sentinel.local","password":"PASSWORD"}' | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')

curl -s -k https://localhost:8443/api/cameras \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
REMOTE
```

## Zone Management

### Listing Zones for a Camera

```bash
ssh jetson << 'REMOTE'
TOKEN=$(curl -s -k https://localhost:8443/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@sentinel.local","password":"PASSWORD"}' | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')

curl -s -k "https://localhost:8443/api/zones?camera_id=1" \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
REMOTE
```

### Creating a Restricted Zone

```bash
ssh jetson << 'REMOTE'
TOKEN=$(curl -s -k https://localhost:8443/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@sentinel.local","password":"PASSWORD"}' | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')

curl -s -k https://localhost:8443/api/zones \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "camera_id": 1,
    "name": "Warehouse Entrance",
    "zone_type": "restricted",
    "polygon": [[0.1, 0.2], [0.9, 0.2], [0.9, 0.8], [0.1, 0.8]]
  }' | python3 -m json.tool

# Restart inference to pick up the new zone
sudo systemctl restart sentinel-inference
REMOTE
```

## Database Direct Access

For queries that are not exposed via the API, use SQLite directly:

```bash
ssh jetson << 'REMOTE'
# Read-only query — safe to run anytime
sudo -u sentinel sqlite3 /mnt/sentinel-data/analytics/sentinel.db << 'SQL'
.mode column
.headers on

-- Count alerts by type in the last 7 days
SELECT alert_type, severity, COUNT(*) as count
FROM alerts
WHERE created_at > datetime('now', '-7 days')
GROUP BY alert_type, severity
ORDER BY count DESC;
SQL
REMOTE
```

```bash
# Database size and table row counts
ssh jetson << 'REMOTE'
sudo -u sentinel sqlite3 /mnt/sentinel-data/analytics/sentinel.db << 'SQL'
.mode column
.headers on
SELECT name, (SELECT COUNT(*) FROM alerts) as alerts,
       (SELECT COUNT(*) FROM users) as users,
       (SELECT COUNT(*) FROM cameras) as cameras,
       (SELECT COUNT(*) FROM zones) as zones
FROM sqlite_master WHERE name='alerts';
SQL

ls -lh /mnt/sentinel-data/analytics/sentinel.db
REMOTE
```
