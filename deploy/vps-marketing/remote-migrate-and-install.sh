#!/usr/bin/env bash
# Run on the VPS as root. Migrates current horizonsvc.com files to novabyhorizon.com
# and installs the new marketing SPA into horizonsvc.com docroot.
#
# Required env:
#   LEGACY_HORIZON_ROOT  — directory that currently holds the live horizonsvc.com site
#   NEW_MARKETING_DIST   — directory containing the built web app (index.html + assets/)
#
# Example:
#   export LEGACY_HORIZON_ROOT=/var/www/horizonsvc.com/public_html
#   export NEW_MARKETING_DIST=/tmp/sentinel-marketing-dist
#   ./remote-migrate-and-install.sh

set -euo pipefail

NOVA_WEBROOT="/var/www/novabyhorizon.com/html"
HORIZON_WEBROOT="/var/www/horizonsvc.com/html"
STAMP=$(date +%Y%m%d-%H%M%S)
BACKUP_ROOT="/var/backups/horizonsvc-pre-migrate-${STAMP}"

if [[ -z "${LEGACY_HORIZON_ROOT:-}" ]] || [[ ! -d "$LEGACY_HORIZON_ROOT" ]]; then
  echo "ERROR: Set LEGACY_HORIZON_ROOT to an existing directory (current horizonsvc.com files)."
  exit 1
fi
if [[ -z "${NEW_MARKETING_DIST:-}" ]] || [[ ! -f "${NEW_MARKETING_DIST}/index.html" ]]; then
  echo "ERROR: Set NEW_MARKETING_DIST to the Vite build output (must contain index.html)."
  exit 1
fi
LEGACY_REAL=$(realpath -e "$LEGACY_HORIZON_ROOT")
DIST_REAL=$(realpath -e "$NEW_MARKETING_DIST")
if [[ "$LEGACY_REAL" == "/" ]] || [[ "$DIST_REAL" == "/" ]]; then
  echo "ERROR: Refusing to run rsync against '/'."
  exit 1
fi
if [[ "$LEGACY_REAL" == "$NOVA_WEBROOT" ]] || [[ "$DIST_REAL" == "$HORIZON_WEBROOT" ]]; then
  echo "ERROR: Source directory must not equal destination webroot."
  exit 1
fi

echo "== Backup legacy horizon site to ${BACKUP_ROOT}"
mkdir -p "$BACKUP_ROOT"
rsync -a "$LEGACY_HORIZON_ROOT/" "$BACKUP_ROOT/"

echo "== Copy legacy site → ${NOVA_WEBROOT} (novabyhorizon.com)"
mkdir -p "$NOVA_WEBROOT"
rsync -a --delete "$LEGACY_HORIZON_ROOT/" "$NOVA_WEBROOT/"

echo "== Install new marketing build → ${HORIZON_WEBROOT} (horizonsvc.com)"
mkdir -p "$HORIZON_WEBROOT"
rsync -a --delete "$NEW_MARKETING_DIST/" "$HORIZON_WEBROOT/"

echo "== Done."
echo "    Nova (legacy):     $NOVA_WEBROOT"
echo "    Horizon (new SPA): $HORIZON_WEBROOT"
echo "    Backup:            $BACKUP_ROOT"
echo "Next: install nginx configs from deploy/vps-marketing/, nginx -t, certbot for novabyhorizon.com"
