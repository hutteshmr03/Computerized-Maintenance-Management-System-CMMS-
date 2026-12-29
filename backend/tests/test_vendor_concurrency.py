"""Regression tests for concurrency-safe, idempotent vendor seeding (Phase 6 Issue 1)."""
from __future__ import annotations

import threading
from datetime import date, timedelta

from sqlalchemy import delete, select

from app import models as m
from app.db import SessionLocal, apply_pg_rls_context
from app.main import DEFAULT_VENDORS_SEED, ensure_vendors_seeded


def _login(client, email: str = "superadmin@cmms.test", password: str = "SuperAdmin@123") -> dict[str, str]:
    res = client.post("/api/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


def _clear_org_vendors(org_id: int = 1) -> list[tuple[int, int | None]]:
    """Temporarily clear vendors for an org cleanly (preserving contract vendor_id links to restore)."""
    saved_links: list[tuple[int, int | None]] = []
    with SessionLocal() as db:
        apply_pg_rls_context(db, org_id, True)
        contracts = db.scalars(
            select(m.Contract).where(m.Contract.organization_id == org_id)
        ).all()
        for c in contracts:
            if c.vendor_id is not None:
                saved_links.append((c.id, c.vendor_id))
                c.vendor_id = None
        db.flush()
        db.execute(delete(m.Vendor).where(m.Vendor.organization_id == org_id))
        db.commit()
    return saved_links


def test_fresh_empty_db_vendor_seeding_and_idempotency(client):
    _login(client)
    _clear_org_vendors(1)
    try:
        with SessionLocal() as db:
            apply_pg_rls_context(db, 1, True)
            changed_first = ensure_vendors_seeded(db, organization_id=1)
            db.commit()
            assert changed_first is True

            vendors = db.scalars(
                select(m.Vendor).where(m.Vendor.organization_id == 1).order_by(m.Vendor.code)
            ).all()
            assert [v.code for v in vendors] == [row[0] for row in DEFAULT_VENDORS_SEED]

            # Repeated execution is a strict no-op without duplicates.
            changed_second = ensure_vendors_seeded(db, organization_id=1)
            db.commit()
            assert changed_second is False
            vendors_after = db.scalars(
                select(m.Vendor).where(m.Vendor.organization_id == 1)
            ).all()
            assert len(vendors_after) == len(DEFAULT_VENDORS_SEED)
    finally:
        with SessionLocal() as db:
            apply_pg_rls_context(db, 1, True)
            ensure_vendors_seeded(db, organization_id=1)
            db.commit()


def test_concurrent_independent_sessions_vendor_seeding(client):
    _login(client)
    _clear_org_vendors(1)
    workers = 12
    barrier = threading.Barrier(workers)
    errors: list[BaseException] = []

    def worker():
        try:
            with SessionLocal() as db:
                apply_pg_rls_context(db, 1, False)
                barrier.wait(timeout=10)
                if ensure_vendors_seeded(db, organization_id=1):
                    db.commit()
        except BaseException as exc:  # pragma: no cover - surfaced in assertion
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert errors == [], f"Concurrent vendor seeding raised errors: {errors!r}"
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        vendors = db.scalars(
            select(m.Vendor).where(m.Vendor.organization_id == 1).order_by(m.Vendor.code)
        ).all()
        assert [v.code for v in vendors] == [row[0] for row in DEFAULT_VENDORS_SEED]


def test_concurrent_http_vendors_and_contracts_no_500(client):
    org1_mgr_hdr = _login(client, "manager@cmms.test", "Manager@123")
    _clear_org_vendors(1)
    workers = 12
    barrier = threading.Barrier(workers)
    results: list[tuple[str, int]] = []
    lock = threading.Lock()

    def hit(idx: int):
        path = "/api/vendors" if idx % 2 == 0 else "/api/contracts"
        barrier.wait(timeout=10)
        res = client.get(path, headers=org1_mgr_hdr)
        with lock:
            results.append((path, res.status_code))

    threads = [threading.Thread(target=hit, args=(i,)) for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert len(results) == workers
    assert all(code == 200 for _, code in results), f"Non-200 responses: {results}"
    vendors_res = client.get("/api/vendors", headers=org1_mgr_hdr)
    assert vendors_res.status_code == 200
    assert len(vendors_res.json()) == len(DEFAULT_VENDORS_SEED)


def test_manual_vendors_preserved_and_not_overwritten(client):
    admin_hdr = _login(client)
    org1_mgr_hdr = _login(client, "manager@cmms.test", "Manager@123")
    _clear_org_vendors(1)
    try:
        # Case A: manual vendor exists alone on empty org -> no demo vendors overwritten or forced
        res = client.post(
            "/api/vendors",
            json={
                "code": "VND-CUSTOM-901",
                "name": "Precision Robotics India",
                "service_category": "Automation",
                "sla_rating": 4.9,
            },
            headers=admin_hdr,
        )
        assert res.status_code == 201, res.text

        listed = client.get("/api/vendors", headers=org1_mgr_hdr)
        assert listed.status_code == 200
        rows = listed.json()
        assert [r["code"] for r in rows] == ["VND-CUSTOM-901"]
        assert rows[0]["name"] == "Precision Robotics India"

        # Case B: if a vendor shares a default code (e.g. VND-001 customized), ON CONFLICT preserves it
        with SessionLocal() as db:
            apply_pg_rls_context(db, 1, True)
            db.execute(delete(m.Vendor).where(m.Vendor.organization_id == 1))
            db.add(
                m.Vendor(
                    organization_id=1,
                    code="VND-001",
                    name="Edited Manual VND-001",
                    service_category="Custom",
                    active=True,
                )
            )
            db.commit()

        after = client.get("/api/vendors", headers=org1_mgr_hdr)
        assert after.status_code == 200
        assert [r["name"] for r in after.json() if r["code"] == "VND-001"] == [
            "Edited Manual VND-001"
        ]
    finally:
        with SessionLocal() as db:
            apply_pg_rls_context(db, 1, True)
            db.execute(delete(m.Vendor).where(m.Vendor.organization_id == 1))
            ensure_vendors_seeded(db, organization_id=1)
            db.commit()


def test_vendor_seeding_respects_production_mode_and_org_isolation(client, monkeypatch):
    admin_hdr = _login(client)
    org1_mgr_hdr = _login(client, "manager@cmms.test", "Manager@123")
    _clear_org_vendors(1)
    try:
        # Production mode with demo seeding disabled must NOT create demo vendors.
        monkeypatch.setenv("CMMS_ENV", "production")
        monkeypatch.delenv("CMMS_SEED_DEMO", raising=False)
        res = client.get("/api/vendors", headers=org1_mgr_hdr)
        assert res.status_code == 200
        assert res.json() == []

        # Re-enable dev/test seeding -> Org 1 gets default vendors.
        monkeypatch.setenv("CMMS_ENV", "test")
        res2 = client.get("/api/vendors", headers=org1_mgr_hdr)
        assert res2.status_code == 200
        assert len(res2.json()) == len(DEFAULT_VENDORS_SEED)

        # Organization isolation: Org 2 contract backfill & vendor list never seed Org 1 demo vendors into Org 2.
        org_res = client.post(
            "/api/organizations",
            json={"code": "ORG-VND-ISO", "name": "Vendor Isolation Plant"},
            headers=admin_hdr,
        )
        assert org_res.status_code in (200, 201), org_res.text
        org2_id = org_res.json()["id"]

        with SessionLocal() as db:
            apply_pg_rls_context(db, org2_id, True)
            site2 = m.Site(
                organization_id=org2_id,
                code="SITE-VND2",
                name="Org 2 Site",
            )
            db.add(site2)
            db.flush()
            asset2 = m.Asset(
                organization_id=org2_id,
                site_id=site2.id,
                code="AST-VND2",
                name="Org 2 Press",
                category="Press",
                criticality="B",
                status="operational",
            )
            db.add(asset2)
            db.flush()
            contract2 = m.Contract(
                organization_id=org2_id,
                asset_id=asset2.id,
                vendor_name="Org 2 Local Vendor",
                contract_type="amc",
                contract_number="",
                start_date=date.today(),
                end_date=date.today() + timedelta(days=90),
            )
            db.add(contract2)
            db.flush()
            c2_id = contract2.id
            changed = ensure_vendors_seeded(db, organization_id=org2_id)
            db.commit()
            assert changed is True

            org2_vendors = db.scalars(
                select(m.Vendor).where(m.Vendor.organization_id == org2_id)
            ).all()
            assert org2_vendors == []
            refreshed = db.get(m.Contract, c2_id)
            assert refreshed is not None
            assert refreshed.contract_number.startswith(f"AMC-{date.today().year}-")
    finally:
        with SessionLocal() as db:
            apply_pg_rls_context(db, 1, True)
            ensure_vendors_seeded(db, organization_id=1)
            db.commit()
