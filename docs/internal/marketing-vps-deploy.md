# Marketing website — VPS deployment

**VPS:** `<marketing-host>` (dedicated unprivileged deploy account; no root SSH)
**Primary domain:** https://horizonsvc.com — React app from repo `web/`  
**Legacy domain:** https://novabyhorizon.com — former horizonsvc.com content

## DNS

| Host | Record | Value |
|------|--------|-------|
| horizonsvc.com | A | `<marketing-host>` |
| www.horizonsvc.com | A or CNAME | as needed |
| novabyhorizon.com | A | `<marketing-host>` |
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

---

## Deployment record template

| Host | Serves |
|------|--------|
| **horizonsvc.com** | Static Sentinel marketing SPA from `/var/www/horizonsvc.com/html` (`nginx`: `/etc/nginx/sites-available/horizonalerts.conf`). |
| **novabyhorizon.com** | Previous Horizon app: Next.js `:3000`, API `:4000` (`nginx`: `/etc/nginx/sites-available/novabyhorizon.conf`). Docker project **`horizon`**, compose `/root/horizon/docker-compose.prod.yml`. |

**Env:** `PUBLIC_SITE_URL` and `NEXT_PUBLIC_API_BASE` set to `https://novabyhorizon.com` in `/root/horizon/.env`. After domain changes, rebuild web:  
`cd /root/horizon && docker compose -f docker-compose.prod.yml --env-file .env build --no-cache web && docker compose -f docker-compose.prod.yml up -d web api`

**Backups:** `/etc/nginx/sites-available/horizonalerts.conf` pre-change → `/var/backups/nginx-deploy-20260318/`; `/root/horizon/.env` → `.env.bak.sentinel20260318`.

**Follow-ups:** Add **novabyhorizon.com** (and **www** if used) to Firebase **Authorized domains** and any Stripe webhook URLs that still pointed at horizonsvc.com.

### Nova dashboard URL (2026-03-18)

| URL | Role |
|-----|------|
| **https://dashboard.novabyhorizon.com** | Nova by Horizon login (reverse-proxied to legacy host `198.51.100.68` with SNI `nova.horizonsvc.com`; cookies/redirects rewritten). Nginx: `sites-available/dashboard-novabyhorizon.conf`. |
| **http://nova.horizonsvc.com** | After the approved **A record** points to `<marketing-host>`, HTTP redirects to `https://dashboard.novabyhorizon.com`. |

**HTTPS bookmarks to nova.horizonsvc.com:** After DNS cutover, run  
`certbot certonly --webroot -w /var/www/certbot -d nova.horizonsvc.com`  
then add the 443 `return 301` block from `deploy/vps-marketing/nova-horizonsvc-redirect.conf`.

**Until DNS changes:** `nova.horizonsvc.com` still resolves to the old host; add a **301 to dashboard** there or cut DNS to this VPS as above.
