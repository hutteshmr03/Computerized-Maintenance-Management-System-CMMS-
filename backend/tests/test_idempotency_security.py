"""Security Hardening Round 2 Tests: Per-User DB Idempotency, Secrets, CORS & Auth Rate Limiting."""
import os
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient

from conftest import login
from app import main as main_mod
from app import models as m
from app.db import SessionLocal


BACKEND_DIR = str(Path(__file__).resolve().parents[1])


def _get_plant_a_asset_id(client, admin_headers) -> int:
    locs = client.get("/api/locations", headers=admin_headers).json()
    loc_id = next((l["id"] for l in locs if l["name"] == "Plant A"), locs[0]["id"])
    r = client.post(
        "/api/assets",
        headers=admin_headers,
        json={"name": "Sec Hardening Pump", "location_id": loc_id, "criticality": "B"},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_idempotency_isolated_across_different_users_same_key_and_path(client, admin, manager):
    """(a) Two different users sending identical path + X-Idempotency-Key both execute independently."""
    asset_id = _get_plant_a_asset_id(client, admin)
    shared_key = "shared-client-key-001"

    p_admin = {
        "asset_id": asset_id,
        "title": "Admin request payload",
        "description": "Submitted by admin",
        "category": "breakdown",
        "severity": "high",
        "machine_stopped": False,
    }
    p_mgr = {
        "asset_id": asset_id,
        "title": "Manager request payload",
        "description": "Submitted by manager",
        "category": "breakdown",
        "severity": "medium",
        "machine_stopped": False,
    }

    r1 = client.post("/api/requests", headers={**admin, "X-Idempotency-Key": shared_key}, json=p_admin)
    r2 = client.post("/api/requests", headers={**manager, "X-Idempotency-Key": shared_key}, json=p_mgr)

    assert r1.status_code == 201, r1.text
    assert r2.status_code == 201, r2.text
    assert r1.json()["id"] != r2.json()["id"]
    assert r1.json()["title"] == "Admin request payload"
    assert r2.json()["title"] == "Manager request payload"
    assert r1.headers.get("X-Idempotent-Replay") is None
    assert r2.headers.get("X-Idempotent-Replay") is None


def test_idempotency_same_user_same_body_replays_and_persists_across_restart(client, admin, production):
    """(b) & (d) Same user + same key + same body creates one record and replays across a fresh TestClient."""
    asset_id = _get_plant_a_asset_id(client, admin)
    key = "persist-replay-key-002"
    payload = {
        "asset_id": asset_id,
        "title": "Persistent vibration alert",
        "description": "Same body replay",
        "category": "abnormal_noise",
        "severity": "medium",
        "machine_stopped": False,
    }
    headers = {**production, "X-Idempotency-Key": key}

    first = client.post("/api/requests", headers=headers, json=payload)
    assert first.status_code == 201, first.text
    assert first.headers.get("X-Idempotent-Replay") is None

    second = client.post("/api/requests", headers=headers, json=payload)
    assert second.status_code == 201, second.text
    assert second.json()["id"] == first.json()["id"]
    assert second.headers.get("X-Idempotent-Replay") == "true"

    # Simulate process restart / second worker via a brand-new TestClient on the same DB
    with TestClient(main_mod.app) as fresh_client:
        third = fresh_client.post("/api/requests", headers=headers, json=payload)
        assert third.status_code == 201, third.text
        assert third.json()["id"] == first.json()["id"]
        assert third.headers.get("X-Idempotent-Replay") == "true"

    matching = [r for r in client.get("/api/requests", headers=production).json() if r["asset_id"] == asset_id]
    assert len(matching) == 1


def test_idempotency_same_user_different_body_returns_422(client, admin, production):
    """(c) Same user reusing an X-Idempotency-Key with a different request body gets 422."""
    asset_id = _get_plant_a_asset_id(client, admin)
    key = "mismatch-body-key-003"
    headers = {**production, "X-Idempotency-Key": key}

    r1 = client.post(
        "/api/requests",
        headers=headers,
        json={"asset_id": asset_id, "title": "Original summary", "category": "breakdown", "severity": "high"},
    )
    assert r1.status_code == 201, r1.text

    r2 = client.post(
        "/api/requests",
        headers=headers,
        json={"asset_id": asset_id, "title": "Tampered different summary", "category": "breakdown", "severity": "high"},
    )
    assert r2.status_code == 422
    assert "different request" in r2.json()["detail"].lower()


def test_unauthenticated_idempotency_requests_are_not_cached(client):
    """Middleware skips idempotency when there is no valid Bearer JWT."""
    headers = {"X-Idempotency-Key": "unauth-key-004"}
    r1 = client.post("/api/login", headers=headers, json={"email": "nobody@cmms.test", "password": "wrong"})
    r2 = client.post("/api/login", headers=headers, json={"email": "nobody@cmms.test", "password": "different"})
    assert r1.status_code == 401
    assert r2.status_code == 401
    assert r2.headers.get("X-Idempotent-Replay") is None


def test_production_startup_requires_strong_secret_and_explicit_cors():
    """Production startup exits with clear error when CMMS_SECRET or CORS_ORIGINS is missing/insecure."""
    base_env = os.environ.copy()
    base_env["CMMS_ENV"] = "production"

    # 1. Missing CMMS_SECRET in production -> fails clearly
    env_no_sec = base_env.copy()
    env_no_sec.pop("CMMS_SECRET", None)
    env_no_sec["CORS_ORIGINS"] = "https://example.com"
    proc1 = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        cwd=BACKEND_DIR,
        env=env_no_sec,
        capture_output=True,
        text=True,
    )
    assert proc1.returncode != 0
    assert "CMMS_SECRET" in proc1.stderr

    # 2. Placeholder / short CMMS_SECRET in production -> fails clearly
    env_bad_sec = base_env.copy()
    env_bad_sec["CMMS_SECRET"] = "change-me-in-production"
    env_bad_sec["CORS_ORIGINS"] = "https://example.com"
    proc2 = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        cwd=BACKEND_DIR,
        env=env_bad_sec,
        capture_output=True,
        text=True,
    )
    assert proc2.returncode != 0
    assert "CMMS_SECRET" in proc2.stderr

    # 3. Wildcard CORS_ORIGINS in production -> fails clearly
    env_bad_cors = base_env.copy()
    env_bad_cors["CMMS_SECRET"] = "prod-valid-secret-that-is-longer-than-32-chars!"
    env_bad_cors["CORS_ORIGINS"] = "*"
    proc3 = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        cwd=BACKEND_DIR,
        env=env_bad_cors,
        capture_output=True,
        text=True,
    )
    assert proc3.returncode != 0
    assert "CORS_ORIGINS" in proc3.stderr


def test_development_ephemeral_secret_warning_and_uniqueness():
    """Dev mode without CMMS_SECRET generates unique per-process random secrets and logs WARNING."""
    env = os.environ.copy()
    env["CMMS_ENV"] = "development"
    env.pop("CMMS_SECRET", None)

    cmd = "import logging; logging.basicConfig(level=logging.WARNING); from app import security; print('SECRET:' + security.SECRET)"
    p1 = subprocess.run([sys.executable, "-c", cmd], cwd=BACKEND_DIR, env=env, capture_output=True, text=True)
    p2 = subprocess.run([sys.executable, "-c", cmd], cwd=BACKEND_DIR, env=env, capture_output=True, text=True)
    assert p1.returncode == 0 and p2.returncode == 0
    assert "WARNING" in p1.stderr and "ephemeral" in p1.stderr.lower()
    s1 = [line for line in p1.stdout.splitlines() if line.startswith("SECRET:")][0]
    s2 = [line for line in p2.stdout.splitlines() if line.startswith("SECRET:")][0]
    assert s1 != s2 and len(s1) >= 40


def test_login_and_reset_rate_limiting_and_window_reset(client, monkeypatch):
    """Per-IP cap allows 50 failed attempts/5m across unknown emails, skips successes, resets after 5m."""
    main_mod._reset_rate_limit_state()
    monkeypatch.setenv("CMMS_RATE_LIMIT_DISABLED", "0")
    monkeypatch.setenv("TRUSTED_PROXY", "0")

    fake_now = [1_700_000_000.0]
    monkeypatch.setattr(main_mod, "_rate_limit_now", lambda: fake_now[0])

    # 1. Successful logins are NOT counted against the IP failure cap (55 consecutive successes succeed)
    for _ in range(55):
        ok_res = client.post("/api/login", json={"email": "tech@cmms.test", "password": "Tech@123"})
        assert ok_res.status_code == 200

    # 2. 50 failed attempts for unknown emails share the single per-IP bucket; 51st -> 429 + Retry-After
    for idx in range(50):
        r = client.post("/api/login", json={"email": f"unknown_{idx}@cmms.test", "password": "wrong"})
        assert r.status_code == 401

    r51 = client.post("/api/login", json={"email": "unknown_50@cmms.test", "password": "wrong"})
    assert r51.status_code == 429
    assert int(r51.headers["Retry-After"]) >= 1

    # 3. Spoofed X-Forwarded-For is ignored when TRUSTED_PROXY=0
    r_spoof = client.post(
        "/api/login",
        headers={"X-Forwarded-For": "203.0.113.50"},
        json={"email": "unknown_other@cmms.test", "password": "wrong"},
    )
    assert r_spoof.status_code == 429

    # 4. Different X-Forwarded-For is counted separately when TRUSTED_PROXY=1
    monkeypatch.setenv("TRUSTED_PROXY", "1")
    r_proxy = client.post(
        "/api/login",
        headers={"X-Forwarded-For": "203.0.113.50"},
        json={"email": "unknown_other@cmms.test", "password": "wrong"},
    )
    assert r_proxy.status_code == 401

    # 5. Advancing past 5 minutes (300s) resets window cleanly
    fake_now[0] += 301.0
    r_after_window = client.post("/api/login", json={"email": "unknown_after@cmms.test", "password": "wrong"})
    assert r_after_window.status_code == 401

    # 6. Spoofed leftmost X-Forwarded-For values are ignored; only TRUSTED_PROXY_HOPS from RIGHT counts
    main_mod._reset_rate_limit_state()
    monkeypatch.setenv("TRUSTED_PROXY", "1")
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")

    for idx in range(50):
        r = client.post(
            "/api/login",
            headers={"X-Forwarded-For": f"198.51.100.{idx}, 203.0.113.7"},
            json={"email": f"spoof_{idx}@cmms.test", "password": "wrong"},
        )
        assert r.status_code == 401

    # 51st attempt with yet another fake leftmost IP shares the same 203.0.113.7 bucket -> 429
    r_forged51 = client.post(
        "/api/login",
        headers={"X-Forwarded-For": "192.0.2.250, 203.0.113.7"},
        json={"email": "spoof_50@cmms.test", "password": "wrong"},
    )
    assert r_forged51.status_code == 429
    assert int(r_forged51.headers["Retry-After"]) >= 1

    # Different rightmost IP gets its own fresh bucket -> 401
    r_diff_right = client.post(
        "/api/login",
        headers={"X-Forwarded-For": "192.0.2.250, 203.0.113.8"},
        json={"email": "spoof_other@cmms.test", "password": "wrong"},
    )
    assert r_diff_right.status_code == 401

    # Fewer XFF entries than TRUSTED_PROXY_HOPS falls back to request.client.host
    from starlette.requests import Request as StarletteRequest

    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "2")
    req_short = StarletteRequest({
        "type": "http",
        "headers": [(b"x-forwarded-for", b"203.0.113.7")],
        "client": ("10.9.9.9", 12345),
    })
    assert main_mod.get_client_ip(req_short) == "10.9.9.9"

    req_two = StarletteRequest({
        "type": "http",
        "headers": [(b"x-forwarded-for", b"1.1.1.1, 198.51.100.9, 10.0.0.5")],
        "client": ("10.9.9.9", 12345),
    })
    assert main_mod.get_client_ip(req_two) == "198.51.100.9"
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")

    # 7. POST /api/auth/reset-password enforces 50 failed attempts / 5 min per IP -> 51st gets 429
    main_mod._reset_rate_limit_state()
    tech_hdrs = login(client, "tech@cmms.test", "Tech@123")
    for _ in range(50):
        rr = client.post("/api/auth/reset-password", headers=tech_hdrs, json={"new_password": "123"})
        assert rr.status_code == 400
    rr51 = client.post("/api/auth/reset-password", headers=tech_hdrs, json={"new_password": "123"})
    assert rr51.status_code == 429
    assert int(rr51.headers["Retry-After"]) >= 1
    main_mod._reset_rate_limit_state()


def test_app_boots_on_empty_database(tmp_path):
    """App lifespan creates schema and boots cleanly on a brand-new empty DB without running alembic CLI first."""
    empty_db = tmp_path / "empty_boot.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{empty_db.as_posix()}"
    env["CMMS_ENV"] = "production"
    env["CMMS_SECRET"] = "boot-test-secret-with-more-than-thirty-two-characters"
    env["CORS_ORIGINS"] = "https://computerized-maintenance-management.vercel.app"
    env["CMMS_ADMIN_EMAIL"] = "bootadmin@example.com"
    env["CMMS_ADMIN_PASSWORD"] = "BootAdminPass123"
    env.pop("CMMS_SEED_DEMO", None)

    script = "\n".join([
        "from fastapi.testclient import TestClient",
        "import app.main as m",
        "with TestClient(m.app) as c:",
        "    h = c.get('/api/health')",
        "    assert h.status_code == 200, h.text",
        "    l = c.post('/api/login', json={'email': 'bootadmin@example.com', 'password': 'BootAdminPass123'})",
        "    assert l.status_code == 200, l.text",
    ])
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert empty_db.exists()
