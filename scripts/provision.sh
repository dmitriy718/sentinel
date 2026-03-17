#!/usr/bin/env bash
# =============================================================================
# Sentinel AI — Fresh Jetson Provisioning Script
#
# Replicates the full Sentinel setup on a new Jetson Orin Nano.
# Run on the Jetson as root or with sudo.
#
# Usage:
#   sudo bash provision.sh \
#     --customer "Acme Corp" \
#     --cameras 2 \
#     --tier standard \
#     --template retail
# =============================================================================

set -euo pipefail

# --- Defaults ---
CUSTOMER_NAME="Default Customer"
NUM_CAMERAS=1
TIER="basic"
TEMPLATE=""
SENTINEL_DIR="/opt/sentinel"
DATA_DIR="/mnt/sentinel-data"

# --- Parse arguments ---
while [[ $# -gt 0 ]]; do
  case $1 in
    --customer)  CUSTOMER_NAME="$2"; shift 2;;
    --cameras)   NUM_CAMERAS="$2"; shift 2;;
    --tier)      TIER="$2"; shift 2;;
    --template)  TEMPLATE="$2"; shift 2;;
    -h|--help)
      echo "Usage: sudo bash provision.sh --customer NAME --cameras N --tier TIER --template TEMPLATE"
      echo ""
      echo "Options:"
      echo "  --customer   Customer/business name"
      echo "  --cameras    Number of cameras (1-4)"
      echo "  --tier       Subscription tier: basic, standard, premium"
      echo "  --template   Config template: retail, parking, warehouse, restaurant"
      exit 0;;
    *) echo "Unknown option: $1"; exit 1;;
  esac
done

echo "============================================"
echo "  Sentinel AI Provisioning"
echo "  Customer: $CUSTOMER_NAME"
echo "  Cameras:  $NUM_CAMERAS"
echo "  Tier:     $TIER"
echo "  Template: ${TEMPLATE:-none}"
echo "============================================"
echo ""

# --- 1. System updates ---
echo "[1/10] Updating system packages..."
apt update -qq && apt upgrade -y -qq

# --- 2. Create sentinel user ---
echo "[2/10] Creating sentinel user..."
id sentinel &>/dev/null || useradd -r -m -d "$SENTINEL_DIR" -s /bin/bash sentinel
usermod -aG video sentinel
usermod -aG render sentinel

# --- 3. Create data directories ---
echo "[3/10] Setting up data directories..."
mkdir -p "$DATA_DIR"/{clips,analytics,models,logs,backups,exports}
chown -R sentinel:sentinel "$DATA_DIR"
chmod -R 775 "$DATA_DIR"

# --- 4. Security hardening ---
echo "[4/10] Hardening security..."
# Firewall
apt install -y -qq ufw
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp comment 'SSH'
ufw allow 443/tcp comment 'HTTPS'
ufw allow 8443/tcp comment 'Sentinel Web UI'
ufw --force enable

# fail2ban
apt install -y -qq fail2ban
cat > /etc/fail2ban/jail.local << 'EOF'
[sshd]
enabled = true
port = ssh
maxretry = 5
bantime = 3600
findtime = 600
EOF
systemctl enable fail2ban
systemctl restart fail2ban

# SSH hardening
sed -i 's/^#*PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
sed -i 's/^#*KbdInteractiveAuthentication.*/KbdInteractiveAuthentication no/' /etc/ssh/sshd_config
systemctl restart sshd

# CUDA library path
echo "/usr/local/cuda/lib64" > /etc/ld.so.conf.d/cuda.conf
ldconfig 2>/dev/null || true

# Log rotation
cat > /etc/logrotate.d/sentinel << 'EOF'
/mnt/sentinel-data/logs/*.log {
    daily
    rotate 14
    compress
    delaycompress
    missingok
    notifempty
    create 0640 sentinel sentinel
}
EOF

# --- 5. Python environment ---
echo "[5/10] Setting up Python environment..."
apt install -y -qq python3-venv python3-pip python3-dev
mkdir -p "$SENTINEL_DIR"
chown -R sentinel:sentinel "$SENTINEL_DIR"
sudo -u sentinel python3 -m venv "$SENTINEL_DIR/venv"
sudo -u sentinel "$SENTINEL_DIR/venv/bin/pip" install --upgrade pip setuptools wheel -q

# Install requirements
if [ -f "$SENTINEL_DIR/requirements.txt" ]; then
  sudo -u sentinel "$SENTINEL_DIR/venv/bin/pip" install -r "$SENTINEL_DIR/requirements.txt" -q
fi

# Link system GPU packages into venv
PYVER=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
VENV_SITE="$SENTINEL_DIR/venv/lib/python${PYVER}/site-packages"
for pkg in cv2 tensorrt tensorrt_dispatch tensorrt_lean; do
  ln -sf "/usr/lib/python${PYVER}/dist-packages/$pkg" "$VENV_SITE/$pkg" 2>/dev/null || true
done

# --- 6. Redis ---
echo "[6/10] Setting up Redis..."
apt install -y -qq redis-server
cat > /etc/redis/sentinel-overrides.conf << 'EOF'
bind 127.0.0.1
maxmemory 100mb
maxmemory-policy allkeys-lru
save ""
appendonly no
EOF
grep -q 'sentinel-overrides' /etc/redis/redis.conf || \
  echo "include /etc/redis/sentinel-overrides.conf" >> /etc/redis/redis.conf
systemctl enable redis-server
systemctl restart redis-server

# --- 7. Nginx ---
echo "[7/10] Setting up Nginx with TLS..."
apt install -y -qq nginx
mkdir -p /etc/nginx/ssl
openssl req -x509 -nodes -days 3650 -newkey rsa:2048 \
  -keyout /etc/nginx/ssl/sentinel.key \
  -out /etc/nginx/ssl/sentinel.crt \
  -subj "/C=US/ST=State/L=City/O=Sentinel AI/CN=sentinel.local" 2>/dev/null
chmod 600 /etc/nginx/ssl/sentinel.key

cat > /etc/nginx/sites-available/sentinel << 'NGINX'
server {
    listen 8443 ssl http2;
    server_name _;
    ssl_certificate /etc/nginx/ssl/sentinel.crt;
    ssl_certificate_key /etc/nginx/ssl/sentinel.key;
    ssl_protocols TLSv1.3;
    add_header Strict-Transport-Security "max-age=31536000" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header X-Frame-Options "SAMEORIGIN" always;
    add_header Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self' ws: wss:; media-src 'self' blob:; frame-ancestors 'self';" always;

    location /api/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
    }
    location /ws/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 86400;
    }
    location / {
        root /opt/sentinel/sentinel/web/static;
        try_files $uri $uri/ /index.html;
    }
    location /clips/ {
        alias /mnt/sentinel-data/clips/;
        add_header Cache-Control "private, no-cache";
    }
    location /health {
        proxy_pass http://127.0.0.1:8000/api/health;
    }
}
NGINX

ln -sf /etc/nginx/sites-available/sentinel /etc/nginx/sites-enabled/sentinel
rm -f /etc/nginx/sites-enabled/default
nginx -t && systemctl restart nginx
systemctl enable nginx

# --- 8. Generate device ID and admin credentials ---
echo "[8/10] Generating device identity..."
DEVICE_ID=$(cat /etc/machine-id | head -c 16)
ADMIN_PASSWORD=$(openssl rand -base64 12 | tr -dc 'a-zA-Z0-9' | head -c 16)
SLUG=$(echo "$CUSTOMER_NAME" | tr '[:upper:]' '[:lower:]' | tr ' ' '-' | tr -cd 'a-z0-9-')

echo "Device ID: $DEVICE_ID"
echo "Admin password: $ADMIN_PASSWORD"

# --- 9. Initialize database with customer info ---
echo "[9/10] Initializing database..."
sudo -u sentinel "$SENTINEL_DIR/venv/bin/python" -c "
import asyncio, sys
sys.path.insert(0, '$SENTINEL_DIR')
from sentinel.config import load_config
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password

async def init():
    config = load_config()
    engine = get_engine(config.database.url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async for session in get_session(engine):
        from sqlalchemy import select
        result = await session.execute(select(Tenant).where(Tenant.slug == '$SLUG'))
        if result.scalar_one_or_none() is None:
            tenant = Tenant(
                name='$CUSTOMER_NAME',
                slug='$SLUG',
                subscription_tier='$TIER',
            )
            session.add(tenant)
            await session.flush()
            admin = User(
                tenant_id=tenant.id,
                email='admin@sentinel.local',
                password_hash=hash_password('$ADMIN_PASSWORD'),
                role='admin',
            )
            session.add(admin)
            await session.commit()
            print(f'Created tenant: $CUSTOMER_NAME (id={tenant.id})')
        else:
            print('Tenant already exists')
    await engine.dispose()

asyncio.run(init())
"

# --- 10. Install systemd services ---
echo "[10/10] Installing systemd services..."
cp "$SENTINEL_DIR/systemd/"*.service /etc/systemd/system/ 2>/dev/null || true
systemctl daemon-reload
systemctl enable sentinel-api sentinel-inference sentinel-worker sentinel-watchdog 2>/dev/null || true

echo ""
echo "============================================"
echo "  Sentinel AI Provisioning Complete!"
echo "============================================"
echo ""
echo "  Customer:    $CUSTOMER_NAME"
echo "  Device ID:   $DEVICE_ID"
echo "  Dashboard:   https://$(hostname -I | awk '{print $1}'):8443"
echo "  Login:       admin@sentinel.local"
echo "  Password:    $ADMIN_PASSWORD"
echo ""
echo "  Start services:"
echo "    sudo systemctl start sentinel-api sentinel-inference"
echo ""
echo "  IMPORTANT: Save the admin password above!"
echo "============================================"
