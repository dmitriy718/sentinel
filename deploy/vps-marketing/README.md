# Marketing site — VPS deploy (horizonsvc.com / novabyhorizon.com)

Deploy the repo’s **`web/`** React marketing build to **horizonsvc.com**, and move the **current** horizonsvc.com files to **novabyhorizon.com** on the same VPS (**203.0.113.193**).

## Prerequisites

- Root SSH: `ssh root@203.0.113.193`
- DNS **A records** for `novabyhorizon.com` and `www.novabyhorizon.com` → `203.0.113.193` (add at registrar before TLS).
- Nginx + Certbot on the VPS.
- **Build locally** with production API URL (forms need this at build time):

  ```bash
  cd web
  cp .env.production.example .env.production
  # Edit VITE_API_URL — e.g. https://horizonsvc.com if Nginx proxies /api to your API
  npm run build
  ```

## One-time: copy old site → Nova, new site → Horizon

1. SSH in and find the directory that **currently** serves horizonsvc.com:

   ```bash
   grep -r "server_name" /etc/nginx/sites-enabled/ /etc/nginx/conf.d/ 2>/dev/null | grep -i horizon
   # Then open that file and note the `root` path (e.g. /var/www/horizonsvc.com/html)
   ```

2. Upload **`dist/`** from your machine to the server (example):

   ```bash
   rsync -avz --delete ./web/dist/ root@203.0.113.193:/tmp/sentinel-marketing-dist/
   ```

3. On the server, run the migrate script (set the path you discovered):

   ```bash
   scp deploy/vps-marketing/remote-migrate-and-install.sh root@203.0.113.193:/root/
   ssh root@203.0.113.193
   chmod +x /root/remote-migrate-and-install.sh
   export LEGACY_HORIZON_ROOT="/var/www/REPLACE_WITH_ACTUAL_PATH"
   export NEW_MARKETING_DIST="/tmp/sentinel-marketing-dist"
   ./remote-migrate-and-install.sh
   ```

4. Copy `deploy/vps-marketing/*.conf` to the server, then:

   ```bash
   cp /root/vps-marketing/nginx-horizonsvc-marketing.conf /etc/nginx/sites-available/horizonsvc-marketing.conf
   cp /root/vps-marketing/nginx-novabyhorizon-legacy.conf /etc/nginx/sites-available/novabyhorizon-legacy.conf
   ln -sf /etc/nginx/sites-available/horizonsvc-marketing.conf /etc/nginx/sites-enabled/
   ln -sf /etc/nginx/sites-available/novabyhorizon-legacy.conf /etc/nginx/sites-enabled/
   nginx -t && systemctl reload nginx
   ```

5. TLS for **novabyhorizon.com** (horizonsvc.com may already have a cert):

   ```bash
   certbot --nginx -d novabyhorizon.com -d www.novabyhorizon.com
   ```

6. If the marketing site should call the API on the same host, uncomment the **`/api/`** `location` block in `nginx-horizonsvc-marketing.conf` and set `proxy_pass` to your FastAPI upstream; then use `VITE_API_URL=https://horizonsvc.com` in `web/.env.production` and rebuild.

## Files in this directory

| File | Purpose |
|------|---------|
| `remote-migrate-and-install.sh` | Copies legacy horizon docroot → novabyhorizon, installs new `dist` → horizonsvc docroot |
| `nginx-horizonsvc-marketing.conf` | SPA + optional `/api` proxy |
| `nginx-novabyhorizon-legacy.conf` | Serves migrated static site |

See also **`docs/internal/marketing-vps-deploy.md`**.
