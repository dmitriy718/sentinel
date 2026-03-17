#!/usr/bin/env bash
# ============================================================================
# Sentinel — Deploy to a New Jetson
# ============================================================================
# One-command deployment to a fresh Jetson Orin with Docker + NVIDIA runtime.
#
# Usage:
#   ./scripts/deploy-new-jetson.sh <jetson-host> [--customer "Acme Corp"] [--password auto]
#
# Prerequisites on the Jetson:
#   - Docker installed with NVIDIA container runtime
#   - SSH access configured
#   - /mnt/sentinel-data exists (or will be created)
# ============================================================================

set -euo pipefail

JETSON_HOST="${1:?Usage: $0 <jetson-host> [--customer NAME]}"
shift

CUSTOMER_NAME="Default Customer"
ADMIN_PASSWORD=""

while [[ $# -gt 0 ]]; do
  case $1 in
    --customer)  CUSTOMER_NAME="$2"; shift 2;;
    --password)  ADMIN_PASSWORD="$2"; shift 2;;
    *)           echo "Unknown option: $1"; exit 1;;
  esac
done

if [ -z "$ADMIN_PASSWORD" ] || [ "$ADMIN_PASSWORD" = "auto" ]; then
    ADMIN_PASSWORD=$(openssl rand -base64 12 | tr -dc 'a-zA-Z0-9' | head -c 16)
fi

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "============================================"
echo "  Sentinel — Container Deployment"
echo "  Target: ${JETSON_HOST}"
echo "  Customer: ${CUSTOMER_NAME}"
echo "============================================"
echo ""

# --- 1. Sync project files ---
echo "[1/5] Syncing project to ${JETSON_HOST}..."
rsync -avz --exclude='node_modules' --exclude='__pycache__' --exclude='.git' \
    --exclude='*.pyc' --exclude='.claude' --exclude='Tests/DailyTests' \
    "${PROJECT_DIR}/" "${JETSON_HOST}:/opt/sentinel-deploy/" 2>&1 | tail -3

# --- 2. Prepare data directory ---
echo "[2/5] Preparing data directories..."
ssh "$JETSON_HOST" 'sudo mkdir -p /mnt/sentinel-data/{clips,models,logs,backups,exports,analytics} && sudo chmod -R 777 /mnt/sentinel-data'

# --- 3. Generate TLS cert if missing ---
echo "[3/5] Setting up TLS certificates..."
ssh "$JETSON_HOST" 'mkdir -p /opt/sentinel-deploy/nginx/ssl && \
    [ -f /opt/sentinel-deploy/nginx/ssl/sentinel.crt ] || \
    openssl req -x509 -nodes -days 3650 -newkey rsa:2048 \
        -keyout /opt/sentinel-deploy/nginx/ssl/sentinel.key \
        -out /opt/sentinel-deploy/nginx/ssl/sentinel.crt \
        -subj "/C=US/ST=State/L=City/O=Sentinel AI/CN=sentinel.local" 2>/dev/null'

# --- 4. Build and start containers ---
echo "[4/5] Building and starting containers..."
ssh "$JETSON_HOST" 'cd /opt/sentinel-deploy && docker compose build --no-cache && docker compose up -d'

# --- 5. Initialize database ---
echo "[5/5] Initializing database..."
SLUG=$(echo "$CUSTOMER_NAME" | tr '[:upper:]' '[:lower:]' | tr ' ' '-' | tr -cd 'a-z0-9-')
ssh "$JETSON_HOST" "cd /opt/sentinel-deploy && docker compose exec api python -c \"
import asyncio
from sentinel.config import load_config
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password
# Import all models to register tables
from sentinel.models import alert, camera, camera_profile, face, frame_embedding, heatmap, hotkey, incident, plate_read, schedule, zone

async def init():
    config = load_config()
    engine = get_engine(config.database.url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async for session in get_session(engine):
        from sqlalchemy import select
        result = await session.execute(select(Tenant).where(Tenant.slug == '${SLUG}'))
        if result.scalar_one_or_none() is None:
            tenant = Tenant(name='${CUSTOMER_NAME}', slug='${SLUG}')
            session.add(tenant)
            await session.flush()
            admin = User(
                tenant_id=tenant.id,
                email='admin@sentinel.local',
                password_hash=hash_password('${ADMIN_PASSWORD}'),
                role='admin',
            )
            session.add(admin)
            await session.commit()
            print(f'Tenant created: ${CUSTOMER_NAME}')
        else:
            print('Tenant already exists')
    await engine.dispose()

asyncio.run(init())
\""

IP=$(ssh "$JETSON_HOST" 'hostname -I | awk "{print \$1}"')

echo ""
echo "============================================"
echo "  Deployment Complete!"
echo "============================================"
echo ""
echo "  Dashboard:  https://${IP}:8443"
echo "  Login:      admin@sentinel.local"
echo "  Password:   ${ADMIN_PASSWORD}"
echo ""
echo "  Manage:"
echo "    ssh ${JETSON_HOST}"
echo "    cd /opt/sentinel-deploy"
echo "    docker compose logs -f"
echo "    docker compose restart"
echo ""
echo "  IMPORTANT: Save the admin password above!"
echo "============================================"
