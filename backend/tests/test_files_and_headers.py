"""Security Hardening Round 3 Tests: Signed File URLs, Upload Validation, Security Headers & PBKDF2 Upgrade."""
from datetime import timedelta
import hashlib
from urllib.parse import parse_qs, urlparse
import uuid

from conftest import login
from app import db as db_mod
from app import main as main_mod
from app import models as m
from app import security as sec_mod
from app.db import SessionLocal
from app.security import hash_password, signed_file_url, verify_password


JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 64
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n"
ZIP_DOCX_BYTES = b"PK\x03\x04" + b"\x00" * 64


def test_signed_file_url_protection_and_traversal(client):
    """1. /uploads/{file} blocks unsigned/expired/tampered/traversal requests and allows valid signatures."""
    fname = f"test_sig_{uuid.uuid4().hex[:8]}.png"
    target = main_mod.UPLOAD_DIR / fname
    target.write_bytes(PNG_BYTES)

    try:
        # Anonymous GET without sig -> 403
        assert client.get(f"/uploads/{fname}").status_code == 403
        # Non-existent file without valid sig ALSO returns 403 (never leaks existence)
        assert client.get(f"/uploads/does_not_exist_{uuid.uuid4().hex}.png").status_code == 403

        # Valid signed URL -> 200 with safe caching/nosniff headers
        signed = signed_file_url(fname)
        r_ok = client.get(signed)
        assert r_ok.status_code == 200
        assert r_ok.content == PNG_BYTES
        assert r_ok.headers.get("X-Content-Type-Options") == "nosniff"
        assert r_ok.headers.get("Cache-Control") == "private, max-age=300"
        assert "inline" in (r_ok.headers.get("Content-Disposition") or "").lower()

        parsed = urlparse(signed)
        qs = parse_qs(parsed.query)
        exp = int(qs["exp"][0])
        sig = qs["sig"][0]

        # Expired exp -> 403
        past_exp = exp - 999999
        past_sig = sec_mod.sign_file_token(fname, past_exp)
        assert client.get(f"/uploads/{fname}?exp={past_exp}&sig={past_sig}").status_code == 403

        # Tampered sig or filename -> 403
        bad_sig = ("0" if sig[0] != "0" else "1") + sig[1:]
        assert client.get(f"/uploads/{fname}?exp={exp}&sig={bad_sig}").status_code == 403
        assert client.get(f"/uploads/other_{fname}?exp={exp}&sig={sig}").status_code == 403

        # Path traversal -> 403 or 404
        r_trav1 = client.get(f"/uploads/..%2F{fname}?exp={exp}&sig={sig}")
        assert r_trav1.status_code in (403, 404)
        r_trav2 = client.get(f"/uploads/../{fname}?exp={exp}&sig={sig}")
        assert r_trav2.status_code in (403, 404)
    finally:
        target.unlink(missing_ok=True)


def test_api_returned_photo_url_is_signed_and_scoped_to_filename(client, tech, manager):
    """2. API photo URL is signed & fetches cleanly; another file reusing that sig fails."""
    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]
    asset_res = client.post(
        "/api/assets",
        headers=manager,
        json={"name": f"Signed Photo Pump {uuid.uuid4().hex[:5]}", "location_id": loc_id, "criticality": "B"},
    )
    assert asset_res.status_code == 201, asset_res.text
    asset_id = asset_res.json()["id"]
    job_res = client.post(
        "/api/jobs",
        headers=manager,
        json={"title": "Signed Photo URL Test Job", "asset_id": asset_id, "job_type": "corrective"},
    )
    assert job_res.status_code in (200, 201), job_res.text
    job_id = job_res.json()["id"]

    up = client.post(
        f"/api/jobs/{job_id}/photos",
        headers=tech,
        files={"file": ("evidence.jpg", JPEG_BYTES, "image/jpeg")},
        data={"note": "Pump leak"},
    )
    assert up.status_code == 200, up.text
    photos = up.json()["photos"]
    assert len(photos) == 1
    photo_url = photos[0]["url"]
    assert "exp=" in photo_url and "sig=" in photo_url

    assert client.get(photo_url).status_code == 200

    # Create a 2nd photo and verify swapping signature across filenames fails (403)
    up2 = client.post(
        f"/api/jobs/{job_id}/photos",
        headers=tech,
        files={"file": ("evidence2.png", PNG_BYTES, "image/png")},
        data={"note": "Second photo"},
    )
    assert up2.status_code == 200
    url2 = up2.json()["photos"][1]["url"]
    qs1 = parse_qs(urlparse(photo_url).query)
    path2 = urlparse(url2).path
    assert client.get(f"{path2}?exp={qs1['exp'][0]}&sig={qs1['sig'][0]}").status_code == 403


def test_cross_tenant_no_org_a_file_urls_visible_to_org_b(client, superadmin):
    """3. Cross-tenant: ORG-B user never receives ORG-A signed file URLs from API responses."""
    with SessionLocal() as db:
        org_a = m.Organization(code=f"FA_{uuid.uuid4().hex[:5]}", name="File Tenant A")
        org_b = m.Organization(code=f"FB_{uuid.uuid4().hex[:5]}", name="File Tenant B")
        db.add_all([org_a, org_b])
        db.flush()
        loc_a = m.Location(organization_id=org_a.id, name=f"Z_LocA_{uuid.uuid4().hex[:5]}")
        db.add(loc_a)
        db.flush()
        asset_a = m.Asset(
            organization_id=org_a.id,
            location_id=loc_a.id,
            code=f"AST-FA-{uuid.uuid4().hex[:5]}",
            name="OrgA Asset",
        )
        db.add(asset_a)
        db.flush()
        ua_email = f"fa_{uuid.uuid4().hex[:6]}@cmms.test"
        ub_email = f"fb_{uuid.uuid4().hex[:6]}@cmms.test"
        ua = m.User(
            name="OrgA Tech", email=ua_email, password_hash=hash_password("TenantPass@123"),
            role="maintenance_manager", organization_id=org_a.id,
        )
        ub = m.User(
            name="OrgB Mgr", email=ub_email, password_hash=hash_password("TenantPass@123"),
            role="maintenance_manager", organization_id=org_b.id,
        )
        db.add_all([ua, ub])
        db.commit()
        aid_a = asset_a.id
        org_a_id, org_b_id, loc_a_id, ua_id, ub_id = org_a.id, org_b.id, loc_a.id, ua.id, ub.id

    org_a_filename = None
    doc_id = None
    try:
        hdr_a = login(client, ua_email, "TenantPass@123")
        hdr_b = login(client, ub_email, "TenantPass@123")

        up_a = client.post(
            "/api/documents",
            headers=hdr_a,
            data={"asset_id": str(aid_a), "title": "ORG-A Secret Manual", "doc_type": "manual", "version": "1.0"},
            files={"file": ("secret_a.pdf", PDF_BYTES, "application/pdf")},
        )
        assert up_a.status_code == 201, up_a.text
        doc_id = up_a.json()["id"]
        org_a_filename = urlparse(up_a.json()["url"]).path.rsplit("/", 1)[-1]

        b_docs = client.get("/api/documents", headers=hdr_b)
        assert b_docs.status_code == 200
        assert org_a_filename not in b_docs.text
        assert client.get(f"/api/assets/{aid_a}/documents", headers=hdr_b).status_code == 404
    finally:
        if org_a_filename:
            (main_mod.UPLOAD_DIR / org_a_filename).unlink(missing_ok=True)
        with SessionLocal() as db:
            db.query(m.AuditLog).filter(m.AuditLog.organization_id.in_([org_a_id, org_b_id])).delete(synchronize_session=False)
            if doc_id:
                d = db.get(m.AssetDocument, doc_id)
                if d:
                    db.delete(d)
            for uid_del in (ua_id, ub_id):
                u = db.get(m.User, uid_del)
                if u:
                    db.delete(u)
            a_del = db.get(m.Asset, aid_a)
            if a_del:
                db.delete(a_del)
            l_del = db.get(m.Location, loc_a_id)
            if l_del:
                db.delete(l_del)
            db.flush()
            for oid_del in (org_a_id, org_b_id):
                o = db.get(m.Organization, oid_del)
                if o:
                    db.delete(o)
            db.commit()


def test_upload_validation_extensions_magic_bytes_size_and_empty(client, manager, tech, monkeypatch):
    """4. Reject bad ext (415), spoofed magic bytes (415), oversized with cleanup (413), empty (400); allow valid types."""
    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]
    asset_id = client.post(
        "/api/assets",
        headers=manager,
        json={"name": f"Upload Val Asset {uuid.uuid4().hex[:5]}", "location_id": loc_id, "criticality": "B"},
    ).json()["id"]
    job_id = client.post(
        "/api/jobs",
        headers=manager,
        json={"title": "Upload Validation Job", "asset_id": asset_id, "job_type": "corrective"},
    ).json()["id"]

    # .html rejected -> 415
    assert client.post(
        "/api/documents",
        headers=manager,
        data={"asset_id": str(asset_id), "title": "Evil HTML"},
        files={"file": ("evil.html", b"<script>alert(1)</script>", "text/html")},
    ).status_code == 415

    # .exe renamed .jpg (bad magic bytes) -> 415
    assert client.post(
        f"/api/jobs/{job_id}/photos",
        headers=tech,
        files={"file": ("malware.jpg", b"MZ\x90\x00fake-exe", "image/jpeg")},
    ).status_code == 415

    # .pdf rejected on photo-only endpoint -> 415
    assert client.post(
        f"/api/jobs/{job_id}/photos",
        headers=tech,
        files={"file": ("manual.pdf", PDF_BYTES, "application/pdf")},
    ).status_code == 415

    # Empty file -> 400
    assert client.post(
        f"/api/jobs/{job_id}/photos",
        headers=tech,
        files={"file": ("empty.jpg", b"", "image/jpeg")},
    ).status_code == 400

    # Oversized file (> CMMS_MAX_UPLOAD_MB) -> 413 and NO partial file left on disk
    monkeypatch.setenv("CMMS_MAX_UPLOAD_MB", "1")
    before_files = set(p.name for p in main_mod.UPLOAD_DIR.iterdir())
    big_payload = JPEG_BYTES + (b"A" * (1024 * 1024 + 4096))
    r_big = client.post(
        f"/api/jobs/{job_id}/photos",
        headers=tech,
        files={"file": ("huge.jpg", big_payload, "image/jpeg")},
    )
    assert r_big.status_code == 413
    after_files = set(p.name for p in main_mod.UPLOAD_DIR.iterdir())
    assert after_files == before_files

    # Valid jpg, png, pdf, docx accepted on appropriate endpoints
    assert client.post(
        f"/api/jobs/{job_id}/photos",
        headers=tech,
        files={"file": ("valid.PNG", PNG_BYTES, "image/png")},
    ).status_code == 200
    assert client.post(
        "/api/documents",
        headers=manager,
        data={"asset_id": str(asset_id), "title": "Valid SOP DOCX", "doc_type": "manual"},
        files={"file": ("sop.docx", ZIP_DOCX_BYTES, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    ).status_code == 201


def test_legacy_html_served_as_attachment_octet_stream(client):
    """5. A legacy .html file already on disk is served as attachment + application/octet-stream, never text/html."""
    fname = f"legacy_xss_{uuid.uuid4().hex[:8]}.html"
    path = main_mod.UPLOAD_DIR / fname
    path.write_text("<html><script>alert(1)</script></html>", encoding="utf-8")
    try:
        res = client.get(signed_file_url(fname))
        assert res.status_code == 200
        assert res.headers.get("Content-Type", "").startswith("application/octet-stream")
        assert "attachment" in (res.headers.get("Content-Disposition") or "").lower()
        assert res.headers.get("X-Content-Type-Options") == "nosniff"
    finally:
        path.unlink(missing_ok=True)


def test_security_headers_and_prod_hsts(client, tech, monkeypatch):
    """6. Security headers on /api/health, API route, and 4xx error; HSTS added only when CMMS_ENV=production."""
    monkeypatch.setenv("CMMS_ENV", "development")
    for res, expect_api_csp in [
        (client.get("/api/health"), True),
        (client.get("/api/assets", headers=tech), True),
        (client.get("/api/assets/99999999", headers=tech), True),
    ]:
        assert res.headers.get("X-Content-Type-Options") == "nosniff"
        assert res.headers.get("X-Frame-Options") == "DENY"
        assert res.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
        assert res.headers.get("Permissions-Policy") == "camera=(self), microphone=(), geolocation=()"
        if expect_api_csp:
            assert res.headers.get("Content-Security-Policy") == "default-src 'none'; frame-ancestors 'none'"
        assert "Strict-Transport-Security" not in res.headers

    monkeypatch.setenv("CMMS_ENV", "production")
    r_prod = client.get("/api/health")
    assert r_prod.headers.get("Strict-Transport-Security") == "max-age=31536000; includeSubDomains"


def test_legacy_pbkdf2_hash_verifies_and_upgrades_on_login(client, monkeypatch):
    """7. Legacy 120k salt$digest verifies, silently upgrades to pbkdf2_sha256$<iters>$... on login, and rejects wrong pw."""
    raw_pw = "LegacyUser@2026"
    legacy_salt = "deadbeefcafebabe"
    legacy_digest = hashlib.pbkdf2_hmac("sha256", raw_pw.encode("utf-8"), legacy_salt.encode("utf-8"), 120_000).hex()
    legacy_hash = f"{legacy_salt}${legacy_digest}"

    assert verify_password(raw_pw, legacy_hash) is True
    assert verify_password("WrongPass@2026", legacy_hash) is False

    monkeypatch.setenv("CMMS_PBKDF2_ITERATIONS", "2000")
    email = f"legacy_hash_{uuid.uuid4().hex[:6]}@cmms.test"
    now = db_mod.utcnow()
    with SessionLocal() as db:
        u = m.User(
            name="Legacy Hash User",
            email=email,
            password_hash=legacy_hash,
            role="technician",
            organization_id=1,
            last_activity_at=now,
            password_changed_at=now - timedelta(days=2),
            created_at=now - timedelta(days=2),
        )
        db.add(u)
        db.commit()
        db.refresh(u)
        uid = u.id

    try:
        # Wrong password still rejected against legacy hash
        assert client.post("/api/login", json={"email": email, "password": "WrongPass@2026"}).status_code == 401

        # Correct password succeeds and upgrades hash format silently
        res = client.post("/api/login", json={"email": email, "password": raw_pw})
        assert res.status_code == 200

        with SessionLocal() as db:
            upgraded = db.get(m.User, uid)
            assert upgraded.password_hash.startswith("pbkdf2_sha256$2000$")
            assert verify_password(raw_pw, upgraded.password_hash) is True
            assert verify_password("WrongPass@2026", upgraded.password_hash) is False
    finally:
        with SessionLocal() as db:
            u = db.get(m.User, uid)
            if u:
                db.delete(u)
                db.commit()
