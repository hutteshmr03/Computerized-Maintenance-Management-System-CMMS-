"""Phase 7 Issue 3: strict input validation tests for reconciliation resolution endpoints."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app import models as m
from app.db import SessionLocal, apply_pg_rls_context, utcnow
from app.security import hash_password


def _login(client, email: str, password: str) -> dict[str, str]:
    res = client.post("/api/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


_INVALID_ACTION_OR_RESOLUTION_VALUES = [
    None,
    True,
    False,
    5,
    0,
    -1,
    1.5,
    "",
    "   ",
    [],
    {},
    ["reauthor"],
    {"value": "assign"},
    "approve",
    "merge",
    "unknown_action",
]

_INVALID_ID_VALUES = [
    None,
    True,
    False,
    0,
    -1,
    1.5,
    "1",
    "",
    "   ",
    [],
    {},
]


def test_resolve_sop_legacy_review_strict_validation(client):
    adm_hdr = _login(client, "superadmin@cmms.test", "SuperAdmin@123")
    qual_hdr = _login(client, "quality@cmms.test", "Quality@123")
    plant_hdr = _login(client, "planthead@cmms.test", "PlantHead@123")

    org2_res = client.post(
        "/api/organizations",
        json={"code": "ORG-VAL-SOP2", "name": "Validation SOP Org 2"},
        headers=adm_hdr,
    )
    assert org2_res.status_code in (200, 201), org2_res.text
    org2_id = org2_res.json()["id"]

    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        eng = db.scalar(select(m.User).where(m.User.email == "engineer@cmms.test"))
        assert eng is not None
        eng_id = int(eng.id)
        sop = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-VAL-STRICT-01",
            title="Validation Strict SOP",
            version="1.0",
            status="draft",
            author_id=None,
            author_name="Legacy Engineer",
            content_rev=1,
            legacy_review_required=True,
            legacy_review_notes="Unresolved draft",
        )
        db.add(sop)
        u_org2 = m.User(
            organization_id=org2_id,
            name="Org2 Val User",
            email="org2valuser@cmms.test",
            username="org2valuser",
            password_hash=hash_password("ValUser@123"),
            role="engineer" if False else "maintenance_engineer",
            status="active",
            must_reset_password=False,
        )
        db.add(u_org2)
        db.commit()
        sop_id = sop.id
        org2_user_id = u_org2.id

    # 1. Invalid resolution values -> 422
    for bad in _INVALID_ACTION_OR_RESOLUTION_VALUES:
        res = client.post(
            f"/api/sops/{sop_id}/resolve-legacy-review",
            json={"resolution": bad, "notes": "Valid notes"},
            headers=qual_hdr,
        )
        assert res.status_code == 422, f"Expected 422 for resolution={bad!r}, got {res.status_code}: {res.text}"

    # 2. Invalid revision_id values -> 422
    for bad_id in _INVALID_ID_VALUES:
        res = client.post(
            f"/api/sops/{sop_id}/resolve-legacy-review",
            json={"revision_id": bad_id, "resolution": "reauthor", "notes": "Valid notes"},
            headers=qual_hdr,
        )
        assert res.status_code == 422, f"Expected 422 for revision_id={bad_id!r}, got {res.status_code}: {res.text}"

    # 3. Invalid verified_author_id values (including nonexistent & cross-org) -> 422
    for bad_uid in [*_INVALID_ID_VALUES, 999999, org2_user_id]:
        res = client.post(
            f"/api/sops/{sop_id}/resolve-legacy-review",
            json={"resolution": "verified", "verified_author_id": bad_uid, "notes": "Valid notes"},
            headers=qual_hdr,
        )
        assert res.status_code == 422, f"Expected 422 for verified_author_id={bad_uid!r}, got {res.status_code}: {res.text}"

    # 4. Invalid verified_contributor_ids values -> 422
    bad_contrib_payloads = [
        None,
        True,
        False,
        5,
        1.5,
        "1",
        {},
        [True],
        [False],
        [0],
        [-1],
        [1.5],
        ["1"],
        [None],
        [999999],
        [org2_user_id],
    ]
    for bad_cs in bad_contrib_payloads:
        res = client.post(
            f"/api/sops/{sop_id}/resolve-legacy-review",
            json={
                "resolution": "verified",
                "verified_author_id": eng_id,
                "verified_contributor_ids": bad_cs,
                "notes": "Valid notes",
            },
            headers=qual_hdr,
        )
        assert res.status_code == 422, f"Expected 422 for verified_contributor_ids={bad_cs!r}, got {res.status_code}: {res.text}"

    # 5. DB must remain completely untouched after all failed requests
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        row = db.get(m.SOPDocument, sop_id)
        assert row.author_id is None
        assert row.legacy_review_required is True
        assert row.content_rev == 1
        logs = db.scalars(
            select(m.AuditLog).where(
                m.AuditLog.entity == "sop_document",
                m.AuditLog.entity_id == sop_id,
                m.AuditLog.action == "sop_resolve_legacy_review",
            )
        ).all()
        assert logs == []

    # 6. Omitted optional resolution still defaults cleanly to 'reauthor'
    ok_default = client.post(
        f"/api/sops/{sop_id}/resolve-legacy-review",
        json={"notes": "Omitted resolution defaults to reauthor"},
        headers=qual_hdr,
    )
    assert ok_default.status_code == 200, ok_default.text
    assert ok_default.json()["legacy_review_required"] is False

    # And peer can approve after valid reauthor
    app_res = client.post(
        f"/api/sops/{sop_id}/action/approve",
        json={"content_rev": ok_default.json()["content_rev"], "signature_password": "PlantHead@123", "signature_meaning": "Approve"},
        headers=plant_hdr,
    )
    assert app_res.status_code == 200, app_res.text

    # 7. Valid 'verified' resolution also works cleanly
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        sop2 = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-VAL-STRICT-02",
            title="Validation Strict Verified SOP",
            version="1.0",
            status="draft",
            author_id=None,
            author_name="Kiran",
            content_rev=1,
            legacy_review_required=True,
            legacy_review_notes="Unresolved draft",
        )
        db.add(sop2)
        db.commit()
        sop2_id = sop2.id

    ok_ver = client.post(
        f"/api/sops/{sop2_id}/resolve-legacy-review",
        json={
            "resolution": "verified",
            "verified_author_id": eng_id,
            "verified_contributor_ids": [eng_id],
            "notes": "Confirmed engineer author",
        },
        headers=qual_hdr,
    )
    assert ok_ver.status_code == 200, ok_ver.text
    assert ok_ver.json()["author_id"] == eng_id
    assert ok_ver.json()["legacy_review_required"] is False


def test_resolve_custom_role_ownership_strict_validation(client):
    adm_hdr = _login(client, "superadmin@cmms.test", "SuperAdmin@123")
    o_a = client.post("/api/organizations", json={"code": "ORG-VAL-RLA", "name": "Val Role A"}, headers=adm_hdr).json()["id"]
    o_b = client.post("/api/organizations", json={"code": "ORG-VAL-RLB", "name": "Val Role B"}, headers=adm_hdr).json()["id"]

    with SessionLocal() as db:
        role_single = m.CustomRole(
            organization_id=None,
            name="val_strict_role_single",
            display_name="Val Strict Single",
            privileges=["asset.view"],
            is_global=False,
            review_required=True,
            review_notes="Needs resolution",
            created_at=utcnow(),
        )
        role_shared = m.CustomRole(
            organization_id=None,
            name="val_strict_role_shared",
            display_name="Val Strict Shared",
            privileges=["asset.view"],
            is_global=False,
            review_required=True,
            review_notes="Multi-org",
            created_at=utcnow(),
        )
        db.add_all([role_single, role_shared])
        db.flush()
        db.add_all([
            m.User(
                organization_id=o_a,
                name="Val Shr A",
                email="valshra@cmms.test",
                username="valshra",
                password_hash=hash_password("ValRole@123"),
                role="val_strict_role_shared",
                status="active",
                must_reset_password=False,
            ),
            m.User(
                organization_id=o_b,
                name="Val Shr B",
                email="valshrb@cmms.test",
                username="valshrb",
                password_hash=hash_password("ValRole@123"),
                role="val_strict_role_shared",
                status="active",
                must_reset_password=False,
            ),
        ])
        db.commit()
        single_id = role_single.id
        shared_id = role_shared.id

    # 1. Invalid action values -> 422 (never 500 or unintended default)
    for bad_action in _INVALID_ACTION_OR_RESOLUTION_VALUES:
        res = client.post(
            f"/api/admin/roles/{single_id}/resolve-ownership",
            json={"action": bad_action, "organization_id": o_a},
            headers=adm_hdr,
        )
        assert res.status_code == 422, f"Expected 422 for action={bad_action!r}, got {res.status_code}: {res.text}"

    # 2. Invalid organization_id values -> 422
    for bad_org in [*_INVALID_ID_VALUES, 999999]:
        res = client.post(
            f"/api/admin/roles/{single_id}/resolve-ownership",
            json={"action": "assign", "organization_id": bad_org},
            headers=adm_hdr,
        )
        assert res.status_code == 422, f"Expected 422 for org_id={bad_org!r}, got {res.status_code}: {res.text}"

    # Missing organization_id on assign -> 422
    miss_org = client.post(
        f"/api/admin/roles/{single_id}/resolve-ownership",
        json={"action": "assign"},
        headers=adm_hdr,
    )
    assert miss_org.status_code == 422

    # 3. DB untouched after all invalid requests
    with SessionLocal() as db:
        r = db.get(m.CustomRole, single_id)
        assert r.organization_id is None
        assert r.review_required is True
        logs = db.scalars(
            select(m.AuditLog).where(
                m.AuditLog.entity == "custom_role",
                m.AuditLog.entity_id == single_id,
                m.AuditLog.action == "role_resolve_ownership",
            )
        ).all()
        assert logs == []

    # 4. Omitted optional action defaults cleanly to 'assign'
    ok_default = client.post(
        f"/api/admin/roles/{single_id}/resolve-ownership",
        json={"organization_id": o_a},
        headers=adm_hdr,
    )
    assert ok_default.status_code == 200, ok_default.text
    assert ok_default.json()["organization_id"] == o_a
    assert ok_default.json()["review_required"] is False

    # 5. Valid 'split' still succeeds
    ok_split = client.post(
        f"/api/admin/roles/{shared_id}/resolve-ownership",
        json={"action": "split"},
        headers=adm_hdr,
    )
    assert ok_split.status_code == 200, ok_split.text
    assert {c["organization_id"] for c in ok_split.json()["created_roles"]} == {o_a, o_b}
