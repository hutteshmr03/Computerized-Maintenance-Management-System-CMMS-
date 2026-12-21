"""Tests for granular workforce.manage and workforce.dispatch RBAC permissions."""
import uuid

from sqlalchemy import select

from conftest import login
from app import models as m
from app.db import SessionLocal
from app.main import ensure_builtin_roles
from app.security import hash_password


def _make_job(client, headers, title_prefix: str) -> int:
    loc_id = client.get("/api/locations", headers=headers).json()[0]["id"]
    tag = uuid.uuid4().hex[:6]
    asset = client.post(
        "/api/assets",
        headers=headers,
        json={"name": f"{title_prefix} Asset {tag}", "location_id": loc_id, "criticality": "B"},
    ).json()
    job = client.post(
        "/api/jobs",
        headers=headers,
        json={"title": f"{title_prefix} Job {tag}", "asset_id": asset["id"], "priority": "medium"},
    )
    assert job.status_code == 201, job.text
    return job.json()["id"]


def test_workforce_privileges_in_editor_and_builtin_defaults(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    priv_res = client.get("/api/roles/privileges", headers=admin)
    assert priv_res.status_code == 200, priv_res.text
    privs = priv_res.json()
    all_keys = {p for grp in privs.values() for p in grp}
    assert {"workforce.manage", "workforce.dispatch"}.issubset(all_keys)

    roles = {r["name"]: set(r["privileges"]) for r in client.get("/api/roles", headers=admin).json()}
    assert "workforce.manage" in roles["maintenance_manager"]
    assert "workforce.dispatch" in roles["maintenance_manager"]
    assert "workforce.dispatch" in roles["maintenance_engineer"]
    assert "workforce.manage" not in roles["maintenance_engineer"]
    assert "workforce.dispatch" in roles["plant_head"]
    assert "workforce.manage" not in roles["plant_head"]
    for rname in ("technician", "store_manager", "production_manager", "purchase_manager", "quality_manager", "auditor"):
        assert "workforce.manage" not in roles[rname]
        assert "workforce.dispatch" not in roles[rname]


def test_workforce_builtin_roles_behavior(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    manager = login(client, "manager@cmms.test", "Manager@123")
    engineer = login(client, "engineer@cmms.test", "Engineer@123")
    tech = login(client, "tech@cmms.test", "Tech@123")
    plant_head = login(client, "planthead@cmms.test", "PlantHead@123")

    techs = client.get("/api/technicians", headers=manager).json()
    tech_prof = next(t for t in techs if t["email"] == "tech@cmms.test")
    eng_prof = next(t for t in techs if t["email"] == "engineer@cmms.test")

    job_id = _make_job(client, manager, "WF-Perms")

    # Engineer: cannot edit another profile -> 403; cannot edit own rate/certs -> 403;
    # can edit own availability -> 200; cannot create shift -> 403; CAN dispatch -> 201
    assert client.put(f"/api/technicians/{tech_prof['user_id']}", headers=engineer, json={"availability": "busy"}).status_code == 403
    assert client.put(f"/api/technicians/{eng_prof['user_id']}", headers=engineer, json={"hourly_rate": 900}).status_code == 403
    assert client.put(f"/api/technicians/{eng_prof['user_id']}", headers=engineer, json={"certifications": ["Fake"]}).status_code == 403
    assert client.put(f"/api/technicians/{eng_prof['user_id']}", headers=engineer, json={"availability": "busy"}).status_code == 200
    assert client.put(f"/api/technicians/{eng_prof['user_id']}", headers=engineer, json={"availability": "available"}).status_code == 200
    assert client.post("/api/shifts", headers=engineer, json={"code": f"SHF-E-{uuid.uuid4().hex[:4]}", "name": "Eng Blocked"}).status_code == 403
    d_eng = client.post(f"/api/jobs/{job_id}/assignments", headers=engineer, json={"user_id": tech_prof["user_id"], "role_in_job": "lead"})
    assert d_eng.status_code == 201, d_eng.text

    # Plant head: can dispatch -> 201, cannot manage shifts/profiles -> 403
    assert client.post("/api/shifts", headers=plant_head, json={"code": f"SHF-P-{uuid.uuid4().hex[:4]}", "name": "PH Blocked"}).status_code == 403
    assert client.put(f"/api/technicians/{tech_prof['user_id']}", headers=plant_head, json={"availability": "busy"}).status_code == 403
    assert client.post(f"/api/jobs/{job_id}/assignments", headers=plant_head, json={"user_id": eng_prof["user_id"], "role_in_job": "helper"}).status_code == 201

    # Technician: unchanged (own availability ok, rate/other/shift/dispatch -> 403)
    assert client.put(f"/api/technicians/{tech_prof['user_id']}", headers=tech, json={"availability": "off_shift"}).status_code == 200
    assert client.put(f"/api/technicians/{tech_prof['user_id']}", headers=tech, json={"availability": "available"}).status_code == 200
    assert client.put(f"/api/technicians/{tech_prof['user_id']}", headers=tech, json={"hourly_rate": 999}).status_code == 403
    assert client.put(f"/api/technicians/{eng_prof['user_id']}", headers=tech, json={"availability": "busy"}).status_code == 403
    assert client.post("/api/shifts", headers=tech, json={"code": f"SHF-T-{uuid.uuid4().hex[:4]}", "name": "Tech Blocked"}).status_code == 403
    assert client.post(f"/api/jobs/{job_id}/assignments", headers=tech, json={"user_id": tech_prof["user_id"]}).status_code == 403

    # Manager & Admin: full profile edit, create shift -> 201, dispatch -> 201
    for hdrs, label in ((manager, "M"), (admin, "A")):
        sh = client.post(
            "/api/shifts",
            headers=hdrs,
            json={"code": f"SHF-{label}-{uuid.uuid4().hex[:4]}", "name": f"Valid Shift {label}"},
        )
        assert sh.status_code == 201, sh.text
        upd = client.put(f"/api/technicians/{tech_prof['user_id']}", headers=hdrs, json={"phone": "+49-12345"})
        assert upd.status_code == 200, upd.text
        disp = client.post(f"/api/jobs/{job_id}/assignments", headers=hdrs, json={"user_id": tech_prof["user_id"], "role_in_job": "lead"})
        assert disp.status_code == 201, disp.text


def test_workforce_custom_roles_and_live_role_editor_toggle(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    manager = login(client, "manager@cmms.test", "Manager@123")
    tag = uuid.uuid4().hex[:6]

    tech_id = next(t["user_id"] for t in client.get("/api/technicians", headers=admin).json() if t["email"] == "tech@cmms.test")
    job_id = _make_job(client, manager, f"CustomRole-{tag}")

    # Create custom role with only workforce.manage and another with only workforce.dispatch
    r_mgr_name = f"wf_mgr_{tag}"
    r_dsp_name = f"wf_dsp_{tag}"
    r_mgr = client.post("/api/roles", headers=admin, json={"name": r_mgr_name, "display_name": "WF Manager", "privileges": ["workforce.manage"]})
    r_dsp = client.post("/api/roles", headers=admin, json={"name": r_dsp_name, "display_name": "WF Dispatcher", "privileges": ["workforce.dispatch"]})
    assert r_mgr.status_code == 201 and r_dsp.status_code == 201
    r_dsp_id = r_dsp.json()["id"]

    u_mgr_email = f"{r_mgr_name}@cmms.test"
    u_dsp_email = f"{r_dsp_name}@cmms.test"
    with SessionLocal() as db:
        for em, rn in ((u_mgr_email, r_mgr_name), (u_dsp_email, r_dsp_name)):
            db.add(
                m.User(
                    name=rn,
                    full_name=rn,
                    username=rn,
                    email=em,
                    password_hash=hash_password("CustomWfPass@123"),
                    role=rn,
                    organization_id=1,
                    site_id=1,
                    status="active",
                )
            )
        db.commit()

    hdr_mgr = login(client, u_mgr_email, "CustomWfPass@123")
    hdr_dsp = login(client, u_dsp_email, "CustomWfPass@123")

    # Menu logic includes "jobs" (so /workforce is visible in sidebar)
    assert "jobs" in client.get("/api/me", headers=hdr_mgr).json()["menu"]
    assert "jobs" in client.get("/api/me", headers=hdr_dsp).json()["menu"]

    # workforce.manage-only role: can edit profiles + create shifts, cannot dispatch
    assert client.put(f"/api/technicians/{tech_id}", headers=hdr_mgr, json={"phone": "+49-999"}).status_code == 200
    assert client.post("/api/shifts", headers=hdr_mgr, json={"code": f"SHF-CM-{tag}", "name": "Custom Mgr Shift"}).status_code == 201
    assert client.post(f"/api/jobs/{job_id}/assignments", headers=hdr_mgr, json={"user_id": tech_id, "role_in_job": "lead"}).status_code == 403

    # workforce.dispatch-only role: can dispatch, cannot create shift or edit another profile
    assert client.post(f"/api/jobs/{job_id}/assignments", headers=hdr_dsp, json={"user_id": tech_id, "role_in_job": "lead"}).status_code == 201
    assert client.post("/api/shifts", headers=hdr_dsp, json={"code": f"SHF-CD-{tag}", "name": "Custom Dsp Shift"}).status_code == 403
    assert client.put(f"/api/technicians/{tech_id}", headers=hdr_dsp, json={"phone": "+49-000"}).status_code == 403

    # Toggling checkboxes via Role Editor updates behavior immediately with no code change
    toggle_on = client.put(
        f"/api/roles/{r_dsp_id}",
        headers=admin,
        json={"privileges": ["workforce.manage"]},
    )
    assert toggle_on.status_code == 200
    # Now gains manage powers and loses dispatch
    assert client.put(f"/api/technicians/{tech_id}", headers=hdr_dsp, json={"phone": "+49-777"}).status_code == 200
    assert client.post("/api/shifts", headers=hdr_dsp, json={"code": f"SHF-TG-{tag}", "name": "Toggled Shift"}).status_code == 201
    assert client.post(f"/api/jobs/{job_id}/assignments", headers=hdr_dsp, json={"user_id": tech_id, "role_in_job": "lead"}).status_code == 403


def test_existing_db_builtin_roles_sync_workforce_permissions(client):
    with SessionLocal() as db:
        for role_name in ("maintenance_manager", "maintenance_engineer", "plant_head"):
            row = db.scalar(select(m.CustomRole).where(m.CustomRole.name == role_name))
            assert row is not None
            row.privileges = [
                p for p in (row.privileges or []) if p not in ("workforce.manage", "workforce.dispatch")
            ]
        db.commit()

        ensure_builtin_roles(db)

        mgr = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "maintenance_manager"))
        eng = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "maintenance_engineer"))
        ph = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "plant_head"))
        tech = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "technician"))

        assert {"workforce.manage", "workforce.dispatch"}.issubset(set(mgr.privileges or []))
        assert "workforce.dispatch" in (eng.privileges or [])
        assert "workforce.manage" not in (eng.privileges or [])
        assert "workforce.dispatch" in (ph.privileges or [])
        assert "workforce.manage" not in (ph.privileges or [])
        assert "workforce.manage" not in (tech.privileges or [])
        assert "workforce.dispatch" not in (tech.privileges or [])


def test_technician_workforce_lists_only_own_profile_and_shift(client):
    tech = login(client, "tech@cmms.test", "Tech@123")
    manager = login(client, "manager@cmms.test", "Manager@123")

    # Manager sees multiple workforce profiles and shifts
    mgr_techs = client.get("/api/technicians", headers=manager).json()
    mgr_shifts = client.get("/api/shifts", headers=manager).json()
    assert len(mgr_techs) >= 2
    assert len(mgr_shifts) >= 2

    # Technician sees ONLY their own profile and their own assigned shift
    tech_me = client.get("/api/me", headers=tech).json()
    own_techs = client.get("/api/technicians", headers=tech).json()
    assert len(own_techs) == 1
    assert own_techs[0]["user_id"] == tech_me["id"]

    own_shifts = client.get("/api/shifts", headers=tech).json()
    if own_techs[0]["shift_id"]:
        assert [s["id"] for s in own_shifts] == [own_techs[0]["shift_id"]]
        assert own_shifts[0]["technician_count"] == 1
    else:
        assert own_shifts == []

