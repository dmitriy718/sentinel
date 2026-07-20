# Marketing site — VPS deploy (horizonsvc.com / novabyhorizon.com)

Deploy the repo’s **`web/`** React marketing build to the approved marketing
host. Keep hostnames, addresses, and credentials in the deployment operator's
private inventory rather than committing them to this repository.

## Prerequisites

- A dedicated, unprivileged deployment account with narrowly scoped `sudo`
  access. Direct root SSH must be disabled.
- DNS records for the approved public names pointed to `<marketing-host>`.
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
   rsync -avz --delete ./web/dist/ deploy@<marketing-host>:/tmp/sentinel-marketing-dist/
   ```

3. On the server, run the migrate script (set the path you discovered):

   ```bash
   scp deploy/vps-marketing/remote-migrate-and-install.sh deploy@<marketing-host>:/tmp/
   ssh deploy@<marketing-host>
   chmod +x /tmp/remote-migrate-and-install.sh
   export LEGACY_HORIZON_ROOT="/var/www/REPLACE_WITH_ACTUAL_PATH"
   export NEW_MARKETING_DIST="/tmp/sentinel-marketing-dist"
   sudo --preserve-env=LEGACY_HORIZON_ROOT,NEW_MARKETING_DIST /tmp/remote-migrate-and-install.sh
   ```

4. Copy `deploy/vps-marketing/*.conf` to the server, then:

   ```bash
   sudo cp /tmp/vps-marketing/nginx-horizonsvc-marketing.conf /etc/nginx/sites-available/horizonsvc-marketing.conf
   sudo cp /tmp/vps-marketing/nginx-novabyhorizon-legacy.conf /etc/nginx/sites-available/novabyhorizon-legacy.conf
   sudo ln -sf /etc/nginx/sites-available/horizonsvc-marketing.conf /etc/nginx/sites-enabled/
   sudo ln -sf /etc/nginx/sites-available/novabyhorizon-legacy.conf /etc/nginx/sites-enabled/
   sudo nginx -t && sudo systemctl reload nginx
   ```

5. TLS for **novabyhorizon.com** (horizonsvc.com may already have a cert):

   ```bash
   sudo certbot --nginx -d novabyhorizon.com -d www.novabyhorizon.com
   ```

6. If the marketing site should call the API on the same host, uncomment the **`/api/`** `location` block in `nginx-horizonsvc-marketing.conf` and set `proxy_pass` to your FastAPI upstream; then use `VITE_API_URL=https://horizonsvc.com` in `web/.env.production` and rebuild.

## Files in this directory

| File | Purpose |
|------|---------|
| `remote-migrate-and-install.sh` | Copies legacy horizon docroot → novabyhorizon, installs new `dist` → horizonsvc docroot |
| `nginx-horizonsvc-marketing.conf` | SPA + optional `/api` proxy |
| `nginx-novabyhorizon-legacy.conf` | Serves migrated static site |

See also **`docs/internal/marketing-vps-deploy.md`**.
