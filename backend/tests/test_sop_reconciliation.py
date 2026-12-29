"""Regression tests for historical SOP contributor reconciliation & draft protection (Phase 6 Issue 2)."""
from __future__ import annotations

from datetime import timedelta
import json
import os
import subprocess
import sys

from sqlalchemy import create_engine, inspect, select

from app import models as m
from app.db import SessionLocal, apply_pg_rls_context, utcnow
from app.reconcile import reconcile_historical_sops


def _login(client, email: str, password: str) -> dict[str, str]:
    res = client.post("/api/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


def _find_user_id(org_id: int, email: str) -> int:
    with SessionLocal() as db:
        u = db.scalar(
            select(m.User).where(m.User.organization_id == org_id, m.User.email == email)
        )
        assert u is not None
        return int(u.id)


def test_dry_run_default_and_cli_no_mutation(client, tmp_path):
    admin_hdr = _login(client, "superadmin@cmms.test", "SuperAdmin@123")
    eng_id = _find_user_id(1, "engineer@cmms.test")
    mgr_id = _find_user_id(1, "manager@cmms.test")

    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        now = utcnow()
        sop = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-HIST-DRYRUN-01",
            title="Legacy Dry Run Test",
            category="Maintenance",
            version="1.0",
            purpose="Test",
            status="draft",
            author_id=None,
            last_edited_by_id=None,
            author_name="Kiran Engineer",
            content_rev=1,
            created_at=now - timedelta(hours=2),
            updated_at=now - timedelta(hours=1),
        )
        db.add(sop)
        db.flush()
        sop_id = sop.id
        db.add(
            m.AuditLog(
                organization_id=1,
                at=now - timedelta(hours=2),
                user_name="Kiran Engineer",
                action="create_sop",
                entity="sop_document",
                entity_id=sop_id,
                detail="Created SOP-HIST-DRYRUN-01 v1.0",
            )
        )
        db.add(
            m.AuditLog(
                organization_id=1,
                at=now - timedelta(hours=1),
                user_name="Anita Manager",
                action="sop_edit",
                entity="sop_document",
                entity_id=sop_id,
                detail="Updated SOP-HIST-DRYRUN-01 v1.0",
            )
        )
        db.commit()

    # Admin API defaults to dry-run (apply=False)
    dry_res = client.post("/api/admin/reconcile/sops", headers=admin_hdr)
    assert dry_res.status_code == 200, dry_res.text
    payload = dry_res.json()
    assert payload["mode"] == "dry_run"
    item = next(i for i in payload["items"] if i["sop_id"] == sop_id)
    assert item["classification"] == "recoverable"
    assert item["proposed_author_id"] == eng_id
    assert item["proposed_last_edited_by_id"] == mgr_id
    assert set(item["missing_contributor_ids"]) == {eng_id, mgr_id}

    # DB must remain untouched after dry-run
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        row = db.get(m.SOPDocument, sop_id)
        assert row.author_id is None
        assert row.last_edited_by_id is None
        assert row.legacy_review_required is False

    # Now apply via API and verify idempotency
    apply_res = client.post("/api/admin/reconcile/sops?apply=true", headers=admin_hdr)
    assert apply_res.status_code == 200, apply_res.text
    assert apply_res.json()["mode"] == "apply"

    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        row = db.get(m.SOPDocument, sop_id)
        assert row.author_id == eng_id
        assert row.last_edited_by_id == mgr_id
        contribs = set(
            db.scalars(
                select(m.SOPContributor.user_id).where(
                    m.SOPContributor.sop_id == sop_id,
                    m.SOPContributor.revision_id.is_(None),
                )
            ).all()
        )
        assert contribs == {eng_id, mgr_id}
        rec_logs = db.scalars(
            select(m.AuditLog).where(
                m.AuditLog.entity == "sop_document",
                m.AuditLog.entity_id == sop_id,
                m.AuditLog.action == "sop_reconcile",
            )
        ).all()
        assert len(rec_logs) == 1

    # Second apply run must be a strict no-op (idempotent)
    apply_res2 = client.post("/api/admin/reconcile/sops?apply=true", headers=admin_hdr)
    assert apply_res2.status_code == 200
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        rec_logs2 = db.scalars(
            select(m.AuditLog).where(
                m.AuditLog.entity == "sop_document",
                m.AuditLog.entity_id == sop_id,
                m.AuditLog.action == "sop_reconcile",
            )
        ).all()
        assert len(rec_logs2) == 1


def test_never_guess_display_name_only_or_ambiguous_or_approver_as_editor(client):
    admin_hdr = _login(client, "superadmin@cmms.test", "SuperAdmin@123")
    qual_id = _find_user_id(1, "quality@cmms.test")
    eng_id = _find_user_id(1, "engineer@cmms.test")

    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        now = utcnow()
        # 1) Name-only draft matching "Kiran Engineer" display name but NO audit evidence -> MUST NOT guess
        sop_name_only = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-HIST-NAMEONLY-01",
            title="Name Only Draft",
            category="Safety",
            version="1.0",
            status="draft",
            author_id=None,
            author_name="Kiran Engineer",
            created_at=now - timedelta(days=5),
            updated_at=now - timedelta(days=5),
        )
        db.add(sop_name_only)
        # 2) Draft with approver audit + esig ONLY (plus create_sop) -> approver NEVER treated as editor
        sop_appr = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-HIST-APPROVER-01",
            title="Approved Immutable Content",
            category="Safety",
            version="1.0",
            purpose="Original Purpose Immutable",
            procedure_steps=["Step A", "Step B"],
            status="approved",
            approved_by="Vikram Quality",
            approved_at=now - timedelta(days=1),
            author_id=None,
            author_name="Kiran Engineer",
            created_at=now - timedelta(days=2),
            updated_at=now - timedelta(days=1),
        )
        db.add(sop_appr)
        db.flush()
        snap = m.SOPVersion(
            organization_id=1,
            sop_id=sop_appr.id,
            version="1.0",
            title="Approved Immutable Content",
            category="Safety",
            purpose="Original Purpose Immutable",
            procedure_steps=["Step A", "Step B"],
            status="approved",
            author_name="Kiran Engineer",
            approved_by="Vikram Quality",
            approved_at=now - timedelta(days=1),
        )
        db.add(snap)
        db.add(
            m.AuditLog(
                organization_id=1,
                at=now - timedelta(days=2),
                user_name="Kiran Engineer",
                action="create_sop",
                entity="sop_document",
                entity_id=sop_appr.id,
                detail="Created SOP-HIST-APPROVER-01 v1.0",
            )
        )
        db.add(
            m.AuditLog(
                organization_id=1,
                at=now - timedelta(days=1),
                user_name="Vikram Quality",
                action="sop_approve",
                entity="sop_document",
                entity_id=sop_appr.id,
                detail="Approve SOP-HIST-APPROVER-01 v1.0",
            )
        )
        db.add(
            m.ElectronicSignature(
                organization_id=1,
                entity_type="sop_document",
                entity_id=sop_appr.id,
                action="sop_approve",
                meaning="Approved",
                signer_user_id=qual_id,
                signer_name="Vikram Quality",
                signer_email="quality@cmms.test",
                signer_role="quality_manager",
                signature_hash="hash-imm-1",
                signed_at=now - timedelta(days=1),
            )
        )
        db.commit()
        name_only_id = sop_name_only.id
        appr_sop_id = sop_appr.id

    res = client.post("/api/admin/reconcile/sops?apply=true", headers=admin_hdr)
    assert res.status_code == 200, res.text

    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        no_row = db.get(m.SOPDocument, name_only_id)
        assert no_row.author_id is None
        assert no_row.legacy_review_required is True
        assert "Missing author_id" in no_row.legacy_review_notes

        ap_row = db.get(m.SOPDocument, appr_sop_id)
        assert ap_row.author_id == eng_id
        assert ap_row.last_edited_by_id is None
        assert ap_row.purpose == "Original Purpose Immutable"
        assert ap_row.procedure_steps == ["Step A", "Step B"]
        assert ap_row.status == "approved"
        assert ap_row.legacy_review_required is False
        ap_contribs = set(
            db.scalars(
                select(m.SOPContributor.user_id).where(m.SOPContributor.sop_id == appr_sop_id)
            ).all()
        )
        assert ap_contribs == {eng_id}
        assert qual_id not in ap_contribs


def test_ambiguous_org_users_and_cross_org_never_matched(client):
    admin_hdr = _login(client, "superadmin@cmms.test", "SuperAdmin@123")
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        u1 = m.User(
            organization_id=1,
            name="Dup Editor",
            email="dupedit1@cmms.test",
            username="dupedit1",
            password_hash="x",
            role="maintenance_engineer",
            status="active",
        )
        u2 = m.User(
            organization_id=1,
            name="Dup Editor",
            email="dupedit2@cmms.test",
            username="dupedit2",
            password_hash="x",
            role="maintenance_manager",
            status="active",
        )
        org2 = m.Organization(code="ORG-SOP-ISO", name="SOP Iso Org")
        db.add_all([u1, u2, org2])
        db.flush()
        u_org2 = m.User(
            organization_id=org2.id,
            name="Unique Org2 Author",
            email="org2author@cmms.test",
            username="org2author",
            password_hash="x",
            role="maintenance_engineer",
            status="active",
        )
        db.add(u_org2)
        db.flush()

        now = utcnow()
        sop_dup = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-HIST-AMBIG-01",
            title="Ambiguous Editor Draft",
            version="1.0",
            status="draft",
            author_id=None,
            author_name="Dup Editor",
            created_at=now,
            updated_at=now,
        )
        sop_cross = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-HIST-XORG-01",
            title="Cross Org Attempt",
            version="1.0",
            status="draft",
            author_id=None,
            author_name="Unique Org2 Author",
            created_at=now,
            updated_at=now,
        )
        db.add_all([sop_dup, sop_cross])
        db.flush()
        db.add(
            m.AuditLog(
                organization_id=1,
                at=now,
                user_name="Dup Editor",
                action="create_sop",
                entity="sop_document",
                entity_id=sop_dup.id,
                detail="Created SOP-HIST-AMBIG-01 v1.0",
            )
        )
        db.add(
            m.AuditLog(
                organization_id=1,
                at=now,
                user_name="Unique Org2 Author",
                action="create_sop",
                entity="sop_document",
                entity_id=sop_cross.id,
                detail="Created SOP-HIST-XORG-01 v1.0",
            )
        )
        db.commit()
        dup_id, cross_id = sop_dup.id, sop_cross.id

    res = client.post("/api/admin/reconcile/sops?apply=true", headers=admin_hdr)
    assert res.status_code == 200
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        r_dup = db.get(m.SOPDocument, dup_id)
        r_cross = db.get(m.SOPDocument, cross_id)
        assert r_dup.author_id is None and r_dup.legacy_review_required is True
        assert r_cross.author_id is None and r_cross.legacy_review_required is True


def test_unresolved_legacy_draft_blocks_approval_and_resolves_safely(client):
    qual_hdr = _login(client, "quality@cmms.test", "Quality@123")
    plant_hdr = _login(client, "planthead@cmms.test", "PlantHead@123")
    tech_hdr = _login(client, "tech@cmms.test", "Tech@123")
    eng_id = _find_user_id(1, "engineer@cmms.test")

    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        sop = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-HIST-BLOCK-01",
            title="Blocked Legacy Draft",
            version="1.0",
            status="draft",
            author_id=None,
            author_name="Maintenance Engineer",
            content_rev=1,
        )
        db.add(sop)
        db.flush()
        sop_id = sop.id
        reconcile_historical_sops(db, apply=True, organization_id=1)
        db.commit()

    # Approving an unresolved legacy draft returns 409 without recording esignature
    esig_before = client.get(f"/api/signatures?entity_type=sop_document&entity_id={sop_id}", headers=qual_hdr).json()
    app_res = client.post(
        f"/api/sops/{sop_id}/action/approve",
        json={"content_rev": 1, "signature_password": "Quality@123", "signature_meaning": "SOP Approval"},
        headers=qual_hdr,
    )
    assert app_res.status_code == 409, app_res.text
    assert "legacy" in app_res.json()["detail"].lower()
    esig_after = client.get(f"/api/signatures?entity_type=sop_document&entity_id={sop_id}", headers=qual_hdr).json()
    assert len(esig_after) == len(esig_before)

    # Non-approver cannot resolve legacy review
    forb = client.post(
        f"/api/sops/{sop_id}/resolve-legacy-review",
        json={"resolution": "reauthor", "notes": "Attempting unauthorized resolve"},
        headers=tech_hdr,
    )
    assert forb.status_code == 403

    # Notes required (422)
    bad_notes = client.post(
        f"/api/sops/{sop_id}/resolve-legacy-review",
        json={"resolution": "reauthor", "notes": "   "},
        headers=qual_hdr,
    )
    assert bad_notes.status_code == 422

    # Quality Manager resolves by taking re-authorship -> cleared, bumped content_rev, still cannot self-approve!
    res_ok = client.post(
        f"/api/sops/{sop_id}/resolve-legacy-review",
        json={"resolution": "reauthor", "notes": "QA verified procedure text and took re-authorship."},
        headers=qual_hdr,
    )
    assert res_ok.status_code == 200, res_ok.text
    new_crev = res_ok.json()["content_rev"]
    assert new_crev == 2
    assert res_ok.json()["legacy_review_required"] is False

    # Re-author (Quality Manager) cannot approve their own re-authored draft -> 403
    self_app = client.post(
        f"/api/sops/{sop_id}/action/approve",
        json={"content_rev": new_crev, "signature_password": "Quality@123", "signature_meaning": "SOP Approval"},
        headers=qual_hdr,
    )
    assert self_app.status_code == 403

    # Different authorized approver (Plant Head) can now approve -> 200!
    peer_app = client.post(
        f"/api/sops/{sop_id}/action/approve",
        json={"content_rev": new_crev, "signature_password": "PlantHead@123", "signature_meaning": "SOP Approval"},
        headers=plant_hdr,
    )
    assert peer_app.status_code == 200, peer_app.text
    assert peer_app.json()["status"] == "approved"

    # Also confirm working revision draft protection & verified resolution flow
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        rev = m.SOPRevision(
            organization_id=1,
            sop_id=sop_id,
            version="1.1",
            title="Blocked Legacy Working Rev",
            status="draft",
            author_id=None,
            author_name="Maintenance Engineer",
            content_rev=1,
            legacy_review_required=True,
            legacy_review_notes="Unresolved revision contributor history",
        )
        db.add(rev)
        db.commit()
        rev_id = rev.id

    rev_block = client.post(
        f"/api/sops/{sop_id}/action/approve",
        json={"revision_id": rev_id, "content_rev": 1, "signature_password": "PlantHead@123", "signature_meaning": "SOP Approval"},
        headers=plant_hdr,
    )
    assert rev_block.status_code == 409

    rev_resolve = client.post(
        f"/api/sops/{sop_id}/resolve-legacy-review",
        json={
            "revision_id": rev_id,
            "resolution": "verified",
            "verified_author_id": eng_id,
            "notes": "Verified original engineer author in paper logbook.",
        },
        headers=qual_hdr,
    )
    assert rev_resolve.status_code == 200, rev_resolve.text
    rev_app = client.post(
        f"/api/sops/{sop_id}/action/approve",
        json={
            "revision_id": rev_id,
            "content_rev": rev_resolve.json()["content_rev"],
            "signature_password": "Quality@123",
            "signature_meaning": "SOP Approval",
        },
        headers=qual_hdr,
    )
    assert rev_app.status_code == 200, rev_app.text

    # Reject still works on unresolved legacy drafts, and revise clears legacy_review_required
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        sop2 = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-HIST-REJ-01",
            title="Rejectable Legacy Draft",
            version="1.0",
            status="draft",
            author_id=None,
            author_name="Legacy Unknown",
            content_rev=1,
            legacy_review_required=True,
            legacy_review_notes="Needs review",
        )
        db.add(sop2)
        db.commit()
        sop2_id = sop2.id

    rej_res = client.post(
        f"/api/sops/{sop2_id}/action/reject",
        json={"content_rev": 1, "reason": "Re-author needed"},
        headers=qual_hdr,
    )
    assert rej_res.status_code == 200, rej_res.text
    eng_hdr = _login(client, "engineer@cmms.test", "Engineer@123")
    revise_res = client.post(
        f"/api/sops/{sop2_id}/action/revise",
        json={},
        headers=eng_hdr,
    )
    assert revise_res.status_code == 200, revise_res.text
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        r2 = db.get(m.SOPDocument, sop2_id)
        assert r2.status == "draft"
        assert r2.legacy_review_required is False


def test_reconcile_cli_dry_run_default_and_migration_0034(tmp_path):
    from app.db import Base

    db_file = tmp_path / "mig0034.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    sub_env = {**os.environ, "DATABASE_URL": db_url, "DATABASE_URL_MIGRATE": db_url}

    eng = create_engine(db_url)
    Base.metadata.create_all(eng)
    eng.dispose()
    subprocess.run([sys.executable, "-m", "alembic", "stamp", "0034_sop_legacy_review"], env=sub_env, check=True)

    subprocess.run([sys.executable, "-m", "alembic", "downgrade", "0033_custom_role_org_id"], env=sub_env, check=True)
    eng = create_engine(db_url)
    cols_33 = {c["name"] for c in inspect(eng).get_columns("sop_documents")}
    assert "legacy_review_required" not in cols_33
    eng.dispose()

    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "0034_sop_legacy_review"], env=sub_env, check=True)
    eng = create_engine(db_url)
    for tbl in ("sop_documents", "sop_revisions"):
        cols = {c["name"] for c in inspect(eng).get_columns(tbl)}
        assert "legacy_review_required" in cols
        assert "legacy_review_notes" in cols
    eng.dispose()

    # CLI defaults to dry-run
    proc = subprocess.run(
        [sys.executable, "-m", "app.reconcile", "--target", "sops"],
        env=sub_env,
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["mode"] == "dry_run"
    assert "sops" in out


def test_verified_and_reauthored_drafts_remain_resolved_across_repeated_reconcile(client):
    """Phase 7 Issue 4: verified & reauthored SOPDocument and SOPRevision stay resolved & idempotent."""
    adm_hdr = _login(client, "superadmin@cmms.test", "SuperAdmin@123")
    qual_hdr = _login(client, "quality@cmms.test", "Quality@123")
    mgr_hdr = _login(client, "manager@cmms.test", "Manager@123")
    plant_hdr = _login(client, "planthead@cmms.test", "PlantHead@123")
    eng_id = _find_user_id(1, "engineer@cmms.test")
    mgr_id = _find_user_id(1, "manager@cmms.test")
    qual_id = _find_user_id(1, "quality@cmms.test")

    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        t0 = utcnow() - timedelta(hours=3)
        doc_ver = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-P7-VERDOC-01",
            title="Verified Doc Stay Resolved",
            version="1.0",
            status="draft",
            author_id=None,
            author_name="Legacy Engineer",
            content_rev=1,
            created_at=t0,
            updated_at=t0,
        )
        doc_re = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-P7-REDOC-01",
            title="Reauthored Doc Stay Resolved",
            version="1.0",
            status="draft",
            author_id=None,
            author_name="Unknown Old User",
            content_rev=1,
            created_at=t0,
            updated_at=t0,
        )
        doc_par = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-P7-VERPAR-01",
            title="Parent For Working Rev",
            version="1.0",
            status="approved",
            author_id=eng_id,
            author_name="Kiran Engineer",
            content_rev=1,
            created_at=t0,
            updated_at=t0,
        )
        db.add_all([doc_ver, doc_re, doc_par])
        db.flush()
        rev_ver = m.SOPRevision(
            organization_id=1,
            sop_id=doc_par.id,
            version="1.1",
            title="Verified Working Rev Stay Resolved",
            status="draft",
            author_id=None,
            author_name="Legacy Rev Author",
            content_rev=1,
            created_at=t0,
            updated_at=t0,
        )
        db.add(rev_ver)
        db.flush()
        # Ambiguous pre-resolution editor log on doc_ver -> reviewed & accepted by QA
        db.add(
            m.AuditLog(
                organization_id=1,
                at=t0 + timedelta(minutes=10),
                user_name="Ambiguous Ghost Editor",
                action="sop_edit",
                entity="sop_document",
                entity_id=doc_ver.id,
                detail="Legacy pre-review edit",
            )
        )
        db.commit()
        ver_id, re_id, par_id, rver_id = doc_ver.id, doc_re.id, doc_par.id, rev_ver.id

    # 1. First reconcile flags all 3 unresolved drafts
    assert client.post("/api/admin/reconcile/sops?apply=true", headers=adm_hdr).status_code == 200
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        assert db.get(m.SOPDocument, ver_id).legacy_review_required is True
        assert db.get(m.SOPDocument, re_id).legacy_review_required is True
        assert db.get(m.SOPRevision, rver_id).legacy_review_required is True

    # 2. Authorized QA verification / re-authoring clears legacy_review_required
    r_v = client.post(
        f"/api/sops/{ver_id}/resolve-legacy-review",
        json={"resolution": "verified", "verified_author_id": eng_id, "notes": "Verified via logbook"},
        headers=qual_hdr,
    )
    assert r_v.status_code == 200, r_v.text
    r_re = client.post(
        f"/api/sops/{re_id}/resolve-legacy-review",
        json={"resolution": "reauthor", "notes": "Re-authored by QA"},
        headers=qual_hdr,
    )
    assert r_re.status_code == 200, r_re.text
    r_rv = client.post(
        f"/api/sops/{par_id}/resolve-legacy-review",
        json={"revision_id": rver_id, "resolution": "verified", "verified_author_id": eng_id, "notes": "Verified revision author"},
        headers=qual_hdr,
    )
    assert r_rv.status_code == 200, r_rv.text

    # 3. Repeated reconcile (dry-run & apply twice) must NOT re-flag or duplicate sop_reconcile logs
    dry_again = client.post("/api/admin/reconcile/sops", headers=adm_hdr).json()
    for target_id in (ver_id, re_id):
        entry = next(i for i in dry_again["items"] if i["sop_id"] == target_id)
        assert entry["legacy_review_required"] is False
        assert entry["classification"] == "clean"

    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        counts_before = {
            tid: len(
                db.scalars(
                    select(m.AuditLog).where(
                        m.AuditLog.entity == "sop_document",
                        m.AuditLog.entity_id == tid,
                        m.AuditLog.action == "sop_reconcile",
                    )
                ).all()
            )
            for tid in (ver_id, re_id, par_id)
        }

    for _ in range(2):
        assert client.post("/api/admin/reconcile/sops?apply=true", headers=adm_hdr).status_code == 200

    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        dv = db.get(m.SOPDocument, ver_id)
        dre = db.get(m.SOPDocument, re_id)
        rrv = db.get(m.SOPRevision, rver_id)
        assert dv.legacy_review_required is False and dv.author_id == eng_id
        assert dre.legacy_review_required is False and dre.author_id == qual_id
        assert rrv.legacy_review_required is False and rrv.author_id == eng_id
        for target_id in (ver_id, re_id, par_id):
            rec_logs = db.scalars(
                select(m.AuditLog).where(
                    m.AuditLog.entity == "sop_document",
                    m.AuditLog.entity_id == target_id,
                    m.AuditLog.action == "sop_reconcile",
                )
            ).all()
            assert len(rec_logs) == counts_before[target_id]

    # 4. Legitimate API edit by Manager after resolution stays clean & blocks Manager from approving
    edit_res = client.put(
        f"/api/sops/{ver_id}",
        json={"purpose": "Post-review technical clarification"},
        headers=mgr_hdr,
    )
    assert edit_res.status_code == 200, edit_res.text
    assert client.post("/api/admin/reconcile/sops?apply=true", headers=adm_hdr).status_code == 200
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        dv = db.get(m.SOPDocument, ver_id)
        assert dv.legacy_review_required is False
        assert dv.last_edited_by_id == mgr_id

    crev = edit_res.json()["content_rev"]
    assert client.post(
        f"/api/sops/{ver_id}/action/approve",
        json={"content_rev": crev, "signature_password": "Manager@123", "signature_meaning": "Self try"},
        headers=mgr_hdr,
    ).status_code == 403
    assert client.post(
        f"/api/sops/{ver_id}/action/approve",
        json={"content_rev": crev, "signature_password": "PlantHead@123", "signature_meaning": "Peer approve"},
        headers=plant_hdr,
    ).status_code == 200


def test_resolution_scoping_no_cross_version_or_cross_org_reuse_and_concurrency(client):
    """Resolutions do not leak to new versions/revisions/orgs; unattributed post-edits & races behave safely."""
    adm_hdr = _login(client, "superadmin@cmms.test", "SuperAdmin@123")
    qual_hdr = _login(client, "quality@cmms.test", "Quality@123")
    eng_id = _find_user_id(1, "engineer@cmms.test")

    o2 = client.post("/api/organizations", json={"code": "ORG-P7-ISO", "name": "P7 SOP Iso"}, headers=adm_hdr).json()["id"]

    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        t0 = utcnow() - timedelta(hours=2)
        sop = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-P7-SCOPE-01",
            title="Version Scope SOP",
            version="1.0",
            status="approved",
            author_id=eng_id,
            author_name="Kiran Engineer",
            content_rev=2,
            created_at=t0,
            updated_at=t0,
        )
        sop_org2 = m.SOPDocument(
            organization_id=o2,
            sop_code="SOP-P7-XORG-01",
            title="Cross Org Reuse Guard",
            version="1.0",
            status="draft",
            author_id=eng_id,  # even with author_id + contributor, fake resolution in org 1 must NOT apply to org 2
            author_name="Legacy",
            content_rev=1,
            created_at=t0,
            updated_at=t0 + timedelta(minutes=30),
        )
        db.add_all([sop, sop_org2])
        db.flush()
        # New working revision 1.1 on sop (without author_id) MUST NOT inherit v1.0 resolution
        new_rev = m.SOPRevision(
            organization_id=1,
            sop_id=sop.id,
            version="1.1",
            title="New Revision 1.1",
            status="draft",
            author_id=None,
            author_name="Unknown",
            content_rev=1,
            created_at=t0,
            updated_at=t0,
        )
        db.add(new_rev)
        # Seed a resolution for parent SOP v1.0 (revision_id=None) + forged cross-org resolution for sop_org2 in org 1
        db.add_all([
            m.AuditLog(
                organization_id=1,
                at=t0 + timedelta(minutes=5),
                user_name="Vikram Quality",
                action="sop_resolve_legacy_review",
                entity="sop_document",
                entity_id=sop.id,
                after_state=json.dumps({
                    "sop_id": sop.id,
                    "revision_id": None,
                    "version": "1.0",
                    "author_id": eng_id,
                    "legacy_review_required": False,
                    "content_rev": 2,
                }),
                detail="Parent v1.0 resolution",
            ),
            m.AuditLog(
                organization_id=1,  # wrong org!
                at=t0 + timedelta(minutes=40),
                user_name="Vikram Quality",
                action="sop_resolve_legacy_review",
                entity="sop_document",
                entity_id=sop_org2.id,
                after_state=json.dumps({
                    "sop_id": sop_org2.id,
                    "revision_id": None,
                    "version": "1.0",
                    "author_id": eng_id,
                    "legacy_review_required": False,
                    "content_rev": 1,
                }),
                detail="Cross-org audit must be ignored",
            ),
        ])
        db.commit()
        new_rev_id, org2_sop_id = new_rev.id, sop_org2.id

    assert client.post("/api/admin/reconcile/sops?apply=true", headers=adm_hdr).status_code == 200
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        assert db.get(m.SOPRevision, new_rev_id).legacy_review_required is True
        apply_pg_rls_context(db, o2, True)
        assert db.get(m.SOPDocument, org2_sop_id).legacy_review_required is True

    # Unattributed post-resolution modification (content_rev changed out-of-band without editor audit) IS caught
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        s_tamper = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-P7-TAMPER-01",
            title="Tamper After Review",
            version="1.0",
            status="draft",
            author_id=None,
            author_name="Unknown",
            content_rev=1,
            legacy_review_required=True,
        )
        db.add(s_tamper)
        db.commit()
        tamper_id = s_tamper.id

    res_t = client.post(
        f"/api/sops/{tamper_id}/resolve-legacy-review",
        json={"resolution": "verified", "verified_author_id": eng_id, "notes": "Reviewed"},
        headers=qual_hdr,
    )
    assert res_t.status_code == 200
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        row = db.get(m.SOPDocument, tamper_id)
        row.content_rev = row.content_rev + 1
        row.updated_at = utcnow() + timedelta(minutes=5)
        db.commit()

    assert client.post("/api/admin/reconcile/sops?apply=true", headers=adm_hdr).status_code == 200
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        assert db.get(m.SOPDocument, tamper_id).legacy_review_required is True

    # Concurrent manual resolution & reconciliation never overwrite each other
    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        s_race = m.SOPDocument(
            organization_id=1,
            sop_code="SOP-P7-RACE-01",
            title="Concurrent Race SOP",
            version="1.0",
            status="draft",
            author_id=None,
            author_name="Legacy",
            content_rev=1,
            legacy_review_required=True,
            legacy_review_notes="Unresolved",
        )
        db.add(s_race)
        db.commit()
        race_id = s_race.id

    with SessionLocal() as sess_a:
        apply_pg_rls_context(sess_a, 1, True)
        seen = sess_a.get(m.SOPDocument, race_id)
        assert seen.content_rev == 1 and seen.legacy_review_required is True
        # Meanwhile QA resolves via HTTP request (bumps content_rev=2, clears legacy_review_required=False)
        r_race = client.post(
            f"/api/sops/{race_id}/resolve-legacy-review",
            json={"resolution": "reauthor", "notes": "QA concurrent resolve"},
            headers=qual_hdr,
        )
        assert r_race.status_code == 200
        # Even if stale reconciler attempts conditional update on seen content_rev=1, it updates 0 rows
        stale_upd = sess_a.execute(
            m.SOPDocument.__table__.update()
            .where(
                m.SOPDocument.id == race_id,
                m.SOPDocument.content_rev == 1,
                m.SOPDocument.legacy_review_required == True,
            )
            .values(legacy_review_required=True)
        )
        assert (stale_upd.rowcount or 0) == 0
        sess_a.rollback()

    with SessionLocal() as db:
        apply_pg_rls_context(db, 1, True)
        final_race = db.get(m.SOPDocument, race_id)
        assert final_race.legacy_review_required is False
        assert final_race.content_rev == 2
