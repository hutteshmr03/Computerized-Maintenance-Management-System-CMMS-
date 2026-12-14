# CMMS — Proof of Concept

A full-stack Computerised Maintenance Management System POC built with **FastAPI + React**.

---

## Quick start (development)

### 1. Backend

```bash
cd backend
pip install -r requirements.txt        # or: pip install -r requirements.txt --break-system-packages
python -m uvicorn app.main:app --reload --port 8000
```

The first run seeds the database with demo data automatically (`cmms.db` created in `backend/`).

> **Security Note:** Seeded demo user credentials (`@cmms.test`) are strictly for local/development testing and **must be changed or removed in any real or production deployment**.

### 2. Frontend (dev mode)

```bash
cd frontend
npm install
npm run dev        # runs on http://localhost:5173, proxies /api to :8000
```

### 3. Frontend (production — served by FastAPI)

```bash
cd frontend
npm run build      # outputs to frontend/dist/
# FastAPI already serves dist/ and falls back to index.html for SPA routing
# Just start the backend — open http://localhost:8000
```
## Switch to PostgreSQL

Set the environment variable before starting the backend:

```bash
export DATABASE_URL="postgresql://user:password@localhost:5432/cmms"
python -m uvicorn app.main:app --port 8000
```

The schema is created automatically on first start. Re-run the seed manually if needed:

```bash
python -c "from app.seed import seed; from app.db import SessionLocal; seed(SessionLocal())"
```

### PostgreSQL Row-Level Security (Multi-Tenant Isolation)

Migration `0012_postgresql_rls` enables PostgreSQL Row-Level Security (`RLS`) across all tenant-scoped tables using `app.current_org` and `app.is_admin` (`SET LOCAL` per transaction).

Because PostgreSQL **superusers** and roles with `BYPASSRLS` automatically bypass RLS policies, run the FastAPI application in production with a dedicated **non-superuser DB role**:

```sql
CREATE ROLE cmms_app LOGIN PASSWORD 'strong-random-password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
GRANT USAGE ON SCHEMA public TO cmms_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO cmms_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO cmms_app;
```

Then point `DATABASE_URL` in `backend/.env` to `cmms_app` (`postgresql://cmms_app:...@localhost:5432/cmms`), and keep migrations running under the table owner role (`alembic upgrade head`).

### Reverse Proxy & Rate Limiting (`TRUSTED_PROXY` / `TRUSTED_PROXY_HOPS`)

- Set `TRUSTED_PROXY=1` when deployed behind a reverse proxy (e.g., Render). When `TRUSTED_PROXY=0` (default), `X-Forwarded-For` is ignored and `request.client.host` is used directly.
- Set `TRUSTED_PROXY_HOPS=1` (default) to extract the real client IP appended `TRUSTED_PROXY_HOPS` positions from the **right** of `X-Forwarded-For` (Render only = `1`; add `1` more for each additional trusted proxy sitting in front, e.g., CDN/WAF -> Render = `2`). Anything to the left of that position is treated as untrusted client input and ignored.

### Empty-Database Boot & Render Startup (`render.yaml`)

- `render.yaml` launches `uvicorn app.main:app --host 0.0.0.0 --port $PORT` directly without pre-running `alembic upgrade head`.
- `app.main` runs `run_all_migrations()` and `Base.metadata.create_all(engine)` inside its FastAPI `lifespan`, so the app boots and initializes schema cleanly on an empty database (whereas standalone `alembic upgrade head` on an empty DB fails at revision `0002` with `NoSuchTableError: users`). For pre-existing PostgreSQL databases managed via Alembic, create/stamp tables before upgrading.
- For full **Step 13 production deployment** (Docker Compose stack, MilesWeb VPS + Nginx + Let's Encrypt SSL, non-superuser PostgreSQL RLS role, and automated backup/restore), see [`DEPLOYMENT_MILESWEB.md`](DEPLOYMENT_MILESWEB.md).

### Signed File Uploads, Hashing & Security Headers

- Uploaded files are validated by extension and magic bytes (`CMMS_MAX_UPLOAD_MB`, default `15`), assigned UUID filenames, and served via `GET /uploads/{filename}` with expiring HMAC signatures (`CMMS_FILE_URL_TTL_MIN`, default `480`).
- Passwords use `pbkdf2_sha256$<iterations>$<salt>$<digest>` (`CMMS_PBKDF2_ITERATIONS`, default `600000`), upgrading legacy hashes silently on login.
- **Content Security Policy (Vercel)**: `vercel.json` and `frontend/vercel.json` currently ship `Content-Security-Policy-Report-Only`. Before switching to enforcing mode:
  1. Deploy and browse all workflows (login, QR camera scanner, reports/charts, file previews/downloads) while watching the browser DevTools Console for any CSP violation warnings.
  2. Adjust `connect-src` / `img-src` / `font-src` if a custom API or CDN origin is added.
  3. Rename the header key from `Content-Security-Policy-Report-Only` to `Content-Security-Policy` in `vercel.json` and `frontend/vercel.json` and redeploy.

### Observability, Request IDs & How to Find an Error from a Ref ID

- Every API response includes an `X-Request-ID` header. When an unexpected 500 error occurs, the UI displays `(Ref: <request_id>)` (for example, `(Ref: 4f9c2a1b8e7d...)`).
- **How to trace an error from a Ref ID**:
  1. Copy the hexadecimal ID inside `(Ref: ...)` from the user's error message.
  2. Search your backend host logs (Render / server stdout) for `"request_id": "<id>"` (production JSON logs) or `[req=<id> ...]` (development text logs) — sensitive fields (`sig=`, `token=`, passwords, raw failed-login emails) are automatically redacted/hashed.
  3. If `SENTRY_DSN` is enabled, search Sentry by tag `request_id:<id>` (events carry `request_id` and `organization_id` tags with headers/cookies/bodies/query strings stripped).
  4. Admins can also call `GET /api/admin/system-status` for database connectivity, schema revision, disk space, Redis status, uptime, and last-1h failed login / rate-limit / 5xx counts.
- Environment variables: `CMMS_LOG_LEVEL` (default `INFO`), `CMMS_LOG_FORMAT` (`text` or `json`, defaults to `json` in production), `SENTRY_DSN` (optional), `SENTRY_TRACES_RATE` (default `0`).

---

## Project structure

```
cmms-poc/
├── backend/
│   ├── app/
│   │   ├── main.py        # All API endpoints
│   │   ├── models.py      # SQLAlchemy models
│   │   ├── security.py    # Auth, roles, permissions
│   │   ├── db.py          # DB session / engine
│   │   └── seed.py        # Demo data
│   ├── tests/
│   │   ├── conftest.py
│   │   └── test_rules.py  # 20 business-rule tests
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── pages/         # Login, Dashboard, Assets, Jobs, Parts, Reports, Audit…
│   │   ├── App.jsx        # Shell, routing, notifications
│   │   ├── auth.jsx       # Auth context
│   │   ├── api.js         # Fetch wrapper
│   │   ├── ui.jsx         # Shared components
│   │   └── styles.css     # All styles
│   ├── public/
│   │   └── manifest.webmanifest   # PWA manifest
│   └── vite.config.js
└── README.md
```

---

## Running tests

```bash
cd backend
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest tests/ -v
```

All tests (core business rules, multi-tenant sweep, UAT suite, security hardening, session/password policy, and file/header checks) should pass.

---

## Key features (POC scope)

- **Assets** — fixed and movable, QR code label per asset, location history, transfer workflow
- **Jobs** — repair and scheduled service, 5-step approval workflow, work notes, photos, spare parts, cost tracking
- **Spare parts** — min/max stock, reorder alerts, stock deduction on job close
- **Reports** — downtime trend chart (12 months), MTBF/MTTR, maintenance KPIs; CSV export
- **Roles** — admin / manager / technician / executive; role-based menus and dashboards
- **Audit log** — every state change recorded with user and timestamp
- **Notifications** — in-app alerts for approvals, low stock, overdue jobs
- **Mobile** — responsive layout, bottom navigation bar, "Scan or enter asset code" on technician dashboard

---

## Assumptions and limitations (POC)

| Area | POC behaviour | Full 2.0 |
|------|---------------|----------|
| PDF/Excel export | CSV + browser print | Proper PDF/Excel |
| Offline sync | Banner only (no background sync) | Service Worker with queue |
| QR scanning | Phone camera opens /scan/:code URL | In-app camera scanner |
| Currency | ₹ (Indian Rupee) hardcoded | Configurable |
| Account lockout | 5 failed attempts → 15 min lock | Configurable |
| Preventive trigger | Date-based due date | Hours, both, either |
| Email notifications | Not implemented | SMTP integration |

---

## Photo uploads

Photos are stored in `backend/uploads/` and served at `/uploads/<filename>`.  
The folder is created automatically on first photo upload.

---

*Built as a Phase-1 POC. See the CMMS 2.0 User Manual for the full feature specification.*
