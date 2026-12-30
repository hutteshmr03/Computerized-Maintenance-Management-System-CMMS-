"""Tests for session timeout, password expiry, password history/complexity, lockout duration, and offline queue safety."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import subprocess
import uuid

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect as sa_inspect, text

from conftest import login
from app import db as db_mod
from app import models as m
from app import security as sec_mod
from app.db import SessionLocal
from app.security import hash_password, make_token


REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"


def _restore_default_security_settings():
    with SessionLocal() as db:
        s = db.get(m.SecuritySettings, 1)
        if not s:
            s = m.SecuritySettings(id=1)
            db.add(s)
        s.password_expiry_days = 90
        s.session_timeout_minutes = 30
        s.max_login_attempts = 5
        s.lockout_minutes = 30
        db.commit()
    sec_mod.invalidate_security_settings_cache()


def _create_user_direct(email: str, password: str, role: str = "technician", must_reset: bool = False) -> int:
    now = db_mod.utcnow()
    with SessionLocal() as db:
        u = m.User(
            name=email.split("@")[0],
            full_name=email.split("@")[0],
            email=email,
            password_hash=hash_password(password),
            role=role,
            organization_id=1,
            site_id=1,
            status="active",
            must_reset_password=must_reset,
            last_activity_at=now,
            password_changed_at=now,
            created_at=now,
        )
        db.add(u)
        db.commit()
        db.refresh(u)
        return u.id


def _delete_user_direct(user_id: int):
    with SessionLocal() as db:
        u = db.get(m.User, user_id)
        if u:
            db.delete(u)
            db.commit()


def test_session_timeout_and_ping_and_cache_window(client, monkeypatch):
    """1. Idle > timeout -> 401 session_expired; active & ping work; lowered timeout applies within 30s; PUT 4/2000 -> 422."""
    fake_now = [datetime.now(timezone.utc).replace(tzinfo=None)]
    monkeypatch.setattr(db_mod, "utcnow", lambda: fake_now[0])
    sec_mod.invalidate_security_settings_cache()

    uid_admin = _create_user_direct(f"sess_adm_{uuid.uuid4().hex[:6]}@cmms.test", "StrongPass@123", role="admin")
    uid_tech = _create_user_direct(f"sess_tech_{uuid.uuid4().hex[:6]}@cmms.test", "StrongPass@123", role="technician")

    try:
        with SessionLocal() as db:
            adm_email = db.get(m.User, uid_admin).email
            tech_email = db.get(m.User, uid_tech).email

        adm_hdrs = login(client, adm_email, "StrongPass@123")

        # Validate bounds on PUT /api/security-settings: 4 and 2000 rejected with 422
        r_low = client.put(
            "/api/security-settings",
            headers=adm_hdrs,
            json={"password_expiry_days": 90, "session_timeout_minutes": 4, "max_login_attempts": 5},
        )
        assert r_low.status_code == 422
        r_high = client.put(
            "/api/security-settings",
            headers=adm_hdrs,
            json={"password_expiry_days": 90, "session_timeout_minutes": 2000, "max_login_attempts": 5},
        )
        assert r_high.status_code == 422

        # Set session_timeout_minutes = 15
        r_set = client.put(
            "/api/security-settings",
            headers=adm_hdrs,
            json={"password_expiry_days": 90, "session_timeout_minutes": 15, "max_login_attempts": 5, "lockout_minutes": 30},
        )
        assert r_set.status_code == 200

        login_res = client.post("/api/login", json={"email": tech_email, "password": "StrongPass@123"})
        assert login_res.status_code == 200
        assert login_res.json()["session_timeout_minutes"] == 15
        tech_hdrs = {"Authorization": f"Bearer {login_res.json()['token']}"}

        # /api/me returns session_timeout_minutes
        me1 = client.get("/api/me", headers=tech_hdrs)
        assert me1.status_code == 200
        assert me1.json()["session_timeout_minutes"] == 15

        # Advance 10 min -> still active, updates last_activity_at
        fake_now[0] += timedelta(minutes=10)
        assert client.get("/api/me", headers=tech_hdrs).status_code == 200

        # Advance 5 min (total 15 from start, 5 from last /api/me) -> ping keeps alive
        fake_now[0] += timedelta(minutes=5)
        ping_res = client.post("/api/session/ping", headers=tech_hdrs)
        assert ping_res.status_code == 200

        # Advance 10 more min from ping (total 25 from login) -> still valid
        fake_now[0] += timedelta(minutes=10)
        assert client.get("/api/me", headers=tech_hdrs).status_code == 200

        # Advance 16 min without activity -> idle > 15m -> 401 + X-Auth-Reason: session_expired
        fake_now[0] += timedelta(minutes=16)
        exp_res = client.get("/api/me", headers=tech_hdrs)
        assert exp_res.status_code == 401
        assert exp_res.json()["detail"] == "Your session has expired. Please log in again."
        assert exp_res.headers.get("X-Auth-Reason") == "session_expired"

        # 2nd request with expired session also rejected, but audit log written ONCE per expiry
        exp_res2 = client.get("/api/assets", headers=tech_hdrs)
        assert exp_res2.status_code == 401
        assert exp_res2.headers.get("X-Auth-Reason") == "session_expired"
        with SessionLocal() as db:
            logs = db.query(m.AuditLog).filter(
                m.AuditLog.action == "session_expired",
                m.AuditLog.entity == "user",
                m.AuditLog.entity_id == uid_tech,
            ).all()
            assert len(logs) == 1

        # Lowering timeout in DB takes effect within 30s cache window (even for admin role)
        adm_hdrs2 = login(client, adm_email, "StrongPass@123")
        with SessionLocal() as db:
            s = db.get(m.SecuritySettings, 1)
            s.session_timeout_minutes = 5
            db.commit()
        fake_now[0] += timedelta(minutes=6)  # > 5 min idle AND > 30s cache window
        adm_exp = client.get("/api/me", headers=adm_hdrs2)
        assert adm_exp.status_code == 401
        assert adm_exp.headers.get("X-Auth-Reason") == "session_expired"
    finally:
        _restore_default_security_settings()
        _delete_user_direct(uid_admin)
        _delete_user_direct(uid_tech)


def test_password_expiry_enforcement_and_zero_never_expires(client, monkeypatch):
    """2. Expired password forces reset & blocks other endpoints (403 password_reset_required); expiry=0 never expires."""
    fake_now = [datetime.now(timezone.utc).replace(tzinfo=None)]
    monkeypatch.setattr(db_mod, "utcnow", lambda: fake_now[0])
    sec_mod.invalidate_security_settings_cache()

    uid = _create_user_direct(f"pw_exp_{uuid.uuid4().hex[:6]}@cmms.test", "InitialPass@123", role="technician", must_reset=True)
    try:
        with SessionLocal() as db:
            u = db.get(m.User, uid)
            email = u.email
            s = db.get(m.SecuritySettings, 1)
            s.password_expiry_days = 90
            s.session_timeout_minutes = 30
            db.commit()
        sec_mod.invalidate_security_settings_cache()

        # First verify temp-password server-side enforcement
        l_temp = client.post("/api/login", json={"email": email, "password": "InitialPass@123"})
        assert l_temp.status_code == 200
        assert l_temp.json()["user"]["must_reset_password"] is True
        temp_hdrs = {"Authorization": f"Bearer {l_temp.json()['token']}"}

        blocked = client.get("/api/assets", headers=temp_hdrs)
        assert blocked.status_code == 403
        assert blocked.json() == {
            "detail": "You must reset your password before continuing.",
            "code": "password_reset_required",
        }
        assert client.get("/api/me", headers=temp_hdrs).status_code == 200
        assert client.post("/api/session/ping", headers=temp_hdrs).status_code == 200

        # Reset temp password -> access restored
        r_reset1 = client.post("/api/auth/reset-password", headers=temp_hdrs, json={"new_password": "ValidPass1@2026"})
        assert r_reset1.status_code == 200
        assert r_reset1.json()["user"]["must_reset_password"] is False
        assert client.get("/api/assets", headers=temp_hdrs).status_code == 200

        # Advance 85 days -> warning threshold (<= 7 days left)
        fake_now[0] += timedelta(days=85)
        l_warn = client.post("/api/login", json={"email": email, "password": "ValidPass1@2026"})
        assert l_warn.status_code == 200
        assert l_warn.json()["password_days_left"] == 5
        assert l_warn.json()["password_expiry_warning"] is True
        assert l_warn.json()["user"]["must_reset_password"] is False

        # Advance past 90 days (day 92) -> login returns password_expired=True and locks routes until reset
        fake_now[0] += timedelta(days=7)
        l_exp = client.post("/api/login", json={"email": email, "password": "ValidPass1@2026"})
        assert l_exp.status_code == 200
        body = l_exp.json()
        assert body["password_expired"] is True
        assert body["password_expiry_days"] == 90
        assert body["password_days_left"] == 0
        assert body["reason"] == "expired"
        assert body["user"]["must_reset_password"] is True

        exp_hdrs = {"Authorization": f"Bearer {body['token']}"}
        for ep_res in [
            client.get("/api/assets", headers=exp_hdrs),
            client.get("/api/jobs", headers=exp_hdrs),
            client.post("/api/jobs", headers=exp_hdrs, json={"title": "Blocked"}),
        ]:
            assert ep_res.status_code == 403
            assert ep_res.json()["code"] == "password_reset_required"
            assert ep_res.json()["detail"] == "You must reset your password before continuing."

        assert client.get("/api/me", headers=exp_hdrs).status_code == 200
        assert client.post("/api/session/ping", headers=exp_hdrs).status_code == 200

        # Self-reset restores access and updates password_changed_at
        r_reset2 = client.post("/api/auth/reset-password", headers=exp_hdrs, json={"new_password": "ValidPass2@2026"})
        assert r_reset2.status_code == 200
        assert r_reset2.json()["user"]["must_reset_password"] is False
        assert r_reset2.json()["user"]["password_days_left"] == 90
        assert client.get("/api/assets", headers=exp_hdrs).status_code == 200

        with SessionLocal() as db:
            u_after = db.get(m.User, uid)
            assert u_after.password_changed_at == fake_now[0]
            exp_audit = db.query(m.AuditLog).filter(
                m.AuditLog.action == "password_expired",
                m.AuditLog.entity_id == uid,
            ).first()
            assert exp_audit is not None

        # Set password_expiry_days = 0 -> advance 10 years -> never expires
        with SessionLocal() as db:
            s = db.get(m.SecuritySettings, 1)
            s.password_expiry_days = 0
            db.commit()
        sec_mod.invalidate_security_settings_cache()
        fake_now[0] += timedelta(days=3650)

        l_never = client.post("/api/login", json={"email": email, "password": "ValidPass2@2026"})
        assert l_never.status_code == 200
        assert l_never.json()["password_days_left"] is None
        assert l_never.json()["password_expiry_warning"] is False
        assert l_never.json()["user"]["must_reset_password"] is False
    finally:
        _restore_default_security_settings()
        _delete_user_direct(uid)


def test_migration_0014_backfill_no_user_expired(tmp_path, monkeypatch):
    """3. Running Alembic migration 0014 backfills existing users so none are immediately expired."""
    db_file = tmp_path / "mig_0014.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    eng = create_engine(db_url)
    # Create legacy pre-0014 tables (users without last_activity_at / password_changed_at, security_settings without lockout_minutes)
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE organizations (id INTEGER PRIMARY KEY, name VARCHAR(120))"))
        conn.execute(text("INSERT INTO organizations (id, name) VALUES (1, 'Default')"))
        conn.execute(text(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, name VARCHAR(100), email VARCHAR(120), "
            "password_hash VARCHAR(200), role VARCHAR(60), organization_id INTEGER, created_at DATETIME)"
        ))
        old_created = datetime(2020, 1, 1, 0, 0, 0)
        conn.execute(
            text("INSERT INTO users (id, name, email, password_hash, role, organization_id, created_at) "
                 "VALUES (1, 'Legacy', 'legacy@cmms.test', 'x$y', 'technician', 1, :c)"),
            {"c": old_created},
        )
        conn.execute(text(
            "CREATE TABLE security_settings (id INTEGER PRIMARY KEY, password_expiry_days INTEGER, "
            "session_timeout_minutes INTEGER, max_login_attempts INTEGER)"
        ))
        conn.execute(text("INSERT INTO security_settings (id, password_expiry_days, session_timeout_minutes, max_login_attempts) VALUES (1, 90, 30, 5)"))
    eng.dispose()

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.stamp(cfg, "0013_idempotency_keys")
    command.upgrade(cfg, "0014_session_password_policy")

    eng2 = create_engine(db_url)
    insp = sa_inspect(eng2)
    assert "password_history" in set(insp.get_table_names())
    assert "last_activity_at" in {c["name"] for c in insp.get_columns("users")}
    assert "password_changed_at" in {c["name"] for c in insp.get_columns("users")}
    assert "lockout_minutes" in {c["name"] for c in insp.get_columns("security_settings")}

    with eng2.connect() as conn:
        row = conn.execute(text("SELECT last_activity_at, password_changed_at FROM users WHERE id = 1")).mappings().first()
        sec_row = conn.execute(text("SELECT lockout_minutes FROM security_settings WHERE id = 1")).mappings().first()
        assert row["last_activity_at"] is not None
        assert row["password_changed_at"] is not None
        assert sec_row["lockout_minutes"] == 30
        pw_dt = datetime.fromisoformat(str(row["password_changed_at"]))
        assert (datetime.now(timezone.utc).replace(tzinfo=None) - pw_dt) < timedelta(minutes=5)
    eng2.dispose()


def test_password_strength_and_last_3_history_reuse(client, superadmin):
    """4. New passwords require >=10 chars + letter + digit; current and last 3 previous passwords cannot be reused."""
    email = f"hist_{uuid.uuid4().hex[:6]}@cmms.test"

    # Admin create rejects weak passwords
    weak_admin = client.post(
        "/api/admin/users",
        headers=superadmin,
        json={"name": "Weak", "email": email, "password": "Short123", "role": "technician"},
    )
    assert weak_admin.status_code == 400
    assert "10" in weak_admin.json()["detail"]

    weak_nodigit = client.post(
        "/api/admin/users",
        headers=superadmin,
        json={"name": "Weak", "email": email, "password": "OnlyLettersHere", "role": "technician"},
    )
    assert weak_nodigit.status_code == 400

    p0 = "Password0@Init"
    create_res = client.post(
        "/api/admin/users",
        headers=superadmin,
        json={"name": "Hist User", "email": email, "password": p0, "role": "technician"},
    )
    assert create_res.status_code == 201
    uid = create_res.json()["id"]

    try:
        tok = client.post("/api/login", json={"email": email, "password": p0}).json()["token"]
        hdrs = {"Authorization": f"Bearer {tok}"}

        # Self-reset rejects weak passwords
        assert client.post("/api/auth/reset-password", headers=hdrs, json={"new_password": "Tiny1@"}).status_code == 400
        assert client.post("/api/auth/reset-password", headers=hdrs, json={"new_password": "NoDigitsAtAll"}).status_code == 400
        assert client.post("/api/auth/reset-password", headers=hdrs, json={"new_password": "12345678901"}).status_code == 400

        # Cannot reuse initial/current password p0
        assert client.post("/api/auth/reset-password", headers=hdrs, json={"new_password": p0}).status_code == 400

        p1 = "Password1@Next"
        p2 = "Password2@Next"
        p3 = "Password3@Next"
        p4 = "Password4@Next"

        # Reset p0 -> p1 (must_reset becomes False)
        assert client.post("/api/auth/reset-password", headers=hdrs, json={"new_password": p1}).status_code == 200

        # Voluntary change without current_password or wrong current_password fails
        assert client.post("/api/auth/reset-password", headers=hdrs, json={"new_password": p2}).status_code == 400
        assert client.post("/api/auth/reset-password", headers=hdrs, json={"current_password": "Wrong@1234", "new_password": p2}).status_code == 400

        # p1 -> p2 -> p3 -> p4
        assert client.post("/api/auth/reset-password", headers=hdrs, json={"current_password": p1, "new_password": p2}).status_code == 200
        assert client.post("/api/auth/reset-password", headers=hdrs, json={"current_password": p2, "new_password": p3}).status_code == 200
        assert client.post("/api/auth/reset-password", headers=hdrs, json={"current_password": p3, "new_password": p4}).status_code == 200

        # Current (p4) and last 3 previous (p3, p2, p1) are ALL rejected
        for blocked_pw in (p4, p3, p2, p1):
            r_reuse = client.post(
                "/api/auth/reset-password",
                headers=hdrs,
                json={"current_password": p4, "new_password": blocked_pw},
            )
            assert r_reuse.status_code == 400

        # p0 is now 4 resets behind current (outside last 3 in password_history) -> accepted
        r_old_ok = client.post(
            "/api/auth/reset-password",
            headers=hdrs,
            json={"current_password": p4, "new_password": p0},
        )
        assert r_old_ok.status_code == 200
    finally:
        client.delete(f"/api/admin/users/{uid}", headers=superadmin)


def test_security_settings_impact_endpoint(client, tech, monkeypatch):
    """5. /api/security-settings/impact counts affected users accurately and is admin-only."""
    fake_now = [datetime.now(timezone.utc).replace(tzinfo=None)]
    monkeypatch.setattr(db_mod, "utcnow", lambda: fake_now[0])

    # Non-admin denied
    assert client.get("/api/security-settings/impact?password_expiry_days=30", headers=tech).status_code == 403

    uid_adm = _create_user_direct(f"imp_adm_{uuid.uuid4().hex[:6]}@cmms.test", "StrongPass@123", role="admin")
    uid_old = _create_user_direct(f"imp_old_{uuid.uuid4().hex[:6]}@cmms.test", "StrongPass@123", role="technician")
    uid_new = _create_user_direct(f"imp_new_{uuid.uuid4().hex[:6]}@cmms.test", "StrongPass@123", role="technician")
    try:
        with SessionLocal() as db:
            adm_user = db.get(m.User, uid_adm)
            adm_hdrs = {"Authorization": f"Bearer {make_token(adm_user)}"}
            old_u = db.get(m.User, uid_old)
            old_u.password_changed_at = fake_now[0] - timedelta(days=45)
            new_u = db.get(m.User, uid_new)
            new_u.password_changed_at = fake_now[0] - timedelta(days=10)
            db.commit()

        r30 = client.get("/api/security-settings/impact?password_expiry_days=30", headers=adm_hdrs)
        assert r30.status_code == 200
        assert r30.json()["affected_users"] >= 1

        r5 = client.get("/api/security-settings/impact?password_expiry_days=5", headers=adm_hdrs)
        assert r5.status_code == 200
        assert r5.json()["affected_users"] >= r30.json()["affected_users"] + 1

        r0 = client.get("/api/security-settings/impact?password_expiry_days=0", headers=adm_hdrs)
        assert r0.status_code == 200
        assert r0.json()["affected_users"] == 0
    finally:
        _delete_user_direct(uid_adm)
        _delete_user_direct(uid_old)
        _delete_user_direct(uid_new)


def test_lockout_duration_and_prod_super_alias(client, monkeypatch):
    """6. lockout_minutes=1 unlocks after 1 min; lockout_minutes=0 stays locked until admin unlock; super@ alias blocked in prod."""
    fake_now = [datetime.now(timezone.utc).replace(tzinfo=None)]
    monkeypatch.setattr(db_mod, "utcnow", lambda: fake_now[0])
    sec_mod.invalidate_security_settings_cache()

    uid_adm = _create_user_direct(f"lock_adm_{uuid.uuid4().hex[:6]}@cmms.test", "StrongPass@123", role="admin")
    uid_u = _create_user_direct(f"lock_u_{uuid.uuid4().hex[:6]}@cmms.test", "StrongPass@123", role="technician")

    try:
        with SessionLocal() as db:
            adm_user = db.get(m.User, uid_adm)
            u = db.get(m.User, uid_u)
            u_email = u.email
            adm_hdrs = {"Authorization": f"Bearer {make_token(adm_user)}"}

        # Case A: lockout_minutes = 1
        r_set = client.put(
            "/api/security-settings",
            headers=adm_hdrs,
            json={"password_expiry_days": 90, "session_timeout_minutes": 30, "max_login_attempts": 3, "lockout_minutes": 1},
        )
        assert r_set.status_code == 200
        assert r_set.json()["lockout_minutes"] == 1

        assert client.post("/api/login", json={"email": u_email, "password": "wrong"}).status_code == 401
        assert client.post("/api/login", json={"email": u_email, "password": "wrong"}).status_code == 401
        r_lock = client.post("/api/login", json={"email": u_email, "password": "wrong"})
        assert r_lock.status_code == 423
        assert "UTC" in r_lock.json()["detail"]

        # After 30s still locked
        fake_now[0] += timedelta(seconds=30)
        assert client.post("/api/login", json={"email": u_email, "password": "StrongPass@123"}).status_code == 423

        # After 65s (> 1 min) automatically unlocked!
        fake_now[0] += timedelta(seconds=35)
        assert client.post("/api/login", json={"email": u_email, "password": "StrongPass@123"}).status_code == 200

        # Case B: lockout_minutes = 0 (stays locked until admin unlocks)
        adm_hdrs2 = {"Authorization": f"Bearer {make_token(db.get(m.User, uid_adm) if False else type('U', (), {'id': uid_adm, 'name': 'adm', 'email': 'adm', 'role': 'admin'})())}"}
        with SessionLocal() as db:
            adm_hdrs2 = {"Authorization": f"Bearer {make_token(db.get(m.User, uid_adm))}"}
        client.put(
            "/api/security-settings",
            headers=adm_hdrs2,
            json={"password_expiry_days": 90, "session_timeout_minutes": 30, "max_login_attempts": 3, "lockout_minutes": 0},
        )
        for _ in range(2):
            assert client.post("/api/login", json={"email": u_email, "password": "wrong"}).status_code == 401
        r_perm = client.post("/api/login", json={"email": u_email, "password": "wrong"})
        assert r_perm.status_code == 423
        assert "administrator unlocks" in r_perm.json()["detail"].lower()

        fake_now[0] += timedelta(days=2)
        assert client.post("/api/login", json={"email": u_email, "password": "StrongPass@123"}).status_code == 423

        with SessionLocal() as db:
            adm_email = db.get(m.User, uid_adm).email
        adm_hdrs3 = login(client, adm_email, "StrongPass@123")
        assert client.put(f"/api/admin/users/{uid_u}/unlock", headers=adm_hdrs3).status_code == 200
        assert client.post("/api/login", json={"email": u_email, "password": "StrongPass@123"}).status_code == 200

        # super@cmms.test alias: works in dev/test, disabled in production
        monkeypatch.setenv("CMMS_ENV", "development")
        assert client.post("/api/login", json={"email": "super@cmms.test", "password": "SuperAdmin@123"}).status_code == 200
        monkeypatch.setenv("CMMS_ENV", "production")
        assert client.post("/api/login", json={"email": "super@cmms.test", "password": "SuperAdmin@123"}).status_code == 401
    finally:
        _restore_default_security_settings()
        _delete_user_direct(uid_adm)
        _delete_user_direct(uid_u)


def test_frontend_offline_queue_preserved_on_session_expiry():
    """7. Offline queue keeps items with X-Idempotency-Key on 401 session_expired and replays after re-login."""
    node_exe = shutil.which("node")
    assert node_exe, "Node.js is required to run frontend offline queue unit test"

    api_js_path = (REPO_ROOT / "frontend" / "src" / "api.js").as_uri()
    js_script = f"""
import assert from 'node:assert/strict';

const makeStorage = () => {{
  const map = new Map();
  return {{
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
  }};
}};

globalThis.localStorage = makeStorage();
globalThis.sessionStorage = makeStorage();
globalThis.CustomEvent = class CustomEvent {{ constructor(type, init) {{ this.type = type; this.detail = init?.detail; }} }};
const events = [];
globalThis.window = {{
  dispatchEvent: (ev) => events.push(ev.type),
  location: {{ href: '/jobs' }},
}};
Object.defineProperty(globalThis, 'navigator', {{
  value: {{ onLine: true }},
  configurable: true,
}});

// Provide import.meta fallback? api.js uses import.meta.env?.VITE_API_URL
const mod = await import('{api_js_path}');

mod.setToken('expired-token');
mod.setSessionTimeoutMinutes(15);
const a1 = mod.enqueueOfflineAction({{ method: 'PUT', url: '/api/jobs/1/work', body: {{ action_taken: 'Pump Fix' }} }});
const a2 = mod.enqueueOfflineAction({{ method: 'POST', url: '/api/jobs/1/checklists/1/toggle', body: {{}} }});
assert.equal(mod.getOfflineQueue().length, 2);

// Step 1: Server returns 401 with X-Auth-Reason: session_expired during flush
const calls = [];
globalThis.fetch = async (url, opts) => {{
  calls.push({{ url, headers: opts.headers }});
  return {{
    status: 401,
    ok: false,
    headers: {{ get: (h) => (h.toLowerCase() === 'x-auth-reason' ? 'session_expired' : null) }},
    json: async () => ({{ detail: 'Your session has expired. Please log in again.' }}),
  }};
}};

const r1 = await mod.flushOfflineQueue();
assert.equal(r1.authExpired, true);
assert.equal(r1.remaining, 2);
assert.equal(mod.getOfflineQueue().length, 2, 'Queued actions must NOT be discarded on 401 session_expired');
assert.equal(mod.getOfflineQueue()[0].id, a1.id);
assert.equal(mod.getOfflineQueue()[1].id, a2.id);
assert.equal(mod.getToken(), null);
assert.equal(globalThis.window.location.href, '/login');
assert.equal(mod.consumeSessionExpiredMessage(), 'Your session expired after 15 minutes of inactivity. Please log in again.');

// Step 2: User logs in again -> replay succeeds with original X-Idempotency-Key headers
mod.setToken('fresh-token');
const replayCalls = [];
globalThis.fetch = async (url, opts) => {{
  replayCalls.push({{ url, headers: opts.headers }});
  return {{
    status: 200,
    ok: true,
    headers: {{ get: () => null }},
    json: async () => ({{ ok: true }}),
  }};
}};

const r2 = await mod.flushOfflineQueue();
assert.equal(r2.processed, 2);
assert.equal(r2.failed, 0);
assert.equal(mod.getOfflineQueue().length, 0);
assert.equal(replayCalls.length, 2);
assert.equal(replayCalls[0].headers['X-Idempotency-Key'], a1.id);
assert.equal(replayCalls[1].headers['X-Idempotency-Key'], a2.id);
assert.equal(replayCalls[0].headers.Authorization, 'Bearer fresh-token');
"""
    proc = subprocess.run(
        [node_exe, "--input-type=module", "-e", js_script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
