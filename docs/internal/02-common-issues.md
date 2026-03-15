# Common Issues — Troubleshooting Guide

Each issue follows the format: **Symptoms**, **Root Cause**, **Diagnosis Steps**, **Fix**.

All commands assume you are SSH'd into the customer's Jetson:

```bash
ssh jetson
```

---

## 1. API Won't Start

### Symptoms

- Customer sees "Connection refused" or blank page in browser.
- `https://<jetson-ip>:8443` times out or returns 502 Bad Gateway.
- Dashboard was working before, now shows nothing.

### Root Cause

The `sentinel-api` service (Uvicorn) has crashed or failed to start. Common reasons:

- Python import error after a bad update
- Database file missing or corrupted (SQLAlchemy initialization fails)
- Port 8000 already bound by another process
- Redis not running (API depends on it for health data and config toggles)

### Diagnosis Steps

```bash
# 1. Check if the API service is running
sudo systemctl status sentinel-api

# 2. Read the last 50 lines of journal logs for the service
sudo journalctl -u sentinel-api --no-pager -n 50

# 3. Check if uvicorn process exists
pgrep -fa uvicorn

# 4. Test the API directly (bypass NGINX)
curl -s http://127.0.0.1:8000/api/health

# 5. Check if Redis is running (API depends on it)
redis-cli ping

# 6. Check if port 8000 is in use by something else
sudo ss -tlnp | grep 8000

# 7. Check if NGINX is running (if 502 from browser but API is fine)
sudo systemctl status nginx

# 8. Test a manual start to see the error output
sudo -u sentinel /opt/sentinel/venv/bin/uvicorn sentinel.main:app --host 127.0.0.1 --port 8000 2>&1 | head -30
# Press Ctrl+C after reading the output
```

### Fix

```bash
# If Redis is down — start it first
sudo systemctl start redis-server

# If the service just crashed — restart it
sudo systemctl restart sentinel-api

# If port 8000 is occupied by a stale process
sudo fuser -k 8000/tcp
sudo systemctl restart sentinel-api

# If import error after update — check Python venv integrity
/opt/sentinel/venv/bin/python -c "import sentinel; print('OK')"
# If this fails, reinstall dependencies:
sudo -u sentinel /opt/sentinel/venv/bin/pip install -e /opt/sentinel/

# If database file is missing
ls -la /mnt/sentinel-data/analytics/sentinel.db
# If missing, reinitialize:
sudo -u sentinel /opt/sentinel/venv/bin/python /opt/sentinel/scripts/init_db.py

# If NGINX is down (API works on :8000 but not :8443)
sudo systemctl restart nginx

# Verify everything is up
curl -s http://127.0.0.1:8000/api/health
curl -s -k https://localhost:8443/api/health
```

---

## 2. Camera Not Detected

### Symptoms

- Live View shows "Stream unavailable" or a black rectangle.
- Camera status shows "Offline" in the dashboard even though the camera is physically connected.
- The inference pipeline starts but logs "Cannot open camera."

### Root Cause

- Camera physically disconnected or USB cable loose.
- Camera device index changed after reboot (was `/dev/video0`, now `/dev/video2`).
- Another process is holding the camera device.
- CSI camera requires a GStreamer pipeline and the `nvarguscamerasrc` plugin is not available.
- USB bandwidth saturated (multiple USB cameras on the same hub).

### Diagnosis Steps

```bash
# 1. List all detected video devices
v4l2-ctl --list-devices

# 2. Check USB connections
lsusb

# 3. Check dmesg for USB or camera errors
dmesg | tail -30 | grep -i "usb\|video\|cam\|error"

# 4. Is the inference pipeline running?
sudo systemctl status sentinel-inference

# 5. Check pipeline logs for camera errors
sudo journalctl -u sentinel-inference --no-pager -n 30

# 6. Is another process holding the camera?
sudo fuser /dev/video0

# 7. Can we grab a frame manually?
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
import cv2
cap = cv2.VideoCapture(0, cv2.CAP_V4L2)
ret, frame = cap.read()
cap.release()
print('OK' if ret else 'FAIL', frame.shape if ret else '')
"

# 8. Is a frame being published to Redis?
redis-cli EXISTS sentinel:frame:1
# Returns 1 if pipeline is publishing frames, 0 if not
```

### Fix

```bash
# If camera is not in v4l2-ctl list:
# 1. Unplug and replug the USB camera
# 2. Try a different USB port (prefer ports directly on the Jetson, not a hub)
# 3. Check cable

# If device index changed (e.g., now /dev/video2 instead of /dev/video0):
# Update the systemd service ExecStart:
sudo systemctl edit sentinel-inference
# Add override:
# [Service]
# ExecStart=
# ExecStart=/opt/sentinel/venv/bin/python scripts/run_pipeline.py --camera-id 1 --source /dev/video2 --source-type usb

# If another process holds the camera:
sudo fuser /dev/video0      # shows the PID
sudo kill <PID>
sudo systemctl restart sentinel-inference

# For CSI cameras not detected:
# Verify the ribbon cable is connected with contacts facing the board
# Check if nvarguscamerasrc is available:
gst-inspect-1.0 nvarguscamerasrc

# After any fix, restart the pipeline:
sudo systemctl restart sentinel-inference

# Verify:
redis-cli EXISTS sentinel:frame:1   # should return 1
```

---

## 3. High GPU Temperature

### Symptoms

- Dashboard System Health shows GPU temp above 80 degrees C.
- FPS drops below expected values.
- Watchdog logs show throttling messages.
- In extreme cases, the Jetson reboots (thermal shutdown above 100 degrees C).

### Root Cause

- Jetson enclosed in a sealed box with no airflow.
- Hot ambient environment (above 35 degrees C).
- Running multiple camera streams that max out the GPU.
- Fan not working or not connected.
- Heatsink not properly seated.

### Diagnosis Steps

```bash
# 1. Read current temperatures from all thermal zones
cat /sys/devices/virtual/thermal/thermal_zone*/temp 2>/dev/null | while read t; do echo "$((t/1000))°C"; done

# 2. Check fan status (if PWM fan is connected)
cat /sys/devices/pwm-fan/target_pwm 2>/dev/null

# 3. Check watchdog logs for throttle events
sudo journalctl -u sentinel-watchdog --no-pager -n 30 | grep -i "throttle\|temp\|thermal"

# 4. Check Redis health data
redis-cli GET sentinel:health | python3 -m json.tool

# 5. Check GPU usage
sudo tegrastats 2>/dev/null | head -5
# Press Ctrl+C after a few readings
```

### Fix

```bash
# Immediate: the watchdog handles throttling automatically
# - 80°C → reduces FPS
# - 85°C → throttles inference
# - 90°C → pauses inference entirely

# Physical fixes (relay to customer or field technician):
# 1. Ensure the Jetson is not sealed in an airtight enclosure
# 2. Add a small 5V fan directed at the heatsink
# 3. If ambient temp >35°C, consider moving the unit or adding cooling

# Software fix: reduce GPU load
# Switch to a lighter model:
sudo vi /opt/sentinel/config/sentinel.yaml
# Change: inference.model_name: "yolov8n"   (nano instead of small)
sudo systemctl restart sentinel-inference

# Or reduce camera resolution:
# Edit the camera's source config or update sentinel.yaml:
# camera_defaults.resolution_width: 1280
# camera_defaults.resolution_height: 720
sudo systemctl restart sentinel-inference

# Verify: temperatures should stabilize below 75°C within 5 minutes
```

---

## 4. Disk Full

### Symptoms

- Web UI shows errors or becomes unresponsive.
- New alerts are not being saved.
- Pipeline logs show "No space left on device."
- SQLite writes fail (database is read-only errors).

### Root Cause

- Alert clips accumulate faster than the nightly retention cleanup removes them.
- Retention period too long for the available disk space.
- High alert rate (many false positives generating clips).
- Log files grown too large.

### Diagnosis Steps

```bash
# 1. Check disk usage
df -h /mnt/sentinel-data

# 2. Find what is consuming the space
du -sh /mnt/sentinel-data/clips/
du -sh /mnt/sentinel-data/analytics/
du -sh /mnt/sentinel-data/logs/
du -sh /mnt/sentinel-data/backups/
du -sh /mnt/sentinel-data/models/

# 3. Count clip files
find /mnt/sentinel-data/clips -name "*.mp4" | wc -l

# 4. Check oldest and newest clips
ls -lt /mnt/sentinel-data/clips/*/*/ 2>/dev/null | head -5
ls -ltr /mnt/sentinel-data/clips/*/*/ 2>/dev/null | head -5

# 5. Check current retention config
grep retention_days /opt/sentinel/config/sentinel.yaml
```

### Fix

```bash
# 1. Immediate: manual cleanup of old clips
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
from sentinel.watchdog.recovery import cleanup_old_clips
deleted = cleanup_old_clips('/mnt/sentinel-data/clips', retention_days=7)
print(f'Deleted {deleted} files')
"

# 2. If critically full (>95%), emergency cleanup
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
from sentinel.watchdog.recovery import emergency_cleanup
emergency_cleanup('/mnt/sentinel-data/clips')
"

# 3. Compress existing clips to save space
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
from sentinel.storage.compression import compress_all_clips
result = compress_all_clips('/mnt/sentinel-data/clips')
print(f'Compressed: {result[\"compressed\"]}, saved: {result[\"bytes_saved\"] / 1024 / 1024:.0f} MB')
"

# 4. Truncate old logs
sudo truncate -s 0 /mnt/sentinel-data/logs/*.log 2>/dev/null

# 5. Delete old backups (keep last 3)
ls -t /mnt/sentinel-data/backups/ | tail -n +4 | xargs -I{} rm -f /mnt/sentinel-data/backups/{}

# 6. Reduce retention period permanently
# Edit /opt/sentinel/config/sentinel.yaml:
#   storage:
#     retention_days: 14    (was 30)

# 7. If false positives are generating too many clips, raise confidence threshold:
# Edit /opt/sentinel/config/sentinel.yaml:
#   inference:
#     confidence_threshold: 0.7    (was 0.5)
sudo systemctl restart sentinel-inference

# Verify:
df -h /mnt/sentinel-data
# Should show >20% free space
```

---

## 5. Notifications Not Sending

### Symptoms

- Alerts appear in the web UI but no Telegram/email/SMS/WhatsApp messages arrive.
- Customer says "I used to get notifications but they stopped."

### Root Cause

- `sentinel-worker` service not running (crashed or never started).
- Redis not running (worker cannot subscribe to alert channel).
- User's `notification_prefs` are null or all channels disabled.
- Notification credentials invalid (Telegram bot token revoked, SMTP password changed, Twilio credits exhausted).
- License expired past the 7-day grace period (notifications disabled).
- SMS rate limiting (max 1 per alert type per 5 minutes).
- Network connectivity issue (Jetson cannot reach external APIs).

### Diagnosis Steps

```bash
# 1. Is the alert worker running?
sudo systemctl status sentinel-worker

# 2. Is Redis running?
redis-cli ping

# 3. Check for queued Celery tasks
redis-cli LLEN celery

# 4. Check worker logs for errors
sudo journalctl -u sentinel-worker --no-pager -n 50 | grep -i "error\|fail\|telegram\|email\|sms\|whatsapp"

# 5. Check license status
TOKEN=$(curl -s -k https://localhost:8443/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@sentinel.local","password":"PASSWORD"}' | python3 -c 'import sys,json; print(json.load(sys.stdin).get("access_token","FAILED"))')
curl -s -k https://localhost:8443/api/system/license \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool

# 6. Check user notification prefs
curl -s -k https://localhost:8443/api/auth/me \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
# Look at notification_prefs — should have channels with "enabled": true

# 7. Test external connectivity
curl -s https://api.telegram.org/ | head -1
curl -s https://api.twilio.com/ | head -1
```

### Fix

```bash
# Worker not running:
sudo systemctl restart sentinel-worker

# Redis not running:
sudo systemctl start redis-server
sudo systemctl restart sentinel-worker

# Telegram bot token revoked (customer created a new bot):
# Get new token from customer, update their notification_prefs:
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
import asyncio
from sentinel.models.base import get_engine, get_session
from sentinel.models.user import User
from sqlalchemy import select
import json
async def update():
    engine = get_engine('sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db')
    async for s in get_session(engine):
        r = await s.execute(select(User).where(User.email == 'admin@sentinel.local'))
        user = r.scalar_one_or_none()
        if user:
            prefs = user.notification_prefs or {}
            prefs['telegram'] = {'enabled': True, 'bot_token': 'NEW_BOT_TOKEN', 'chat_id': 'CHAT_ID'}
            user.notification_prefs = prefs
            await s.commit()
            print('Updated')
    await engine.dispose()
asyncio.run(update())
"

# License expired:
# Generate a new license on your admin machine (see 04-customer-config.md)

# Network issue:
# Check if Jetson has internet access:
ping -c 3 8.8.8.8
# If no internet, notifications requiring external APIs will not work
# Telegram, SMS, WhatsApp, and email (external SMTP) all require outbound internet

# Verify: trigger a test alert (walk in front of camera in a restricted zone)
# Notification should arrive within 30 seconds
```

---

## 6. Login Failures

### Symptoms

- Customer sees "Invalid email or password" on the login page.
- Login page loads but submitting credentials fails silently.
- Customer forgot their password.

### Root Cause

- Wrong password (customer forgot it).
- API server not running (login request fails at network level).
- Database missing or corrupted (no user records).
- Browser caching an expired JWT token (rare — usually just shows as "session expired").

### Diagnosis Steps

```bash
# 1. Test API health
curl -s -k https://localhost:8443/api/health

# 2. Test login directly via API
curl -s -k https://localhost:8443/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"admin@sentinel.local","password":"test"}' | python3 -m json.tool

# 3. List all users in the database
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
import asyncio
from sentinel.models.base import get_engine, get_session
from sentinel.models.user import User
from sqlalchemy import select
async def check():
    engine = get_engine('sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db')
    async for s in get_session(engine):
        r = await s.execute(select(User))
        for u in r.scalars().all():
            print(f'{u.email}  role={u.role}  active={u.is_active}')
    await engine.dispose()
asyncio.run(check())
"

# 4. Check if database file exists
ls -la /mnt/sentinel-data/analytics/sentinel.db
```

### Fix

```bash
# Password reset:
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
            user.password_hash = hash_password('newpassword123')
            await s.commit()
            print('Password reset to: newpassword123')
        else:
            print('User not found')
    await engine.dispose()
asyncio.run(reset())
"
# Tell the customer to log in with the new password and change it immediately

# API not running:
sudo systemctl restart sentinel-api

# Database missing:
sudo -u sentinel /opt/sentinel/venv/bin/python /opt/sentinel/scripts/init_db.py

# Browser cache: tell customer to try incognito/private browsing window
```

---

## 7. Slow Dashboard

### Symptoms

- Dashboard takes more than 5 seconds to load.
- Pages feel sluggish, especially Alerts and Analytics.
- Live View frames update slowly or lag behind reality.
- Browser shows spinner indefinitely.

### Root Cause

- API server under memory pressure (system swapping to disk).
- SQLite database grown too large with unindexed queries on alerts table.
- Disk I/O contention (inference writing clips while API reads database).
- NGINX not running (browser falls back to direct API which is slower).
- GPU thermal throttling causing pipeline slowdown, which backs up Redis.
- Desktop environment (GNOME) consuming RAM that should go to Sentinel.

### Diagnosis Steps

```bash
# 1. Check system resources
free -h
df -h /mnt/sentinel-data
uptime

# 2. Check what is consuming CPU and memory
top -bn1 | head -20

# 3. Check NGINX
sudo systemctl status nginx

# 4. Check API response time
time curl -s -k https://localhost:8443/api/health

# 5. Check API response time directly (bypassing NGINX)
time curl -s http://127.0.0.1:8000/api/health

# 6. Check database size
ls -lh /mnt/sentinel-data/analytics/sentinel.db

# 7. Check GPU temperature (throttling reduces pipeline throughput)
redis-cli GET sentinel:health | python3 -m json.tool

# 8. Check if desktop environment is running
systemctl get-default
# If "graphical.target" — GNOME is consuming ~877 MB RAM
```

### Fix

```bash
# 1. If desktop environment is running — disable it (saves ~877 MB RAM)
sudo systemctl set-default multi-user.target
sudo reboot
# Customer accesses Sentinel via browser from their own device, not the Jetson

# 2. If Docker is running but not needed
sudo systemctl disable docker containerd
sudo systemctl stop docker containerd

# 3. Restart all services to clear any memory leaks
sudo systemctl restart sentinel-api sentinel-worker sentinel-inference

# 4. If database is very large (>500 MB), vacuum it
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
import sqlite3
conn = sqlite3.connect('/mnt/sentinel-data/analytics/sentinel.db')
conn.execute('VACUUM')
conn.close()
print('Database vacuumed')
"

# 5. If disk is nearly full (I/O contention)
# See "Disk Full" issue above for cleanup steps

# 6. If NGINX is down
sudo systemctl restart nginx

# Verify: dashboard should load within 2 seconds
time curl -s -k https://localhost:8443/api/health
# Should return in <500ms
```

---

## 8. pip/Python Errors

### Symptoms

- Services fail to start with Python import errors.
- Running any sentinel command gives `ModuleNotFoundError`.
- `pip install` inside the venv fails with permission or version errors.
- After an update, services crash on startup with tracebacks.

### Root Cause

- Virtual environment corrupted (broken symlinks, deleted system Python).
- Package version conflict after partial update.
- Disk full, causing incomplete pip install.
- Wrong Python version (system Python updated, venv points to old version).
- Permissions: files owned by root instead of `sentinel` user.

### Diagnosis Steps

```bash
# 1. Check venv Python works
/opt/sentinel/venv/bin/python --version

# 2. Check if sentinel package is importable
/opt/sentinel/venv/bin/python -c "import sentinel; print(sentinel.__file__)"

# 3. Check for broken imports
/opt/sentinel/venv/bin/python -c "
from sentinel.main import app
print('FastAPI app OK')
"

# 4. Check pip and installed packages
/opt/sentinel/venv/bin/pip list 2>&1 | head -20

# 5. Check for permission issues
ls -la /opt/sentinel/venv/bin/python
ls -la /opt/sentinel/venv/lib/

# 6. Check disk space (pip needs temp space)
df -h /opt/sentinel /tmp

# 7. Check systemd service logs for the specific error
sudo journalctl -u sentinel-api --no-pager -n 30
```

### Fix

```bash
# If a single package is missing:
sudo -u sentinel /opt/sentinel/venv/bin/pip install <package_name>

# If sentinel package needs reinstall:
sudo -u sentinel /opt/sentinel/venv/bin/pip install -e /opt/sentinel/

# If permissions are wrong:
sudo chown -R sentinel:sentinel /opt/sentinel/venv
sudo chown -R sentinel:sentinel /opt/sentinel/sentinel

# If venv is completely broken — rebuild it:
sudo -u sentinel python3 -m venv /opt/sentinel/venv --clear
sudo -u sentinel /opt/sentinel/venv/bin/pip install -e /opt/sentinel/

# If system Python was updated and venv symlinks are broken:
# Check what Python version exists:
ls /usr/bin/python3*
# Recreate venv with the available Python:
sudo -u sentinel /usr/bin/python3 -m venv /opt/sentinel/venv --clear
sudo -u sentinel /opt/sentinel/venv/bin/pip install -e /opt/sentinel/

# After any fix, restart all services:
sudo systemctl restart sentinel-api sentinel-worker sentinel-inference sentinel-watchdog

# Verify:
/opt/sentinel/venv/bin/python -c "from sentinel.main import app; print('OK')"
sudo systemctl status sentinel-api
```

---

## Quick Diagnostic Checklist

When you first SSH in, run this to get a quick overview:

```bash
# System overview
echo "=== UPTIME ===" && uptime
echo "=== MEMORY ===" && free -h
echo "=== DISK ===" && df -h /mnt/sentinel-data
echo "=== TEMPERATURES ===" && cat /sys/devices/virtual/thermal/thermal_zone*/temp 2>/dev/null | while read t; do echo "$((t/1000))°C"; done
echo "=== SERVICES ===" && for svc in sentinel-api sentinel-inference sentinel-worker sentinel-watchdog nginx redis-server; do printf "%-25s %s\n" "$svc" "$(systemctl is-active $svc)"; done
echo "=== API HEALTH ===" && curl -s http://127.0.0.1:8000/api/health
echo ""
echo "=== REDIS HEALTH ===" && redis-cli ping
echo "=== DB EXISTS ===" && ls -lh /mnt/sentinel-data/analytics/sentinel.db 2>/dev/null || echo "MISSING"
echo "=== CAMERA DEVICES ===" && v4l2-ctl --list-devices 2>/dev/null || echo "v4l2-ctl not available"
```

This gives you a snapshot of whether the basic infrastructure is healthy before digging into specific issues.
