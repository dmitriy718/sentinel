# Sub-Project 1: Foundation — Implementation Plan

> **For agentic workers:** REQUIRED: Use superpowers:subagent-driven-development (if subagents available) or superpowers:executing-plans to implement this plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Establish a hardened, production-ready Jetson Orin Nano environment with SSD storage, both cameras verified, Python virtual environment with all dependencies, Redis, Nginx with TLS, and the base Sentinel project scaffolding — ready for Sub-Project 2 (Detection + Alerts) to build on.

**Architecture:** All work happens on the Jetson via SSH (`ssh jetson`). The system is hardened (firewall, fail2ban, key-only SSH), a dedicated `sentinel` user owns all application files, and the Python project is scaffolded at `/opt/sentinel/` with config, models, tests, and systemd directories ready. Both cameras (CSI + USB) are verified producing frames.

**Tech Stack:** Ubuntu (JetPack 6.1+), Python 3.10+, Redis, Nginx, UFW, fail2ban, OpenCV (GStreamer build), SQLAlchemy, FastAPI, ext4 SSD

**Spec Reference:** `docs/superpowers/specs/2026-03-14-sentinel-ai-design.md` — Sections 1, 2, 3, 4, 10, 11

---

## Chunk 1: System Setup & Hardening

### Task 1: Verify SSH and JetPack Version

**Files:** None (system verification only)

- [ ] **Step 1: SSH into the Jetson**

```bash
ssh jetson
```

Expected: Successful login as `dima`.

- [ ] **Step 2: Verify JetPack version**

```bash
cat /etc/nv_tegra_release
dpkg -l | grep nvidia-jetpack
```

Expected: JetPack 6.1+ (L4T R36.x). If older, stop and coordinate with the user to reflash.

- [ ] **Step 3: Check available memory and GPU**

```bash
free -h
cat /proc/device-tree/model
timeout 3 tegrastats --interval 1000 || true
```

Expected: ~8GB total RAM, Orin Nano model, tegrastats showing GPU/CPU utilization.

- [ ] **Step 4: Update all system packages**

```bash
sudo apt update && sudo apt upgrade -y
sudo apt autoremove -y
```

Expected: All packages at latest JetPack-compatible versions. May require reboot.

- [ ] **Step 5: Reboot if kernel was updated**

```bash
sudo reboot
```

Wait 30 seconds, then reconnect: `ssh jetson`

---

### Task 2: Mount External SSD

**Files:**
- Modify: `/etc/fstab`

- [ ] **Step 1: Identify the SSD device**

```bash
lsblk -f
```

Expected: An unmounted disk (likely `/dev/sda` or `/dev/nvme0n1`). Note the device name.

- [ ] **Step 2: Create ext4 filesystem (if not already formatted)**

```bash
# Replace /dev/sdX with actual device from Step 1
sudo mkfs.ext4 -L sentinel-data /dev/sdX
```

Expected: Filesystem created. **WARNING: This erases all data on the device.** Skip if already formatted.

- [ ] **Step 3: Create mount point and mount**

```bash
sudo mkdir -p /mnt/sentinel-data
sudo mount /dev/sdX /mnt/sentinel-data
```

Expected: No errors. `df -h /mnt/sentinel-data` shows the SSD capacity.

- [ ] **Step 4: Add to fstab for persistent mount**

Get the UUID:
```bash
sudo blkid /dev/sdX
```

Add to `/etc/fstab`:
```
UUID=<uuid-from-blkid>  /mnt/sentinel-data  ext4  defaults,noatime  0  2
```

- [ ] **Step 5: Verify fstab works**

```bash
sudo umount /mnt/sentinel-data
sudo mount -a
df -h /mnt/sentinel-data
```

Expected: SSD mounted at `/mnt/sentinel-data` via fstab entry.

- [ ] **Step 6: Create directory structure**

```bash
sudo mkdir -p /mnt/sentinel-data/{clips,analytics,models,logs,backups,exports}
```

Expected: All six directories exist under `/mnt/sentinel-data/`.

---

### Task 3: Create Sentinel System User

**Files:** None (system config)

- [ ] **Step 1: Create the sentinel user**

```bash
sudo useradd -r -m -d /opt/sentinel -s /bin/bash sentinel
```

Expected: User `sentinel` created with home at `/opt/sentinel`.

- [ ] **Step 2: Set ownership on data directory**

```bash
sudo chown -R sentinel:sentinel /mnt/sentinel-data
```

Expected: `ls -la /mnt/sentinel-data` shows `sentinel` as owner.

- [ ] **Step 3: Set ownership on application directory**

```bash
sudo mkdir -p /opt/sentinel
sudo chown -R sentinel:sentinel /opt/sentinel
```

Expected: `/opt/sentinel` owned by `sentinel`.

- [ ] **Step 4: Add dima to sentinel group (for development)**

```bash
sudo usermod -aG sentinel dima
```

Expected: `dima` can access sentinel-owned files via group permissions.

---

### Task 4: Security Hardening

**Files:**
- Modify: `/etc/ssh/sshd_config`

- [ ] **Step 1: Disable password SSH login**

```bash
sudo sed -i 's/^#*PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
sudo sed -i 's/^#*ChallengeResponseAuthentication.*/ChallengeResponseAuthentication no/' /etc/ssh/sshd_config
sudo sed -i 's/^#*KbdInteractiveAuthentication.*/KbdInteractiveAuthentication no/' /etc/ssh/sshd_config
sudo systemctl restart sshd
```

Expected: `sshd_config` has `PasswordAuthentication no`. Verify you can still SSH in with key before closing current session.

- [ ] **Step 2: Configure UFW firewall**

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp comment 'SSH'
sudo ufw allow 443/tcp comment 'HTTPS'
sudo ufw allow 8443/tcp comment 'Sentinel Web UI'
sudo ufw --force enable
sudo ufw status verbose
```

Expected: UFW active with only SSH (22), HTTPS (443), and Sentinel UI (8443) allowed. RTSP (554) will be opened later if needed in sub-project 6.

- [ ] **Step 3: Install and configure fail2ban**

```bash
sudo apt install -y fail2ban
sudo tee /etc/fail2ban/jail.local << 'JAILEOF'
[sshd]
enabled = true
port = ssh
filter = sshd
logpath = /var/log/auth.log
maxretry = 5
bantime = 3600
findtime = 600
JAILEOF
sudo systemctl enable fail2ban
sudo systemctl restart fail2ban
```

Expected: `sudo fail2ban-client status sshd` shows jail active.

- [ ] **Step 4: Enable unattended security upgrades**

```bash
sudo apt install -y unattended-upgrades
sudo dpkg-reconfigure -plow unattended-upgrades
```

Select "Yes" when prompted. Verify:
```bash
cat /etc/apt/apt.conf.d/20auto-upgrades
```

Expected: `APT::Periodic::Unattended-Upgrade "1";`

- [ ] **Step 5: Configure log rotation for Sentinel logs**

```bash
sudo tee /etc/logrotate.d/sentinel << 'LOGEOF'
/mnt/sentinel-data/logs/*.log {
    daily
    rotate 14
    compress
    delaycompress
    missingok
    notifempty
    create 0640 sentinel sentinel
}
LOGEOF
```

Expected: `sudo logrotate -d /etc/logrotate.d/sentinel` shows dry-run without errors.

---

## Chunk 2: Python Environment & Services

### Task 5: Create Python Virtual Environment

**Files:** None (system setup)

- [ ] **Step 1: Verify Python version**

```bash
python3 --version
```

Expected: Python 3.10 or higher (JetPack 6.1 ships with 3.10+).

- [ ] **Step 2: Install venv and pip**

```bash
sudo apt install -y python3-venv python3-pip python3-dev
```

- [ ] **Step 3: Create virtual environment as sentinel user**

```bash
sudo -u sentinel python3 -m venv /opt/sentinel/venv
```

Expected: `/opt/sentinel/venv/bin/python` exists.

- [ ] **Step 4: Upgrade pip in the venv**

```bash
sudo -u sentinel /opt/sentinel/venv/bin/pip install --upgrade pip setuptools wheel
```

Expected: pip upgraded to latest version.

---

### Task 6: Install Core Python Dependencies

**Files:**
- Create: `/opt/sentinel/requirements.txt`

- [ ] **Step 1: Write requirements.txt**

Create `/opt/sentinel/requirements.txt`:

```
# Web Framework
fastapi>=0.109.0
uvicorn[standard]>=0.27.0
python-multipart>=0.0.6
jinja2>=3.1.3
aiofiles>=23.2.0

# Database
sqlalchemy[asyncio]>=2.0.25
alembic>=1.13.0
aiosqlite>=0.19.0

# Security
python-jose[cryptography]>=3.3.0
passlib[bcrypt]>=1.7.4
cryptography>=42.0.0

# Notifications
python-telegram-bot>=20.7
twilio>=8.10.0
aiosmtplib>=3.0.0
httpx>=0.26.0

# Task Queue
celery>=5.3.6
redis>=5.0.1

# Monitoring
prometheus-client>=0.19.0
psutil>=5.9.8

# Storage
boto3>=1.34.0

# Image Processing
numpy>=1.24.0
Pillow>=10.0.0

# Configuration
pyyaml>=6.0.1
pydantic>=2.5.0
pydantic-settings>=2.1.0

# Testing
pytest>=8.0.0
pytest-asyncio>=0.23.0
pytest-cov>=4.1.0

# Linting
black>=24.1.0
ruff>=0.2.0
```

- [ ] **Step 2: Install non-GPU dependencies**

```bash
sudo -u sentinel /opt/sentinel/venv/bin/pip install -r /opt/sentinel/requirements.txt
```

Expected: All packages install successfully.

- [ ] **Step 3: Install Jetson-specific GPU packages**

These use NVIDIA's pre-built wheels for JetPack 6.x:

```bash
# OpenCV with GStreamer (JetPack ships a system-wide build)
# Link system OpenCV into the venv
PYTHON_VERSION=$(/opt/sentinel/venv/bin/python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
VENV_SITE="/opt/sentinel/venv/lib/python${PYTHON_VERSION}/site-packages"
sudo -u sentinel ln -sf /usr/lib/python3/dist-packages/cv2 "${VENV_SITE}/cv2"

# Verify OpenCV with GStreamer
sudo -u sentinel /opt/sentinel/venv/bin/python -c "import cv2; print(cv2.getBuildInformation())" | grep GStreamer
```

Expected: `GStreamer: YES` in OpenCV build info.

- [ ] **Step 4: Install PyTorch for Jetson**

```bash
# NVIDIA provides Jetson-specific PyTorch wheels.
# The correct URL depends on your JetPack/L4T version.
# Step 1: Find current L4T version
cat /etc/nv_tegra_release

# Step 2: Find the matching wheel from NVIDIA's index:
#   https://developer.download.nvidia.com/compute/redist/jp/v61/pytorch/
# Browse that directory and find the torch wheel matching your Python version (cp310/cp312).
# If the v61 directory doesn't exist, check v60 or the forum post below.

# Step 3: Install (replace URL with the correct one from Step 2):
sudo -u sentinel /opt/sentinel/venv/bin/pip install --no-cache \
  https://developer.download.nvidia.com/compute/redist/jp/v61/pytorch/torch-2.3.0-cp310-cp310-linux_aarch64.whl

# If the URL 404s, go to:
#   https://forums.developer.nvidia.com/t/pytorch-for-jetson
# and find the current wheel URL for your JetPack version. Do NOT proceed
# until PyTorch is installed and CUDA is available.

# Step 4: Install torchvision matching the PyTorch version
sudo -u sentinel /opt/sentinel/venv/bin/pip install --no-cache torchvision

# Step 5: Verify
sudo -u sentinel /opt/sentinel/venv/bin/python -c "import torch; print(f'CUDA: {torch.cuda.is_available()}')"
```

Expected: `CUDA: True`. If False, stop and debug — this is a hard requirement for inference.

- [ ] **Step 5: Install TensorRT Python bindings**

```bash
# JetPack installs TensorRT system-wide. Link into venv:
sudo -u sentinel ln -sf /usr/lib/python3/dist-packages/tensorrt* "${VENV_SITE}/"
sudo -u sentinel /opt/sentinel/venv/bin/python -c "import tensorrt; print(tensorrt.__version__)"
```

Expected: TensorRT version printed (8.6+ for JetPack 6.1).

- [ ] **Step 6: Install Ultralytics (YOLO)**

```bash
sudo -u sentinel /opt/sentinel/venv/bin/pip install ultralytics
```

Expected: `python -c "from ultralytics import YOLO; print('OK')"` prints OK.

- [ ] **Step 7: Install PyCUDA**

```bash
sudo -u sentinel /opt/sentinel/venv/bin/pip install pycuda
sudo -u sentinel /opt/sentinel/venv/bin/python -c "import pycuda.autoinit; print('PyCUDA OK')"
```

Expected: PyCUDA initializes without error.

- [ ] **Step 8: Commit requirements.txt**

```bash
cd .
# Copy requirements.txt to project repo for version control
cp /opt/sentinel/requirements.txt ./requirements.txt
git add requirements.txt
git commit -m "Add Python dependency requirements

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

### Task 7: Install and Configure Redis

**Files:** None (system service)

- [ ] **Step 1: Install Redis**

```bash
sudo apt install -y redis-server
```

- [ ] **Step 2: Configure Redis for Sentinel**

```bash
sudo tee /etc/redis/sentinel-overrides.conf << 'REDISEOF'
# Bind to localhost only
bind 127.0.0.1
# Limit memory to 100MB
maxmemory 100mb
maxmemory-policy allkeys-lru
# Disable persistence (we use it as cache/queue, not primary store)
save ""
appendonly no
REDISEOF

# Include overrides in main config (idempotent — skip if already present)
grep -q 'sentinel-overrides' /etc/redis/redis.conf || \
  echo "include /etc/redis/sentinel-overrides.conf" | sudo tee -a /etc/redis/redis.conf
```

- [ ] **Step 3: Restart and verify Redis**

```bash
sudo systemctl restart redis-server
sudo systemctl enable redis-server
redis-cli ping
```

Expected: `PONG`

- [ ] **Step 4: Verify memory limit**

```bash
redis-cli CONFIG GET maxmemory
```

Expected: `104857600` (100MB in bytes).

---

### Task 8: Install and Configure Nginx

**Files:**
- Create: `/etc/nginx/sites-available/sentinel`
- Create: Self-signed TLS certificate

- [ ] **Step 1: Install Nginx**

```bash
sudo apt install -y nginx
```

- [ ] **Step 2: Generate self-signed TLS certificate**

```bash
sudo mkdir -p /etc/nginx/ssl
sudo openssl req -x509 -nodes -days 3650 -newkey rsa:2048 \
  -keyout /etc/nginx/ssl/sentinel.key \
  -out /etc/nginx/ssl/sentinel.crt \
  -subj "/C=US/ST=State/L=City/O=Sentinel AI/CN=sentinel.local"
sudo chmod 600 /etc/nginx/ssl/sentinel.key
```

Expected: Key and cert files created at `/etc/nginx/ssl/`.

- [ ] **Step 3: Create Nginx site config**

```bash
sudo tee /etc/nginx/sites-available/sentinel << 'NGINXEOF'
server {
    listen 8443 ssl http2;
    server_name _;

    ssl_certificate /etc/nginx/ssl/sentinel.crt;
    ssl_certificate_key /etc/nginx/ssl/sentinel.key;
    ssl_protocols TLSv1.3;
    ssl_ciphers HIGH:!aNULL:!MD5;
    ssl_prefer_server_ciphers on;

    # HSTS
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;

    # API proxy
    location /api/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    # WebSocket proxy
    location /ws/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_read_timeout 86400;
    }

    # React SPA static files
    location / {
        root /opt/sentinel/sentinel/web/static;
        try_files $uri $uri/ /index.html;
    }

    # Clip files (served directly by Nginx for performance)
    location /clips/ {
        alias /mnt/sentinel-data/clips/;
        add_header Cache-Control "private, no-cache";
    }

    # Health check (no auth)
    location /health {
        proxy_pass http://127.0.0.1:8000/api/health;
    }
}

NGINXEOF
```

- [ ] **Step 4: Enable the site and test config**

```bash
sudo ln -sf /etc/nginx/sites-available/sentinel /etc/nginx/sites-enabled/sentinel
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
```

Expected: `nginx: configuration file /etc/nginx/nginx.conf syntax is ok`

- [ ] **Step 5: Restart Nginx**

```bash
sudo systemctl restart nginx
sudo systemctl enable nginx
```

Expected: `sudo systemctl status nginx` shows active.

- [ ] **Step 6: Verify HTTPS is responding**

```bash
curl -k https://localhost:8443/health
```

Expected: 502 Bad Gateway (FastAPI isn't running yet — that's correct). The important thing is that Nginx is accepting HTTPS connections on port 8443.

- [ ] **Step 7: Verify HTTPS from development machine**

From the local machine (not the Jetson):
```bash
curl -k https://jetson:8443/health
```

Expected: 502 Bad Gateway. Confirms UFW and Nginx are both allowing remote access on 8443.

---

## Chunk 3: Camera Verification

### Task 9: Verify CSI Camera (RPi Global Shutter)

**Files:** None (hardware verification)

**Note:** The RPi Global Shutter Camera uses the IMX296 sensor with a native resolution of 1456x1088. It may not support 1920x1080. The steps below query supported modes first, then capture at the sensor's native resolution.

- [ ] **Step 1: Ensure v4l2-ctl and video group are available**

```bash
which v4l2-ctl || sudo apt install -y v4l2-utils
# Add sentinel user to video group for camera access
sudo usermod -aG video sentinel
```

- [ ] **Step 2: Check if CSI camera is detected**

```bash
ls /dev/video*
v4l2-ctl --list-devices
```

Expected: A video device associated with the CSI camera. Note the device path.

- [ ] **Step 3: Test CSI camera with nvarguscamerasrc**

```bash
# First try nvarguscamerasrc (NVIDIA's ISP pipeline)
gst-launch-1.0 nvarguscamerasrc num-buffers=150 ! \
  'video/x-raw(memory:NVMM),width=1456,height=1088,framerate=30/1' ! \
  nvvideoconvert ! video/x-raw,format=I420 ! \
  fakesink -v
```

Expected: Pipeline runs for ~5 seconds and exits cleanly.

**If nvarguscamerasrc fails**, the IMX296 sensor may not be supported by NVIDIA's ISP. Try the V4L2 fallback:
```bash
# Fallback: use v4l2src on the CSI device node
# Find the CSI device: v4l2-ctl --list-devices (look for "imx" or "vi-output")
gst-launch-1.0 v4l2src device=/dev/videoN num-buffers=150 ! \
  video/x-raw,width=1456,height=1088,framerate=30/1 ! \
  videoconvert ! fakesink -v
```

If both fail, check `dmesg | grep -i -E 'cam|imx|csi'` for driver errors. The CSI camera may need a device tree overlay for the IMX296 — stop and escalate to the user.

- [ ] **Step 4: Capture a test frame with OpenCV**

```bash
sudo -u sentinel /opt/sentinel/venv/bin/python3 << 'PYEOF'
import cv2
import sys

# Try nvarguscamerasrc first (NVIDIA ISP pipeline)
gst_pipeline = (
    "nvarguscamerasrc num-buffers=1 ! "
    "video/x-raw(memory:NVMM),width=1456,height=1088,framerate=30/1 ! "
    "nvvideoconvert ! video/x-raw,format=BGRx ! "
    "videoconvert ! video/x-raw,format=BGR ! "
    "appsink drop=1"
)

cap = cv2.VideoCapture(gst_pipeline, cv2.CAP_GSTREAMER)
ret, frame = cap.read()
cap.release()

if not ret:
    print("nvarguscamerasrc failed, trying v4l2src fallback...")
    # Fallback: try V4L2 directly (replace N with CSI device number)
    cap = cv2.VideoCapture("/dev/video0", cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1456)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 1088)
    ret, frame = cap.read()
    cap.release()

if ret:
    print(f"CSI camera OK: frame shape = {frame.shape}")
    cv2.imwrite("/mnt/sentinel-data/test_csi.jpg", frame)
    print("Test frame saved to /mnt/sentinel-data/test_csi.jpg")
else:
    print("ERROR: Failed to capture frame from CSI camera")
    sys.exit(1)
PYEOF
```

Expected: `CSI camera OK: frame shape = (1088, 1456, 3)` (or similar — the exact resolution depends on the sensor mode).

---

### Task 10: Verify USB Camera (ArduCam IMX219)

**Files:** None (hardware verification)

- [ ] **Step 1: Identify USB camera device**

```bash
v4l2-ctl --list-devices
```

Expected: ArduCam appears as a `/dev/videoN` device. Note the device number.

- [ ] **Step 2: Check supported formats and resolutions**

```bash
# Replace N with the device number from Step 1
v4l2-ctl -d /dev/videoN --list-formats-ext
```

Expected: Lists supported resolutions. Look for 1920x1080 or highest available.

- [ ] **Step 3: Capture a test frame with OpenCV**

```bash
sudo -u sentinel /opt/sentinel/venv/bin/python3 << 'PYEOF'
import cv2

# Try V4L2 directly for USB camera
# Replace N with actual device number from Step 1
cap = cv2.VideoCapture("/dev/videoN", cv2.CAP_V4L2)
cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1920)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 1080)
cap.set(cv2.CAP_PROP_FPS, 30)

ret, frame = cap.read()
cap.release()

if ret:
    print(f"USB camera OK: frame shape = {frame.shape}")
    cv2.imwrite("/mnt/sentinel-data/test_usb.jpg", frame)
    print("Test frame saved to /mnt/sentinel-data/test_usb.jpg")
else:
    print("ERROR: Failed to capture frame from USB camera")
PYEOF
```

Expected: `USB camera OK: frame shape = (1080, 1920, 3)`

- [ ] **Step 4: Verify both test images are valid**

```bash
sudo -u sentinel /opt/sentinel/venv/bin/python3 << 'PYEOF'
from PIL import Image

for name in ["test_csi.jpg", "test_usb.jpg"]:
    path = f"/mnt/sentinel-data/{name}"
    try:
        img = Image.open(path)
        img.verify()
        img = Image.open(path)  # re-open after verify
        print(f"{name}: OK — {img.size[0]}x{img.size[1]}, mode={img.mode}")
    except Exception as e:
        print(f"{name}: FAILED — {e}")
PYEOF
```

Expected: Both images report OK with reasonable dimensions. Optionally SCP them to the local machine to visually verify: `scp jetson:/mnt/sentinel-data/test_*.jpg .`

---

## Chunk 4: Project Scaffolding

### Task 11: Create Project Directory Structure

**Files:**
- Create: `/opt/sentinel/sentinel/__init__.py`
- Create: `/opt/sentinel/sentinel/config.py`
- Create: `/opt/sentinel/sentinel/main.py`
- Create: `/opt/sentinel/sentinel/models/__init__.py`
- Create: `/opt/sentinel/sentinel/api/__init__.py`
- Create: `/opt/sentinel/sentinel/inference/__init__.py`
- Create: `/opt/sentinel/sentinel/notifications/__init__.py`
- Create: `/opt/sentinel/sentinel/watchdog/__init__.py`
- Create: `/opt/sentinel/sentinel/storage/__init__.py`
- Create: `/opt/sentinel/sentinel/utils/__init__.py`
- Create: `/opt/sentinel/config/sentinel.yaml`
- Create: `/opt/sentinel/setup.py`

- [ ] **Step 1: Create all package directories**

```bash
sudo -u sentinel mkdir -p /opt/sentinel/sentinel/{models,api,inference,notifications,watchdog,storage,utils,web/static}
sudo -u sentinel mkdir -p /opt/sentinel/{tests,scripts,config,systemd,nginx}
```

- [ ] **Step 2: Create __init__.py files**

```bash
sudo -u sentinel touch /opt/sentinel/sentinel/__init__.py
sudo -u sentinel touch /opt/sentinel/sentinel/{models,api,inference,notifications,watchdog,storage,utils}/__init__.py
```

- [ ] **Step 3: Write the config loader**

Create `/opt/sentinel/sentinel/config.py`:

```python
"""Central configuration loader.

Loads from /opt/sentinel/config/sentinel.yaml with environment variable overrides.
Environment variables take precedence. Naming convention: SENTINEL_<SECTION>_<KEY>
e.g., SENTINEL_SERVER_PORT=8000 overrides server.port in YAML.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings


class DatabaseConfig(BaseModel):
    url: str = "sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db"
    echo: bool = False


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000
    workers: int = 1


class RedisConfig(BaseModel):
    url: str = "redis://127.0.0.1:6379/0"


class StorageConfig(BaseModel):
    clips_dir: str = "/mnt/sentinel-data/clips"
    models_dir: str = "/mnt/sentinel-data/models"
    logs_dir: str = "/mnt/sentinel-data/logs"
    backups_dir: str = "/mnt/sentinel-data/backups"
    exports_dir: str = "/mnt/sentinel-data/exports"
    retention_days: int = 30


class CameraDefaults(BaseModel):
    resolution_width: int = 1920
    resolution_height: int = 1080
    fps: int = 30


class InferenceConfig(BaseModel):
    model_name: str = "yolov8s"
    precision: str = "fp16"
    confidence_threshold: float = 0.5
    input_size: int = 640
    batch_size: int = 1


class SecurityConfig(BaseModel):
    jwt_algorithm: str = "RS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7
    bcrypt_rounds: int = 12


class YamlConfigSettingsSource:
    """Custom settings source that loads from a YAML file."""

    def __init__(self, yaml_data: dict[str, Any]) -> None:
        self._yaml_data = yaml_data

    def __call__(self) -> dict[str, Any]:
        return self._yaml_data


class SentinelConfig(BaseSettings):
    """Root configuration.

    Precedence (highest to lowest): env vars > YAML file > defaults.
    """

    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    redis: RedisConfig = Field(default_factory=RedisConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    camera_defaults: CameraDefaults = Field(default_factory=CameraDefaults)
    inference: InferenceConfig = Field(default_factory=InferenceConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    debug: bool = False

    model_config = {"env_prefix": "SENTINEL_", "env_nested_delimiter": "_"}

    # Class-level storage for YAML data to be injected by load_config
    _yaml_data: dict[str, Any] = {}

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: Any,
        env_settings: Any,
        dotenv_settings: Any,
        file_secret_settings: Any,
    ) -> tuple[Any, ...]:
        """Env vars first (highest priority), then init kwargs, then YAML."""
        return (
            env_settings,
            init_settings,
            dotenv_settings,
            file_secret_settings,
        )


def load_config(config_path: Path | None = None) -> SentinelConfig:
    """Load configuration from YAML file with env var overrides.

    Precedence: env vars > YAML values > defaults.
    """
    if config_path is None:
        config_path = Path("/opt/sentinel/config/sentinel.yaml")

    yaml_data: dict[str, Any] = {}
    if config_path.exists():
        with open(config_path) as f:
            yaml_data = yaml.safe_load(f) or {}

    # Pass YAML data as init kwargs; env vars override via settings_customise_sources
    return SentinelConfig(**yaml_data)
```

- [ ] **Step 4: Write the default YAML config**

Create `/opt/sentinel/config/sentinel.yaml`:

```yaml
# Sentinel AI Configuration
# Environment variables override these values.
# Convention: SENTINEL_<SECTION>_<KEY> (e.g., SENTINEL_SERVER_PORT=9000)

database:
  url: "sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db"
  echo: false

server:
  host: "127.0.0.1"
  port: 8000
  workers: 1

redis:
  url: "redis://127.0.0.1:6379/0"

storage:
  clips_dir: "/mnt/sentinel-data/clips"
  models_dir: "/mnt/sentinel-data/models"
  logs_dir: "/mnt/sentinel-data/logs"
  backups_dir: "/mnt/sentinel-data/backups"
  exports_dir: "/mnt/sentinel-data/exports"
  retention_days: 30

camera_defaults:
  resolution_width: 1920
  resolution_height: 1080
  fps: 30

inference:
  model_name: "yolov8s"
  precision: "fp16"
  confidence_threshold: 0.5
  input_size: 640
  batch_size: 1

security:
  jwt_algorithm: "RS256"
  access_token_expire_minutes: 15
  refresh_token_expire_days: 7
  bcrypt_rounds: 12

debug: false
```

- [ ] **Step 5: Write the FastAPI app entry point**

Create `/opt/sentinel/sentinel/main.py`:

```python
"""FastAPI application entry point."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI

from sentinel.config import load_config


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application startup and shutdown lifecycle."""
    config = load_config()
    app.state.config = config
    yield


app = FastAPI(
    title="Sentinel AI",
    description="Edge AI Surveillance & Business Analytics",
    version="0.1.0",
    lifespan=lifespan,
)


@app.get("/api/health")
async def health_check() -> dict[str, str]:
    """Health check endpoint (no auth required)."""
    return {"status": "ok", "version": "0.1.0"}
```

- [ ] **Step 6: Write setup.py**

Create `/opt/sentinel/setup.py`:

```python
from setuptools import find_packages, setup

setup(
    name="sentinel",
    version="0.1.0",
    packages=find_packages(),
    python_requires=">=3.10",
)
```

- [ ] **Step 7: Create .gitignore**

Create `.gitignore` in the project root:

```
__pycache__/
*.pyc
*.pyo
*.egg-info/
dist/
build/
venv/
.env
*.engine
.superpowers/
```

- [ ] **Step 8: Copy scaffolding to project repo and commit**

```bash
cd .

# Mirror the project structure
mkdir -p sentinel/{models,api,inference,notifications,watchdog,storage,utils,web/static}
mkdir -p {tests,scripts,config,systemd,nginx}

# Copy the files we created
cp /opt/sentinel/sentinel/__init__.py sentinel/__init__.py
cp /opt/sentinel/sentinel/config.py sentinel/config.py
cp /opt/sentinel/sentinel/main.py sentinel/main.py
cp /opt/sentinel/setup.py setup.py
cp /opt/sentinel/config/sentinel.yaml config/sentinel.yaml

# Create __init__.py files
touch sentinel/{models,api,inference,notifications,watchdog,storage,utils}/__init__.py
touch tests/__init__.py

git add .gitignore sentinel/ tests/ scripts/ config/ systemd/ nginx/ setup.py
git commit -m "Scaffold Sentinel project structure

Adds package layout, config loader (YAML + env var overrides),
FastAPI entry point with health check, and default configuration.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

### Task 12: Write and Run Config Tests

**Files:**
- Create: `tests/test_config.py`

- [ ] **Step 1: Write the config test**

Create `tests/test_config.py`:

```python
"""Tests for configuration loading."""

from pathlib import Path

import pytest
import yaml

from sentinel.config import SentinelConfig, load_config


def test_default_config_loads():
    """Config loads with all defaults when no file exists."""
    config = SentinelConfig()
    assert config.server.port == 8000
    assert config.database.url.startswith("sqlite")
    assert config.inference.precision == "fp16"
    assert config.security.bcrypt_rounds == 12


def test_load_config_from_yaml(tmp_path: Path):
    """Config loads values from a YAML file."""
    yaml_content = {
        "server": {"port": 9000},
        "debug": True,
    }
    config_file = tmp_path / "test_config.yaml"
    config_file.write_text(yaml.dump(yaml_content))

    config = load_config(config_file)
    assert config.server.port == 9000
    assert config.debug is True
    # Unset values keep defaults
    assert config.inference.model_name == "yolov8s"


def test_load_config_missing_file():
    """Config falls back to defaults when file doesn't exist."""
    config = load_config(Path("/nonexistent/path.yaml"))
    assert config.server.port == 8000


def test_env_var_override(monkeypatch: pytest.MonkeyPatch):
    """Environment variables override defaults."""
    monkeypatch.setenv("SENTINEL_SERVER_PORT", "7777")
    monkeypatch.setenv("SENTINEL_DEBUG", "true")

    config = SentinelConfig()
    assert config.server.port == 7777
    assert config.debug is True


def test_env_var_overrides_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Environment variables take precedence over YAML values."""
    yaml_content = {"server": {"port": 9000}}
    config_file = tmp_path / "test_config.yaml"
    config_file.write_text(yaml.dump(yaml_content))

    # Env var should win over YAML
    monkeypatch.setenv("SENTINEL_SERVER_PORT", "5555")
    config = load_config(config_file)
    assert config.server.port == 5555
```

- [ ] **Step 2: Run tests to verify they pass**

```bash
cd .
/opt/sentinel/venv/bin/python -m pytest tests/test_config.py -v
```

Expected: All 5 tests pass.

- [ ] **Step 3: Commit tests**

```bash
git add tests/test_config.py
git commit -m "Add config loader tests

Tests default loading, YAML loading, missing file fallback,
and environment variable overrides.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

### Task 13: Write Structured Logging Setup

**Files:**
- Create: `sentinel/utils/logging.py`
- Create: `tests/test_logging.py`

- [ ] **Step 1: Write the logging test**

Create `tests/test_logging.py`:

```python
"""Tests for structured logging setup."""

import json
import logging

from sentinel.utils.logging import setup_logging


def test_setup_logging_returns_logger():
    """setup_logging returns a configured logger."""
    logger = setup_logging("test_sentinel")
    assert isinstance(logger, logging.Logger)
    assert logger.name == "test_sentinel"


def test_json_log_format(capfd):
    """Log output is valid JSON with expected fields."""
    logger = setup_logging("test_json", log_file=None)
    logger.info("test message", extra={"component": "test"})

    captured = capfd.readouterr()
    # Find the JSON line in output
    for line in captured.err.strip().split("\n"):
        if "test message" in line:
            data = json.loads(line)
            assert data["message"] == "test message"
            assert "timestamp" in data
            assert data["level"] == "INFO"
            break
    else:
        pytest.fail("Expected JSON log line not found in output")
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
/opt/sentinel/venv/bin/python -m pytest tests/test_logging.py -v
```

Expected: FAIL — `sentinel.utils.logging` module doesn't exist yet.

- [ ] **Step 3: Write the logging module**

Create `sentinel/utils/logging.py`:

```python
"""Structured JSON logging configuration."""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path


class JSONFormatter(logging.Formatter):
    """Formats log records as single-line JSON."""

    def format(self, record: logging.LogRecord) -> str:
        log_data = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        # Include extra fields if provided
        for key in ("component", "camera_id", "tenant_id", "alert_id", "track_id"):
            value = getattr(record, key, None)
            if value is not None:
                log_data[key] = value

        if record.exc_info and record.exc_info[1]:
            log_data["exception"] = self.formatException(record.exc_info)

        return json.dumps(log_data)


def setup_logging(
    name: str = "sentinel",
    level: int = logging.INFO,
    log_file: Path | str | None = "/mnt/sentinel-data/logs/sentinel.log",
) -> logging.Logger:
    """Configure structured JSON logging.

    Args:
        name: Logger name.
        level: Logging level.
        log_file: Path to log file. None for stderr only.

    Returns:
        Configured logger.
    """
    logger = logging.getLogger(name)
    logger.setLevel(level)

    # Avoid adding handlers if already configured
    if logger.handlers:
        return logger

    formatter = JSONFormatter()

    # Always log to stderr
    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    # Optionally log to file
    if log_file is not None:
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_path)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    return logger
```

- [ ] **Step 4: Run tests to verify they pass**

```bash
/opt/sentinel/venv/bin/python -m pytest tests/test_logging.py -v
```

Expected: Both tests pass.

- [ ] **Step 5: Commit**

```bash
git add sentinel/utils/logging.py tests/test_logging.py
git commit -m "Add structured JSON logging

JSON-formatted log output with timestamp, level, logger name,
and optional context fields (component, camera_id, tenant_id).
Logs to stderr and optionally to file.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

### Task 14: Write Security Utilities

**Files:**
- Create: `sentinel/utils/security.py`
- Create: `tests/test_security.py`

- [ ] **Step 1: Write the security tests**

Create `tests/test_security.py`:

```python
"""Tests for security utilities."""

import pytest

from sentinel.utils.security import (
    decrypt_value,
    encrypt_value,
    get_device_key,
    hash_password,
    verify_password,
)


def test_password_hash_and_verify():
    """Hashed password verifies correctly."""
    password = "test-password-123!"
    hashed = hash_password(password)
    assert hashed != password
    assert verify_password(password, hashed) is True


def test_password_verify_wrong_password():
    """Wrong password does not verify."""
    hashed = hash_password("correct-password")
    assert verify_password("wrong-password", hashed) is False


def test_encrypt_decrypt_roundtrip():
    """Encrypted value decrypts back to original."""
    key = get_device_key()
    original = "my-secret-api-key-12345"
    encrypted = encrypt_value(original, key)
    assert encrypted != original
    decrypted = decrypt_value(encrypted, key)
    assert decrypted == original


def test_encrypt_produces_different_ciphertext():
    """Same plaintext produces different ciphertext each time (Fernet uses random IV)."""
    key = get_device_key()
    plaintext = "test-secret"
    enc1 = encrypt_value(plaintext, key)
    enc2 = encrypt_value(plaintext, key)
    assert enc1 != enc2  # Different due to timestamp/IV


def test_decrypt_wrong_key_fails():
    """Decryption with wrong key raises an error."""
    from cryptography.fernet import Fernet

    key1 = Fernet.generate_key()
    key2 = Fernet.generate_key()
    encrypted = encrypt_value("secret", key1)
    with pytest.raises(Exception):
        decrypt_value(encrypted, key2)


def test_device_key_is_stable():
    """Device key is deterministic (same on repeated calls)."""
    key1 = get_device_key()
    key2 = get_device_key()
    assert key1 == key2
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
/opt/sentinel/venv/bin/python -m pytest tests/test_security.py -v
```

Expected: FAIL — module not found.

- [ ] **Step 3: Write the security module**

Create `sentinel/utils/security.py`:

```python
"""Security utilities: password hashing, Fernet encryption, device key derivation."""

from __future__ import annotations

import base64
import hashlib
import platform
import uuid

from cryptography.fernet import Fernet
from passlib.context import CryptContext

_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(password: str) -> str:
    """Hash a password with bcrypt."""
    return _pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its bcrypt hash."""
    return _pwd_context.verify(plain_password, hashed_password)


def get_device_key() -> bytes:
    """Derive a Fernet-compatible encryption key from device hardware identifiers.

    Uses a combination of machine-id and hostname as the seed, run through
    PBKDF2 to produce a 32-byte key suitable for Fernet.

    Returns:
        bytes: A URL-safe base64-encoded 32-byte key.
    """
    # Collect device identifiers
    try:
        with open("/etc/machine-id") as f:
            machine_id = f.read().strip()
    except FileNotFoundError:
        machine_id = str(uuid.getnode())  # Fallback to MAC address

    seed = f"{machine_id}:{platform.node()}".encode()

    # Derive key using PBKDF2
    derived = hashlib.pbkdf2_hmac(
        "sha256",
        seed,
        salt=b"sentinel-ai-device-key-v1",
        iterations=100_000,
    )

    return base64.urlsafe_b64encode(derived[:32])


def encrypt_value(plaintext: str, key: bytes) -> str:
    """Encrypt a string value using Fernet symmetric encryption.

    Args:
        plaintext: The value to encrypt.
        key: Fernet-compatible key (from get_device_key).

    Returns:
        Base64-encoded encrypted string.
    """
    f = Fernet(key)
    return f.encrypt(plaintext.encode()).decode()


def decrypt_value(encrypted: str, key: bytes) -> str:
    """Decrypt a Fernet-encrypted value.

    Args:
        encrypted: Base64-encoded encrypted string.
        key: Fernet-compatible key (from get_device_key).

    Returns:
        Decrypted plaintext string.
    """
    f = Fernet(key)
    return f.decrypt(encrypted.encode()).decode()
```

- [ ] **Step 4: Run tests to verify they pass**

```bash
/opt/sentinel/venv/bin/python -m pytest tests/test_security.py -v
```

Expected: All 6 tests pass.

- [ ] **Step 5: Commit**

```bash
git add sentinel/utils/security.py tests/test_security.py
git commit -m "Add security utilities

Password hashing (bcrypt), Fernet encryption with device-derived
key (PBKDF2 from machine-id), encrypt/decrypt for storing secrets.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

### Task 15: Verify Full Stack on Jetson

**Files:** None (integration verification)

- [ ] **Step 1: Deploy project files to Jetson**

```bash
# From local machine, sync project to Jetson
rsync -avz --exclude='.git' --exclude='__pycache__' --exclude='.superpowers' \
  ./ jetson:/opt/sentinel/
ssh jetson 'sudo chown -R sentinel:sentinel /opt/sentinel'
```

- [ ] **Step 2: Run tests on Jetson**

```bash
ssh jetson 'sudo -u sentinel /opt/sentinel/venv/bin/python -m pytest /opt/sentinel/tests/ -v'
```

Expected: All tests pass on the Jetson.

- [ ] **Step 3: Start FastAPI and verify health endpoint**

```bash
ssh jetson << 'TESTEOF'
# Start uvicorn in background with nohup so it survives shell exit
cd /opt/sentinel
sudo -u sentinel nohup /opt/sentinel/venv/bin/uvicorn sentinel.main:app \
  --host 127.0.0.1 --port 8000 > /tmp/sentinel-test.log 2>&1 &
sleep 3
# Test through Nginx HTTPS proxy
curl -k https://localhost:8443/health
TESTEOF
```

Expected: `{"status":"ok","version":"0.1.0"}` — served through Nginx HTTPS proxy.

- [ ] **Step 4: Stop the test server**

```bash
ssh jetson 'sudo pkill -f "uvicorn sentinel.main:app"'
```

- [ ] **Step 5: Verify system services summary**

```bash
ssh jetson << 'VERIFYEOF'
echo "=== System Checks ==="
echo "SSD Mount:"
df -h /mnt/sentinel-data

echo ""
echo "Sentinel User:"
id sentinel

echo ""
echo "Firewall:"
sudo ufw status

echo ""
echo "Redis:"
redis-cli ping

echo ""
echo "Nginx:"
sudo systemctl status nginx --no-pager -l | head -5

echo ""
echo "fail2ban:"
sudo fail2ban-client status sshd | head -3

echo ""
echo "Python venv:"
/opt/sentinel/venv/bin/python --version

echo ""
echo "GPU (PyTorch):"
/opt/sentinel/venv/bin/python -c "import torch; print(f'CUDA available: {torch.cuda.is_available()}')"

echo ""
echo "TensorRT:"
/opt/sentinel/venv/bin/python -c "import tensorrt; print(f'TensorRT: {tensorrt.__version__}')"

echo ""
echo "OpenCV GStreamer:"
/opt/sentinel/venv/bin/python -c "import cv2; bi = cv2.getBuildInformation(); print('GStreamer: YES' if 'GStreamer:                  YES' in bi else 'GStreamer: NO')"
VERIFYEOF
```

Expected: All checks pass — SSD mounted, sentinel user exists, UFW active, Redis responding, Nginx running, Python/PyTorch/TensorRT/OpenCV available.

- [ ] **Step 6: Final commit with verification results**

```bash
cd .
git status
# Only stage files that are part of the project (review git status output first)
git add sentinel/ tests/ config/ requirements.txt setup.py
git commit -m "Complete Sub-Project 1: Foundation

Verified on Jetson Orin Nano:
- OS hardened (UFW, fail2ban, key-only SSH, unattended-upgrades)
- External SSD mounted at /mnt/sentinel-data with directory structure
- Python venv with all dependencies (PyTorch CUDA, TensorRT, OpenCV+GStreamer)
- Redis configured (100MB limit, localhost only)
- Nginx with TLS 1.3 reverse proxy on port 8443
- Both cameras (CSI + USB) verified producing 1080p frames
- Project scaffolded with config loader, logging, security utils
- All tests passing

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```
