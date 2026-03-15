# Sentinel AI — Troubleshooting Runbook

## 1. "My camera shows a black screen on the live view"

**Symptoms:** Live View page shows "Stream unavailable" or a black rectangle.

**Diagnose:**
```bash
# Is the pipeline running?
sudo systemctl status sentinel-inference

# Is the camera device present?
ls -la /dev/video*

# Is there a frame in Redis?
redis-cli EXISTS sentinel:frame:1
# Returns 1 if pipeline is publishing, 0 if not

# Can we grab a frame manually?
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
import cv2; c=cv2.VideoCapture(0, cv2.CAP_V4L2)
r,f=c.read(); c.release(); print('OK' if r else 'FAIL', f.shape if r else '')
"
```

**Root cause:** Usually one of:
- Pipeline service not running (crashed or not started)
- Camera unplugged or USB connection loose
- Wrong camera ID in the pipeline config vs what was added in the UI
- Another process holding the camera device

**Fix:**
```bash
# 1. Restart the pipeline
sudo systemctl restart sentinel-inference

# 2. If camera device not found — replug USB, then:
sudo systemctl restart sentinel-inference

# 3. If another process holds the camera:
sudo fuser /dev/video0  # shows PID
sudo kill <PID>
sudo systemctl restart sentinel-inference

# 4. If camera ID mismatch — check what ID the UI assigned:
curl -s -k https://localhost:8443/api/cameras \
  -H "Authorization: Bearer $(curl -s -k https://localhost:8443/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@sentinel.local","password":"YOUR_PASSWORD"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')" | python3 -m json.tool
# Note the camera ID, then update the systemd service ExecStart to use --camera-id <correct_id>
```

**Verify:** Refresh the Live View page — should see the camera feed within 10 seconds.

---

## 2. "I'm not getting any notifications"

**Symptoms:** Alerts appear in the web UI but no Telegram/Email/SMS/WhatsApp messages arrive.

**Diagnose:**
```bash
# Is the alert worker running?
sudo systemctl status sentinel-worker

# Is Redis running?
redis-cli ping

# Are there Celery tasks queued?
redis-cli LLEN celery

# Check worker logs for errors
sudo journalctl -u sentinel-worker --no-pager -n 30 | grep -i "error\|fail"

# Check if notification prefs are configured for the user
curl -s -k https://localhost:8443/api/auth/me \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
# Look at notification_prefs — should have channels with "enabled": true
```

**Root cause:** Usually:
- Alert worker service not running
- Notification credentials not configured (SMTP, Twilio API keys, Telegram bot token)
- User's notification_prefs are null or all channels disabled
- Network connectivity issue (can't reach Telegram/Twilio API)
- License expired past grace period (notifications disabled)

**Fix:**
```bash
# 1. Start the worker if not running
sudo systemctl start sentinel-worker

# 2. Configure notification credentials in sentinel.yaml or via user prefs
# Telegram example — update user notification_prefs:
# (Currently done via direct DB update until settings UI is fully connected)

# 3. Check license status
curl -s -k https://localhost:8443/api/system/license \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool

# 4. Test network connectivity
curl -s https://api.telegram.org/ | head -1  # should return HTML
```

**Verify:** Trigger a test alert (walk in front of camera in a restricted zone), check for notification within 30 seconds.

---

## 3. "The system says camera offline but it's plugged in"

**Symptoms:** Camera shows "Offline" status in the dashboard, but the physical camera is connected.

**Diagnose:**
```bash
# List detected video devices
v4l2-ctl --list-devices

# Check USB connections
lsusb | grep -i cam

# Check dmesg for USB errors
dmesg | tail -20 | grep -i "usb\|video\|cam"

# Check if the pipeline has the camera open
sudo fuser /dev/video*
```

**Root cause:**
- USB cable loose or faulty
- Camera on a USB hub without enough power
- Camera driver not loaded (CSI cameras may need device tree overlay)
- Camera device index changed after reboot (was /dev/video0, now /dev/video2)

**Fix:**
```bash
# 1. Replug the USB camera
# 2. Try a different USB port (prefer ports directly on the Jetson, not a hub)
# 3. If device index changed:
v4l2-ctl --list-devices  # find the new device path
# Update the camera source_uri in the database or restart pipeline with new --source
```

**Verify:** `v4l2-ctl --list-devices` shows the camera, pipeline restarts successfully.

---

## 4. "False alarms keep going off at night"

**Symptoms:** Multiple intrusion/motion alerts during nighttime hours when nobody is present.

**Diagnose:**
```bash
# Check recent alerts and their confidence scores
curl -s -k https://localhost:8443/api/alerts?severity=high&limit=20 \
  -H "Authorization: Bearer $TOKEN" | python3 -c "
import sys, json
alerts = json.load(sys.stdin)
for a in alerts:
    print(f'{a[\"created_at\"][:19]} | {a[\"alert_type\"]:15} | conf={a[\"confidence\"]:.0%} | cam={a[\"camera_id\"]}')"
```

**Root cause:**
- IR camera reflections creating patterns YOLO interprets as objects
- Animals (cats, raccoons) triggering person detection at low confidence
- Headlights from passing cars creating moving shadows
- Confidence threshold too low

**Fix:**
```bash
# 1. Raise confidence threshold
# Edit /opt/sentinel/config/sentinel.yaml:
#   inference:
#     confidence_threshold: 0.7  (was 0.5)
sudo systemctl restart sentinel-inference

# 2. Use time-restricted zones (only alert during business hours)
# Create a zone with active_hours config:
curl -s -k https://localhost:8443/api/zones \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "camera_id": 1,
    "name": "Night Watch",
    "zone_type": "restricted",
    "polygon": [[0,0],[1,0],[1,1],[0,1]],
    "config": {"active_hours": "22:00-06:00", "sensitivity": 0.8}
  }'

# 3. Mark false positives — this data improves the model over time
# In the web UI: click each false alert → "False Positive" button
```

**Verify:** Monitor alerts for the next night. False positive rate should drop significantly with higher threshold.

---

## 5. "The parking counter shows wrong numbers"

**Symptoms:** Parking dashboard shows spots as occupied when they're empty, or vice versa.

**Diagnose:**
```bash
# Check parking zone polygons
curl -s -k https://localhost:8443/api/zones?camera_id=1 \
  -H "Authorization: Bearer $TOKEN" | python3 -c "
import sys, json
for z in json.load(sys.stdin):
    if z['zone_type'] == 'parking_spot':
        print(f'Spot {z[\"id\"]}: {z[\"name\"]} polygon={z[\"polygon\"]}')"

# Check current parking state
curl -s -k https://localhost:8443/api/parking/status \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
```

**Root cause:**
- Parking zone polygons don't align with actual spot positions (camera was moved)
- Camera angle changed, so normalized coordinates are off
- Shadows or adjacent vehicles overlap with spot polygons
- Verification timeout too short (car just arrived, hasn't been verified yet)

**Fix:**
1. Open the camera feed and note where spots actually are
2. Update zone polygons to match current camera view:
```bash
curl -s -k -X PATCH https://localhost:8443/api/zones/<zone_id> \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"polygon": [[0.1, 0.2], [0.25, 0.2], [0.25, 0.5], [0.1, 0.5]]}'
```
3. Restart pipeline to reload zones: `sudo systemctl restart sentinel-inference`

**Verify:** Check parking status matches physical reality.

---

## 6. "The people counter is double-counting"

**Symptoms:** Entry count is much higher than actual foot traffic.

**Diagnose:**
```bash
# Check current counts
curl -s -k https://localhost:8443/api/analytics/people-count \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool

# Check entry line zone placement
curl -s -k https://localhost:8443/api/zones \
  -H "Authorization: Bearer $TOKEN" | python3 -c "
import sys, json
for z in json.load(sys.stdin):
    if z['zone_type'] == 'entry_line':
        print(f'Line {z[\"id\"]}: {z[\"name\"]} points={z[\"polygon\"]}')"
```

**Root cause:**
- Entry line placed where people linger (near a display or desk) — they cross back and forth
- Tracker losing and re-acquiring the same person (creates new track ID, counted again)
- Two entry lines overlapping the same path
- Camera FPS too low, causing large jumps between frames that fragment tracks

**Fix:**
1. Move the entry line to a narrow chokepoint (doorway) where people cross once and keep walking
2. Ensure the line spans the full width of the passage so people can't walk around it
3. If FPS <15, the tracker struggles — check GPU temperature and system load

**Verify:** Stand at the entrance and count 10 people walking in. The counter should match within ±1.

---

## 7. "The web UI is very slow / won't load"

**Symptoms:** Dashboard takes >5 seconds to load, or shows connection error.

**Diagnose:**
```bash
# Is Nginx running?
sudo systemctl status nginx

# Is the API server running?
sudo systemctl status sentinel-api
# Or check for uvicorn:
pgrep -fa uvicorn

# Test the API directly (bypassing Nginx)
curl -s http://localhost:8000/api/health

# Test through Nginx
curl -s -k https://localhost:8443/health

# Check system resources
free -h
df -h /mnt/sentinel-data
```

**Root cause:**
- API server not running
- Nginx not running
- Disk full (SQLite can't write)
- System under heavy memory pressure (swapping)
- Too many alerts in database causing slow queries

**Fix:**
```bash
# 1. Start services
sudo systemctl start nginx
sudo systemctl start sentinel-api  # or start uvicorn manually

# 2. If disk full
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
from sentinel.watchdog.recovery import emergency_cleanup
emergency_cleanup('/mnt/sentinel-data/clips')
"

# 3. If memory pressure — disable desktop
sudo systemctl set-default multi-user.target
sudo reboot
```

**Verify:** `curl -k https://localhost:8443/health` returns `{"status":"ok"}` within 1 second.

---

## 8. "I ran out of storage space"

**Symptoms:** System stops recording clips, web UI may show errors.

**Diagnose:**
```bash
df -h /mnt/sentinel-data
du -sh /mnt/sentinel-data/clips/
du -sh /mnt/sentinel-data/analytics/
du -sh /mnt/sentinel-data/logs/
```

**Root cause:** Clips accumulate faster than retention cleanup removes them, especially with many alerts per day.

**Fix:**
```bash
# 1. Manual cleanup — delete clips older than 7 days
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
from sentinel.watchdog.recovery import cleanup_old_clips
deleted = cleanup_old_clips('/mnt/sentinel-data/clips', retention_days=7)
print(f'Deleted {deleted} files')
"

# 2. Compress existing clips to H.265
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
from sentinel.storage.compression import compress_all_clips
result = compress_all_clips('/mnt/sentinel-data/clips')
print(f'Compressed: {result[\"compressed\"]}, saved: {result[\"bytes_saved\"] / 1024 / 1024:.0f} MB')
"

# 3. Reduce retention period
# Edit /opt/sentinel/config/sentinel.yaml:
#   storage:
#     retention_days: 14  (was 30)

# 4. Raise confidence threshold to generate fewer alerts/clips
```

**Verify:** `df -h /mnt/sentinel-data` shows >20% free space.

---

## 9. "The system rebooted on its own"

**Symptoms:** Customer reports the system was offline briefly and came back up.

**Diagnose:**
```bash
# Check reboot history
last reboot | head -5

# Check for kernel panic or OOM
dmesg | grep -i "oom\|panic\|killed" | tail -10

# Check uptime
uptime

# Check system journal around the time of reboot
sudo journalctl --since "1 hour ago" | grep -i "reboot\|shutdown\|oom\|killed" | head -10
```

**Root cause:**
- Thermal shutdown (GPU >100°C)
- OOM killer terminated critical processes, system became unstable
- Power interruption
- Kernel panic (rare, hardware issue)
- Unattended security update required reboot

**Fix:**
- **Thermal:** Improve ventilation, add a fan. Check `gpu_temp_c` in system health.
- **OOM:** Disable GNOME desktop, reduce memory usage. See scenario #19.
- **Power:** Add a UPS (uninterruptible power supply).
- **Updates:** Check `/var/log/unattended-upgrades/` for recent update activity.

**Verify:** Monitor uptime over next 48 hours. If it reboots again, check dmesg immediately after.

---

## 10. "My Telegram/WhatsApp notifications stopped"

**Symptoms:** Was receiving notifications before, now stopped.

**Diagnose:**
```bash
# Check worker logs for Telegram errors
sudo journalctl -u sentinel-worker --no-pager -n 50 | grep -i "telegram\|whatsapp\|error"

# Check if the bot token is still valid (Telegram)
curl -s "https://api.telegram.org/bot<BOT_TOKEN>/getMe" | python3 -m json.tool

# Check license status
curl -s -k https://localhost:8443/api/system/license \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
```

**Root cause:**
- Telegram bot token was revoked (customer created a new bot)
- Twilio account ran out of credit
- License expired past 7-day grace period
- Alert worker crashed and wasn't restarted
- SMS rate limiting kicked in (max 1 per alert type per 5 minutes)

**Fix:**
- **Token revoked:** Get new bot token from @BotFather, update config
- **Twilio credit:** Customer tops up their Twilio account
- **License expired:** Generate and install a new license key
- **Worker crashed:** `sudo systemctl restart sentinel-worker`
- **Rate limited:** This is by design — wait 5 minutes or check a different alert type

**Verify:** Trigger a test alert, notification should arrive within 30 seconds.

---

## 11. "I can't log in to the web interface"

**Symptoms:** Login page shows "Invalid email or password" or doesn't load at all.

**Diagnose:**
```bash
# Test API health
curl -s -k https://localhost:8443/health

# Test login directly
curl -s -k https://localhost:8443/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"admin@sentinel.local","password":"test"}' | python3 -m json.tool

# Check if the database exists and has users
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
            print(f'{u.email} role={u.role} active={u.is_active}')
    await engine.dispose()
asyncio.run(check())
"
```

**Root cause:**
- Wrong password (customer forgot it)
- API server not running
- Database file missing or corrupted
- Browser caching an old invalid JWT token

**Fix:**
```bash
# 1. Reset password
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
    await engine.dispose()
asyncio.run(reset())
"

# 2. Clear browser cache or try incognito mode

# 3. If database missing, reinitialize:
sudo -u sentinel /opt/sentinel/venv/bin/python scripts/init_db.py
```

**Verify:** Login with the new password.

---

## 12. "The video clips are corrupted or won't play"

**Symptoms:** Clicking a clip in the Alerts page shows a blank player or error.

**Diagnose:**
```bash
# Check if clip files exist
ls -la /mnt/sentinel-data/clips/1/1/$(date +%Y-%m-%d)/

# Try to play a clip with ffprobe
ffprobe /mnt/sentinel-data/clips/1/1/2026-03-15/abc123.mp4 2>&1 | tail -5

# Check clip sizes (very small = incomplete recording)
find /mnt/sentinel-data/clips -name "*.mp4" -size -10k -exec ls -lh {} \;
```

**Root cause:**
- Pipeline crashed during post-roll recording (clip is truncated)
- OpenCV's mp4v codec not supported by browser (needs H.264)
- Nginx isn't serving the clips directory correctly
- File permissions prevent Nginx from reading clips

**Fix:**
```bash
# 1. Re-encode a corrupt clip
ffmpeg -y -i /path/to/clip.mp4 -c:v libx264 -crf 23 /path/to/clip_fixed.mp4

# 2. Check Nginx clips config
grep -A3 "location /clips" /etc/nginx/sites-available/sentinel

# 3. Fix permissions
sudo chown -R sentinel:sentinel /mnt/sentinel-data/clips
sudo chmod -R 755 /mnt/sentinel-data/clips
```

**Verify:** Refresh the alert page and try playing the clip.

---

## 13. "High GPU temperature warning"

**Symptoms:** Dashboard shows GPU temp >80°C, FPS may have dropped.

**Diagnose:**
```bash
# Current temperatures
cat /sys/devices/virtual/thermal/thermal_zone*/temp 2>/dev/null | while read t; do echo "$((t/1000))°C"; done

# Fan status (if available)
cat /sys/devices/pwm-fan/target_pwm 2>/dev/null

# Check if throttling is active
sudo journalctl -u sentinel-watchdog --no-pager -n 20 | grep -i "throttle\|temp"
```

**Root cause:** Inadequate cooling. The Jetson Orin Nano can handle brief spikes to 85°C but sustained high temps reduce lifespan.

**Fix:**
1. Ensure the Jetson is not enclosed in a sealed box — needs airflow
2. Add a small 5V fan pointed at the heatsink
3. If in a hot environment (>35°C ambient), consider a larger heatsink
4. The watchdog automatically: reduces FPS at 80°C, throttles at 85°C, pauses at 90°C

**Verify:** Temperature should drop below 75°C within 5 minutes of improved cooling.

---

## 14. "License expired warning"

**Symptoms:** Dashboard shows "License Expired" banner.

**Diagnose:**
```bash
curl -s -k https://localhost:8443/api/system/license \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
```

**Root cause:** License expiry date has passed.

**Fix:**
```bash
# Generate a new license on your admin machine:
python scripts/generate_license.py \
  --customer "Customer Name" \
  --device-id <DEVICE_ID_FROM_ABOVE> \
  --expiry 2027-03-15 \
  --cameras 2 \
  --output new_license.key

# Install on the Jetson:
scp new_license.key jetson:/opt/sentinel/config/license.key
ssh jetson 'sudo chown sentinel:sentinel /opt/sentinel/config/license.key'
# No restart needed — license is checked on each API call
```

**Grace period:** Notifications continue for 7 days after expiry, then stop. Cameras always keep recording regardless of license status.

**Verify:** Refresh dashboard — banner should disappear. `GET /api/system/license` should show `expired: false`.

---

## 15. "The system detected a fight but it was just people hugging"

**Symptoms:** Fight detection (Tier 2/Beta) triggers on normal social interactions.

**Root cause:** This is a known limitation. Tier 2 behaviors (fight, vandalism) use pose estimation heuristics that can't reliably distinguish aggressive from friendly physical contact. This is why they're labeled "Beta" in the spec.

**Fix:**
1. Mark as false positive in the UI (this trains the model to be less sensitive)
2. Raise the fight detection confidence threshold
3. Disable fight detection for this camera if the false positive rate is too high
4. Consider disabling Tier 2 behaviors entirely if not needed

**Verify:** False positive rate should be tracked at `GET /api/analytics/alert-summary`.

---

## 16. "How do I add a new camera?"

**Steps:**
1. Physically connect the camera (USB or CSI)
2. Open Settings in the dashboard
3. Click "+ Add Camera"
4. Enter: name, type (USB/CSI/RTSP), source URI (`/dev/video0` for USB)
5. Click Save
6. Restart the pipeline to pick up the new camera:
   ```bash
   sudo systemctl restart sentinel-inference
   ```

Or via API:
```bash
curl -s -k https://localhost:8443/api/cameras \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"Back Door","source_type":"usb","source_uri":"/dev/video1"}'
```

---

## 17. "How do I change my notification settings?"

Currently notification credentials are configured in `/opt/sentinel/config/sentinel.yaml` on the Jetson. The Settings page in the dashboard shows the channels but credential entry is done via config file or API.

**For Telegram:**
```yaml
# In sentinel.yaml or via user notification_prefs in the database
# The user's notification_prefs JSON should look like:
# {"telegram": {"enabled": true, "chat_id": "123456", "bot_token": "123:ABC..."}}
```

---

## 18. "How do I export my analytics data?"

```bash
# Alert summary
curl -s -k https://localhost:8443/api/analytics/alert-summary?days=30 \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool

# All alerts as JSON (pipe to file)
curl -s -k https://localhost:8443/api/alerts?limit=200 \
  -H "Authorization: Bearer $TOKEN" > alerts_export.json

# Direct database export
ssh jetson 'sudo cp /mnt/sentinel-data/analytics/sentinel.db /tmp/ && sudo chmod 644 /tmp/sentinel.db'
scp jetson:/tmp/sentinel.db ./sentinel_backup.db
# Open with any SQLite viewer (DB Browser for SQLite, etc.)
```

---

## 19. "The system is running slow / low FPS"

**Diagnose:**
```bash
# Check system resources
free -h
df -h
cat /sys/devices/virtual/thermal/thermal_zone*/temp | while read t; do echo "$((t/1000))°C"; done

# Check FPS — watch pipeline logs
sudo journalctl -u sentinel-inference -f  # look for processing times

# Check what's consuming CPU/memory
top -bn1 | head -20
```

**Root cause:** Usually thermal throttling, memory pressure, or disk I/O contention.

**Fix:**
```bash
# 1. Disable desktop environment (saves ~877 MB RAM)
sudo systemctl set-default multi-user.target
sudo reboot

# 2. Disable Docker if not using it
sudo systemctl disable docker containerd
sudo systemctl stop docker containerd

# 3. Switch to YOLOv8n (nano) for faster inference
# Edit sentinel.yaml: inference.model_name: "yolov8n"
# Build the engine if not already built, then restart pipeline

# 4. Reduce camera resolution to 720p
# Edit camera config or re-add with lower resolution
```

**Verify:** FPS should be >25 for a single camera stream.

---

## 20. "I want to move a camera to a different location"

**What needs to be redone:**

1. **Physical move** — unplug, remount at new location, replug
2. **Verify camera detected:** `v4l2-ctl --list-devices`
3. **Update zones** — old zone polygons won't match the new camera view. Delete old zones and create new ones for the new view:
   ```bash
   # Delete old zones
   curl -s -k -X DELETE https://localhost:8443/api/zones/<zone_id> \
     -H "Authorization: Bearer $TOKEN"

   # Create new zones matching the new view
   curl -s -k https://localhost:8443/api/zones \
     -H "Authorization: Bearer $TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"camera_id":1,"name":"New Entrance","zone_type":"entry_line","polygon":[[0.3,0.5],[0.7,0.5]]}'
   ```
4. **Restart pipeline:** `sudo systemctl restart sentinel-inference`
5. **Verify:** Check Live View shows the new angle, test that zones trigger correctly

**What does NOT need to be redone:** Camera name, notification settings, alert history, analytics data — all preserved.
