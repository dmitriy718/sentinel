#!/usr/bin/env bash
# Deploy the ARM64 Sentinel containers to an SSH-accessible Jetson host.

set -euo pipefail
umask 077

usage() {
  echo "Usage: $0 HOST [--customer NAME] [--tier basic|standard|premium] [--password-file FILE]"
}

[[ $# -ge 1 ]] || { usage >&2; exit 2; }
JETSON_HOST="$1"
shift
CUSTOMER_NAME="System Admin"
TIER="admin"
PASSWORD_FILE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --customer) [[ $# -ge 2 ]] || { usage >&2; exit 2; }; CUSTOMER_NAME="$2"; shift 2 ;;
    --tier) [[ $# -ge 2 ]] || { usage >&2; exit 2; }; TIER="$2"; shift 2 ;;
    --password-file) [[ $# -ge 2 ]] || { usage >&2; exit 2; }; PASSWORD_FILE="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

[[ "$JETSON_HOST" =~ ^[A-Za-z0-9][A-Za-z0-9_.@:\[\]-]{0,252}$ ]] || {
  echo "Invalid SSH host." >&2
  exit 2
}
[[ "$CUSTOMER_NAME" =~ ^[A-Za-z0-9][A-Za-z0-9._\ -]{0,99}$ ]] || {
  echo "Customer name may contain letters, digits, spaces, period, underscore, and hyphen." >&2
  exit 2
}
[[ "$TIER" =~ ^(admin|basic|standard|premium)$ ]] || {
  echo "Invalid tier." >&2
  exit 2
}

SLUG="$(printf '%s' "$CUSTOMER_NAME" |
  tr '[:upper:]' '[:lower:]' |
  sed -E 's/[^a-z0-9]+/-/g; s/^-+//' |
  cut -c1-63 |
  sed -E 's/-+$//')"
[[ -n "$SLUG" ]] || { echo "Customer name did not produce a valid slug." >&2; exit 2; }

if [[ -n "$PASSWORD_FILE" ]]; then
  [[ -f "$PASSWORD_FILE" ]] || { echo "Password file not found." >&2; exit 2; }
  IFS= read -r ADMIN_PASSWORD < "$PASSWORD_FILE"
else
  ADMIN_PASSWORD="S!$(openssl rand -hex 12)A1"
fi

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CREDENTIAL_FILE="${HOME}/sentinel-bootstrap-${SLUG}-$(date +%Y%m%d%H%M%S).txt"

echo "Deploying Sentinel to ${JETSON_HOST} for ${CUSTOMER_NAME}..."
rsync -az --delete \
  --exclude='.git' --exclude='.venv' --exclude='node_modules' \
  --exclude='web/node_modules' --exclude='frontend/node_modules' \
  --exclude='.sentinel-data' --exclude='sentinel/reviews' \
  --exclude='.env' --exclude='.env.*' \
  --exclude='config/sentinel.yaml' \
  --exclude='nginx/ssl/*.key' --exclude='nginx/ssl/*.crt' \
  "${PROJECT_DIR}/" "${JETSON_HOST}:/opt/sentinel-deploy/"

ssh "$JETSON_HOST" '
  set -eu
  sudo install -d -o 10001 -g 10001 -m 0750 \
    /mnt/sentinel-data/analytics /mnt/sentinel-data/clips \
    /mnt/sentinel-data/models /mnt/sentinel-data/logs \
    /mnt/sentinel-data/backups /mnt/sentinel-data/exports \
    /mnt/sentinel-data/secrets /mnt/sentinel-data/timelapses \
    /mnt/sentinel-data/faces /mnt/sentinel-data/false_positives \
    /mnt/sentinel-data/pattern-dpia
  sudo install -d -o 10001 -g 10001 -m 0700 /mnt/sentinel-data/secrets/key_vault
  sudo install -d -o 10001 -g 999 -m 0750 /mnt/sentinel-data/redis-secrets
  data_vol="${SENTINEL_DATA_VOLUME:-sentinel_sentinel-data}"
  if ! docker volume inspect "$data_vol" >/dev/null 2>&1; then
    docker volume create \
      --driver local \
      --opt type=none \
      --opt o=bind \
      --opt device=/mnt/sentinel-data \
      --label com.docker.compose.project=sentinel \
      --label com.docker.compose.volume=sentinel-data \
      "$data_vol" >/dev/null
  fi
  cd /opt/sentinel-deploy
  if [ ! -e config/sentinel.yaml ]; then
    cp -n config/sentinel.yaml.example config/sentinel.yaml
  fi
  install -d -m 0700 /opt/sentinel-deploy/nginx/ssl
  if [ ! -s /opt/sentinel-deploy/nginx/ssl/sentinel.crt ] ||
     [ ! -s /opt/sentinel-deploy/nginx/ssl/sentinel.key ]; then
    openssl req -x509 -nodes -days 825 -newkey rsa:3072 \
      -keyout /opt/sentinel-deploy/nginx/ssl/sentinel.key \
      -out /opt/sentinel-deploy/nginx/ssl/sentinel.crt \
      -subj "/O=Sentinel/CN=sentinel.local" \
      -addext "subjectAltName=DNS:sentinel.local,DNS:localhost,IP:127.0.0.1" >/dev/null 2>&1
    chmod 0600 /opt/sentinel-deploy/nginx/ssl/sentinel.key
  fi
  docker compose -f docker-compose.yml -f docker-compose.jetson.yml build --pull
  docker compose -f docker-compose.yml -f docker-compose.jetson.yml up -d
  api_ready=0
  i=0
  while [ "$i" -lt 30 ]; do
    if docker compose -f docker-compose.yml -f docker-compose.jetson.yml exec -T api \
      python -c "import urllib.request; urllib.request.urlopen('\''http://127.0.0.1:8000/api/ready'\'', timeout=3)" >/dev/null 2>&1; then
      api_ready=1
      break
    fi
    i=$((i + 1))
    sleep 2
  done
  if [ "$api_ready" -ne 1 ]; then
    echo "Timed out waiting for Sentinel API readiness (/api/ready)." >&2
    exit 1
  fi
'

# Values below are deliberately expanded locally after strict allow-list
# validation above; the password itself travels only through standard input.
# shellcheck disable=SC2029
printf '%s' "$ADMIN_PASSWORD" |
  ssh "$JETSON_HOST" \
    "cd /opt/sentinel-deploy && docker compose -f docker-compose.yml -f docker-compose.jetson.yml exec -T api python scripts/init_db.py --password-stdin --email admin@sentinel.com --tenant-name '$CUSTOMER_NAME' --tenant-slug '$SLUG' --tier '$TIER'"

IP="$(ssh "$JETSON_HOST" 'hostname -I | awk '\''{print $1}'\''')"
{
  echo "Dashboard: https://${IP}:8443"
  echo "Email: admin@sentinel.com"
  echo "Password: ${ADMIN_PASSWORD}"
} > "$CREDENTIAL_FILE"
chmod 0600 "$CREDENTIAL_FILE"
unset ADMIN_PASSWORD

echo "Deployment complete: https://${IP}:8443"
echo "Bootstrap credentials were written with mode 0600 to: ${CREDENTIAL_FILE}"
echo "Delete that file after storing the password in an approved password manager."
