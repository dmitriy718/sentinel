# Deployment Guide

How to deploy code updates to a customer's Jetson device, verify the deployment, and roll back if something goes wrong.

## Prerequisites

- SSH access to the customer's Jetson (`ssh jetson` or `ssh sentinel@<ip>`)
- The updated code on your local machine (or a staging server)
- The customer has been notified of the maintenance window (downtime is typically under 2 minutes)

## Pre-Deployment Checklist

Before deploying, verify the current state:

```bash
# SSH into the Jetson
ssh jetson

# Record current state for rollback reference
uptime
sudo systemctl status sentinel-api sentinel-inference sentinel-worker sentinel-watchdog
curl -s http://127.0.0.1:8000/api/health
```

## Step 1: Create a Backup

Always back up before deploying:

```bash
ssh jetson << 'REMOTE'
# Backup the database
sudo -u sentinel cp /mnt/sentinel-data/analytics/sentinel.db \
  /mnt/sentinel-data/backups/sentinel_pre_deploy_$(date +%Y%m%d_%H%M%S).db

# Backup the current code
sudo tar czf /mnt/sentinel-data/backups/sentinel_code_$(date +%Y%m%d_%H%M%S).tar.gz \
  -C /opt sentinel/sentinel sentinel/scripts sentinel/setup.py sentinel/config

# Backup the config
sudo cp /opt/sentinel/config/sentinel.yaml \
  /mnt/sentinel-data/backups/sentinel_yaml_$(date +%Y%m%d_%H%M%S).yaml

echo "Backup complete"
ls -lh /mnt/sentinel-data/backups/ | tail -5
REMOTE
```

## Step 2: Deploy Code Updates

### Option A: rsync (Recommended)

Use rsync to push only changed files. This is the fastest method and preserves file permissions.

```bash
# From your local machine, sync the Python package:
rsync -avz --delete \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='.git' \
  --exclude='node_modules' \
  --exclude='venv' \
  --exclude='*.engine' \
  ./sentinel/ jetson:/opt/sentinel/sentinel/

# Sync scripts:
rsync -avz \
  --exclude='__pycache__' \
  ./scripts/ jetson:/opt/sentinel/scripts/

# Sync setup.py if dependencies changed:
rsync -avz ./setup.py jetson:/opt/sentinel/setup.py
```

### Option B: rsync from Staging Server

If you have a staging/build server:

```bash
rsync -avz --delete \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='venv' \
  staging:/opt/sentinel/sentinel/ jetson:/opt/sentinel/sentinel/
```

### Option C: Full Package Tar

For major updates or new installations:

```bash
# On your local machine, create the package:
tar czf sentinel-update.tar.gz \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='venv' \
  --exclude='node_modules' \
  --exclude='.git' \
  sentinel/ scripts/ setup.py

# Copy to Jetson:
scp sentinel-update.tar.gz jetson:/tmp/

# On the Jetson, extract:
ssh jetson << 'REMOTE'
cd /opt/sentinel
sudo -u sentinel tar xzf /tmp/sentinel-update.tar.gz
rm /tmp/sentinel-update.tar.gz
REMOTE
```

## Step 3: Deploy Frontend Updates

If the React SPA was updated:

```bash
# Build locally first (or use a CI artifact):
cd frontend && npm run build

# Sync the build output to the Jetson:
rsync -avz --delete ./frontend/dist/ jetson:/opt/sentinel/frontend/dist/
```

NGINX serves files from the frontend dist directory. No NGINX restart is needed for static file updates.

## Step 4: Install New Dependencies (If Needed)

If `setup.py` or requirements changed:

```bash
ssh jetson << 'REMOTE'
sudo -u sentinel /opt/sentinel/venv/bin/pip install -e /opt/sentinel/
REMOTE
```

## Step 5: Apply Config Changes (If Needed)

If `sentinel.yaml` needs updating:

```bash
# Push updated config:
scp config/sentinel.yaml jetson:/opt/sentinel/config/sentinel.yaml
ssh jetson 'sudo chown sentinel:sentinel /opt/sentinel/config/sentinel.yaml'
```

Or edit in place:

```bash
ssh jetson 'sudo -u sentinel vi /opt/sentinel/config/sentinel.yaml'
```

## Step 6: Apply Database Migrations (If Needed)

If the database schema changed:

```bash
ssh jetson << 'REMOTE'
# Back up DB first (if not already done)
sudo -u sentinel cp /mnt/sentinel-data/analytics/sentinel.db \
  /mnt/sentinel-data/backups/sentinel_pre_migrate_$(date +%Y%m%d_%H%M%S).db

# Run migration script
sudo -u sentinel /opt/sentinel/venv/bin/python /opt/sentinel/scripts/init_db.py
REMOTE
```

## Step 7: Restart Services

Restart services in dependency order:

```bash
ssh jetson << 'REMOTE'
# Stop services (reverse dependency order)
sudo systemctl stop sentinel-watchdog
sudo systemctl stop sentinel-inference
sudo systemctl stop sentinel-worker
sudo systemctl stop sentinel-api

# Start services (dependency order)
sudo systemctl start sentinel-api
sleep 2
sudo systemctl start sentinel-worker
sudo systemctl start sentinel-inference
sudo systemctl start sentinel-watchdog

echo "Services restarted"
REMOTE
```

Shortcut for minor updates (services have auto-restart on failure):

```bash
ssh jetson 'sudo systemctl restart sentinel-api sentinel-worker sentinel-inference sentinel-watchdog'
```

## Step 8: Verify Health

```bash
ssh jetson << 'REMOTE'
echo "=== SERVICE STATUS ==="
for svc in sentinel-api sentinel-inference sentinel-worker sentinel-watchdog nginx redis-server; do
  printf "%-25s %s\n" "$svc" "$(systemctl is-active $svc)"
done

echo ""
echo "=== API HEALTH ==="
curl -s http://127.0.0.1:8000/api/health

echo ""
echo "=== API VERSION ==="
curl -s http://127.0.0.1:8000/api/health | python3 -c "import sys,json; print(json.load(sys.stdin).get('version','unknown'))"

echo ""
echo "=== REDIS FRAME CHECK ==="
redis-cli EXISTS sentinel:frame:1
# Should return 1 if inference is running

echo ""
echo "=== RECENT LOGS (errors only) ==="
sudo journalctl -u sentinel-api --no-pager -n 10 --since "2 minutes ago" 2>/dev/null | grep -i error || echo "No API errors"
sudo journalctl -u sentinel-inference --no-pager -n 10 --since "2 minutes ago" 2>/dev/null | grep -i error || echo "No inference errors"
sudo journalctl -u sentinel-worker --no-pager -n 10 --since "2 minutes ago" 2>/dev/null | grep -i error || echo "No worker errors"
REMOTE
```

### Verification Checklist

- [ ] All 4 sentinel services active
- [ ] NGINX active
- [ ] Redis responding to ping
- [ ] `/api/health` returns `{"status":"ok"}`
- [ ] `sentinel:frame:1` exists in Redis (inference publishing frames)
- [ ] No errors in recent journal logs
- [ ] Dashboard loads in the browser (`https://<ip>:8443`)
- [ ] Live View shows camera feed
- [ ] Test alert triggers and notification arrives (if possible)

## Rollback Procedure

If the deployment caused issues, roll back immediately.

### Quick Rollback (Code Only)

```bash
ssh jetson << 'REMOTE'
# Stop all services
sudo systemctl stop sentinel-api sentinel-worker sentinel-inference sentinel-watchdog

# Restore code from backup
LATEST_CODE=$(ls -t /mnt/sentinel-data/backups/sentinel_code_*.tar.gz | head -1)
if [ -n "$LATEST_CODE" ]; then
  echo "Restoring from: $LATEST_CODE"
  sudo -u sentinel tar xzf "$LATEST_CODE" -C /opt
  echo "Code restored"
else
  echo "ERROR: No code backup found"
fi

# Restore config if it was changed
LATEST_YAML=$(ls -t /mnt/sentinel-data/backups/sentinel_yaml_*.yaml | head -1)
if [ -n "$LATEST_YAML" ]; then
  sudo -u sentinel cp "$LATEST_YAML" /opt/sentinel/config/sentinel.yaml
  echo "Config restored"
fi

# Start services
sudo systemctl start sentinel-api sentinel-worker sentinel-inference sentinel-watchdog

# Verify
sleep 3
for svc in sentinel-api sentinel-inference sentinel-worker sentinel-watchdog; do
  printf "%-25s %s\n" "$svc" "$(systemctl is-active $svc)"
done
curl -s http://127.0.0.1:8000/api/health
REMOTE
```

### Full Rollback (Code + Database)

Only use this if the migration corrupted the database. This loses any data created after the backup.

```bash
ssh jetson << 'REMOTE'
# Stop all services
sudo systemctl stop sentinel-api sentinel-worker sentinel-inference sentinel-watchdog

# Restore code
LATEST_CODE=$(ls -t /mnt/sentinel-data/backups/sentinel_code_*.tar.gz | head -1)
sudo -u sentinel tar xzf "$LATEST_CODE" -C /opt

# Restore database
LATEST_DB=$(ls -t /mnt/sentinel-data/backups/sentinel_pre_deploy_*.db /mnt/sentinel-data/backups/sentinel_pre_migrate_*.db 2>/dev/null | head -1)
if [ -n "$LATEST_DB" ]; then
  echo "Restoring DB from: $LATEST_DB"
  sudo -u sentinel cp "$LATEST_DB" /mnt/sentinel-data/analytics/sentinel.db
  echo "Database restored"
else
  echo "ERROR: No database backup found"
fi

# Restore config
LATEST_YAML=$(ls -t /mnt/sentinel-data/backups/sentinel_yaml_*.yaml | head -1)
if [ -n "$LATEST_YAML" ]; then
  sudo -u sentinel cp "$LATEST_YAML" /opt/sentinel/config/sentinel.yaml
fi

# Start services
sudo systemctl start sentinel-api sentinel-worker sentinel-inference sentinel-watchdog
sleep 3
curl -s http://127.0.0.1:8000/api/health
REMOTE
```

## Deploying Systemd Service Changes

If the service unit files themselves need updating:

```bash
# Push updated service files
scp systemd/sentinel-api.service jetson:/tmp/
scp systemd/sentinel-worker.service jetson:/tmp/
scp systemd/sentinel-inference.service jetson:/tmp/
scp systemd/sentinel-watchdog.service jetson:/tmp/

ssh jetson << 'REMOTE'
sudo cp /tmp/sentinel-*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart sentinel-api sentinel-worker sentinel-inference sentinel-watchdog
rm /tmp/sentinel-*.service
REMOTE
```

## Deploying NGINX Config Changes

```bash
scp nginx/sentinel.conf jetson:/tmp/sentinel

ssh jetson << 'REMOTE'
sudo cp /tmp/sentinel /etc/nginx/sites-available/sentinel
sudo nginx -t   # Test config before reloading
if [ $? -eq 0 ]; then
  sudo systemctl reload nginx
  echo "NGINX reloaded"
else
  echo "ERROR: NGINX config test failed, not reloading"
fi
rm /tmp/sentinel
REMOTE
```

## Deploying Model Updates

If a new TensorRT engine needs to be built (engine files are device-specific and must be built on the target Jetson):

```bash
# Push new PyTorch weights
scp models/yolov8s_custom.pt jetson:/mnt/sentinel-data/models/yolov8s.pt

ssh jetson << 'REMOTE'
sudo chown sentinel:sentinel /mnt/sentinel-data/models/yolov8s.pt

# Remove old engine (forces rebuild)
sudo rm -f /mnt/sentinel-data/models/yolov8s_fp16.engine
sudo rm -f /mnt/sentinel-data/models/yolov8s_fp16.json

# Build new engine (takes 5-15 minutes on Orin Nano)
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
from sentinel.inference.engine import ModelManager
mm = ModelManager('/mnt/sentinel-data/models')
mm.export_to_engine('yolov8s', 'fp16', 640)
print('Engine built')
"

# Restart inference to use new model
sudo systemctl restart sentinel-inference
REMOTE
```

## Deploying License Updates

```bash
# Generate license on your admin machine
python scripts/generate_license.py \
  --customer "Customer Name" \
  --device-id <DEVICE_ID> \
  --expiry 2027-03-15 \
  --cameras 2 \
  --output new_license.key

# Push to Jetson
scp new_license.key jetson:/opt/sentinel/config/license.key
ssh jetson 'sudo chown sentinel:sentinel /opt/sentinel/config/license.key'
# No restart needed — license is checked on each API call
```

## Multi-Device Fleet Deployment

For deploying to multiple Jetsons:

```bash
# Define target devices
DEVICES="jetson-site-a jetson-site-b jetson-site-c"

for device in $DEVICES; do
  echo "=== Deploying to $device ==="

  # Sync code
  rsync -avz --delete \
    --exclude='__pycache__' --exclude='*.pyc' --exclude='venv' \
    ./sentinel/ $device:/opt/sentinel/sentinel/

  # Restart services
  ssh $device 'sudo systemctl restart sentinel-api sentinel-worker sentinel-inference sentinel-watchdog'

  # Verify
  ssh $device 'curl -s http://127.0.0.1:8000/api/health'

  echo "=== $device done ==="
  echo ""
done
```
