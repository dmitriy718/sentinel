# Marketing website — VPS deployment

**VPS:** 203.0.113.193 (root SSH)  
**Primary domain:** https://horizonsvc.com — React app from repo `web/`  
**Legacy domain:** https://novabyhorizon.com — former horizonsvc.com content

## DNS

| Host | Record | Value |
|------|--------|-------|
| horizonsvc.com | A | 203.0.113.193 |
| www.horizonsvc.com | A or CNAME | as needed |
| novabyhorizon.com | A | 203.0.113.193 |
| www.novabyhorizon.com | A or CNAME | as needed |

## Operator checklist

1. Build `web/` with `.env.production` (see `web/.env.production.example`).
2. Rsync `web/dist/` to the server (e.g. `/tmp/sentinel-marketing-dist`).
3. Set `LEGACY_HORIZON_ROOT` to the live docroot before migration; run `deploy/vps-marketing/remote-migrate-and-install.sh`.
4. Enable Nginx configs under `deploy/vps-marketing/`; `nginx -t && systemctl reload nginx`.
5. `certbot --nginx` for novabyhorizon.com if not already HTTPS.
6. If old Nginx server blocks still point `horizonsvc.com` elsewhere, disable duplicate `server_name` entries so only the marketing config owns horizonsvc.com.

## Rollback

Backups are written to `/var/backups/horizonsvc-pre-migrate-YYYYMMDD-HHMMSS/` by the migrate script. Restore with rsync from that directory into `/var/www/horizonsvc.com/html` if needed.
