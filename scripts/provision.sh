#!/usr/bin/env bash
# Provision Sentinel from a repository already present on a Jetson Orin host.

set -euo pipefail
umask 077

[[ "$(id -u)" -eq 0 ]] || {
  echo "Run as root: sudo bash scripts/provision.sh [options]" >&2
  exit 2
}
[[ "$(uname -m)" =~ ^(aarch64|arm64)$ ]] || {
  echo "This script is for ARM64 Jetson hosts. Use docker-compose.yml on x86_64." >&2
  exit 2
}
command -v docker >/dev/null || { echo "Docker is required." >&2; exit 2; }
docker compose version >/dev/null || { echo "Docker Compose v2 is required." >&2; exit 2; }

CUSTOMER_NAME="System Admin"
TIER="admin"
PASSWORD_FILE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --customer) CUSTOMER_NAME="${2:?Missing customer name}"; shift 2 ;;
    --tier) TIER="${2:?Missing tier}"; shift 2 ;;
    --password-file) PASSWORD_FILE="${2:?Missing password file}"; shift 2 ;;
    -h|--help)
      echo "Usage: sudo bash scripts/provision.sh [--customer NAME] [--tier TIER] [--password-file FILE]"
      exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

[[ "$CUSTOMER_NAME" =~ ^[A-Za-z0-9][A-Za-z0-9._\ -]{0,99}$ ]] || {
  echo "Invalid customer name." >&2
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
[[ -n "$SLUG" ]] || { echo "Invalid tenant slug." >&2; exit 2; }

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"
[[ -f docker-compose.jetson.yml ]] || { echo "Jetson Compose override is missing." >&2; exit 2; }

if [[ -n "$PASSWORD_FILE" ]]; then
  [[ -f "$PASSWORD_FILE" ]] || { echo "Password file not found." >&2; exit 2; }
  IFS= read -r ADMIN_PASSWORD < "$PASSWORD_FILE"
else
  ADMIN_PASSWORD="S!$(openssl rand -hex 12)A1"
fi

if [[ ! -e config/sentinel.yaml ]]; then
  cp -n config/sentinel.yaml.example config/sentinel.yaml
fi

install -d -o 10001 -g 10001 -m 0750 \
  /mnt/sentinel-data/analytics /mnt/sentinel-data/clips \
  /mnt/sentinel-data/models /mnt/sentinel-data/logs \
  /mnt/sentinel-data/backups /mnt/sentinel-data/exports \
  /mnt/sentinel-data/secrets /mnt/sentinel-data/timelapses \
  /mnt/sentinel-data/faces /mnt/sentinel-data/false_positives \
  /mnt/sentinel-data/pattern-dpia
install -d -o 10001 -g 10001 -m 0700 /mnt/sentinel-data/secrets/key_vault
install -d -o 10001 -g 999 -m 0750 /mnt/sentinel-data/redis-secrets

DATA_VOLUME="${SENTINEL_DATA_VOLUME:-sentinel_sentinel-data}"
if ! docker volume inspect "$DATA_VOLUME" >/dev/null 2>&1; then
  docker volume create \
    --driver local \
    --opt type=none \
    --opt o=bind \
    --opt device=/mnt/sentinel-data \
    --label com.docker.compose.project=sentinel \
    --label com.docker.compose.volume=sentinel-data \
    "$DATA_VOLUME" >/dev/null
fi
install -d -m 0700 nginx/ssl
if [[ ! -s nginx/ssl/sentinel.crt || ! -s nginx/ssl/sentinel.key ]]; then
  openssl req -x509 -nodes -days 825 -newkey rsa:3072 \
    -keyout nginx/ssl/sentinel.key \
    -out nginx/ssl/sentinel.crt \
    -subj "/O=Sentinel/CN=sentinel.local" \
    -addext "subjectAltName=DNS:sentinel.local,DNS:localhost,IP:127.0.0.1" >/dev/null 2>&1
  chmod 0600 nginx/ssl/sentinel.key
fi

docker compose -f docker-compose.yml -f docker-compose.jetson.yml build --pull
docker compose -f docker-compose.yml -f docker-compose.jetson.yml up -d

API_READY=0
for _ in $(seq 1 30); do
  if docker compose -f docker-compose.yml -f docker-compose.jetson.yml exec -T api \
    python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/ready', timeout=3)" >/dev/null 2>&1; then
    API_READY=1
    break
  fi
  sleep 2
done
[[ "$API_READY" -eq 1 ]] || {
  echo "Timed out waiting for Sentinel API readiness (/api/ready)." >&2
  exit 1
}

printf '%s' "$ADMIN_PASSWORD" |
  docker compose -f docker-compose.yml -f docker-compose.jetson.yml exec -T api \
    python scripts/init_db.py --password-stdin \
      --email admin@sentinel.com \
      --tenant-name "$CUSTOMER_NAME" \
      --tenant-slug "$SLUG" \
      --tier "$TIER"

CREDENTIAL_FILE="/root/sentinel-bootstrap-${SLUG}-$(date +%Y%m%d%H%M%S).txt"
{
  echo "Dashboard: https://$(hostname -I | awk '{print $1}'):8443"
  echo "Email: admin@sentinel.com"
  echo "Password: ${ADMIN_PASSWORD}"
} > "$CREDENTIAL_FILE"
chmod 0600 "$CREDENTIAL_FILE"
unset ADMIN_PASSWORD

echo "Provisioning complete. Credentials: ${CREDENTIAL_FILE} (mode 0600)."
echo "Move the password to an approved password manager, then delete the file."
