"""Observability & Scale Hardening Round 4 Tests."""
from datetime import datetime, timezone
import io
import json
import logging
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from conftest import login
from app import logging_config as lc
from app import main as main_mod
from app import models as m
from app.db import SessionLocal
from app.security import hash_password, signed_file_url
from app.sentry_init import init_sentry, scrub_sentry_event


REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"


def test_request_id_echo_replace_and_present_across_statuses(client, tech, monkeypatch):
    """1. Valid X-Request-ID echoed, invalid replaced, and header present on 200/401/403/404/422/429/500."""
    # Valid echoed
    custom_id = "req_valid_12345678"
    r200 = client.get("/api/health", headers={"X-Request-ID": custom_id})
    assert r200.status_code == 200
    assert r200.headers.get("X-Request-ID") == custom_id

    # Invalid replaced
    r_bad_id = client.get("/api/health", headers={"X-Request-ID": "bad id!"})
    assert r_bad_id.status_code == 200
    rid = r_bad_id.headers.get("X-Request-ID", "")
    assert len(rid) == 32 and rid != "bad id!"

    # 401
    r401 = client.get("/api/jobs")
    assert r401.status_code == 401 and r401.headers.get("X-Request-ID")

    # 403
    r403 = client.get("/api/audit", headers=tech)
    assert r403.status_code == 403 and r403.headers.get("X-Request-ID")

    # 404
    r404 = client.get("/api/assets/99999999", headers=tech)
    assert r404.status_code == 404 and r404.headers.get("X-Request-ID")

    # 422
    r422 = client.put(
        "/api/security-settings",
        headers=tech,
        json={"session_timeout_minutes": "not-an-int"},
    )
    assert r422.status_code == 422 and r422.headers.get("X-Request-ID")

    # 429
    main_mod._reset_rate_limit_state()
    monkeypatch.setenv("CMMS_RATE_LIMIT_DISABLED", "0")
    monkeypatch.setenv("TRUSTED_PROXY", "0")
    try:
        for idx in range(50):
            client.post("/api/login", json={"email": f"rl_{idx}@cmms.test", "password": "wrong"})
        r429 = client.post("/api/login", json={"email": "rl_50@cmms.test", "password": "wrong"})
        assert r429.status_code == 429 and r429.headers.get("X-Request-ID")
    finally:
        main_mod._reset_rate_limit_state()

    # 500 (unhandled error)
    def boom(*_a, **_kw):
        raise RuntimeError("SECRET_INTERNAL_SQL_PATH /var/db/secret")

    monkeypatch.setattr(main_mod, "ensure_sops_seeded", boom)
    r500 = client.get("/api/documents", headers=tech)
    assert r500.status_code == 500 and r500.headers.get("X-Request-ID")


def test_logs_redact_secrets_signatures_and_failed_login_email(client, tech, caplog):
    """2. Logs carry request_id but never passwords, bearer tokens, sig= values, or raw failed-login emails."""
    caplog.set_level(logging.INFO)
    caplog.clear()

    bad_email = "secret_probe_target@cmms.test"
    bad_pw = "SuperSecretWrongPass@99"
    client.post("/api/login", json={"email": bad_email, "password": bad_pw})
    client.post("/api/login", json={"email": "tech@cmms.test", "password": "Tech@123"})

    signed = signed_file_url("missing_demo.png")
    sig_val = signed.split("sig=")[1]
    client.get(signed)
    client.get("/api/assets", headers=tech)

    # Also exercise safety filter directly on sensitive text
    logging.getLogger("cmms.test").warning("Leaked check sig=abcdef12345 token=tok987654 password=MyRawPassword! Bearer abcdefghij123456")

    combined = "\n".join(r.getMessage() + " " + str(getattr(r, "request_id", "")) for r in caplog.records)
    assert bad_email not in combined
    assert bad_pw not in combined
    assert "Tech@123" not in combined
    assert sig_val not in combined
    assert "abcdef12345" not in combined
    assert "tok987654" not in combined
    assert "MyRawPassword!" not in combined
    assert "abcdefghij123456" not in combined
    assert tech["Authorization"].split(" ")[1] not in combined
    assert any(getattr(r, "request_id", "-") != "-" for r in caplog.records)


def test_json_log_formatter_has_request_user_and_org_ids(client, tech, monkeypatch):
    """3. JSON log format produces valid JSON containing request_id, user_id, and org_id."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(lc.JsonFormatter())
    handler.addFilter(lc.RedactingContextFilter())
    api_logger = logging.getLogger("cmms.api")
    api_logger.addHandler(handler)
    try:
        res = client.get("/api/me", headers=tech, headers_unused=None) if False else client.get(
            "/api/me", headers={**tech, "X-Request-ID": "json_fmt_req_9988"}
        )
        assert res.status_code == 200
        lines = [json.loads(line) for line in stream.getvalue().strip().splitlines() if line.strip()]
        access_logs = [entry for entry in lines if entry.get("event") == "http_access" and entry.get("path") == "/api/me"]
        assert access_logs
        entry = access_logs[-1]
        assert entry["request_id"] == "json_fmt_req_9988"
        assert isinstance(entry["user_id"], int)
        assert isinstance(entry["org_id"], int)
        assert entry["status"] == 200
    finally:
        api_logger.removeHandler(handler)


def test_unhandled_exception_safe_500_with_request_id_and_stack_trace(client, tech, caplog, monkeypatch):
    """4. Unhandled exception logs stack trace with request_id and returns generic 500 without leaking internals."""
    def crash(*_a, **_kw):
        raise RuntimeError("SELECT * FROM users WHERE secret_path='/etc/shadow'")

    monkeypatch.setattr(main_mod, "ensure_sops_seeded", crash)
    caplog.set_level(logging.ERROR)
    caplog.clear()

    res = client.get("/api/documents", headers={**tech, "X-Request-ID": "crash_req_12345678"})
    assert res.status_code == 500
    body = res.json()
    assert body["detail"] == "Something went wrong on our side. Please try again or contact support."
    assert body["request_id"] == "crash_req_12345678"
    assert res.headers.get("X-Request-ID") == "crash_req_12345678"
    assert "/etc/shadow" not in res.text
    assert "RuntimeError" not in res.text

    err_records = [r for r in caplog.records if r.levelno >= logging.ERROR and getattr(r, "request_id", None) == "crash_req_12345678"]
    assert err_records
    assert any(r.exc_info is not None for r in err_records)


def test_cross_org_access_logs_tenant_violation_and_returns_404(client, caplog):
    """5. Cross-org record request emits tenant_violation WARNING and still returns 404."""
    with SessionLocal() as db:
        org_a = m.Organization(code=f"TV_A_{uuid.uuid4().hex[:5]}", name="TV Org A")
        org_b = m.Organization(code=f"TV_B_{uuid.uuid4().hex[:5]}", name="TV Org B")
        db.add_all([org_a, org_b])
        db.flush()
        loc_a = m.Location(organization_id=org_a.id, name=f"Z_TV_{uuid.uuid4().hex[:5]}")
        db.add(loc_a)
        db.flush()
        asset_a = m.Asset(
            organization_id=org_a.id, location_id=loc_a.id,
            code=f"AST-TV-{uuid.uuid4().hex[:5]}", name="TV Asset A",
        )
        db.add(asset_a)
        db.flush()
        ub_email = f"tv_b_{uuid.uuid4().hex[:6]}@cmms.test"
        ub = m.User(
            name="TV User B", email=ub_email, password_hash=hash_password("TenantPass@123"),
            role="maintenance_manager", organization_id=org_b.id,
        )
        db.add(ub)
        db.commit()
        aid_a = asset_a.id
        ids_cleanup = (org_a.id, org_b.id, loc_a.id, ub.id)

    try:
        hb = login(client, ub_email, "TenantPass@123")
        caplog.set_level(logging.WARNING)
        caplog.clear()
        res = client.get(f"/api/assets/{aid_a}", headers=hb)
        assert res.status_code == 404
        tv_logs = [r for r in caplog.records if r.levelno == logging.WARNING and "tenant_violation" in r.getMessage()]
        assert tv_logs
        assert f"record_id={aid_a}" in tv_logs[0].getMessage()
    finally:
        with SessionLocal() as db:
            db.query(m.AuditLog).filter(m.AuditLog.organization_id.in_([ids_cleanup[0], ids_cleanup[1]])).delete(synchronize_session=False)
            u = db.get(m.User, ids_cleanup[3])
            if u:
                db.delete(u)
            a = db.get(m.Asset, aid_a)
            if a:
                db.delete(a)
            loc = db.get(m.Location, ids_cleanup[2])
            if loc:
                db.delete(loc)
            db.flush()
            for oid in (ids_cleanup[0], ids_cleanup[1]):
                o = db.get(m.Organization, oid)
                if o:
                    db.delete(o)
            db.commit()


def test_health_ready_and_admin_system_status(client, superadmin, tech, monkeypatch):
    """6. /api/health/ready returns 200 ok or 503 degraded; /api/admin/system-status is admin-only."""
    r_ok = client.get("/api/health/ready")
    assert r_ok.status_code == 200
    assert r_ok.json() == {"status": "ok"}

    assert client.get("/api/admin/system-status", headers=tech).status_code == 403
    r_adm = client.get("/api/admin/system-status", headers=superadmin)
    assert r_adm.status_code == 200
    data = r_adm.json()
    assert data["database_ok"] is True
    assert "dialect" in data and "schema_revision" in data
    assert "uploads_writable" in data and "free_disk_mb" in data
    assert "app_version" in data and "uptime_seconds" in data
    assert "last_hour" in data and "failed_logins" in data["last_hour"]

    def fail_ping():
        raise RuntimeError("DB down")

    monkeypatch.setattr(main_mod, "_ping_database", fail_ping)
    r_fail = client.get("/api/health/ready")
    assert r_fail.status_code == 503
    assert r_fail.json() == {"status": "degraded"}


def test_pagination_headers_truncation_and_max_clamp(client, superadmin, tech, caplog, monkeypatch):
    """7. Pagination supports limit/offset, sets X-Total-Count & X-Result-Truncated, clamps max limit."""
    # Unfiltered call keeps array response shape & exposes X-Total-Count
    r_all = client.get("/api/assets", headers=tech)
    assert r_all.status_code == 200
    all_items = r_all.json()
    assert isinstance(all_items, list)
    total = int(r_all.headers["X-Total-Count"])
    assert total == len(all_items) and total >= 3

    # limit & offset slice cleanly
    r_page = client.get("/api/assets?limit=2&offset=1", headers=tech)
    assert r_page.status_code == 200
    assert len(r_page.json()) == 2
    assert r_page.json()[0]["id"] == all_items[1]["id"]
    assert int(r_page.headers["X-Total-Count"]) == total
    assert "X-Result-Truncated" not in r_page.headers

    # Small default cap triggers X-Result-Truncated + WARNING when caller omits limit
    monkeypatch.setattr(main_mod, "DEFAULT_PAGE_LIMIT", 2)
    caplog.set_level(logging.WARNING)
    caplog.clear()
    # Note: list_assets binds default=DEFAULT_PAGE_LIMIT at call time via default arg? Check paginate() directly and endpoint behavior
    r_trunc_audit = None
    # Patch default param on paginate for this check
    orig_paginate = main_mod.paginate

    def small_default_paginate(stmt, db, response, limit=None, offset=None, default=1000, **kw):
        return orig_paginate(stmt, db, response, limit=limit, offset=offset, default=min(default, 2), **kw)

    monkeypatch.setattr(main_mod, "paginate", small_default_paginate)
    r_trunc = client.get("/api/assets", headers=tech)
    assert r_trunc.status_code == 200
    assert len(r_trunc.json()) == 2
    assert int(r_trunc.headers["X-Total-Count"]) == total
    assert r_trunc.headers.get("X-Result-Truncated") == "true"
    assert any("Result truncated" in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)

    # Very large limit clamped cleanly without error
    r_huge = client.get("/api/audit?limit=999999&offset=0", headers=superadmin)
    assert r_huge.status_code == 200
    assert "X-Total-Count" in r_huge.headers


def test_cors_exposes_observability_and_pagination_headers(client):
    """8. CORS preflight/response includes X-Total-Count, X-Result-Truncated, X-Request-ID, X-Idempotent-Replay."""
    res = client.options(
        "/api/assets",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert res.status_code == 200
    # Starlette returns expose-headers on actual CORS responses; check both preflight/actual GET
    r_get = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    exposed = r_get.headers.get("Access-Control-Expose-Headers", "")
    for hdr in ("X-Total-Count", "X-Result-Truncated", "X-Request-ID", "X-Idempotent-Replay"):
        assert hdr in exposed


def test_sentry_scrub_and_lazy_import(monkeypatch):
    """9. scrub_sentry_event strips auth/cookies/body/query; unset SENTRY_DSN never imports sentry_sdk."""
    # Verify fresh subprocess import of app.main without SENTRY_DSN does NOT import sentry_sdk
    cmd = "import sys, os; os.environ.pop('SENTRY_DSN', None); import app.main; assert 'sentry_sdk' not in sys.modules, 'sentry_sdk was imported!'"
    proc = subprocess.run([sys.executable, "-c", cmd], cwd=str(BACKEND_DIR), capture_output=True, text=True)
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"

    t_rid = lc.request_id_ctx.set("sentry_req_1234")
    t_oid = lc.org_id_ctx.set(7)
    try:
        raw_event = {
            "request": {
                "url": "https://cmms.test/uploads/doc.pdf?exp=999&sig=secret123",
                "headers": {
                    "Authorization": "Bearer super-secret-jwt",
                    "Cookie": "session=abc",
                    "X-Custom": "keep-me",
                },
                "data": {"password": "my-password"},
                "cookies": {"session": "abc"},
                "query_string": "sig=secret123",
            },
            "user": {"id": 42, "email": "sensitive@cmms.test", "username": "secretname"},
        }
        cleaned = scrub_sentry_event(raw_event, None)
        assert "Authorization" not in cleaned["request"]["headers"]
        assert "Cookie" not in cleaned["request"]["headers"]
        assert cleaned["request"]["headers"]["X-Custom"] == "keep-me"
        assert "data" not in cleaned["request"]
        assert "cookies" not in cleaned["request"]
        assert "query_string" not in cleaned["request"]
        assert cleaned["request"]["url"] == "https://cmms.test/uploads/doc.pdf"
        assert "email" not in cleaned["user"] and "username" not in cleaned["user"]
        assert cleaned["tags"]["request_id"] == "sentry_req_1234"
        assert cleaned["tags"]["organization_id"] == "7"
    finally:
        lc.org_id_ctx.reset(t_oid)
        lc.request_id_ctx.reset(t_rid)


def test_render_no_access_log_and_migration_0015_indexes(tmp_path, monkeypatch):
    """10. render.yaml uses --no-access-log; migration 0015 creates composite indexes safely on SQLite."""
    render_text = (REPO_ROOT / "render.yaml").read_text(encoding="utf-8")
    assert "--no-access-log" in render_text

    db_file = tmp_path / "mig_0015.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    eng = create_engine(db_url)
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE assets (id INTEGER PRIMARY KEY, organization_id INTEGER, code VARCHAR(30))"))
        conn.execute(text("CREATE TABLE maintenance_plans (id INTEGER PRIMARY KEY, organization_id INTEGER, asset_id INTEGER)"))
        conn.execute(text("CREATE TABLE jobs (id INTEGER PRIMARY KEY, organization_id INTEGER, status VARCHAR(20), created_at DATETIME)"))
        conn.execute(text("CREATE TABLE maintenance_requests (id INTEGER PRIMARY KEY, organization_id INTEGER, status VARCHAR(20), created_at DATETIME)"))
        conn.execute(text("CREATE TABLE notifications (id INTEGER PRIMARY KEY, organization_id INTEGER, user_id INTEGER, read BOOLEAN, created_at DATETIME)"))
        conn.execute(text("CREATE TABLE audit_log (id INTEGER PRIMARY KEY, organization_id INTEGER, at DATETIME)"))
    eng.dispose()

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.stamp(cfg, "0014_session_password_policy")
    command.upgrade(cfg, "0015_observability_indexes")

    with sqlite3.connect(db_file) as sconn:
        idx_names = {
            row[0]
            for row in sconn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }

    expected_present = {
        "ix_jobs_org_status",
        "ix_jobs_org_created_at",
        "ix_maintenance_requests_org_status",
        "ix_maintenance_requests_org_created_at",
        "ix_notifications_org_created_at",
        "ix_assets_org_code",
        "ix_maintenance_plans_org_asset",
    }
    assert expected_present.issubset(idx_names)
    # Skipped because audit_log uses 'at' (no created_at) and notifications uses 'read' (no is_read)
    assert "ix_audit_log_org_created_at" not in idx_names
    assert "ix_notifications_user_is_read" not in idx_names
