# Step 13 — Production & MilesWeb Deployment Runbook

This guide covers launching **Sumant Cloud CMMS** safely in production on **MilesWeb** (VPS / Cloud Server) or a **Hybrid Stack** (Render + Vercel + MilesWeb PostgreSQL/MySQL).

---

## Option 1: Full MilesWeb VPS / Cloud Server (Docker + Nginx + SSL)

### 1. Server Prerequisites
- Ubuntu 22.04 / 24.04 LTS on MilesWeb VPS with Docker Engine + Docker Compose v2 (`docker compose version`), Nginx, and Certbot installed.
- Domain pointed via DNS `A` record to your MilesWeb server IP (e.g., `cmms.yourdomain.com`).

### 2. Configure Production `.env`
Copy and fill environment variables in the repo root (`.env`, never commit to git):

```bash
# Generate a strong 64+ char secret:
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

```env
POSTGRES_DB=sumant_cmms
POSTGRES_USER=cmms_owner
POSTGRES_PASSWORD=<strong-db-owner-password>
CMMS_APP_DB_PASSWORD=<strong-non-superuser-rls-role-password>

CMMS_ENV=production
CMMS_SECRET=<generated-64-char-secret>
CMMS_ADMIN_EMAIL=admin@yourdomain.com
CMMS_ADMIN_PASSWORD=<strong-temp-password-min-10-chars>
CORS_ORIGINS=https://cmms.yourdomain.com
TRUSTED_PROXY=1
TRUSTED_PROXY_HOPS=1
CMMS_LOG_FORMAT=json
CMMS_LOG_LEVEL=INFO
CMMS_PBKDF2_ITERATIONS=600000
CMMS_MAX_UPLOAD_MB=15
CMMS_FILE_URL_TTL_MIN=480
APP_HTTP_PORT=8080
```

### 3. Build & Start Containers
```bash
docker compose up -d --build
```
- The database service (`db`) runs [`deploy/postgres-init-rls.sh`](deploy/postgres-init-rls.sh) on first boot using `CMMS_APP_DB_PASSWORD` to provision the non-superuser `cmms_app` role (`NOBYPASSRLS`) and grant schema/default privileges for PostgreSQL Row-Level Security.
- In production (`CMMS_ENV=production`), `backend` runs DDL and Alembic migrations over `DATABASE_URL_MIGRATE` (`cmms_owner`) and serves all runtime application queries over `DATABASE_URL` (`cmms_app`) so PostgreSQL RLS policies are enforced automatically on every request.
- When starting against an empty database in production without `CMMS_SEED_DEMO=1`, no `@cmms.test` demo accounts or sample plant records are created; instead, only the baseline roles/failure library/security policy and the single administrator specified by `CMMS_ADMIN_EMAIL` / `CMMS_ADMIN_PASSWORD` are created (flagged for mandatory password reset on first login).
- Check readiness:
  ```bash
  curl -fsS http://127.0.0.1:8080/api/health/ready
  ```

### 4. Standalone / Manual PostgreSQL RLS Provisioning (If Upgrading an Existing DB)
If your PostgreSQL cluster already has a volume or runs outside Compose (e.g., MilesWeb managed Postgres), run [`deploy/postgres-init-rls.sh`](deploy/postgres-init-rls.sh) with `CMMS_APP_DB_PASSWORD` set:
```bash
docker compose exec -e CMMS_APP_DB_PASSWORD="$CMMS_APP_DB_PASSWORD" db /docker-entrypoint-initdb.d/01-init-rls.sh
```
Configure `DATABASE_URL_MIGRATE=postgresql://cmms_owner:<owner-password>@db:5432/sumant_cmms` for startup schema migrations and `DATABASE_URL=postgresql://cmms_app:<app-role-password>@db:5432/sumant_cmms` for runtime RLS-enforced connections.

### 5. Host Nginx Reverse Proxy + Let's Encrypt SSL
Create `/etc/nginx/sites-available/cmms.yourdomain.com`:

```nginx
server {
    listen 80;
    server_name cmms.yourdomain.com;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        client_max_body_size 20m;
    }
}
```

Enable the site and issue an HTTPS certificate:
```bash
ln -s /etc/nginx/sites-available/cmms.yourdomain.com /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
certbot --nginx -d cmms.yourdomain.com --redirect --hsts
```
*(Note: Because host Nginx + container Nginx both sit in front of FastAPI, set `TRUSTED_PROXY_HOPS=2` in `.env` so `get_client_ip` extracts the real visitor IP appended by host Nginx.)*

---

## Option 2: Hybrid Stack (Render + Vercel + MilesWeb Managed DB)

1. **MilesWeb Database**: Create a PostgreSQL or MySQL/MariaDB database and allow remote SSL connections from Render outbound IPs.
2. **Render Dashboard (`cmms-backend`)**: Confirm environment variables match [`render.yaml`](render.yaml):
   - `DATABASE_URL`: MilesWeb Postgres/MySQL connection string (plus optional `DATABASE_URL_MIGRATE` if `DATABASE_URL` uses the non-superuser `cmms_app` role)
   - `CMMS_ENV=production`
   - `CMMS_SECRET`: auto-generated (`32+` chars)
   - `CMMS_ADMIN_EMAIL` & `CMMS_ADMIN_PASSWORD` (for live production; omit `CMMS_SEED_DEMO=1` which is demo-only)
   - `CORS_ORIGINS=https://computerized-maintenance-management.vercel.app`
   - `TRUSTED_PROXY=1`
   - `TRUSTED_PROXY_HOPS=1`
3. **Vercel (`frontend`)**: Set `VITE_API_URL=https://computerized-maintenance-management.onrender.com` (or use [`vercel.json`](vercel.json) rewrites) and verify browser console shows zero CSP violation warnings before switching `Content-Security-Policy-Report-Only` to `Content-Security-Policy`.

---

## Automated Daily Backups & Disaster Recovery

Run checksum-verified backups (`pg_dump` / `mysqldump` / SQLite online backup + `uploads.tar.gz`) with 30-day retention:

```bash
# Manual test run:
python3 scripts/backup_cmms.py \
  --database-url "postgresql://cmms_owner:PASSWORD@127.0.0.1:5432/sumant_cmms" \
  --uploads-dir /var/lib/docker/volumes/cmms-poc_cmms_uploads/_data \
  --output-dir /var/backups/cmms \
  --keep-days 30
```

Schedule daily at 02:00 UTC via `crontab -e`:
```cron
0 2 * * * /usr/bin/python3 /opt/cmms-poc/scripts/backup_cmms.py --database-url "$DATABASE_URL" --uploads-dir /opt/cmms-uploads --output-dir /var/backups/cmms --keep-days 30 >> /var/log/cmms_backup.log 2>&1
```

Restore & verify SHA-256 integrity:
```bash
python3 scripts/restore_cmms.py \
  --backup-dir /var/backups/cmms/cmms_backup_20261214T020000Z \
  --database-url "postgresql://cmms_owner:PASSWORD@127.0.0.1:5432/sumant_cmms" \
  --uploads-dir /opt/cmms-uploads
```

---

## Mandatory Go-Live Security Checklist
1. Ensure `CMMS_SEED_DEMO` is unset (or `0`), log in as the bootstrapped `CMMS_ADMIN_EMAIL` user, and complete the forced first-login password reset immediately.
2. Confirm no `@cmms.test` accounts exist in `users` (`SELECT email FROM users;` shows only authorized users).
2. Verify `GET /api/health/ready` returns `200 {"status": "ok"}` over HTTPS.
3. Verify `GET /api/admin/system-status` shows `database_ok: true`, `uploads_writable: true`, and `pm_scheduler.enabled: true`.
4. Confirm SSL/TLS (`https://`) redirects HTTP -> HTTPS and `Strict-Transport-Security` header is present.
5. Run a test backup + restore to a staging DB before onboarding live plant data.
