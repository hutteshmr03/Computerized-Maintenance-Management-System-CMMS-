"""Tests for strict contractor isolation across job-scoped, search, report, notification, and user endpoints."""
import io
import uuid

from sqlalchemy import select

from conftest import login
from app import models as m
from app.db import SessionLocal
from app.security import hash_password

CONTRACTOR_PW = "Contractor@123"
DEMO_MGR = ("manager@cmms.test", "Manager@123")
DEMO_ENG = ("engineer@cmms.test", "Engineer@123")
DEMO_ADMIN = ("superadmin@cmms.test", "SuperAdmin@123")

# Minimal valid 1x1 PNG bytes for photo upload test
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _create_contractor(name: str, company: str) -> tuple[int, str]:
    suffix = uuid.uuid4().hex[:8]
    email = f"contractor_{suffix}@vendor.test"
    with SessionLocal() as db:
        u = m.User(
            name=name,
            full_name=name,
            username=f"ctr_{suffix}",
            email=email,
            password_hash=hash_password(CONTRACTOR_PW),
            role="contractor",
            organization_id=1,
            contractor_company=company,
            status="active",
            must_reset_password=False,
        )
        db.add(u)
        db.commit()
        db.refresh(u)
        return u.id, email


def _create_asset_and_job(
    client,
    eng_headers: dict,
    mgr_headers: dict,
    *,
    title: str,
    contractor_id: int | None = None,
    loto_required: bool = True,
    job_type: str = "repair",
    assigned_to: int | None = None,
) -> dict:
    locs = client.get("/api/locations", headers=mgr_headers).json()
    existing_assets = client.get("/api/assets?limit=500", headers=mgr_headers).json()
    parent_sys = next((a["id"] for a in existing_assets if a.get("tier") == "system"), None)
    asset_res = client.post(
        "/api/assets",
        headers=mgr_headers,
        json={
            "name": f"Machine {uuid.uuid4().hex[:6]}",
            "category": "CNC",
            "location_id": locs[0]["id"],
            "parent_id": parent_sys,
            "criticality": "B",
            "requires_calibration": False,
        },
    )
    assert asset_res.status_code == 201, asset_res.text
    asset_id = asset_res.json()["id"]

    job_res = client.post(
        "/api/jobs",
        headers=eng_headers,
        json={
            "asset_id": asset_id,
            "type": job_type,
            "din_type": "repair" if job_type == "repair" else "inspection",
            "title": title,
            "priority": "high",
            "contractor_id": contractor_id,
            "assigned_to": assigned_to,
            "loto_required": loto_required,
            "checklists": ["Verify isolation and test"],
        },
    )
    assert job_res.status_code == 201, job_res.text
    job = job_res.json()

    assert client.post(f"/api/jobs/{job['id']}/action/send", headers=eng_headers, json={}).status_code == 200
    assert client.post(f"/api/jobs/{job['id']}/action/approve", headers=mgr_headers, json={}).status_code == 200
    return client.get(f"/api/jobs/{job['id']}", headers=mgr_headers).json()


def test_contractor_isolation_all_endpoints(client):
    admin = login(client, *DEMO_ADMIN)
    mgr = login(client, *DEMO_MGR)
    eng = login(client, *DEMO_ENG)

    # Create a dedicated spare part so parts add/remove/return can be tested on both jobs
    part_res = client.post(
        "/api/parts",
        headers=admin,
        json={
            "sku": f"CTR-PART-{uuid.uuid4().hex[:6].upper()}",
            "name": "Contractor Seal Kit",
            "stock": 10,
            "min_level": 2,
            "unit_cost": 120.0,
        },
    )
    assert part_res.status_code == 201, part_res.text
    part_id = part_res.json()["id"]

    # Look up technician id to verify job's own assignee visibility
    all_users = client.get("/api/users", headers=admin).json()
    tech_user = next(u for u in all_users if u["role"] == "technician")
    eng_user = next(u for u in all_users if u["role"] == "maintenance_engineer")

    cid_a, email_a = _create_contractor("Alpha Contractor", "Alpha Services")
    cid_b, email_b = _create_contractor("Beta Contractor", "Beta Engineering")
    hdr_a = login(client, email_a, CONTRACTOR_PW)
    hdr_b = login(client, email_b, CONTRACTOR_PW)

    unique_tag_a = f"AlphaSpindleFix-{uuid.uuid4().hex[:6]}"
    unique_tag_b = f"BetaValveOverhaul-{uuid.uuid4().hex[:6]}"
    unique_tag_int = f"InternalMotorJob-{uuid.uuid4().hex[:6]}"

    job_a = _create_asset_and_job(
        client,
        eng,
        mgr,
        title=unique_tag_a,
        contractor_id=cid_a,
        assigned_to=tech_user["id"],
        loto_required=True,
    )
    job_b = _create_asset_and_job(
        client,
        eng,
        mgr,
        title=unique_tag_b,
        contractor_id=cid_b,
        loto_required=True,
    )
    job_internal = _create_asset_and_job(
        client,
        eng,
        mgr,
        title=unique_tag_int,
        contractor_id=None,
        loto_required=False,
    )

    # Manager starts job_b, reserves a part, and adds an assignment on job_b so we have B's sub-resource IDs
    assert client.post(
        f"/api/jobs/{job_b['id']}/loto/sign",
        headers=mgr,
        json={"signature_password": DEMO_MGR[1], "signature_meaning": "LOTO OK"},
    ).status_code == 200
    assert client.post(f"/api/jobs/{job_b['id']}/action/start", headers=mgr, json={}).status_code == 200
    b_with_part = client.post(f"/api/jobs/{job_b['id']}/parts", headers=mgr, json={"part_id": part_id, "qty": 1})
    assert b_with_part.status_code == 201, b_with_part.text
    b_jp_id = b_with_part.json()["parts"][0]["id"]
    b_assign_res = client.post(
        f"/api/jobs/{job_b['id']}/assignments",
        headers=mgr,
        json={"user_id": tech_user["id"], "role_in_job": "support", "notes": "Internal assist"},
    )
    assert b_assign_res.status_code == 201, b_assign_res.text
    b_assign_id = b_assign_res.json()["assignments"][0]["id"]
    b_step_id = job_b["checklists"][0]["id"]

    # 1. Lists & Search & Kanban & Gantt: each contractor sees ONLY their own job
    for ep in ("/api/jobs", "/api/contractor/jobs"):
        ids_a = {j["id"] for j in client.get(ep, headers=hdr_a).json()}
        ids_b = {j["id"] for j in client.get(ep, headers=hdr_b).json()}
        assert job_a["id"] in ids_a
        assert job_b["id"] not in ids_a
        assert job_internal["id"] not in ids_a
        assert job_b["id"] in ids_b
        assert job_a["id"] not in ids_b
        assert job_internal["id"] not in ids_b

    # Search with q=
    search_a_for_b = client.get(f"/api/jobs?q={unique_tag_b}", headers=hdr_a).json()
    assert search_a_for_b == []
    search_a_for_a = client.get(f"/api/jobs?q={unique_tag_a}", headers=hdr_a).json()
    assert [j["id"] for j in search_a_for_a] == [job_a["id"]]

    # Kanban
    kanban_a = client.get("/api/jobs/kanban", headers=hdr_a).json()
    kanban_ids_a = {j["id"] for col in kanban_a.values() for j in col}
    assert job_a["id"] in kanban_ids_a
    assert job_b["id"] not in kanban_ids_a
    assert job_internal["id"] not in kanban_ids_a

    # Gantt
    gantt_ids_a = {j["id"] for j in client.get("/api/jobs/gantt", headers=hdr_a).json()}
    assert job_a["id"] in gantt_ids_a
    assert job_b["id"] not in gantt_ids_a
    assert job_internal["id"] not in gantt_ids_a

    # 2. Contractor A can open and act on their OWN job (job_a)
    detail_a = client.get(f"/api/jobs/{job_a['id']}", headers=hdr_a)
    assert detail_a.status_code == 200
    detail_json = detail_a.json()
    assert detail_json["id"] == job_a["id"]
    # Internal creator & dispatcher must be redacted, while job's own assignees remain visible
    assert detail_json["created_by"] == ""
    assert detail_json["created_by_id"] is None
    assert detail_json["assigned_by_id"] is None
    assert detail_json["assigned_to"] == tech_user["id"]
    assert detail_json["assigned_to_name"] == tech_user["name"]
    assert detail_json["contractor_id"] == cid_a

    # Sign LOTO on own job
    loto_a = client.post(
        f"/api/jobs/{job_a['id']}/loto/sign",
        headers=hdr_a,
        json={"signature_password": CONTRACTOR_PW, "signature_meaning": "Isolated safely"},
    )
    assert loto_a.status_code == 200, loto_a.text

    # Start own job
    start_a = client.post(f"/api/jobs/{job_a['id']}/action/start", headers=hdr_a, json={})
    assert start_a.status_code == 200, start_a.text
    assert start_a.json()["status"] == "in_progress"

    # Update work details on own job
    work_a = client.put(
        f"/api/jobs/{job_a['id']}/work",
        headers=hdr_a,
        json={
            "action_taken": "Replaced bearing assembly",
            "failure_mode": "Bearing wear",
            "failure_cause": "Fatigue",
        },
    )
    assert work_a.status_code == 200, work_a.text
    assert work_a.json()["action_taken"] == "Replaced bearing assembly"

    # Toggle checklist on own job
    a_step_id = job_a["checklists"][0]["id"]
    chk_a = client.post(
        f"/api/jobs/{job_a['id']}/checklists/{a_step_id}/toggle",
        headers=hdr_a,
        json={"completed": True, "notes": "Checked"},
    )
    assert chk_a.status_code == 200, chk_a.text

    # Add, return, and add/remove parts on own job
    add_p1 = client.post(f"/api/jobs/{job_a['id']}/parts", headers=hdr_a, json={"part_id": part_id, "qty": 2})
    assert add_p1.status_code == 201, add_p1.text
    jp_return_id = add_p1.json()["parts"][0]["id"]
    ret_p1 = client.post(f"/api/jobs/{job_a['id']}/parts/{jp_return_id}/return", headers=hdr_a, json={})
    assert ret_p1.status_code == 200, ret_p1.text

    add_p2 = client.post(f"/api/jobs/{job_a['id']}/parts", headers=hdr_a, json={"part_id": part_id, "qty": 1})
    assert add_p2.status_code == 201, add_p2.text
    jp_del_id = max(p["id"] for p in add_p2.json()["parts"])
    del_p2 = client.delete(f"/api/jobs/{job_a['id']}/parts/{jp_del_id}", headers=hdr_a)
    assert del_p2.status_code == 200, del_p2.text

    # Upload photo & view via signed URL on own job
    photo_a = client.post(
        f"/api/jobs/{job_a['id']}/photos",
        headers=hdr_a,
        files={"file": ("evidence.png", io.BytesIO(TINY_PNG), "image/png")},
        data={"note": "After alignment"},
    )
    assert photo_a.status_code == 200, photo_a.text
    photo_url = photo_a.json()["photos"][0]["url"]
    assert client.get(photo_url).status_code == 200

    # List assignments on own job
    asgn_a = client.get(f"/api/jobs/{job_a['id']}/assignments", headers=hdr_a)
    assert asgn_a.status_code == 200, asgn_a.text

    # Submit own job for review with invoice details
    rev_a = client.post(
        f"/api/jobs/{job_a['id']}/action/review",
        headers=hdr_a,
        json={"contractor_invoice_amount": 5000.0, "contractor_invoice_ref": "INV-ALPHA-1"},
    )
    assert rev_a.status_code == 200, rev_a.text
    assert rev_a.json()["status"] == "review"

    # 3. Contractor A accessing Contractor B's job (or internal job) gets 404 on EVERY job-scoped endpoint
    for target_id, target_step_id, target_jp_id, target_asgn_id in (
        (job_b["id"], b_step_id, b_jp_id, b_assign_id),
        (job_internal["id"], job_internal["checklists"][0]["id"], b_jp_id, b_assign_id),
    ):
        assert client.get(f"/api/jobs/{target_id}", headers=hdr_a).status_code == 404
        assert client.patch(f"/api/jobs/{target_id}", headers=hdr_a, json={"title": "Hijack"}).status_code == 404
        assert client.put(f"/api/jobs/{target_id}/reschedule", headers=hdr_a, json={"estimated_hours": 1}).status_code == 404
        assert client.put(f"/api/jobs/{target_id}/assign", headers=hdr_a, json={"assigned_to": tech_user["id"]}).status_code == 404
        assert client.post(f"/api/jobs/{target_id}/action/start", headers=hdr_a, json={}).status_code == 404
        assert client.post(f"/api/jobs/{target_id}/action/approve", headers=hdr_a, json={}).status_code == 404
        assert client.post(f"/api/jobs/{target_id}/action/review", headers=hdr_a, json={}).status_code == 404
        assert client.post(f"/api/jobs/{target_id}/action/cancel", headers=hdr_a, json={"reason": "x"}).status_code == 404
        assert client.put(f"/api/jobs/{target_id}/work", headers=hdr_a, json={"action_taken": "Hack"}).status_code == 404
        assert client.get(f"/api/jobs/{target_id}/assignments", headers=hdr_a).status_code == 404
        assert client.post(
            f"/api/jobs/{target_id}/assignments",
            headers=hdr_a,
            json={"user_id": tech_user["id"], "role_in_job": "support"},
        ).status_code == 404
        assert client.delete(f"/api/jobs/{target_id}/assignments/{target_asgn_id}", headers=hdr_a).status_code == 404
        assert client.post(f"/api/jobs/{target_id}/parts", headers=hdr_a, json={"part_id": part_id, "qty": 1}).status_code == 404
        assert client.delete(f"/api/jobs/{target_id}/parts/{target_jp_id}", headers=hdr_a).status_code == 404
        assert client.post(f"/api/jobs/{target_id}/parts/{target_jp_id}/return", headers=hdr_a, json={}).status_code == 404
        assert client.post(f"/api/jobs/{target_id}/checklists/{target_step_id}/toggle", headers=hdr_a, json={}).status_code == 404
        assert client.post(
            f"/api/jobs/{target_id}/loto/sign",
            headers=hdr_a,
            json={"signature_password": CONTRACTOR_PW, "signature_meaning": "x"},
        ).status_code == 404
        assert client.post(
            f"/api/jobs/{target_id}/photos",
            headers=hdr_a,
            files={"file": ("hack.png", io.BytesIO(TINY_PNG), "image/png")},
        ).status_code == 404
        assert client.get(f"/api/breakdowns/{target_id}", headers=hdr_a).status_code == 404
        assert client.put(f"/api/breakdowns/{target_id}/rca", headers=hdr_a, json={"failure_cause": "x"}).status_code == 404
        assert client.get(f"/api/technicians?job_id={target_id}", headers=hdr_a).status_code == 404

    # 4. Notifications: exclude links to other contractors' jobs (even if targeted to contractor_a)
    with SessionLocal() as db:
        db.add(m.Notification(organization_id=1, user_id=cid_a, message="Own job note", link=f"/jobs/{job_a['id']}", read=False))
        db.add(m.Notification(organization_id=1, user_id=cid_a, message="Leaked job B note", link=f"/jobs/{job_b['id']}", read=False))
        db.add(m.Notification(organization_id=1, user_id=cid_a, message="Leaked breakdown note", link=f"/breakdowns/{job_internal['id']}", read=False))
        db.commit()

    notif_res = client.get("/api/notifications", headers=hdr_a).json()
    notif_links = {n["link"] for n in notif_res["items"]}
    assert f"/jobs/{job_a['id']}" in notif_links
    assert f"/jobs/{job_b['id']}" not in notif_links
    assert f"/breakdowns/{job_internal['id']}" not in notif_links

    # 5. Breakdowns, live downtime, dashboard & reports reachable by contractor exclude job_b and job_internal
    bd_ids_a = {x["id"] for x in client.get("/api/breakdowns", headers=hdr_a).json()["items"]}
    assert job_a["id"] in bd_ids_a
    assert job_b["id"] not in bd_ids_a
    assert job_internal["id"] not in bd_ids_a

    live_ids_b = {x["job_id"] for x in client.get("/api/downtime/live", headers=hdr_b).json()}
    assert job_b["id"] in live_ids_b
    assert job_a["id"] not in live_ids_b
    assert job_internal["id"] not in live_ids_b

    dash_a = client.get("/api/dashboard", headers=hdr_a).json()
    recent_ids_a = {j["id"] for j in dash_a["recent_jobs"]}
    assert job_b["id"] not in recent_ids_a
    assert job_internal["id"] not in recent_ids_a

    # Complete job_b as manager with a unique failure mode; contractor_a's reports must NOT include job_b
    assert client.post(
        f"/api/jobs/{job_b['id']}/checklists/{b_step_id}/toggle",
        headers=mgr,
        json={"completed": True},
    ).status_code == 200
    unique_mode_b = f"ModeBetaOnly_{uuid.uuid4().hex[:6]}"
    assert client.post(
        f"/api/jobs/{job_b['id']}/action/close",
        headers=mgr,
        json={
            "breakdown_reason": "Beta fault",
            "failure_mode": unique_mode_b,
            "action_taken": "Fixed beta",
            "signature_password": DEMO_MGR[1],
            "signature_meaning": "Closed B",
        },
    ).status_code == 200

    hm_modes_a = {r["failure_mode"] for r in client.get("/api/reports/failure-heatmap", headers=hdr_a).json()}
    assert unique_mode_b not in hm_modes_a
    kpis_a = client.get("/api/reports/kpis", headers=hdr_a).json()
    # Contractor A's job_a is still open (review) and hasn't closed; job_b's closure must not count in failure_count
    assert kpis_a["failure_count"] == 0
    mtbf_a = client.get("/api/reports/mtbf", headers=hdr_a).json()
    assert mtbf_a["failures"] == 0
    oee_b_dt = next((r["downtime_hours"] for r in client.get("/api/reports/oee", headers=hdr_a).json() if r["asset_id"] == job_b["asset"]["id"]), 0.0)
    assert oee_b_dt == 0.0

    # 6. Internal users' details cannot be seen by contractors beyond the job's own assignees
    users_visible_to_a = client.get("/api/users", headers=hdr_a).json()
    visible_uids_a = {u["id"] for u in users_visible_to_a}
    assert cid_a in visible_uids_a
    assert tech_user["id"] in visible_uids_a  # assignee on job_a
    assert eng_user["id"] not in visible_uids_a  # non-assignee internal engineer hidden
    assert cid_b not in visible_uids_a  # other contractor hidden
    for u in users_visible_to_a:
        assert "email" not in u
        assert "contractor_company" not in u

    sigs_a = client.get("/api/signatures", headers=hdr_a).json()
    assert all(s["entity_type"] == "job" and s["entity_id"] == job_a["id"] for s in sigs_a)

    # 7. Internal roles remain completely unaffected
    for internal_hdr in (mgr, eng, admin):
        all_jobs = {j["id"] for j in client.get("/api/jobs?limit=500", headers=internal_hdr).json()}
        assert job_a["id"] in all_jobs
        assert job_b["id"] in all_jobs
        assert job_internal["id"] in all_jobs
        assert client.get(f"/api/jobs/{job_a['id']}", headers=internal_hdr).status_code == 200
        assert client.get(f"/api/jobs/{job_b['id']}", headers=internal_hdr).status_code == 200
        assert client.get(f"/api/jobs/{job_internal['id']}", headers=internal_hdr).status_code == 200
