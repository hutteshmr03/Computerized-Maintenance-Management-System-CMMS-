import asyncio
import base64
import hashlib
import json
import logging
import math
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi_mail import ConnectionConfig, FastMail, MessageSchema, MessageType
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, delete, func, not_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, aliased, joinedload, selectinload

from . import db as _db
from . import models as m
from .db import Base, SessionLocal, apply_pg_rls_context, engine, get_db, get_migration_engine, utcnow
from .logging_config import (
    configure_logging,
    get_last_hour_metrics,
    get_request_context,
    init_request_context,
    record_5xx_error,
    record_failed_login,
    record_rate_limited,
    reset_request_context,
)
from .sentry_init import init_sentry
from .security import (
    CMMS_ENV,
    DEFAULT_BUILTIN_ROLES,
    MENUS,
    PERMISSIONS,
    PRIVILEGE_ALIASES,
    PRIVILEGE_GROUPS,
    PRIVILEGED_ROLES,
    SYSTEM_BUILTIN_ROLES,
    PasswordResetRequiredException,
    assert_same_tenant,
    check_password_reuse,
    compute_password_expiry_state,
    current_user,
    decode_token_user_id,
    get_security_settings_cached,
    hash_password,
    invalidate_security_settings_cache,
    is_admin_user,
    load_in_tenant,
    make_token,
    password_needs_rehash,
    push_password_history,
    require,
    require_any,
    require_tenant_org_id,
    resolve_create_org,
    resolve_create_site,
    resolve_custom_role_for_user,
    signed_file_url,
    tenant_scope,
    validate_new_password_strength,
    verify_and_record_esig,
    verify_file_signature,
    verify_password,
    verify_sso_identity,
)

configure_logging()
logger = logging.getLogger("cmms.api")
_APP_STARTED_AT = time.monotonic()
_APP_VERSION = "2.0.0"
init_sentry(release=_APP_VERSION)

UPLOAD_DIR = Path(os.getenv("CMMS_UPLOADS", "./uploads"))
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

OPEN_STATES = ("created", "planned", "sent_for_approval", "approved", "in_progress", "review")
PRIORITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 5


INDEXES_SQL = [
    "CREATE INDEX IF NOT EXISTS idx_jobs_asset_id ON jobs (asset_id)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_assigned_to ON jobs (assigned_to)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_contractor_id ON jobs (contractor_id)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON jobs (created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_due_date ON jobs (due_date)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_din_type ON jobs (din_type)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_priority ON jobs (priority)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_asset_status ON jobs (asset_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_job_parts_job_id ON job_parts (job_id)",
    "CREATE INDEX IF NOT EXISTS idx_job_parts_part_id ON job_parts (part_id)",
    "CREATE INDEX IF NOT EXISTS idx_job_checklists_job_id ON work_order_checklists (job_id)",
    "CREATE INDEX IF NOT EXISTS idx_job_loto_job_id ON work_order_loto (job_id)",
    "CREATE INDEX IF NOT EXISTS idx_job_photos_job_id ON job_photos (job_id)",
    "CREATE INDEX IF NOT EXISTS idx_assets_parent_id ON assets (parent_id)",
    "CREATE INDEX IF NOT EXISTS idx_assets_location_id ON assets (location_id)",
    "CREATE INDEX IF NOT EXISTS idx_assets_cost_centre_id ON assets (cost_centre_id)",
    "CREATE INDEX IF NOT EXISTS idx_assets_status ON assets (status)",
    "CREATE INDEX IF NOT EXISTS idx_assets_criticality ON assets (criticality)",
    "CREATE INDEX IF NOT EXISTS idx_assets_tier ON assets (tier)",
    "CREATE INDEX IF NOT EXISTS idx_calibrations_asset_id ON calibrations (asset_id)",
    "CREATE INDEX IF NOT EXISTS idx_calibrations_next_date ON calibrations (next_due_date)",
    "CREATE INDEX IF NOT EXISTS idx_notifications_user_unread ON notifications (user_id, read)",
    "CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_log (entity, entity_id)",
    "CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_log (at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_bom_asset_id ON bom_items (asset_id)",
    "CREATE INDEX IF NOT EXISTS idx_bom_part_id ON bom_items (part_id)",
    "CREATE INDEX IF NOT EXISTS idx_purchase_part_id ON purchase_requests (part_id)",
    "CREATE INDEX IF NOT EXISTS idx_purchase_status ON purchase_requests (status)",
    "CREATE INDEX IF NOT EXISTS idx_condition_readings_asset ON condition_readings (asset_id)",
    "CREATE INDEX IF NOT EXISTS idx_condition_readings_recorded ON condition_readings (recorded_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_transfers_asset ON transfers (asset_id)",
    "CREATE INDEX IF NOT EXISTS idx_transfers_status ON transfers (status)",
]


async def keep_alive_task():
    """Pings the public service URL every 3 minutes (180s) to keep Render awake."""
    await asyncio.sleep(45)  # Initial wait before starting pings
    while True:
        url = os.getenv("RENDER_EXTERNAL_URL") or os.getenv("SELF_PING_URL")
        if url:
            ping_url = f"{url.rstrip('/')}/api/health"
            try:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    await client.get(ping_url)
            except Exception as exc:
                logger.warning("Keep-alive ping to %s failed: %s", ping_url, exc)
        await asyncio.sleep(180)  # Ping every 3 minutes


_PM_SWEEP_LOCK = threading.Lock()
_PM_SCHEDULER_STATE: dict = {
    "last_run_at": None,
    "last_checked_plans": 0,
    "last_generated_wos": 0,
    "last_escalated_pms": 0,
    "last_low_stock_prs": 0,
    "last_calibration_alerts": 0,
    "last_contract_alerts": 0,
    "last_approval_escalations": 0,
    "last_repeat_breakdown_alerts": 0,
    "last_scheduled_reports_sent": 0,
}


def _already_audited_since(
    db: Session,
    org_id: int,
    action: str,
    entity: str,
    entity_id: int,
    since_dt: datetime,
) -> bool:
    return bool(
        db.scalar(
            select(m.AuditLog.id)
            .where(
                m.AuditLog.organization_id == int(org_id),
                m.AuditLog.action == action,
                m.AuditLog.entity == entity,
                m.AuditLog.entity_id == int(entity_id),
                m.AuditLog.at >= since_dt,
            )
            .limit(1)
        )
    )


def _next_pr_number(db: Session) -> str:
    yr = date.today().year
    n = (db.scalar(select(func.max(m.PurchaseRequest.id))) or 0) + 1
    while True:
        cand = f"PR-{yr}-{n:04d}"
        if not db.scalar(select(m.PurchaseRequest.id).where(m.PurchaseRequest.pr_number == cand).limit(1)):
            return cand
        n += 1


def _run_low_stock_automation(db: Session, org_id: int, today_start: datetime) -> int:
    """Create one draft PR per low-stock part (whole qty >= 1) and notify store/purchase managers once per day."""
    requester = db.scalar(
        select(m.User)
        .where(
            m.User.organization_id == org_id,
            m.User.role == "store_manager",
            func.coalesce(m.User.status, "active") != "inactive",
        )
        .order_by(m.User.id.asc())
    ) or db.scalar(
        select(m.User)
        .where(
            m.User.organization_id == org_id,
            m.User.role.in_(("admin", "super_admin", "maintenance_manager")),
            func.coalesce(m.User.status, "active") != "inactive",
        )
        .order_by(m.User.id.asc())
    ) or db.scalar(
        select(m.User)
        .where(
            m.User.role.in_(("super_admin", "admin")),
            func.coalesce(m.User.status, "active") != "inactive",
        )
        .order_by(m.User.id.asc())
    )
    if not requester:
        return 0

    parts = db.scalars(
        select(m.SparePart)
        .where(m.SparePart.organization_id == org_id, m.SparePart.stock <= m.SparePart.min_level)
        .order_by(m.SparePart.id.asc())
    ).all()
    created_count = 0
    recips = users_with_role(db, "store_manager", "purchase_manager", organization_id=org_id)
    for part in parts:
        open_pr = db.scalar(
            select(m.PurchaseRequest.id)
            .where(
                m.PurchaseRequest.organization_id == org_id,
                m.PurchaseRequest.part_id == part.id,
                m.PurchaseRequest.status.in_(("requested", "approved", "ordered")),
            )
            .limit(1)
        )
        if open_pr or _already_audited_since(db, org_id, "auto_low_stock_pr", "spare_part", part.id, today_start):
            continue

        cur_stock = int(part.stock or 0)
        min_lvl = int(part.min_level or 0)
        max_lvl = int(part.max_level or 0)
        if max_lvl > cur_stock:
            qty = max(1, max_lvl - cur_stock)
        else:
            qty = max(1, max(1, min_lvl * 2) - cur_stock)

        pr = m.PurchaseRequest(
            organization_id=org_id,
            site_id=getattr(requester, "site_id", None),
            pr_number=_next_pr_number(db),
            part_id=part.id,
            qty=int(qty),
            estimated_cost=round(float(qty) * float(part.unit_cost or 0.0), 2),
            vendor=part.vendor or "",
            requested_by=requester.id,
            status="requested",
        )
        db.add(pr)
        db.flush()
        notify(
            db,
            recips,
            f"Low stock alert: {part.name} ({part.sku}) at {cur_stock}/{min_lvl}. Auto-created draft {pr.pr_number} (qty: {qty}).",
            "/procurement",
            organization_id=org_id,
        )
        audit(
            db,
            None,
            "auto_low_stock_pr",
            "spare_part",
            part.id,
            f"Auto-created {pr.pr_number} for low-stock {part.sku} (stock={cur_stock}, min={min_lvl}, qty={qty})",
            organization_id=org_id,
        )
        created_count += 1
    return created_count


def _run_calibration_due_automation(db: Session, org_id: int, today: date, today_start: datetime) -> int:
    """Notify Quality & Maintenance Managers at 30, 7, 1 days before calibration due date or when overdue."""
    rows = db.scalars(
        select(m.Calibration)
        .options(joinedload(m.Calibration.asset))
        .where(m.Calibration.organization_id == org_id)
        .order_by(m.Calibration.id.asc())
    ).all()
    recips = users_with_role(db, "quality_manager", "maintenance_manager", organization_id=org_id)
    sent = 0
    for cal in rows:
        days_left = (cal.next_due_date - today).days
        if days_left not in (30, 7, 1) and days_left >= 0:
            continue
        if _already_audited_since(db, org_id, "auto_calibration_due", "calibration", cal.id, today_start):
            continue
        aname = cal.asset.name if cal.asset else f"Asset #{cal.asset_id}"
        status_txt = f"OVERDUE by {abs(days_left)} day(s)" if days_left < 0 else f"due in {days_left} day(s)"
        notify(
            db,
            recips,
            f"Calibration alert ({cal.certificate_number}): {aname} is {status_txt} ({cal.next_due_date.isoformat()}).",
            "/calibration",
            organization_id=org_id,
        )
        audit(
            db,
            None,
            "auto_calibration_due",
            "calibration",
            cal.id,
            f"Calibration {cal.certificate_number} on {aname} {status_txt}",
            organization_id=org_id,
        )
        sent += 1
    return sent


def _run_contract_expiry_automation(db: Session, org_id: int, today: date, today_start: datetime, now: datetime) -> int:
    """Notify Maintenance & Purchase Managers at 30, 7, 1 days before contract end_date or when expired."""
    rows = db.scalars(
        select(m.Contract)
        .options(joinedload(m.Contract.asset))
        .where(m.Contract.organization_id == org_id)
        .order_by(m.Contract.id.asc())
    ).all()
    recips = users_with_role(db, "maintenance_manager", "purchase_manager", organization_id=org_id)
    sent = 0
    for c in rows:
        days_left = (c.end_date - today).days
        if days_left not in (30, 7, 1) and days_left >= 0:
            continue
        if _already_audited_since(db, org_id, "auto_contract_expiry", "contract", c.id, today_start):
            continue
        c.status = "expired" if days_left < 0 else "warning"
        c.last_alert_sent_at = now
        aname = c.asset.name if c.asset else "Equipment"
        cnum = getattr(c, "contract_number", "") or f"AMC-{c.id:04d}"
        status_txt = f"EXPIRED ({abs(days_left)} day(s) ago)" if days_left < 0 else f"expires in {days_left} day(s)"
        notify(
            db,
            recips,
            f"Contract alert: {cnum} ({c.vendor_name} - {aname}) {status_txt}.",
            "/contracts",
            organization_id=org_id,
        )
        audit(
            db,
            None,
            "auto_contract_expiry",
            "contract",
            c.id,
            f"Contract {cnum} ({c.vendor_name}) {status_txt}",
            organization_id=org_id,
        )
        sent += 1
    return sent


def _run_approval_escalation_automation(db: Session, org_id: int, now: datetime) -> int:
    """Escalate jobs waiting in sent_for_approval > 24h once to Maintenance Manager and Plant Head."""
    cutoff = now - timedelta(hours=24)
    jobs = db.scalars(
        select(m.Job)
        .options(joinedload(m.Job.asset))
        .where(
            m.Job.organization_id == org_id,
            m.Job.status == "sent_for_approval",
            func.coalesce(m.Job.sent_for_approval_at, m.Job.created_at) <= cutoff,
        )
        .order_by(m.Job.id.asc())
    ).all()
    recips = users_with_role(db, "maintenance_manager", "plant_head", organization_id=org_id)
    sent = 0
    for job in jobs:
        if _already_audited_since(db, org_id, "auto_approval_escalation", "job", job.id, datetime(2000, 1, 1)):
            continue
        wo_num = job.wo_number or f"WO-#{job.id}"
        aname = job.asset.name if job.asset else "Equipment"
        notify(
            db,
            recips,
            f"Approval escalation: {wo_num} ({job.title} on {aname}) awaiting approval for >24h.",
            f"/jobs/{job.id}",
            organization_id=org_id,
        )
        audit(
            db,
            None,
            "auto_approval_escalation",
            "job",
            job.id,
            f"Escalated pending approval for {wo_num} (>24h)",
            organization_id=org_id,
        )
        sent += 1
    return sent


def _run_repeat_breakdown_automation(db: Session, org_id: int, now: datetime) -> int:
    """Alert Maintenance Manager & Plant Head once per 30 days if an asset has >=3 repair jobs in 30 days."""
    since_30d = now - timedelta(days=30)
    repairs = db.scalars(
        select(m.Job)
        .options(joinedload(m.Job.asset))
        .where(
            m.Job.organization_id == org_id,
            or_(m.Job.type == "repair", m.Job.din_type == "repair"),
            m.Job.created_at >= since_30d,
        )
    ).all()
    counts_by_asset: dict[int, int] = {}
    asset_objs: dict[int, m.Asset] = {}
    for job in repairs:
        counts_by_asset[job.asset_id] = counts_by_asset.get(job.asset_id, 0) + 1
        if job.asset:
            asset_objs[job.asset_id] = job.asset

    recips = users_with_role(db, "maintenance_manager", "plant_head", organization_id=org_id)
    sent = 0
    for aid, cnt in sorted(counts_by_asset.items()):
        if cnt < 3:
            continue
        if _already_audited_since(db, org_id, "auto_repeat_breakdown", "asset", aid, since_30d):
            continue
        asset = asset_objs.get(aid) or db.get(m.Asset, aid)
        aname = asset.name if asset else f"Asset #{aid}"
        acode = asset.code if asset else str(aid)
        notify(
            db,
            recips,
            f"Repeat breakdown alert: {aname} ({acode}) recorded {cnt} repair breakdowns in the last 30 days.",
            f"/assets/{aid}",
            organization_id=org_id,
        )
        audit(
            db,
            None,
            "auto_repeat_breakdown",
            "asset",
            aid,
            f"Repeat breakdown alert on {acode} ({cnt} repairs in 30d)",
            organization_id=org_id,
        )
        sent += 1
    return sent


def _mail_connection_config() -> ConnectionConfig | None:
    mail_username = os.getenv("MAIL_USERNAME")
    mail_password = os.getenv("MAIL_PASSWORD")
    mail_from = os.getenv("MAIL_FROM")
    mail_server = os.getenv("MAIL_SERVER")
    if not (mail_server and mail_from):
        return None
    mail_port = int(os.getenv("MAIL_PORT", "587"))
    try:
        return ConnectionConfig(
            MAIL_USERNAME=mail_username or "",
            MAIL_PASSWORD=mail_password or "",
            MAIL_FROM=mail_from,
            MAIL_PORT=mail_port,
            MAIL_SERVER=mail_server,
            MAIL_STARTTLS=os.getenv("MAIL_STARTTLS", "True").lower() in ("true", "1"),
            MAIL_SSL_TLS=os.getenv("MAIL_SSL_TLS", "False").lower() in ("true", "1"),
            USE_CREDENTIALS=bool(mail_username and mail_password),
            VALIDATE_CERTS=False,
        )
    except Exception as exc:
        logger.warning("Invalid MAIL_* configuration, skipping scheduled report email: %s", exc)
        return None


def _send_email_sync(conf: ConnectionConfig, message: MessageSchema) -> None:
    fm = FastMail(conf)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(fm.send_message(message))
        return
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, fm.send_message(message)).result()


def _schedule_is_due(sched: m.ReportSchedule, now: datetime) -> bool:
    if sched.last_sent_at is None:
        return True
    freq = (sched.frequency or "weekly").strip().lower()
    delta = now - sched.last_sent_at
    if freq == "daily":
        return delta >= timedelta(hours=24)
    if freq == "monthly":
        return delta >= timedelta(days=30)
    return delta >= timedelta(days=7)


def _fmt_kpi(val, suffix: str = "", prefix: str = "") -> str:
    return "N/A" if val is None else f"{prefix}{val}{suffix}"


def _build_kpis_csv(kpis: dict) -> str:
    headers = ["Metric", "Value", "Standard Reference"]
    rows = [
        headers,
        ["PM Compliance %", _fmt_kpi(kpis["pm_compliance_pct"], "%"), "DIN 31051"],
        ["Planned Maintenance Share %", _fmt_kpi(kpis.get("planned_pct"), "%"), "EN 13306"],
        ["Reactive Repairs %", _fmt_kpi(kpis.get("reactive_pct"), "%"), "EN 13306"],
        ["Backlog Hours", _fmt_kpi(kpis["backlog_hours"], " h"), "EN 13306"],
        ["Wrench Time %", _fmt_kpi(kpis["wrench_time_pct"], "%"), "EN 13306"],
        ["MTBF", _fmt_kpi(kpis["mtbf_hours"], " h"), "ISO 14224 / EN 13306"],
        ["MTTR", _fmt_kpi(kpis["mttr_hours"], " h"), "ISO 14224 / EN 13306"],
        ["MTTA", _fmt_kpi(kpis["mtta_hours"], " h"), "EN 13306"],
        ["Total Maintenance Cost", _fmt_kpi(kpis["total_cost"], prefix="₹"), "ISO 55001"],
    ]
    return "\n".join([",".join([f'"{str(cell).replace(chr(34), chr(34) * 2)}"' for cell in r]) for r in rows])


def _build_oee_csv(data: list[dict]) -> str:
    headers = [
        "Asset ID",
        "Asset Name",
        "Code",
        "Criticality",
        "Availability %",
        "Performance %",
        "Quality %",
        "OEE %",
        "Downtime (h)",
        "Performance & Quality Basis",
    ]
    rows = [headers] + [
        [
            d["asset_id"],
            d["asset_name"],
            d["code"],
            d["criticality"],
            d["availability_pct"],
            d["performance_pct"],
            d["quality_pct"],
            d["oee_pct"],
            d["downtime_hours"],
            d.get("performance_quality_basis") or "assumed",
        ]
        for d in data
    ]
    return "\n".join([",".join([f'"{str(cell).replace(chr(34), chr(34) * 2)}"' for cell in r]) for r in rows])


def _build_scheduled_report_payload(db: Session, org_id: int, report_type: str, now: datetime) -> tuple[str, str, str]:
    rtype = (report_type or "breakdown").strip().lower()
    generated_str = now.strftime("%Y-%m-%d %H:%M:%S UTC")

    if rtype == "kpis":
        kpis = _compute_en13306_kpis(db, None, organization_id=org_id)
        title = "EN 13306 Maintenance KPIs"
        body_txt = (
            f"Hello,\n\n"
            f"Report: {title} ({kpis['year']})\n\n"
            f"- PM Compliance: {_fmt_kpi(kpis['pm_compliance_pct'], '%')} ({kpis['pm_on_time']}/{kpis['pm_total']} on time)\n"
            f"- Planned Maintenance Share: {_fmt_kpi(kpis.get('planned_pct'), '%')}\n"
            f"- Backlog Hours: {_fmt_kpi(kpis['backlog_hours'], ' h')} ({kpis['open_orders_count']} open work orders)\n"
            f"- Wrench Time: {_fmt_kpi(kpis['wrench_time_pct'], '%')}\n"
            f"- MTBF: {_fmt_kpi(kpis['mtbf_hours'], ' h')}\n"
            f"- MTTR: {_fmt_kpi(kpis['mttr_hours'], ' h')}\n"
            f"- MTTA: {_fmt_kpi(kpis['mtta_hours'], ' h')}\n"
            f"- Total Maintenance Cost: {_fmt_kpi(kpis['total_cost'], prefix='₹')}\n\n"
            f"EN 13306 KPI CSV report attached.\nGenerated: {generated_str}\n"
        )
        return title, body_txt, _build_kpis_csv(kpis)

    if rtype == "oee":
        oee_rows = _compute_oee_metrics(db, None, organization_id=org_id)
        title = "OEE Equipment Effectiveness Report"
        lines = [
            f"- {row['code']} ({row['asset_name']}): Availability {row['availability_pct']}%, Performance {row['performance_pct']}%, Quality {row['quality_pct']}%, OEE {row['oee_pct']}%"
            for row in oee_rows[:15]
        ]
        table_txt = "\n".join(lines) if lines else "- No active equipment records found."
        has_recorded = any(row.get("performance_quality_basis") == "recorded" for row in oee_rows)
        has_assumed = any((row.get("performance_quality_basis") or "assumed") == "assumed" for row in oee_rows)
        note_lines = []
        if has_assumed or not oee_rows:
            note_lines.append("Note: Performance and Quality use standard assumed values; Availability is calculated from recorded downtime.")
        if has_recorded:
            note_lines.append("Performance and Quality are recorded values.")
        notes_block = "\n".join(note_lines)
        body_txt = (
            f"Hello,\n\n"
            f"Report: {title} ({now.year}, {len(oee_rows)} asset(s))\n\n"
            f"{table_txt}\n\n"
            f"{notes_block}\n"
            f"OEE table CSV report attached.\nGenerated: {generated_str}\n"
        )
        return title, body_txt, _build_oee_csv(oee_rows)

    if rtype == "summary":
        analysis = _compute_breakdown_analysis(db, None, organization_id=org_id, recent_limit=None)
        kpi = analysis["kpi"]
        today = date.today()
        open_wo_count = int(
            db.scalar(select(func.count(m.Job.id)).where(m.Job.organization_id == org_id, m.Job.status.in_(OPEN_STATES))) or 0
        )
        overdue_pm_count = int(
            db.scalar(
                select(func.count(m.MaintenancePlan.id)).where(
                    m.MaintenancePlan.organization_id == org_id,
                    m.MaintenancePlan.active == True,  # noqa: E712
                    m.MaintenancePlan.trigger_type == "calendar",
                    m.MaintenancePlan.next_due_date < today,
                )
            )
            or 0
        )
        title = "Executive Maintenance Summary"
        body_txt = (
            f"Hello,\n\n"
            f"Report: {title} ({analysis['year']})\n\n"
            f"Executive Highlights:\n"
            f"- Open Work Orders: {open_wo_count}\n"
            f"- Overdue PM Plans: {overdue_pm_count}\n"
            f"- Total Breakdown Downtime: {kpi['total_downtime_hours']} h\n"
            f"- MTTR: {kpi['mttr_hours']} h\n"
            f"- MTBF: {kpi['mtbf_hours']} h\n"
            f"- Open Breakdowns: {kpi['open_breakdowns']}\n"
            f"- Completed Breakdowns: {kpi['breakdown_count']}\n\n"
            f"Executive summary CSV report attached.\nGenerated: {generated_str}\n"
        )
        summary_rows = [
            ["Metric", "Value"],
            ["Open Work Orders", open_wo_count],
            ["Overdue PM Plans", overdue_pm_count],
            ["Total Downtime (h)", kpi["total_downtime_hours"]],
            ["MTTR (h)", kpi["mttr_hours"]],
            ["MTBF (h)", kpi["mtbf_hours"]],
            ["Open Breakdowns", kpi["open_breakdowns"]],
            ["Completed Breakdowns", kpi["breakdown_count"]],
        ]
        csv_text = "\n".join([",".join([f'"{str(cell).replace(chr(34), chr(34) * 2)}"' for cell in r]) for r in summary_rows])
        return title, body_txt, csv_text

    # Default / breakdown
    analysis = _compute_breakdown_analysis(db, None, organization_id=org_id, recent_limit=None)
    kpi = analysis["kpi"]
    title = "Breakdown Analysis"
    body_txt = (
        f"Hello,\n\n"
        f"Report: {title} ({analysis['year']})\n\n"
        f"Breakdown KPI Summary ({analysis['year']}):\n"
        f"- Total Downtime: {kpi['total_downtime_hours']} h\n"
        f"- MTTR: {kpi['mttr_hours']} h\n"
        f"- MTBF: {kpi['mtbf_hours']} h\n"
        f"- Open Breakdowns: {kpi['open_breakdowns']}\n"
        f"- Completed Breakdowns: {kpi['breakdown_count']}\n\n"
        f"Breakdown CSV report attached.\nGenerated: {generated_str}\n"
    )
    return title, body_txt, _build_breakdown_csv(analysis)


def _run_scheduled_email_reports(db: Session, org_id: int, now: datetime) -> int:
    schedules = db.scalars(
        select(m.ReportSchedule)
        .where(m.ReportSchedule.organization_id == org_id)
        .order_by(m.ReportSchedule.id.asc())
    ).all()
    if not schedules:
        return 0
    due = [s for s in schedules if _schedule_is_due(s, now)]
    if not due:
        return 0

    conf = _mail_connection_config()
    if conf is None:
        logger.warning(
            "Skipping %s due scheduled report email(s) for org_id=%s: MAIL_SERVER / MAIL_FROM not configured.",
            len(due),
            org_id,
        )
        return 0

    cached_payloads: dict[str, tuple[str, str, str]] = {}
    sent = 0
    for sched in due:
        rtype = (sched.report_type or "breakdown").strip().lower()
        if rtype not in cached_payloads:
            cached_payloads[rtype] = _build_scheduled_report_payload(db, org_id, rtype, now)
        title, body_txt, csv_text = cached_payloads[rtype]
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", prefix=f"cmms_{rtype}_", delete=False, encoding="utf-8") as tf:
                tf.write(csv_text)
                tmp_path = tf.name
            msg = MessageSchema(
                subject=f"CMMS Scheduled {sched.frequency.capitalize()} Report — {title}",
                recipients=[sched.recipient_email],
                body=body_txt,
                attachments=[tmp_path],
                subtype=MessageType.plain,
            )
            _send_email_sync(conf, msg)
            sched.last_sent_at = now
            audit(
                db,
                None,
                "send_scheduled_report",
                "report_schedule",
                sched.id,
                f"Sent scheduled {sched.frequency} {sched.report_type} report to {sched.recipient_email}",
                organization_id=org_id,
            )
            sent += 1
        except Exception as exc:
            logger.warning("Failed sending scheduled report #%s to %s: %s", sched.id, sched.recipient_email, exc)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    return sent


def run_scheduled_pm_sweep(db: Session) -> dict:
    """Evaluate due PM plans, escalate overdue PMs, run automations, and dispatch due report emails."""
    with _PM_SWEEP_LOCK:
        orgs = db.scalars(select(m.Organization).where(m.Organization.is_active == True).order_by(m.Organization.id.asc())).all()  # noqa: E712
        fallback_actor = db.scalar(
            select(m.User).where(m.User.role.in_(("super_admin", "admin")), m.User.status != "inactive").order_by(m.User.id.asc())
        )
        now = utcnow()
        today = date.today()
        today_start = datetime(today.year, today.month, today.day)

        total_checked = 0
        total_generated = 0
        total_escalated = 0
        total_low_stock = 0
        total_cal = 0
        total_contract = 0
        total_approval = 0
        total_repeat = 0
        total_reports_sent = 0

        for org in orgs:
            org_actor = db.scalar(
                select(m.User)
                .where(
                    m.User.organization_id == org.id,
                    m.User.role.in_(("maintenance_manager", "admin", "super_admin", "maintenance_engineer")),
                    m.User.status != "inactive",
                )
                .order_by(m.User.id.asc())
            ) or fallback_actor
            if org_actor:
                res = evaluate_pm_plans_logic(db, org_actor, organization_id=org.id, include_escalation=True)
                total_checked += int(res.get("checked_plans", 0))
                total_generated += len(res.get("generated_wos", []))
                total_escalated += len(res.get("escalated_pms", []))

            total_low_stock += _run_low_stock_automation(db, org.id, today_start)
            total_cal += _run_calibration_due_automation(db, org.id, today, today_start)
            total_contract += _run_contract_expiry_automation(db, org.id, today, today_start, now)
            total_approval += _run_approval_escalation_automation(db, org.id, now)
            total_repeat += _run_repeat_breakdown_automation(db, org.id, now)
            total_reports_sent += _run_scheduled_email_reports(db, org.id, now)
            db.commit()

        _PM_SCHEDULER_STATE["last_run_at"] = utcnow().isoformat()
        _PM_SCHEDULER_STATE["last_checked_plans"] = total_checked
        _PM_SCHEDULER_STATE["last_generated_wos"] = total_generated
        _PM_SCHEDULER_STATE["last_escalated_pms"] = total_escalated
        _PM_SCHEDULER_STATE["last_low_stock_prs"] = total_low_stock
        _PM_SCHEDULER_STATE["last_calibration_alerts"] = total_cal
        _PM_SCHEDULER_STATE["last_contract_alerts"] = total_contract
        _PM_SCHEDULER_STATE["last_approval_escalations"] = total_approval
        _PM_SCHEDULER_STATE["last_repeat_breakdown_alerts"] = total_repeat
        _PM_SCHEDULER_STATE["last_scheduled_reports_sent"] = total_reports_sent
        return dict(_PM_SCHEDULER_STATE)


def _pm_scheduler_interval_seconds() -> int:
    try:
        return max(60, int((os.getenv("CMMS_PM_SCHEDULER_INTERVAL_SEC", "3600") or "3600").strip()))
    except ValueError:
        return 3600


def _run_sweep_in_own_session() -> dict:
    """Open a fresh DB session inside the worker thread for the scheduled PM sweep."""
    with SessionLocal() as db:
        return run_scheduled_pm_sweep(db)


async def pm_scheduler_task():
    """Automatic periodic PM trigger evaluation & missed-PM escalation sweep."""
    await asyncio.sleep(60)
    interval = _pm_scheduler_interval_seconds()
    while True:
        try:
            summary = await asyncio.to_thread(_run_sweep_in_own_session)
            logger.info(
                "Automatic PM sweep completed: checked=%s generated=%s escalated=%s",
                summary["last_checked_plans"],
                summary["last_generated_wos"],
                summary["last_escalated_pms"],
            )
        except Exception as exc:
            logger.warning("Automatic PM sweep failed: %s", exc)
        await asyncio.sleep(interval)


def _should_seed_demo_data() -> bool:
    """Return True when demo data seeding is permitted by environment flags."""
    env_mode = (os.getenv("CMMS_ENV", CMMS_ENV) or "development").strip().lower()
    seed_demo_flag = (os.getenv("CMMS_SEED_DEMO", "") or "").strip() == "1"
    return seed_demo_flag or (env_mode != "production")


@asynccontextmanager
async def lifespan(_app):
    # 1. Run migrations before any queries or admin initialization (uses DATABASE_URL_MIGRATE if set)
    from .migrations import run_all_migrations
    run_all_migrations()
    configure_logging()
    mig_engine, should_dispose = get_migration_engine()
    try:
        Base.metadata.create_all(mig_engine)

        # 2. Ensure performance indexes
        with mig_engine.connect() as conn:
            for idx in INDEXES_SQL:
                try:
                    conn.exec_driver_sql(idx)
                except Exception as exc:
                    logger.warning("Index statement failed (%s): %s", idx, exc)
            conn.commit()
    finally:
        if should_dispose:
            mig_engine.dispose()

    # 3. Seed demo data (dev/test/CMMS_SEED_DEMO=1) or run production admin bootstrap
    env_mode = (os.getenv("CMMS_ENV", CMMS_ENV) or "development").strip().lower()
    seed_demo_flag = (os.getenv("CMMS_SEED_DEMO", "") or "").strip() == "1"
    if seed_demo_flag and env_mode == "production":
        logger.warning(
            "SECURITY WARNING: CMMS_SEED_DEMO=1 is enabled in production! "
            "Demo @cmms.test accounts with published passwords are active."
        )
    should_seed_demo = _should_seed_demo_data()

    with SessionLocal() as db:
        db.info["rls_bound"] = True
        db.info["rls_org_id"] = None
        db.info["rls_is_admin"] = True
        apply_pg_rls_context(db, None, True)

        has_users = bool(db.scalar(select(func.count()).select_from(m.User)))
        if should_seed_demo:
            if not has_users:
                from .seed import seed
                seed(db)
            else:
                # Ensure new roles and demo users exist in DB without overwriting existing user assignments
                from .seed import DEMO_USERS, get_org_default_site_names
                from .scopes import resolve_user_scope_targets, set_user_access_scopes
                default_org = db.scalar(select(m.Organization).where(m.Organization.id == 1))
                default_site = db.scalar(select(m.Site).where(m.Site.id == 1))
                org_id = default_org.id if default_org else 1
                site_id = default_site.id if default_site else 1

                for name, email, pw, role, company, phone in DEMO_USERS:
                    existing = db.scalar(select(m.User).where(func.lower(m.User.email) == email.lower()))
                    if not existing:
                        if role == "admin":
                            default_locs = get_org_default_site_names(db, org_id)
                        elif role in ("plant_head", "quality_manager"):
                            default_locs = ["Plant A", "Plant B"]
                        else:
                            default_locs = ["Plant A"]
                        new_demo_u = m.User(
                            name=name,
                            full_name=name,
                            username=email.split("@")[0],
                            email=email,
                            password_hash=hash_password(pw),
                            role=role,
                            organization_id=org_id,
                            site_id=site_id,
                            locations=default_locs,
                            contractor_company=company,
                            phone=phone,
                            status="active",
                        )
                        db.add(new_demo_u)
                        db.flush()
                        if default_locs:
                            resolved_targets = resolve_user_scope_targets(db, org_id, raw_locations=default_locs)
                            set_user_access_scopes(db, new_demo_u, resolved_targets, clear_review_required=True)
                # Ensure sample calibrations exist
                if not db.scalar(select(func.count()).select_from(m.Calibration)):
                    ast = db.scalar(select(m.Asset))
                    if ast:
                        db.add(m.Calibration(
                            asset_id=ast.id,
                            last_calibrated_date=date.today() - timedelta(days=120),
                            next_due_date=date.today() + timedelta(days=14),
                            calibrated_by="TÜV SÜD Calibration Services",
                            certificate_number="CAL-2026-0091",
                            standard_used="ISO 230-1 / VDI/DGQ 3441",
                            result="pass",
                            notes="Calibration compliant with ISO standards.",
                        ))
                db.commit()
        elif not has_users:
            admin_email = (os.getenv("CMMS_ADMIN_EMAIL", "") or "").strip()
            admin_password = os.getenv("CMMS_ADMIN_PASSWORD", "") or ""
            if not admin_email or not admin_password.strip():
                raise RuntimeError(
                    "CMMS_ENV=production requires CMMS_ADMIN_EMAIL and CMMS_ADMIN_PASSWORD "
                    "to bootstrap the initial admin account when the database has no users."
                )
            try:
                validated_pw = validate_new_password_strength(admin_password)
            except HTTPException as exc:
                raise RuntimeError(
                    f"CMMS_ADMIN_PASSWORD does not meet password policy: {exc.detail}"
                ) from None

            from .seed import seed_production_baseline
            from .scopes import set_user_access_scopes
            org, site = seed_production_baseline(db)
            now = utcnow()
            prod_admin = m.User(
                name="Administrator",
                full_name="System Administrator",
                username=(admin_email.split("@")[0] or "admin")[:60],
                email=admin_email,
                password_hash=hash_password(validated_pw),
                role="admin",
                organization_id=org.id,
                site_id=site.id,
                locations=[],
                contractor_company="",
                phone="",
                status="active",
                must_reset_password=True,
                password_changed_at=now,
                last_activity_at=now,
            )
            db.add(prod_admin)
            db.flush()
            set_user_access_scopes(db, prod_admin, [], clear_review_required=True)
            db.commit()
            logger.info("Bootstrapped initial production administrator email=%s org_id=%s", admin_email, org.id)

        ensure_builtin_roles(db)

    ping_task = asyncio.create_task(keep_alive_task())
    scheduler_disabled = (os.getenv("CMMS_PM_SCHEDULER_DISABLED", "") or "").strip() == "1"
    pm_task = None if scheduler_disabled else asyncio.create_task(pm_scheduler_task())
    try:
        yield
    finally:
        ping_task.cancel()
        if pm_task:
            pm_task.cancel()


app = FastAPI(
    title="Enterprise CMMS (DIN 31051 / EN 13306 / ISO 55001)",
    description="Production-grade Computerized Maintenance Management System with asset hierarchy, ISO 14224 failure codes, multi-trigger PM plans, LOTO safety checklists, BOM procurement, contractor portal, and EN 13306 KPIs.",
    version="2.0.0",
    lifespan=lifespan,
)


@app.exception_handler(PasswordResetRequiredException)
def _password_reset_required_handler(_request: Request, _exc: PasswordResetRequiredException):
    return JSONResponse(
        status_code=403,
        content={
            "detail": "You must reset your password before continuing.",
            "code": "password_reset_required",
        },
    )


@app.exception_handler(Exception)
def _unhandled_exception_handler(request: Request, _exc: Exception):
    req_id, _uid, _oid = get_request_context()
    if not req_id or req_id == "-":
        req_id = uuid.uuid4().hex
    logger.exception(
        "Unhandled exception in route handler",
        extra={"event": "unhandled_exception", "method": request.method, "path": request.url.path},
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Something went wrong on our side. Please try again or contact support.",
            "request_id": req_id,
        },
    )

def _resolve_cors_settings() -> tuple[list[str], bool]:
    """Parse CORS_ORIGINS; disallow '*' or empty list in production."""
    raw = (os.getenv("CORS_ORIGINS", "") or "").strip()
    if CMMS_ENV == "production":
        origins = [o.strip() for o in raw.split(",") if o.strip()]
        if not origins or "*" in origins:
            raise RuntimeError(
                "Invalid CORS_ORIGINS for production: must be a non-empty comma-separated list without '*'."
            )
        return origins, True

    if not raw:
        origins = ["http://localhost:5173"]
    else:
        origins = [o.strip() for o in raw.split(",") if o.strip()] or ["http://localhost:5173"]
    allow_creds = "*" not in origins
    return origins, allow_creds


_cors_origins, _cors_credentials = _resolve_cors_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=_cors_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Total-Count", "X-Result-Truncated", "X-Request-ID", "X-Idempotent-Replay"],
)

_IDEMPOTENCY_TTL_HOURS = 24
_REDIS_CLIENT = None
_REDIS_CHECKED = False


def _get_redis_client():
    global _REDIS_CLIENT, _REDIS_CHECKED
    if _REDIS_CHECKED:
        return _REDIS_CLIENT
    _REDIS_CHECKED = True
    redis_url = (os.getenv("REDIS_URL", "") or "").strip()
    if not redis_url:
        return None
    try:
        import redis  # type: ignore
        _REDIS_CLIENT = redis.Redis.from_url(redis_url, decode_responses=False)
    except Exception as exc:
        logger.warning("Redis client initialization failed, falling back to DB/in-memory: %s", exc)
        _REDIS_CLIENT = None
    return _REDIS_CLIENT


def _cache_get_idempotency(user_id: int, key_hash: str) -> dict | None:
    rds = _get_redis_client()
    if rds is not None:
        raw = rds.get(f"cmms:idem:{user_id}:{key_hash}")
        if not raw:
            return None
        doc = json.loads(raw.decode("utf-8"))
        return {
            "request_hash": doc["request_hash"],
            "status_code": int(doc["status_code"]),
            "response_body": base64.b64decode(doc["response_body_b64"]),
            "content_type": doc.get("content_type") or "application/json",
        }

    cutoff = utcnow() - timedelta(hours=_IDEMPOTENCY_TTL_HOURS)
    with SessionLocal() as idem_db:
        # Opportunistically delete entries older than 24h instead of global clearing
        idem_db.execute(delete(m.IdempotencyKey).where(m.IdempotencyKey.created_at < cutoff))
        idem_db.commit()
        rec = idem_db.scalar(
            select(m.IdempotencyKey).where(
                m.IdempotencyKey.user_id == user_id,
                m.IdempotencyKey.key_hash == key_hash,
            )
        )
        if not rec:
            return None
        return {
            "request_hash": rec.request_hash,
            "status_code": rec.status_code,
            "response_body": bytes(rec.response_body),
            "content_type": rec.content_type or "application/json",
        }


def _cache_set_idempotency(
    user_id: int,
    key_hash: str,
    request_hash: str,
    status_code: int,
    body_bytes: bytes,
    content_type: str,
) -> None:
    rds = _get_redis_client()
    if rds is not None:
        payload = json.dumps({
            "request_hash": request_hash,
            "status_code": status_code,
            "response_body_b64": base64.b64encode(body_bytes).decode("ascii"),
            "content_type": content_type,
        }).encode("utf-8")
        rds.set(f"cmms:idem:{user_id}:{key_hash}", payload, ex=_IDEMPOTENCY_TTL_HOURS * 3600)
        return

    with SessionLocal() as idem_db:
        idem_db.add(
            m.IdempotencyKey(
                user_id=user_id,
                key_hash=key_hash,
                request_hash=request_hash,
                status_code=status_code,
                response_body=body_bytes,
                content_type=content_type,
                created_at=utcnow(),
            )
        )
        try:
            idem_db.commit()
        except IntegrityError:
            idem_db.rollback()


@app.middleware("http")
async def offline_sync_idempotency_middleware(request: Request, call_next):
    """Per-user persistent deduplication for replayed mutations with X-Idempotency-Key."""
    idem_key = (request.headers.get("X-Idempotency-Key") or "").strip()
    if not idem_key or request.method not in ("POST", "PUT", "PATCH"):
        return await call_next(request)

    auth_hdr = request.headers.get("Authorization") or ""
    token = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else None
    user_id = decode_token_user_id(token)
    if user_id is None:
        # Never cache or deduplicate unauthenticated / invalid-token calls
        return await call_next(request)

    offline_uid_hdr = request.headers.get("X-Offline-User-Id")
    if offline_uid_hdr is not None and offline_uid_hdr.strip() != "":
        try:
            claimed_uid = int(offline_uid_hdr.strip())
        except ValueError:
            return JSONResponse(
                status_code=409,
                content={"detail": "Queued action belongs to a different user."},
            )
        if claimed_uid != int(user_id):
            return JSONResponse(
                status_code=409,
                content={"detail": "Queued action belongs to a different user."},
            )

    req_bytes = await request.body()

    async def _rearm_receive():
        return {"type": "http.request", "body": req_bytes, "more_body": False}

    request._receive = _rearm_receive

    key_hash = hashlib.sha256(f"{request.method}:{request.url.path}:{idem_key}".encode("utf-8")).hexdigest()
    request_hash = hashlib.sha256(req_bytes).hexdigest()

    cached = _cache_get_idempotency(user_id, key_hash)
    if cached is not None:
        if cached["request_hash"] != request_hash:
            return Response(
                content=json.dumps({"detail": "Idempotency key reused with a different request."}),
                status_code=422,
                media_type="application/json",
            )
        return Response(
            content=cached["response_body"],
            status_code=cached["status_code"],
            media_type=cached["content_type"],
            headers={"X-Idempotent-Replay": "true"},
        )

    response = await call_next(request)
    if 200 <= response.status_code < 300:
        body_bytes = b"".join([chunk async for chunk in response.body_iterator])
        ctype = response.media_type or "application/json"
        _cache_set_idempotency(user_id, key_hash, request_hash, response.status_code, body_bytes, ctype)
        return Response(content=body_bytes, status_code=response.status_code, media_type=response.media_type)
    return response


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    """Apply hardened HTTP security headers on every response."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
    if (os.getenv("CMMS_ENV", CMMS_ENV) or "development").strip().lower() == "production":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


@app.middleware("http")
async def request_id_and_access_log_middleware(request: Request, call_next):
    """Outermost middleware: assign/echo X-Request-ID, track contextvars, catch unhandled errors, emit access log."""
    incoming_id = (request.headers.get("X-Request-ID") or "").strip()
    req_id = incoming_id if _REQUEST_ID_RE.match(incoming_id) else uuid.uuid4().hex
    ctx_tokens = init_request_context(req_id)
    start = time.perf_counter()
    try:
        try:
            response = await call_next(request)
        except Exception:
            logger.exception(
                "Unhandled exception during request",
                extra={"event": "unhandled_exception", "method": request.method, "path": request.url.path},
            )
            response = JSONResponse(
                status_code=500,
                content={
                    "detail": "Something went wrong on our side. Please try again or contact support.",
                    "request_id": req_id,
                },
            )
        status_code = response.status_code
        response.headers["X-Request-ID"] = req_id
        duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
        if status_code >= 500:
            record_5xx_error()
            log_level = logging.ERROR
        elif status_code >= 400 and status_code not in (401, 404):
            log_level = logging.WARNING
        else:
            log_level = logging.INFO
        logger.log(
            log_level,
            "%s %s -> %s (%.2fms)",
            request.method,
            request.url.path,
            status_code,
            duration_ms,
            extra={
                "event": "http_access",
                "method": request.method,
                "path": request.url.path,
                "status": status_code,
                "duration_ms": duration_ms,
            },
        )
        return response
    finally:
        reset_request_context(ctx_tokens)


# ---------------------------------------------------------------- AUTH RATE LIMITING (Per-IP Failure Cap)
AUTH_RATE_LIMIT_IP_MAX = 50
AUTH_RATE_LIMIT_WINDOW_SEC = 300
_RATE_LIMIT_LOCK = threading.Lock()
_AUTH_RATE_BUCKETS: dict[str, list[float]] = {}


def _rate_limit_now() -> float:
    return time.time()


def _reset_rate_limit_state() -> None:
    with _RATE_LIMIT_LOCK:
        _AUTH_RATE_BUCKETS.clear()


def get_client_ip(request: Request) -> str:
    if (os.getenv("TRUSTED_PROXY", "") or "").strip() == "1":
        xff = request.headers.get("X-Forwarded-For", "")
        if xff:
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            try:
                hops = max(1, int((os.getenv("TRUSTED_PROXY_HOPS", "1") or "1").strip()))
            except ValueError:
                hops = 1
            if len(parts) >= hops:
                return parts[-hops]
    return request.client.host if request.client else "unknown"


def _check_ip_rate_limit(scope_name: str, request: Request) -> None:
    """Reject with 429 + Retry-After if this IP already hit 50 failed attempts in 5 min."""
    if (os.getenv("CMMS_RATE_LIMIT_DISABLED", "") or "").strip() == "1":
        return
    ip = get_client_ip(request)
    bucket_key = f"{scope_name}:ip:{ip}"
    now = _rate_limit_now()
    cutoff = now - AUTH_RATE_LIMIT_WINDOW_SEC

    rds = _get_redis_client()
    if rds is not None:
        r_key = f"cmms:rl:{bucket_key}"
        pipe = rds.pipeline()
        pipe.zremrangebyscore(r_key, 0, cutoff)
        pipe.zcard(r_key)
        _, current_count = pipe.execute()
        if int(current_count or 0) >= AUTH_RATE_LIMIT_IP_MAX:
            oldest = rds.zrange(r_key, 0, 0, withscores=True)
            earliest = float(oldest[0][1]) if oldest else now
            retry_after = max(1, int(math.ceil(earliest + AUTH_RATE_LIMIT_WINDOW_SEC - now)))
            record_rate_limited()
            logger.warning(
                "event=rate_limited scope=%s retry_after=%s",
                scope_name,
                retry_after,
                extra={"event": "rate_limited", "scope": scope_name, "retry_after": retry_after},
            )
            raise HTTPException(
                status_code=429,
                detail=f"Too many failed attempts from this IP. Try again in {retry_after} seconds.",
                headers={"Retry-After": str(retry_after)},
            )
        return

    with _RATE_LIMIT_LOCK:
        hits = [ts for ts in _AUTH_RATE_BUCKETS.get(bucket_key, []) if ts > cutoff]
        _AUTH_RATE_BUCKETS[bucket_key] = hits
        if len(hits) >= AUTH_RATE_LIMIT_IP_MAX:
            retry_after = max(1, int(math.ceil(hits[0] + AUTH_RATE_LIMIT_WINDOW_SEC - now)))
            record_rate_limited()
            logger.warning(
                "event=rate_limited scope=%s retry_after=%s",
                scope_name,
                retry_after,
                extra={"event": "rate_limited", "scope": scope_name, "retry_after": retry_after},
            )
            raise HTTPException(
                status_code=429,
                detail=f"Too many failed attempts from this IP. Try again in {retry_after} seconds.",
                headers={"Retry-After": str(retry_after)},
            )


def _record_ip_failure(scope_name: str, request: Request) -> None:
    """Record one failed attempt against the client IP (successful logins/resets are not counted)."""
    if (os.getenv("CMMS_RATE_LIMIT_DISABLED", "") or "").strip() == "1":
        return
    ip = get_client_ip(request)
    bucket_key = f"{scope_name}:ip:{ip}"
    now = _rate_limit_now()
    cutoff = now - AUTH_RATE_LIMIT_WINDOW_SEC

    rds = _get_redis_client()
    if rds is not None:
        r_key = f"cmms:rl:{bucket_key}"
        member = f"{now}:{uuid.uuid4().hex[:8]}"
        pipe = rds.pipeline()
        pipe.zremrangebyscore(r_key, 0, cutoff)
        pipe.zadd(r_key, {member: now})
        pipe.expire(r_key, AUTH_RATE_LIMIT_WINDOW_SEC)
        pipe.execute()
        return

    with _RATE_LIMIT_LOCK:
        hits = [ts for ts in _AUTH_RATE_BUCKETS.get(bucket_key, []) if ts > cutoff]
        hits.append(now)
        _AUTH_RATE_BUCKETS[bucket_key] = hits


@app.get("/api/uat/readiness")
def get_uat_readiness(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    """Executive UAT & Regulatory Compliance readiness check (TC-001 to TC-014, 21 CFR Part 11 / EU GMP)."""
    if user.role not in ("admin", "super_admin", "plant_head", "quality_manager", "auditor", "maintenance_manager"):
        raise HTTPException(403, "Compliance readiness report requires management or audit access.")
    org_q = tenant_scope(select(func.count(m.Organization.id)), m.Organization, user)
    return {
        "status": "ready",
        "standards": ["DIN 31051", "EN 13306", "ISO 55001", "ISO 14224", "ISO 9001", "21 CFR Part 11 / EU GMP"],
        "counts": {
            "organizations": db.scalar(org_q) or 0,
            "sites": db.scalar(tenant_scope(select(func.count(m.Site.id)), m.Site, user)) or 0,
            "assets": db.scalar(tenant_scope(select(func.count(m.Asset.id)), m.Asset, user)) or 0,
            "pm_plans": db.scalar(tenant_scope(select(func.count(m.MaintenancePlan.id)), m.MaintenancePlan, user)) or 0,
            "work_orders": db.scalar(tenant_scope(select(func.count(m.Job.id)), m.Job, user)) or 0,
            "warehouses": db.scalar(tenant_scope(select(func.count(m.Warehouse.id)), m.Warehouse, user)) or 0,
            "iot_sensors": db.scalar(tenant_scope(select(func.count(m.IoTSensor.id)), m.IoTSensor, user)) or 0,
            "vendors": db.scalar(tenant_scope(select(func.count(m.Vendor.id)), m.Vendor, user)) or 0,
            "sops_approved": db.scalar(tenant_scope(select(func.count(m.SOPDocument.id)).where(m.SOPDocument.status == "approved"), m.SOPDocument, user)) or 0,
            "audit_events": db.scalar(tenant_scope(select(func.count(m.AuditLog.id)), m.AuditLog, user)) or 0,
        },
        "controls": {
            "multi_tenant_isolation": True,
            "loto_safety_gate": True,
            "immutable_audit_trail": True,
            "offline_sync_idempotency": True,
            "account_lockout_policy": True,
            "part11_electronic_signatures": bool(get_security_settings_cached(db).get("require_part11_esig", True)),
            "automatic_pm_scheduler": (os.getenv("CMMS_PM_SCHEDULER_DISABLED", "") or "").strip() != "1",
        },
    }

PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
DOCUMENT_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".pdf", ".docx", ".xlsx"}
_INLINE_MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
}


def _check_magic_bytes(ext: str, header: bytes) -> bool:
    if ext in (".jpg", ".jpeg"):
        return header.startswith(b"\xff\xd8\xff")
    if ext == ".png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == ".webp":
        return len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    if ext == ".pdf":
        return header.startswith(b"%PDF")
    if ext in (".docx", ".xlsx"):
        return header.startswith((b"PK\x03\x04", b"PK\x05\x06"))
    return False


def _get_max_upload_bytes() -> int:
    try:
        mb = max(1, int((os.getenv("CMMS_MAX_UPLOAD_MB", "15") or "15").strip()))
    except ValueError as exc:
        logger.warning("Invalid CMMS_MAX_UPLOAD_MB value, defaulting to 15: %s", exc)
        mb = 15
    return mb * 1024 * 1024


def save_validated_upload(file: UploadFile, prefix: str, allowed_exts: set[str]) -> tuple[str, int]:
    """Validate extension, magic bytes, emptiness, and chunked streaming size limit."""
    raw_ext = Path(file.filename or "").suffix.lower()
    if not raw_ext or raw_ext not in allowed_exts:
        logger.warning(
            "event=upload_rejected reason=unsupported_extension ext=%s",
            raw_ext or "none",
            extra={"event": "upload_rejected", "reason": "unsupported_extension"},
        )
        raise HTTPException(
            415,
            f"Unsupported file type '{raw_ext or '(none)'}'. Allowed: {', '.join(sorted(allowed_exts))}.",
        )

    try:
        file.file.seek(0)
    except Exception as exc:
        logger.warning("Upload stream seek(0) failed: %s", exc)

    chunk_size = 64 * 1024
    first_chunk = file.file.read(chunk_size)
    if not first_chunk:
        logger.warning(
            "event=upload_rejected reason=empty_file ext=%s",
            raw_ext,
            extra={"event": "upload_rejected", "reason": "empty_file"},
        )
        raise HTTPException(400, "Uploaded file is empty.")
    if not _check_magic_bytes(raw_ext, first_chunk[:32]):
        logger.warning(
            "event=upload_rejected reason=magic_bytes_mismatch ext=%s",
            raw_ext,
            extra={"event": "upload_rejected", "reason": "magic_bytes_mismatch"},
        )
        raise HTTPException(415, f"File content does not match declared '{raw_ext}' format.")

    max_bytes = _get_max_upload_bytes()
    if len(first_chunk) > max_bytes:
        logger.warning(
            "event=upload_rejected reason=size_exceeded limit_bytes=%s",
            max_bytes,
            extra={"event": "upload_rejected", "reason": "size_exceeded"},
        )
        raise HTTPException(413, f"File too large. Maximum allowed upload size is {max_bytes // (1024 * 1024)} MB.")

    safe_name = f"{prefix}_{uuid.uuid4().hex}{raw_ext}"
    dest = UPLOAD_DIR / safe_name
    total_size = len(first_chunk)
    try:
        with dest.open("wb") as out:
            out.write(first_chunk)
            while True:
                chunk = file.file.read(chunk_size)
                if not chunk:
                    break
                total_size += len(chunk)
                if total_size > max_bytes:
                    out.close()
                    dest.unlink(missing_ok=True)
                    logger.warning(
                        "event=upload_rejected reason=size_exceeded limit_bytes=%s",
                        max_bytes,
                        extra={"event": "upload_rejected", "reason": "size_exceeded"},
                    )
                    raise HTTPException(
                        413,
                        f"File too large. Maximum allowed upload size is {max_bytes // (1024 * 1024)} MB.",
                    )
                out.write(chunk)
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
    except Exception as exc:
        dest.unlink(missing_ok=True)
        logger.exception("Failed saving validated upload")
        raise HTTPException(500, "Failed to save uploaded file.") from exc

    return safe_name, total_size


@app.get("/uploads/{filename}")
def serve_uploaded_file(
    filename: str,
    exp: str | None = Query(default=None),
    sig: str | None = Query(default=None),
):
    """Serve uploaded files only with a valid HMAC-signed expiring URL."""
    if not filename or "/" in filename or "\\" in filename or ".." in filename or "\x00" in filename:
        logger.warning(
            "event=signed_url_rejected reason=invalid_filename",
            extra={"event": "signed_url_rejected", "reason": "invalid_filename"},
        )
        raise HTTPException(403, "Invalid or expired file link.")
    if not verify_file_signature(filename, exp, sig):
        logger.warning(
            "event=signed_url_rejected reason=invalid_or_expired_signature",
            extra={"event": "signed_url_rejected", "reason": "invalid_or_expired_signature"},
        )
        raise HTTPException(403, "Invalid or expired file link.")

    base_dir = UPLOAD_DIR.resolve()
    target = (base_dir / filename).resolve()
    if target.parent != base_dir or not target.is_file():
        raise HTTPException(404, "File not found.")

    ext = target.suffix.lower()
    safe_headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=300",
    }
    inline_mime = _INLINE_MEDIA_TYPES.get(ext)
    if inline_mime:
        safe_headers["Content-Disposition"] = f'inline; filename="{target.name}"'
        return FileResponse(path=target, media_type=inline_mime, headers=safe_headers)

    safe_headers["Content-Disposition"] = f'attachment; filename="{target.name}"'
    return FileResponse(path=target, media_type="application/octet-stream", headers=safe_headers)


def _ping_database() -> None:
    with engine.connect() as conn:
        conn.exec_driver_sql("SELECT 1")


@app.get("/health")
@app.get("/api/health")
def health_check():
    """Unauthenticated health probe, DB connectivity check, and keep-alive heartbeat target."""
    db_status = "connected"
    dialect = engine.dialect.name
    try:
        _ping_database()
    except Exception as exc:
        logger.warning("Health check database ping failed: %s", exc)
        db_status = "error"
    return {
        "status": "ok" if db_status == "connected" else "degraded",
        "service": "Enterprise CMMS",
        "database": db_status,
        "dialect": dialect,
        "timestamp": utcnow().isoformat(),
        "keep_alive_every": "3min",
    }


@app.get("/api/health/ready")
def health_ready():
    """Minimal unauthenticated readiness probe; returns HTTP 503 if DB ping fails."""
    try:
        _ping_database()
        return {"status": "ok"}
    except Exception as exc:
        logger.warning("Readiness database ping failed: %s", exc)
        return JSONResponse(status_code=503, content={"status": "degraded"})


@app.get("/api/admin/system-status")
def admin_system_status(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    """Admin-only operational diagnostics: DB, schema revision, disk, Redis, uptime, 1h counters."""
    if user.role not in ("admin", "super_admin"):
        raise HTTPException(403, "Admin access required.")

    db_ok = True
    try:
        _ping_database()
    except Exception as exc:
        logger.warning("System status DB check failed: %s", exc)
        db_ok = False

    schema_revision = "self-healed"
    try:
        with engine.connect() as conn:
            res = conn.exec_driver_sql("SELECT version_num FROM alembic_version LIMIT 1").scalar()
            if res:
                schema_revision = str(res)
    except Exception as exc:
        logger.warning("Could not read alembic_version table: %s", exc)
        schema_revision = "self-healed"

    uploads_writable = os.access(UPLOAD_DIR, os.W_OK)
    free_disk_mb = 0
    try:
        free_disk_mb = int(shutil.disk_usage(UPLOAD_DIR).free // (1024 * 1024))
    except Exception as exc:
        logger.warning("Failed reading upload disk usage: %s", exc)

    redis_url = (os.getenv("REDIS_URL", "") or "").strip()
    redis_status = "disabled"
    if redis_url:
        try:
            rds = _get_redis_client()
            if rds is not None and rds.ping():
                redis_status = "ok"
            else:
                redis_status = "error"
        except Exception as exc:
            logger.warning("System status Redis ping failed: %s", exc)
            redis_status = "error"

    return {
        "database_ok": db_ok,
        "dialect": engine.dialect.name,
        "schema_revision": schema_revision,
        "uploads_writable": uploads_writable,
        "free_disk_mb": free_disk_mb,
        "disk_warning": free_disk_mb < 500,
        "redis_status": redis_status,
        "app_version": _APP_VERSION,
        "uptime_seconds": round(time.monotonic() - _APP_STARTED_AT, 1),
        "last_hour": get_last_hour_metrics(),
        "pm_scheduler": {
            "enabled": (os.getenv("CMMS_PM_SCHEDULER_DISABLED", "") or "").strip() != "1",
            "interval_seconds": _pm_scheduler_interval_seconds(),
            "last_run_at": _PM_SCHEDULER_STATE.get("last_run_at"),
            "last_checked_plans": int(_PM_SCHEDULER_STATE.get("last_checked_plans", 0) or 0),
            "last_generated_wos": int(_PM_SCHEDULER_STATE.get("last_generated_wos", 0) or 0),
            "last_escalated_pms": int(_PM_SCHEDULER_STATE.get("last_escalated_pms", 0) or 0),
        },
    }


DEFAULT_PAGE_LIMIT = 1000
MAX_PAGE_LIMIT = 5000


def paginate(
    stmt,
    db: Session,
    response: Response,
    limit: int | None = None,
    offset: int | None = None,
    default: int = DEFAULT_PAGE_LIMIT,
    max_limit: int = MAX_PAGE_LIMIT,
    endpoint: str = "",
    unique_results: bool = False,
):
    """Apply LIMIT/OFFSET pagination, expose X-Total-Count, and warn/flag if default-truncated."""
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    caller_passed_limit = limit is not None
    eff_limit = default if limit is None else max(1, min(int(limit), max_limit))
    eff_offset = max(0, int(offset or 0))

    response.headers["X-Total-Count"] = str(total)
    if not caller_passed_limit and total > default:
        response.headers["X-Result-Truncated"] = "true"
        logger.warning(
            "Result truncated for %s: returning first %d of %d rows",
            endpoint or "list_endpoint",
            default,
            total,
            extra={"event": "result_truncated", "endpoint": endpoint, "total": total},
        )

    res = db.scalars(stmt.limit(eff_limit).offset(eff_offset))
    return list(res.unique()) if unique_results else list(res)


# ---------------------------------------------------------------- helpers & auditing
def audit(
    db: Session,
    user: m.User | None,
    action: str,
    entity: str,
    entity_id: int | None,
    detail: str = "",
    before_state: dict | None = None,
    after_state: dict | None = None,
    organization_id: int | None = None,
):
    """Immutable audit logging compliant with ISO 55001 (stores before and after states)."""
    org_id = int(organization_id or (getattr(user, "organization_id", None) if user else None) or 1)
    db.add(
        m.AuditLog(
            organization_id=org_id,
            user_name=user.name if user else "system",
            action=action,
            entity=entity,
            entity_id=entity_id,
            before_state=json.dumps(before_state, default=str) if before_state else "",
            after_state=json.dumps(after_state, default=str) if after_state else "",
            detail=detail,
            at=_db.utcnow(),
        )
    )


def notify(db: Session, user_ids, message: str, link: str = "", organization_id: int | None = None):
    for uid in set(user_ids):
        if uid:
            rec_org = organization_id
            if rec_org is None:
                recip = db.get(m.User, uid)
                rec_org = getattr(recip, "organization_id", None) or 1
            db.add(m.Notification(organization_id=int(rec_org), user_id=uid, message=message, link=link))


def users_with_role(db: Session, *roles, organization_id: int | None = None):
    stmt = select(m.User).where(m.User.role.in_(roles))
    if organization_id is not None:
        stmt = stmt.where(m.User.organization_id == int(organization_id))
    return [u.id for u in db.scalars(stmt)]


def hours_between(a: datetime | None, b: datetime | None) -> float:
    if not a or not b:
        return 0.0
    return max(0.0, round((b - a).total_seconds() / 3600, 2))


def open_job_for(db: Session, asset_id: int, exclude_id: int | None = None):
    q = select(m.Job).where(m.Job.asset_id == asset_id, m.Job.status.in_(OPEN_STATES))
    if exclude_id:
        q = q.where(m.Job.id != exclude_id)
    return db.scalar(q)


def next_wo_number(db: Session, organization_id: int | None = None) -> str:
    """Atomically allocate the next unique WO-YYYY-XXXX (row-locked on Postgres/MySQL, safe on SQLite)."""
    org_id = int(organization_id or 1)
    yr = date.today().year
    seq = db.scalar(
        select(m.WorkOrderSequence)
        .where(
            m.WorkOrderSequence.organization_id == org_id,
            m.WorkOrderSequence.year == yr,
        )
        .with_for_update()
    )
    if not seq:
        existing_max = (db.scalar(select(func.max(m.Job.id))) or 0) if org_id == 1 else 0
        try:
            with db.begin_nested():
                seq = m.WorkOrderSequence(organization_id=org_id, year=yr, last_number=int(existing_max))
                db.add(seq)
                db.flush()
        except IntegrityError:
            pass
        seq = db.scalar(
            select(m.WorkOrderSequence)
            .where(
                m.WorkOrderSequence.organization_id == org_id,
                m.WorkOrderSequence.year == yr,
            )
            .with_for_update()
        )
    prefix = f"WO-{yr}-" if org_id == 1 else f"WO-O{org_id}-{yr}-"
    while True:
        db.execute(
            update(m.WorkOrderSequence)
            .where(m.WorkOrderSequence.id == seq.id)
            .values(last_number=func.coalesce(m.WorkOrderSequence.last_number, 0) + 1)
        )
        db.refresh(seq)
        candidate = f"{prefix}{int(seq.last_number):04d}"
        if not db.scalar(select(m.Job.id).where(m.Job.wo_number == candidate)):
            return candidate


def _insert_job_with_wo_retry(
    db: Session,
    make_job,
    organization_id: int | None = None,
    max_attempts: int = 3,
) -> m.Job:
    """Allocate wo_number and flush a new Job inside a savepoint, retrying up to 3x on wo_number IntegrityError."""
    last_exc: Exception | None = None
    for _ in range(max_attempts):
        wo_num = next_wo_number(db, organization_id)
        job = make_job(wo_num)
        try:
            with db.begin_nested():
                db.add(job)
                db.flush()
            return job
        except IntegrityError as exc:
            last_exc = exc
            err_txt = str(exc).lower()
            if "wo_number" not in err_txt and "unique" not in err_txt:
                raise
            logger.warning("WO number collision on %s, retrying with fresh number: %s", wo_num, exc)
    raise last_exc or RuntimeError("Failed to allocate unique work order number.")


def compute_job_downtime_minutes(job: m.Job) -> float:
    """Compute precise equipment downtime in minutes from breakdown_start_at -> breakdown_end_at or fallback start_time -> end_time."""
    if getattr(job, "breakdown_start_at", None) and getattr(job, "breakdown_end_at", None):
        mins = (job.breakdown_end_at - job.breakdown_start_at).total_seconds() / 60.0
        return round(max(0.0, mins), 1)
    if getattr(job, "downtime_minutes", 0) and job.downtime_minutes > 0:
        return round(float(job.downtime_minutes), 1)
    if job.start_time and job.end_time:
        return round(max(0.0, (job.end_time - job.start_time).total_seconds() / 60.0), 1)
    if getattr(job, "breakdown_start_at", None) and job.status in OPEN_STATES:
        return round(max(0.0, (utcnow() - job.breakdown_start_at).total_seconds() / 60.0), 1)
    return 0.0


def compute_job_downtime_hours(job: m.Job) -> float:
    return round(compute_job_downtime_minutes(job) / 60.0, 2)


_user_name_cache: dict[int, str] = {}


def user_name(db: Session, uid: int | None) -> str:
    if not uid:
        return ""
    if uid in _user_name_cache:
        return _user_name_cache[uid]
    u = db.get(m.User, uid)
    name = u.name if u else ""
    if u:
        _user_name_cache[uid] = name
    return name


def get_user_permissions(u: m.User, db: Session | None = None) -> list[str]:
    if u.role == "super_admin":
        return ["*"]
    if db is not None:
        cr, blocked = resolve_custom_role_for_user(db, u)
        if blocked:
            return []
        if cr is not None:
            perms = set(cr.privileges or [])
            for p in list(perms):
                if p in PRIVILEGE_ALIASES:
                    perms.add(PRIVILEGE_ALIASES[p])
            return sorted(perms)
    if u.role in PERMISSIONS:
        return sorted(PERMISSIONS[u.role])
    return []


def get_user_menu(u: m.User, db: Session | None = None) -> list[str]:
    perms = get_user_permissions(u, db)
    if u.role == "super_admin" or "*" in perms:
        return MENUS.get(u.role, MENUS["admin"])
    if u.role in MENUS and u.role != "admin":
        base = list(MENUS[u.role])
        default_role_perms = PERMISSIONS.get(u.role, set())
        if (
            ("asset.transfer" in perms or "transfer.decide" in perms)
            and ("asset.transfer" not in default_role_perms and "transfer.decide" not in default_role_perms)
            and "transfers" not in base
        ):
            idx = base.index("assets") + 1 if "assets" in base else len(base)
            base.insert(idx, "transfers")
        return base
    menu = ["dashboard"]
    if any(p.startswith("asset.") or p.startswith("transfer.") or p.startswith("bom.") for p in perms):
        menu.append("assets")
    if any(p.startswith("transfer.") for p in perms):
        menu.append("transfers")
    if any(p.startswith("job.") or p.startswith("wo.") or p.startswith("pm.") or p.startswith("bd.") or p.startswith("plan.") or p.startswith("workforce.") for p in perms):
        menu.append("jobs")
    if any(p.startswith("part.") for p in perms):
        menu.append("parts")
    if any(p.startswith("procurement.") or p.startswith("pr.") for p in perms):
        menu.append("procurement")
    if any(p.startswith("report.") or p.startswith("kpi.") or p.startswith("oee.") or p.startswith("downtime.") for p in perms):
        menu.append("reports")
    if any(p.startswith("audit.") for p in perms):
        menu.append("audit")
    if any(p.startswith("calibration.") for p in perms):
        menu.append("calibration")
    if any(p.startswith("doc.") or p.startswith("sop.") for p in perms):
        menu.append("documents")
    if any(p.startswith("user.") for p in perms):
        menu.append("users")
    if u.role == "admin" and "user.manage" in perms:
        menu.append("security")
    return menu


def _can_manage_roles(user: m.User, db: Session) -> bool:
    if user.role == "super_admin":
        return True
    perms = set(get_user_permissions(user, db))
    return "*" in perms or "user.manage" in perms


def user_payload(u: m.User, db: Session | None = None) -> dict:
    from .scopes import get_user_scope_info
    perms = get_user_permissions(u, db)
    menu = get_user_menu(u, db)
    settings = (
        get_security_settings_cached(db)
        if db is not None
        else {"password_expiry_days": 90, "session_timeout_minutes": 30, "max_login_attempts": 5, "lockout_minutes": 30}
    )
    pw_state = compute_password_expiry_state(u, settings, now=_db.utcnow())
    must_reset = bool(getattr(u, "must_reset_password", False))
    scope_info = (
        get_user_scope_info(db, u.id)
        if db is not None and getattr(u, "id", None) is not None
        else {"locations": [], "ordered_site_ids": [], "inactive_plants": []}
    )
    return {
        "id": u.id,
        "name": u.name,
        "full_name": u.full_name or u.name,
        "username": u.username,
        "email": u.email,
        "role": u.role,
        "locations": list(scope_info["locations"]),
        "site_ids": list(scope_info["ordered_site_ids"]),
        "inactive_plants": list(scope_info["inactive_plants"]),
        "site_access_review_required": bool(getattr(u, "site_access_review_required", False)),
        "units": list(u.units or []),
        "departments": list(u.departments or []),
        "status": u.status or "active",
        "contractor_company": u.contractor_company,
        "must_reset_password": must_reset,
        "session_timeout_minutes": int(settings.get("session_timeout_minutes", 30) or 30),
        "password_expiry_days": pw_state["password_expiry_days"],
        "password_days_left": pw_state["password_days_left"],
        "password_expiry_warning": pw_state["password_expiry_warning"],
        "password_expired": bool(pw_state["expired"]),
        "reset_reason": "expired" if pw_state["expired"] else ("temp_password" if must_reset else None),
        "require_part11_esig": bool(settings.get("require_part11_esig", True)),
        "permissions": perms,
        "menu": menu,
    }


def _is_assigned_worker_or_supervisor(db: Session | None, job: m.Job, user: m.User, perms_set: set[str]) -> bool:
    """True when user may start an approved job: assigned worker, contractor, or supervisor."""
    if (
        user.role in ("super_admin", "maintenance_manager", "maintenance_engineer")
        or "*" in perms_set
        or "job.approve" in perms_set
        or "job.decide" in perms_set
    ):
        return True
    if job.assigned_to == user.id or job.contractor_id == user.id:
        return True
    if db is not None:
        return bool(
            db.scalar(
                select(m.WorkOrderAssignment.id)
                .where(m.WorkOrderAssignment.job_id == job.id, m.WorkOrderAssignment.user_id == user.id)
                .limit(1)
            )
        )
    return False


def job_actions(job: m.Job, user: m.User, db: Session | None = None) -> list[str]:
    """State transition actions available to the user based on role and current job status."""
    role = user.role
    perms_set = set(get_user_permissions(user, db))
    acts: list[str] = []

    # Super Admin, uncustomized Admin (*), and Maintenance Manager
    if role == "super_admin" or (role == "admin" and "*" in perms_set) or role == "maintenance_manager":
        if job.status == "created":
            acts += ["send", "plan", "edit", "cancel"]
        elif job.status == "planned":
            acts += ["send", "approve", "reject", "edit", "cancel"]
        elif job.status == "sent_for_approval":
            acts += ["approve", "reject"]
        elif job.status == "approved":
            acts += ["start", "assign"]
        elif job.status == "in_progress":
            acts += ["review", "close"]
        elif job.status == "review":
            acts += ["close", "revise"]
        elif job.status == "rejected":
            acts += ["revise"]
        if "approve" in acts and (job.created_by == user.id or getattr(job, "assigned_by_id", None) == user.id):
            acts = [a for a in acts if a != "approve"]
        return acts

    # Maintenance Engineer
    elif role == "maintenance_engineer":
        if job.status == "created":
            acts += ["plan", "send", "edit"]
        elif job.status == "planned":
            acts += ["send", "edit"]
        elif job.status == "sent_for_approval":
            acts += ["approve", "reject"]
        elif job.status == "approved":
            acts += ["start", "assign"]
        elif job.status == "in_progress":
            acts += ["review", "close"]
        elif job.status == "review":
            acts += ["close", "revise"]
        elif job.status == "rejected":
            acts.append("revise")

    # Technician
    elif role == "technician":
        if job.status == "created":
            acts += ["send", "edit"]
        elif job.status == "approved":
            if _is_assigned_worker_or_supervisor(db, job, user, perms_set):
                acts.append("start")
        elif job.status == "in_progress":
            acts += ["review", "close"]
        elif job.status == "rejected":
            acts.append("revise")

    # Production Manager can report/send breakdown work orders
    elif role == "production_manager":
        if job.status == "created":
            acts += ["send", "edit"]

    # External Contractor: can start approved assigned jobs and submit in-progress work for review
    elif role == "contractor":
        if job.contractor_id == user.id:
            if job.status == "approved":
                acts.append("start")
            elif job.status == "in_progress":
                acts.append("review")

    # Dynamic custom roles and customized Admin with assigned work order privileges
    if not acts and role not in ("super_admin", "maintenance_manager", "maintenance_engineer", "technician", "production_manager", "contractor") and (role != "admin" or "*" not in perms_set):
        job_perm_keys = ("*", "job.work", "job.create", "job.plan", "job.send", "job.approve", "job.decide", "job.start", "job.review", "job.close")
        if any(p in perms_set for p in job_perm_keys):
            if job.status == "created":
                if "job.plan" in perms_set or "job.approve" in perms_set or "job.decide" in perms_set or "*" in perms_set:
                    acts.append("plan")
                if "job.send" in perms_set or "job.create" in perms_set or "*" in perms_set:
                    acts.append("send")
                acts.append("edit")
            elif job.status == "planned":
                if "job.approve" in perms_set or "job.decide" in perms_set or "*" in perms_set:
                    acts += ["approve", "reject"]
                if "job.send" in perms_set or "*" in perms_set:
                    acts.append("send")
                acts.append("edit")
            elif job.status == "sent_for_approval":
                if "job.approve" in perms_set or "job.decide" in perms_set or "*" in perms_set:
                    acts += ["approve", "reject"]
            elif job.status == "approved":
                if ("job.start" in perms_set or "job.work" in perms_set or "*" in perms_set) and _is_assigned_worker_or_supervisor(db, job, user, perms_set):
                    acts.append("start")
                if "job.plan" in perms_set or "job.approve" in perms_set or "job.decide" in perms_set or "*" in perms_set:
                    acts.append("assign")
            elif job.status == "in_progress":
                if "job.work" in perms_set or "job.review" in perms_set or "*" in perms_set:
                    acts.append("review")
                if "job.close" in perms_set or "job.work" in perms_set or "*" in perms_set:
                    acts.append("close")
            elif job.status == "review":
                if "job.close" in perms_set or "job.work" in perms_set or "*" in perms_set:
                    acts.append("close")
                acts.append("revise")
            elif job.status == "rejected":
                acts.append("revise")

    if job.status in ("created", "planned") and (
        job.created_by == user.id or "job.approve" in perms_set or "job.decide" in perms_set or "*" in perms_set or role == "super_admin"
    ):
        if "cancel" not in acts:
            acts.append("cancel")

    if "approve" in acts and (job.created_by == user.id or getattr(job, "assigned_by_id", None) == user.id):
        acts = [a for a in acts if a != "approve"]

    return acts


CLOSED_JOB_PART_STATUSES = ("completed", "closed", "rejected", "cancelled")
_ASCII_WHOLE_INT_RE = re.compile(r"^[+-]?\d+$")


def _parse_whole_int(raw, field_name: str, *, min_value: int | None = None) -> int:
    """Strictly parse a whole integer; rejects booleans, floats, NaN/Inf, strings with decimals, and nulls."""
    if raw is None:
        raise HTTPException(422, f"{field_name} is required and must be a whole number.")
    if isinstance(raw, bool):
        raise HTTPException(422, f"{field_name} must be a whole number, not a boolean.")
    if isinstance(raw, float):
        raise HTTPException(422, f"{field_name} must be a whole number.")
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip()
        if not s or not _ASCII_WHOLE_INT_RE.fullmatch(s):
            raise HTTPException(422, f"{field_name} must be a whole number.")
        val = int(s)
    else:
        raise HTTPException(422, f"{field_name} must be a whole number.")
    if min_value is not None and val < min_value:
        if min_value == 0:
            raise HTTPException(422, f"{field_name} cannot be negative.")
        raise HTTPException(422, f"{field_name} must be at least {min_value}.")
    return val


def _parse_nonneg_float(raw, field_name: str, *, min_value: float = 0.0, allow_min: bool = True) -> float:
    """Strictly parse a finite numeric value >= min_value (or > min_value when allow_min is False)."""
    if raw is None:
        raise HTTPException(422, f"{field_name} is required and must be numeric.")
    if isinstance(raw, bool):
        raise HTTPException(422, f"{field_name} must be numeric, not a boolean.")
    if isinstance(raw, (int, float)):
        val = float(raw)
    elif isinstance(raw, str):
        s = raw.strip()
        if not s:
            raise HTTPException(422, f"{field_name} must be a valid number.")
        try:
            val = float(s)
        except ValueError:
            raise HTTPException(422, f"{field_name} must be a valid number.")
    else:
        raise HTTPException(422, f"{field_name} must be a valid number.")
    if not math.isfinite(val):
        raise HTTPException(422, f"{field_name} must be a finite number.")
    if allow_min:
        if val < min_value:
            raise HTTPException(422, f"{field_name} cannot be negative." if min_value == 0.0 else f"{field_name} must be at least {min_value}.")
    else:
        if val <= min_value:
            raise HTTPException(422, f"{field_name} must be greater than {min_value}.")
    return val


def _assert_job_access(user: m.User, job: m.Job | None) -> m.Job:
    """Enforce org isolation and restrict contractor users to jobs where contractor_id == user.id."""
    assert_same_tenant(user, job)
    if user.role == "contractor" and job.contractor_id != user.id:
        raise HTTPException(404, "Resource not found.")
    return job


def _lock_job_in_tenant(db: Session, job_id: int, user: m.User) -> m.Job:
    """Load and lock a Job row (FOR UPDATE on PostgreSQL) with tenant and contractor isolation checks."""
    job = db.scalar(select(m.Job).where(m.Job.id == job_id).with_for_update())
    return _assert_job_access(user, job)


def _utc_iso(dt: datetime | None) -> str | None:
    """Serialize datetime consistently as UTC ISO-8601 with trailing 'Z'."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.isoformat() + "Z"


def _parse_utc_datetime(raw, field_name: str) -> datetime:
    """Parse an ISO-8601 datetime string into naive UTC; reject invalid types or formats with 422."""
    if raw is None or isinstance(raw, bool) or not isinstance(raw, str):
        raise HTTPException(422, f"{field_name} must be a valid ISO date/time string.")
    txt = raw.strip()
    if not txt:
        raise HTTPException(422, f"{field_name} must be a valid ISO date/time string.")
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, f"{field_name} must be a valid ISO date/time string.")
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _sync_job_lead_assignment(db: Session, job: m.Job) -> int | None:
    """Synchronize Job.assigned_to with remaining designated lead row without promoting helpers."""
    remaining_lead = db.scalar(
        select(m.WorkOrderAssignment)
        .where(
            m.WorkOrderAssignment.job_id == job.id,
            m.WorkOrderAssignment.role_in_job == "lead",
        )
        .order_by(m.WorkOrderAssignment.assigned_at.desc(), m.WorkOrderAssignment.id.desc())
    )
    job.assigned_to = remaining_lead.user_id if remaining_lead else None
    return job.assigned_to


def _job_scope(query, user: m.User):
    """Apply tenant_scope and contractor isolation on a Job query."""
    q = tenant_scope(query, m.Job, user)
    if user.role == "contractor":
        q = q.where(m.Job.contractor_id == user.id)
    return q


def _contractor_own_job_ids(db: Session, user: m.User) -> list[int]:
    """Return job IDs owned by a contractor user within their tenant."""
    return list(db.scalars(_job_scope(select(m.Job.id), user)).all())


def _contractor_allowed_assignee_ids(db: Session, user: m.User) -> set[int]:
    """Return user IDs of the contractor and assignees on the contractor's own jobs."""
    own_jobs = db.scalars(_job_scope(select(m.Job), user)).all()
    allowed: set[int] = {user.id}
    own_job_ids: list[int] = []
    for j in own_jobs:
        own_job_ids.append(j.id)
        if j.assigned_to:
            allowed.add(j.assigned_to)
        if j.contractor_id:
            allowed.add(j.contractor_id)
    if own_job_ids:
        for uid in db.scalars(
            select(m.WorkOrderAssignment.user_id).where(m.WorkOrderAssignment.job_id.in_(own_job_ids))
        ).all():
            if uid:
                allowed.add(uid)
    return allowed


def _require_any_perm(user: m.User, db: Session, *permissions: str) -> None:
    """Imperative permission check matching security.require_any (403 on missing permission)."""
    if user.role == "super_admin":
        return
    perms = set(get_user_permissions(user, db))
    if "*" in perms:
        return
    for perm in permissions:
        if perm in perms:
            return
    raise HTTPException(
        403,
        f"Your role ({user.role}) is not allowed to perform action: {' or '.join(permissions)}.",
    )


def _job_parts_cost(job: m.Job) -> float:
    """Sum qty * unit_cost for active/consumed parts on a work order, excluding recommended and returned parts."""
    return sum(
        float(p.qty or 0) * float(p.unit_cost or 0.0)
        for p in (job.parts or [])
        if (getattr(p, "status", "reserved") or "reserved") not in ("returned", "recommended")
    )


def job_dict(db: Session, job: m.Job, user: m.User) -> dict:
    parts_cost = _job_parts_cost(job)
    labour = job.labour_hours * job.labour_rate
    contractor_fee = job.contractor_invoice_amount or 0.0
    total = parts_cost + labour + contractor_fee

    loto_pending = bool(job.loto_required and not job.loto_signed)
    checklists_data = [
        {
            "id": c.id,
            "step_number": c.step_number,
            "task_description": c.task_description,
            "is_mandatory": c.is_mandatory,
            "is_completed": c.is_completed,
            "completed_by": c.completed_by,
            "completed_at": c.completed_at.isoformat() if c.completed_at else None,
            "notes": c.notes,
        }
        for c in sorted(job.checklists, key=lambda x: x.step_number)
    ]
    all_mandatory_checked = all(c["is_completed"] for c in checklists_data if c["is_mandatory"])

    loto_steps_data = [
        {
            "id": l.id,
            "step_number": l.step_number,
            "hazard_description": l.hazard_description,
            "loto_type": l.loto_type,
            "verified": l.verified,
            "verified_by": l.verified_by,
            "verified_at": l.verified_at.isoformat() if l.verified_at else None,
        }
        for l in sorted(job.loto_steps, key=lambda x: x.step_number)
    ]

    is_contractor = user.role == "contractor"
    assignee_ids = {user.id}
    if job.assigned_to:
        assignee_ids.add(job.assigned_to)
    if job.contractor_id:
        assignee_ids.add(job.contractor_id)
    assignment_rows = db.scalars(
        select(m.WorkOrderAssignment)
        .options(joinedload(m.WorkOrderAssignment.user))
        .where(m.WorkOrderAssignment.job_id == job.id)
        .order_by(m.WorkOrderAssignment.id.asc())
    ).all()
    for a in assignment_rows:
        if a.user_id:
            assignee_ids.add(a.user_id)

    return {
        "id": job.id,
        "wo_number": job.wo_number or f"WO-{job.created_at.year}-{job.id:04d}",
        "type": job.type,
        "din_type": job.din_type,
        "title": job.title,
        "description": job.description,
        "priority": job.priority,
        "status": job.status,
        "asset": {
            "id": job.asset.id,
            "code": job.asset.code,
            "name": job.asset.name,
            "tier": job.asset.tier,
            "criticality": job.asset.criticality,
            "location": job.asset.location.name if job.asset.location else "Plant Area",
        } if job.asset else None,
        "cost_centre": {
            "id": job.cost_centre.id,
            "code": job.cost_centre.code,
            "name": job.cost_centre.name,
        } if job.cost_centre else None,
        "estimated_cost": job.estimated_cost,
        "estimated_hours": job.estimated_hours,
        "labour_hours": job.labour_hours,
        "labour_rate": job.labour_rate,
        "contractor_invoice_amount": job.contractor_invoice_amount,
        "contractor_invoice_ref": job.contractor_invoice_ref,
        "contractor_notes": job.contractor_notes,
        "due_date": job.due_date.isoformat() if job.due_date else None,
        "scheduled_start": _utc_iso(job.scheduled_start),
        "scheduled_end": _utc_iso(job.scheduled_end),
        "overdue": bool(job.due_date and job.status in OPEN_STATES and job.due_date < date.today()),
        # ISO 14224 failure reporting
        "breakdown_reason": job.breakdown_reason,
        "failure_mode": job.failure_mode,
        "failure_cause": job.failure_cause,
        "failure_effect": job.failure_effect,
        "failure_code_id": job.failure_code_id,
        "action_taken": job.action_taken,
        "rejection_reason": job.rejection_reason,
        "warranty": job.warranty_at_creation,
        "sla_breached": job.sla_breached,
        "created_by": "" if is_contractor else user_name(db, job.created_by),
        "created_by_id": None if is_contractor else job.created_by,
        "assigned_to": job.assigned_to,
        "assigned_to_name": user_name(db, job.assigned_to),
        "assigned_by_id": None if is_contractor else getattr(job, "assigned_by_id", None),
        "contractor_id": job.contractor_id,
        "contractor_name": user_name(db, job.contractor_id),
        "created_at": job.created_at.isoformat(),
        "start_time": job.start_time.isoformat() if job.start_time else None,
        "end_time": job.end_time.isoformat() if job.end_time else None,
        "loto_required": job.loto_required,
        "loto_signed": job.loto_signed,
        "loto_signed_by": (job.loto_signed_by if (not is_contractor or job.loto_signed_by == user.name) else ""),
        "loto_signed_at": job.loto_signed_at.isoformat() if job.loto_signed_at else None,
        "loto_pending": loto_pending,
        "loto_steps": loto_steps_data,
        "checklists": checklists_data,
        "all_mandatory_checked": all_mandatory_checked,
        "parts": [
            {
                "id": p.id,
                "part_id": p.part_id,
                "name": p.part.name,
                "sku": p.part.sku,
                "qty": p.qty,
                "unit_cost": p.unit_cost,
                "location_bin": p.part.location_bin,
                "warehouse_id": getattr(p, "warehouse_id", None),
                "warehouse_name": (
                    p.warehouse.name
                    if getattr(p, "warehouse", None)
                    else (
                        "BOM Recommendation"
                        if (getattr(p, "status", "") == "recommended" and not getattr(p, "is_stock_reserved", False))
                        else "Central Maintenance Store"
                    )
                ),
                "status": getattr(p, "status", "reserved") or "reserved",
                "is_stock_reserved": bool(getattr(p, "is_stock_reserved", False)),
                "reserved_qty": int(getattr(p, "reserved_qty", 0) or 0),
                "reserved_stock_id": getattr(p, "reserved_stock_id", None),
                "reservation_source": getattr(p, "reservation_source", "bom_recommended") or "bom_recommended",
            }
            for p in job.parts
        ],
        "photos": [
            {
                "id": p.id,
                "url": signed_file_url(p.filename),
                "note": p.note,
                "at": p.created_at.isoformat(),
            }
            for p in job.photos
        ],
        "parts_cost": round(parts_cost, 2),
        "labour_cost": round(labour, 2),
        "total_cost": round(total, 2),
        "downtime_hours": compute_job_downtime_hours(job),
        "downtime_minutes": compute_job_downtime_minutes(job),
        "downtime_type": getattr(job, "downtime_type", "unplanned") or "unplanned",
        "breakdown_start_at": job.breakdown_start_at.isoformat() if getattr(job, "breakdown_start_at", None) else None,
        "breakdown_end_at": job.breakdown_end_at.isoformat() if getattr(job, "breakdown_end_at", None) else None,
        "root_cause_analysis": getattr(job, "root_cause_analysis", "") or "",
        "corrective_action": getattr(job, "corrective_action", "") or "",
        "preventive_action": getattr(job, "preventive_action", "") or "",
        "production_confirmed_by": "" if is_contractor else (getattr(job, "production_confirmed_by", "") or ""),
        "production_confirmed_at": job.production_confirmed_at.isoformat() if getattr(job, "production_confirmed_at", None) else None,
        "assignments": [
            {
                "id": a.id,
                "job_id": a.job_id,
                "user_id": a.user_id,
                "user_name": a.user.name if a.user else user_name(db, a.user_id),
                "role_in_job": a.role_in_job,
                "shift_id": a.shift_id,
                "assigned_by": "" if is_contractor else a.assigned_by,
                "assigned_at": a.assigned_at.isoformat() if a.assigned_at else None,
                "notes": a.notes,
            }
            for a in assignment_rows
        ],
        "electronic_signatures": [
            {
                "id": es.id,
                "action": es.action,
                "meaning": es.meaning,
                "signer_name": (
                    es.signer_name
                    if (not is_contractor or es.signer_user_id in assignee_ids)
                    else "Internal Verifier"
                ),
                "signer_email": (
                    es.signer_email
                    if (not is_contractor or es.signer_user_id == user.id)
                    else ""
                ),
                "signer_role": es.signer_role,
                "signature_hash": es.signature_hash,
                "notes": es.notes,
                "signed_at": es.signed_at.isoformat() if es.signed_at else None,
            }
            for es in db.scalars(
                select(m.ElectronicSignature)
                .where(m.ElectronicSignature.entity_type == "job", m.ElectronicSignature.entity_id == job.id)
                .order_by(m.ElectronicSignature.signed_at.desc(), m.ElectronicSignature.id.desc())
            ).all()
        ],
        "actions": job_actions(job, user, db),
    }


def _has_asset_details(user: m.User, db: Session) -> bool:
    if user.role == "super_admin":
        return True
    perms = set(get_user_permissions(user, db))
    return "*" in perms or "asset.details" in perms


def asset_summary_dict(a: m.Asset) -> dict:
    """Minimal directory fields returned when caller lacks asset.details."""
    return {
        "id": a.id,
        "code": a.code,
        "name": a.name,
        "tier": a.tier,
        "parent_id": a.parent_id,
        "criticality": a.criticality,
        "status": a.status,
        "is_movable": a.is_movable,
        "requires_calibration": bool(getattr(a, "requires_calibration", True)),
        "location": a.location.name if a.location else "Plant",
        "location_id": a.location_id,
    }


def asset_dict(db: Session, a: m.Asset) -> dict:
    oj = open_job_for(db, a.id)
    doc_count = db.scalar(select(func.count(m.AssetDocument.id)).where(m.AssetDocument.asset_id == a.id)) or 0
    bom_count = db.scalar(select(func.count(m.BOMItem.id)).where(m.BOMItem.asset_id == a.id)) or 0
    reading_count = db.scalar(select(func.count(m.ConditionReading.id)).where(m.ConditionReading.asset_id == a.id)) or 0
    active_contract = db.scalar(select(m.Contract).where(m.Contract.asset_id == a.id, m.Contract.status == "active"))

    return {
        "id": a.id,
        "code": a.code,
        "name": a.name,
        "tier": a.tier,
        "parent_id": a.parent_id,
        "criticality": a.criticality,
        "category": a.category,
        "status": a.status,
        "is_movable": a.is_movable,
        "under_warranty": a.under_warranty,
        "replacement_value": a.replacement_value,
        "purchase_date": a.purchase_date.isoformat() if getattr(a, "purchase_date", None) else None,
        "purchased_from": getattr(a, "purchased_from", "") or "",
        "purchase_cost": getattr(a, "purchase_cost", 0.0) or 0.0,
        "requires_calibration": bool(getattr(a, "requires_calibration", True)),
        "install_date": a.install_date.isoformat() if a.install_date else None,
        "expected_life_years": a.expected_life_years,
        "serial_number": a.serial_number,
        "manufacturer": a.manufacturer,
        "running_hours": a.running_hours,
        "location": a.location.name if a.location else "Plant",
        "location_id": a.location_id,
        "cost_centre_id": a.cost_centre_id,
        "cost_centre": a.cost_centre.code if a.cost_centre else None,
        "utility_type": a.utility_type,
        "oee_performance_pct": getattr(a, "oee_performance_pct", None),
        "oee_quality_pct": getattr(a, "oee_quality_pct", None),
        "open_job_id": oj.id if oj else None,
        "open_job_status": oj.status if oj else None,
        "open_job_priority": oj.priority if oj else None,
        "doc_count": doc_count,
        "bom_count": bom_count,
        "reading_count": reading_count,
        "contract": {
            "vendor": active_contract.vendor_name,
            "type": active_contract.contract_type,
            "sla_hours": active_contract.sla_response_hours,
            "end_date": active_contract.end_date.isoformat(),
        } if active_contract else None,
    }


# ---------------------------------------------------------------- AUTHENTICATION
class LoginIn(BaseModel):
    email: str
    password: str


@app.post("/api/login")
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    _check_ip_rate_limit("login", request)
    now = _db.utcnow()
    req_email = body.email.strip().lower()
    user = db.scalar(select(m.User).where(func.lower(m.User.email) == req_email))
    env_mode = (os.getenv("CMMS_ENV", CMMS_ENV) or "development").strip().lower()
    if env_mode != "production" and not user and req_email in ("super@cmms.test", "superadmin@cmms.test"):
        user = db.scalar(select(m.User).where(func.lower(m.User.email).in_(["superadmin@cmms.test", "super@cmms.test"])))

    if user and user.locked_until and user.locked_until > now:
        _record_ip_failure("login", request)
        if (user.locked_until - now) > timedelta(days=3650):
            raise HTTPException(
                423,
                "Maximum login attempts reached. Account locked until an administrator unlocks it. Please contact your system administrator to reset your password.",
            )
        raise HTTPException(
            423,
            f"Maximum login attempts reached. Account locked until {user.locked_until.strftime('%Y-%m-%d %H:%M UTC')}. Please try again later or contact your system administrator to reset your password.",
        )

    pw_ok = False
    if user:
        pw_ok = verify_password(body.password, user.password_hash)

    if not user or not pw_ok:
        _record_ip_failure("login", request)
        record_failed_login()
        email_hash = hashlib.sha256(req_email.encode("utf-8")).hexdigest()[:8]
        if user:
            user.failed_logins += 1
            sec_data = get_security_settings_cached(db)
            max_attempts = int(sec_data.get("max_login_attempts", MAX_FAILED_LOGINS))
            lockout_mins = int(sec_data.get("lockout_minutes", 30))
            if max_attempts > 0 and user.failed_logins >= max_attempts:
                user.failed_logins = 0
                if lockout_mins == 0:
                    user.locked_until = now + timedelta(days=36500)
                    msg_423 = "Maximum login attempts reached. Account locked until an administrator unlocks it. Please contact your system administrator to reset your password."
                else:
                    unlock_at = now + timedelta(minutes=lockout_mins)
                    user.locked_until = unlock_at
                    msg_423 = f"Maximum login attempts reached. Account locked until {unlock_at.strftime('%Y-%m-%d %H:%M UTC')}. Please try again later or contact your system administrator to reset your password."
                logger.warning(
                    "event=account_locked user_id=%s email_hash=%s",
                    user.id,
                    email_hash,
                    extra={"event": "account_locked", "email_hash": email_hash},
                )
                audit(db, user, "login_locked", "user", user.id, f"Account locked after {max_attempts} wrong attempts for {user.email}")
                db.commit()
                raise HTTPException(423, msg_423)
            logger.warning(
                "event=login_failed user_id=%s email_hash=%s",
                user.id,
                email_hash,
                extra={"event": "login_failed", "email_hash": email_hash},
            )
            audit(db, user, "login_failed", "user", user.id, f"Wrong password attempt for {user.email}")
            db.commit()
        else:
            logger.warning(
                "event=login_failed email_hash=%s",
                email_hash,
                extra={"event": "login_failed", "email_hash": email_hash},
            )
        raise HTTPException(401, "The email address or password you entered is not correct. Please check your credentials and try again.")

    if user.status == "inactive":
        _record_ip_failure("login", request)
        raise HTTPException(403, "Your account has been deactivated. Please contact your system administrator.")

    user.failed_logins = 0
    user.locked_until = None
    user.last_activity_at = now
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
    sec_data = get_security_settings_cached(db)
    pw_state = compute_password_expiry_state(user, sec_data, now=now)
    if pw_state["expired"]:
        user.must_reset_password = True
        logger.warning(
            "event=password_expired user_id=%s expiry_days=%s",
            user.id,
            pw_state["password_expiry_days"],
            extra={"event": "password_expired"},
        )
        audit(db, user, "password_expired", "user", user.id, f"Password expired after {pw_state['password_expiry_days']} days for {user.email}")
    audit(db, user, "login", "user", user.id, f"User {user.name} ({user.role}) logged in")
    db.commit()

    u_payload = user_payload(user, db)
    resp = {
        "token": make_token(user),
        "user": u_payload,
        "session_timeout_minutes": u_payload["session_timeout_minutes"],
        "password_days_left": u_payload["password_days_left"],
        "password_expiry_warning": u_payload["password_expiry_warning"],
    }
    if pw_state["expired"] or getattr(user, "must_reset_password", False):
        resp["password_expired"] = bool(pw_state["expired"])
        resp["password_expiry_days"] = pw_state["password_expiry_days"]
        resp["password_days_left"] = 0 if pw_state["expired"] else pw_state["password_days_left"]
        resp["reason"] = "expired" if pw_state["expired"] else "temp_password"
    return resp


class SelfPasswordResetIn(BaseModel):
    new_password: str
    current_password: str | None = None


@app.post("/api/auth/reset-password")
def self_reset_password(
    body: SelfPasswordResetIn,
    request: Request,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    _check_ip_rate_limit("reset_password", request)
    now = _db.utcnow()
    if not getattr(user, "must_reset_password", False):
        if not body.current_password or not verify_password(body.current_password, user.password_hash):
            _record_ip_failure("reset_password", request)
            raise HTTPException(400, "Current password is incorrect.")
    elif body.current_password is not None:
        if not verify_password(body.current_password, user.password_hash):
            _record_ip_failure("reset_password", request)
            raise HTTPException(400, "Current password is incorrect.")

    try:
        new_pw = validate_new_password_strength(body.new_password)
        check_password_reuse(db, user, new_pw)
    except HTTPException:
        _record_ip_failure("reset_password", request)
        raise

    push_password_history(db, user.id, user.password_hash)
    user.password_hash = hash_password(new_pw)
    user.password_changed_at = now
    user.last_activity_at = now
    user.must_reset_password = False
    user.failed_logins = 0
    user.locked_until = None
    audit(db, user, "password_reset_self", "user", user.id, f"User {user.email} completed required password reset")
    db.commit()
    db.refresh(user)
    return {"message": "Password reset successfully.", "user": user_payload(user, db)}


@app.post("/api/session/ping")
def session_ping(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    now = _db.utcnow()
    user.last_activity_at = now
    db.commit()
    sec_data = get_security_settings_cached(db)
    return {
        "ok": True,
        "session_timeout_minutes": int(sec_data.get("session_timeout_minutes", 30) or 30),
        "last_activity_at": now.isoformat(),
    }


@app.post("/api/auth/sso/callback")
def sso_callback(payload: dict, db: Session = Depends(get_db)):
    """SSO hook for OIDC/SAML token claims."""
    now = _db.utcnow()
    claims = verify_sso_identity(payload)
    user = db.scalar(select(m.User).where(func.lower(m.User.email) == claims["email"].lower()))
    if not user:
        user = m.User(
            name=claims["name"],
            email=claims["email"],
            password_hash=hash_password(uuid.uuid4().hex),
            role=claims["role"],
            organization_id=1,
            password_changed_at=now,
            last_activity_at=now,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    else:
        user.last_activity_at = now
    audit(db, user, "sso_login", "user", user.id, f"SSO authenticated via {claims.get('provider', 'OIDC')}")
    db.commit()
    u_payload = user_payload(user, db)
    return {
        "token": make_token(user),
        "user": u_payload,
        "session_timeout_minutes": u_payload["session_timeout_minutes"],
        "password_days_left": u_payload["password_days_left"],
        "password_expiry_warning": u_payload["password_expiry_warning"],
    }


@app.get("/api/me")
def me(user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    return user_payload(user, db)


@app.get("/api/users")
def list_users(
    response: Response,
    q: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    stmt = tenant_scope(select(m.User), m.User, user).order_by(m.User.name, m.User.id)
    ql = q.strip().lower()
    if ql:
        like = f"%{ql}%"
        stmt = stmt.where(
            or_(
                func.lower(m.User.name).like(like),
                func.lower(m.User.full_name).like(like),
                func.lower(m.User.email).like(like),
            )
        )
    if user.role == "contractor":
        allowed_uids = _contractor_allowed_assignee_ids(db, user)
        stmt = stmt.where(m.User.id.in_(allowed_uids))
        rows = paginate(stmt, db, response, limit, offset, endpoint="/api/users")
        return [
            {
                "id": u.id,
                "name": u.name,
                "role": u.role,
            }
            for u in rows
        ]
    rows = paginate(stmt, db, response, limit, offset, endpoint="/api/users")
    user_perms = set(get_user_permissions(user, db))
    can_view_full = user.role == "super_admin" or "*" in user_perms or "user.view" in user_perms
    if can_view_full:
        from .scopes import load_user_scopes_map
        scopes_map = load_user_scopes_map(db, [u.id for u in rows])
        return [
            {
                "id": u.id,
                "name": u.name,
                "role": u.role,
                "email": u.email,
                "contractor_company": u.contractor_company,
                "locations": list(scopes_map[u.id]["locations"]),
                "site_ids": list(scopes_map[u.id]["ordered_site_ids"]),
                "inactive_plants": list(scopes_map[u.id]["inactive_plants"]),
            }
            for u in rows
        ]
    return [
        {
            "id": u.id,
            "name": u.name,
            "role": u.role,
        }
        for u in rows
    ]


# ---------------------------------------------------------------- ASSET HIERARCHY (Tree Structure)
@app.get("/api/hierarchy")
def get_hierarchy_tree(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    """
    Returns full asset tree structure (Site -> Location -> System -> Asset -> Component)
    compliant with DIN 31051 and ISO 55001.
    """
    stmt = tenant_scope(select(m.Asset), m.Asset, user).order_by(m.Asset.tier, m.Asset.name)
    all_nodes = db.scalars(stmt).all()
    nodes_by_id = {}
    for a in all_nodes:
        nodes_by_id[a.id] = {**asset_dict(db, a), "children": []}

    roots = []
    for a in all_nodes:
        if a.parent_id and a.parent_id in nodes_by_id:
            nodes_by_id[a.parent_id]["children"].append(nodes_by_id[a.id])
        else:
            roots.append(nodes_by_id[a.id])
    return roots


class NodeIn(BaseModel):
    name: str
    tier: str = "asset"  # site | location | system | asset | component
    parent_id: int | None = None
    criticality: str = "B"
    category: str = ""
    replacement_value: float = 0.0
    install_date: date | None = None
    expected_life_years: int = 10
    serial_number: str = ""
    manufacturer: str = ""
    is_movable: bool = False
    under_warranty: bool = False
    location_id: int | None = None
    cost_centre_id: int | None = None


@app.post("/api/hierarchy/nodes", status_code=201)
def create_node(body: NodeIn, db: Session = Depends(get_db), user: m.User = Depends(require("asset.create"))):
    if not body.name.strip():
        raise HTTPException(422, "Please enter node name.")
    prefix_map = {"site": "SITE", "location": "LOC", "system": "SYS", "asset": "AST", "component": "CMP"}
    prefix = prefix_map.get(body.tier, "AST")
    n = (db.scalar(select(func.max(m.Asset.id))) or 0) + 1
    code = f"{prefix}-{n:04d}"

    parent = load_in_tenant(db, m.Asset, body.parent_id, user, allow_none=True) if body.parent_id else None
    loc = load_in_tenant(db, m.Location, body.location_id, user)
    if not _location_allowed_for_user(loc, user, db=db):
        raise HTTPException(403, f"You are not assigned to register assets at '{loc.name}'.") if body.location_id else None
    if not loc and parent:
        loc = db.get(m.Location, parent.location_id)
    if not loc:
        loc = db.scalar(tenant_scope(select(m.Location), m.Location, user))
    if not loc:
        raise HTTPException(422, "Please choose a location.")
    cc = load_in_tenant(db, m.CostCentre, body.cost_centre_id, user, allow_none=True) if body.cost_centre_id else None
    org_id = resolve_create_org(user, parent_org_id=(parent.organization_id if parent else loc.organization_id))
    site_id = resolve_create_site(user, parent_site_id=(parent.site_id if parent else loc.site_id))

    node = m.Asset(
        code=code,
        name=body.name.strip(),
        tier=body.tier,
        parent_id=parent.id if parent else None,
        criticality=body.criticality,
        category=body.category,
        replacement_value=body.replacement_value,
        install_date=body.install_date,
        expected_life_years=body.expected_life_years,
        serial_number=body.serial_number,
        manufacturer=body.manufacturer,
        is_movable=body.is_movable,
        under_warranty=body.under_warranty,
        location_id=loc.id,
        site_id=site_id,
        organization_id=org_id,
        cost_centre_id=cc.id if cc else None,
    )
    db.add(node)
    db.flush()
    db.add(m.LocationHistory(organization_id=org_id, site_id=site_id, asset_id=node.id, from_location="", to_location=loc.name))
    audit(db, user, "create_node", "asset_node", node.id, f"Created {node.tier} node: {node.code} {node.name}", organization_id=org_id)
    db.commit()
    db.refresh(node)
    return asset_dict(db, node)


# ---------------------------------------------------------------- MULTI-TENANT ORGANIZATIONS & SITES (Domain A)
class OrganizationCreateIn(BaseModel):
    name: str
    code: str
    domain: str = ""
    tax_id: str = ""
    is_active: bool = True


class OrganizationUpdateIn(BaseModel):
    name: str | None = None
    code: str | None = None
    domain: str | None = None
    tax_id: str | None = None
    is_active: bool | None = None


class SiteCreateIn(BaseModel):
    organization_id: int = 1
    code: str
    name: str
    city: str = ""
    country: str = "Germany"
    address: str = ""
    timezone: str = "Europe/Berlin"
    is_active: bool = True


class SiteUpdateIn(BaseModel):
    organization_id: int | None = None
    code: str | None = None
    name: str | None = None
    city: str | None = None
    country: str | None = None
    address: str | None = None
    timezone: str | None = None
    is_active: bool | None = None


@app.get("/api/organizations")
def list_organizations(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    orgs = db.scalars(tenant_scope(select(m.Organization), m.Organization, user).order_by(m.Organization.name)).all()
    out = []
    for o in orgs:
        out.append({
            "id": o.id,
            "code": o.code,
            "name": o.name,
            "domain": o.domain,
            "tax_id": o.tax_id,
            "is_active": o.is_active,
            "sites_count": len(o.sites),
            "created_at": o.created_at.isoformat() if o.created_at else None,
        })
    return out


@app.post("/api/organizations", status_code=201)
def create_organization(body: OrganizationCreateIn, db: Session = Depends(get_db), user: m.User = Depends(require("user.manage"))):
    clean_code = body.code.strip().upper()
    existing = db.scalar(select(m.Organization).where(m.Organization.code == clean_code))
    if existing:
        raise HTTPException(409, f"Organization with code '{clean_code}' already exists.")
    org = m.Organization(
        code=clean_code,
        name=body.name.strip(),
        domain=body.domain.strip(),
        tax_id=body.tax_id.strip(),
        is_active=body.is_active,
    )
    db.add(org)
    try:
        db.flush()
        audit(db, user, "create_organization", "organization", org.id, f"Created organization {org.name} ({org.code})", organization_id=org.id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(org)
    return {"id": org.id, "code": org.code, "name": org.name, "domain": org.domain, "is_active": org.is_active}


@app.get("/api/organizations/{org_id}")
def get_organization(org_id: int, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    org = load_in_tenant(db, m.Organization, org_id, user)
    return {
        "id": org.id,
        "code": org.code,
        "name": org.name,
        "domain": org.domain,
        "tax_id": org.tax_id,
        "is_active": org.is_active,
        "created_at": org.created_at.isoformat() if org.created_at else None,
        "sites": [
            {
                "id": s.id,
                "code": s.code,
                "name": s.name,
                "city": s.city,
                "country": s.country,
                "timezone": s.timezone,
                "is_active": s.is_active,
            }
            for s in org.sites
        ],
    }


@app.put("/api/organizations/{org_id}")
def update_organization(org_id: int, body: OrganizationUpdateIn, db: Session = Depends(get_db), user: m.User = Depends(require("user.manage"))):
    org = load_in_tenant(db, m.Organization, org_id, user)
    if body.name is not None:
        org.name = body.name.strip()
    if body.code is not None:
        org.code = body.code.strip().upper()
    if body.domain is not None:
        org.domain = body.domain.strip()
    if body.tax_id is not None:
        org.tax_id = body.tax_id.strip()
    if body.is_active is not None:
        org.is_active = body.is_active
    try:
        audit(db, user, "update_organization", "organization", org.id, f"Updated organization {org.name}", organization_id=org.id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"message": "Organization updated successfully."}


@app.get("/api/sites")
def list_sites(organization_id: int | None = None, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    stmt = tenant_scope(select(m.Site).options(joinedload(m.Site.organization)), m.Site, user).order_by(m.Site.code)
    if organization_id and is_admin_user(user):
        stmt = stmt.where(m.Site.organization_id == organization_id)
    sites = db.scalars(stmt).all()
    return [
        {
            "id": s.id,
            "organization_id": s.organization_id,
            "organization_name": s.organization.name if s.organization else "Default",
            "code": s.code,
            "name": s.name,
            "city": s.city,
            "country": s.country,
            "address": s.address,
            "timezone": s.timezone,
            "is_active": s.is_active,
            "created_at": s.created_at.isoformat() if s.created_at else None,
        }
        for s in sites
    ]


@app.post("/api/sites", status_code=201)
def create_site(body: SiteCreateIn, db: Session = Depends(get_db), user: m.User = Depends(require("user.manage"))):
    clean_code = body.code.strip().upper()
    existing = db.scalar(select(m.Site).where(m.Site.code == clean_code))
    if existing:
        raise HTTPException(409, f"Site with code '{clean_code}' already exists.")

    org_id = resolve_create_org(user, body.organization_id)
    if is_admin_user(user) and body.organization_id and not db.get(m.Organization, org_id):
        raise HTTPException(404, "Organization not found.")

    site = m.Site(
        organization_id=org_id,
        code=clean_code,
        name=body.name.strip(),
        city=body.city.strip(),
        country=body.country.strip(),
        address=body.address.strip(),
        timezone=body.timezone.strip(),
        is_active=body.is_active,
    )
    db.add(site)
    db.flush()

    loc_existing = db.scalar(select(m.Location).where(m.Location.name == site.name))
    if not loc_existing:
        db.add(m.Location(name=site.name, organization_id=org_id, site_id=site.id))

    try:
        audit(db, user, "create_site", "site", site.id, f"Created manufacturing site {site.name} ({site.code})", organization_id=site.organization_id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(site)
    return {
        "id": site.id,
        "organization_id": site.organization_id,
        "code": site.code,
        "name": site.name,
        "city": site.city,
        "country": site.country,
        "timezone": site.timezone,
        "is_active": site.is_active,
    }


@app.get("/api/sites/{site_id}")
def get_site(site_id: int, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    site = load_in_tenant(db, m.Site, site_id, user)
    return {
        "id": site.id,
        "organization_id": site.organization_id,
        "code": site.code,
        "name": site.name,
        "city": site.city,
        "country": site.country,
        "address": site.address,
        "timezone": site.timezone,
        "is_active": site.is_active,
    }


@app.put("/api/sites/{site_id}")
def update_site(site_id: int, body: SiteUpdateIn, db: Session = Depends(get_db), user: m.User = Depends(require("user.manage"))):
    from .scopes import invalidate_scope_cache
    site = load_in_tenant(db, m.Site, site_id, user)
    old_name = site.name
    mirror_loc = db.scalar(
        select(m.Location).where(
            m.Location.organization_id == site.organization_id,
            m.Location.site_id == site.id,
            func.lower(m.Location.name) == (old_name or "").strip().lower(),
        )
    )
    if body.name is not None:
        clean_name = body.name.strip()
        if not clean_name:
            raise HTTPException(422, "Site name cannot be empty.")
        if clean_name.casefold() != (old_name or "").strip().casefold():
            dup_site = db.scalar(
                select(m.Site).where(
                    m.Site.organization_id == site.organization_id,
                    m.Site.id != site.id,
                    func.lower(m.Site.name) == clean_name.casefold(),
                )
            )
            if dup_site:
                raise HTTPException(409, "A plant with this name already exists")
            dup_loc_stmt = select(m.Location).where(
                m.Location.organization_id == site.organization_id,
                func.lower(m.Location.name) == clean_name.casefold(),
            )
            if mirror_loc is not None:
                dup_loc_stmt = dup_loc_stmt.where(m.Location.id != mirror_loc.id)
            if db.scalar(dup_loc_stmt):
                raise HTTPException(409, "A plant with this name already exists")
        site.name = clean_name
        if mirror_loc is not None:
            mirror_loc.name = clean_name
    if body.code is not None:
        site.code = body.code.strip().upper()
    if body.city is not None:
        site.city = body.city.strip()
    if body.country is not None:
        site.country = body.country.strip()
    if body.address is not None:
        site.address = body.address.strip()
    if body.timezone is not None:
        site.timezone = body.timezone.strip()
    deactivated = body.is_active is False
    if body.is_active is not None:
        site.is_active = body.is_active

    assigned_user_count = int(
        db.scalar(
            select(func.count(func.distinct(m.UserAccessScope.user_id))).where(m.UserAccessScope.site_id == site.id)
        )
        or 0
    )
    audit_detail = f"Updated manufacturing site {site.name}"
    if deactivated or not bool(site.is_active):
        audit_detail += f" (inactive; assigned_user_count={assigned_user_count})"
    try:
        audit(db, user, "update_site", "site", site.id, audit_detail, organization_id=site.organization_id)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "A plant with this name already exists")
    except Exception:
        db.rollback()
        raise
    invalidate_scope_cache(db)
    resp = {"message": "Site updated successfully."}
    if body.is_active is not None or not bool(site.is_active):
        resp["assigned_user_count"] = assigned_user_count
    return resp


# ---------------------------------------------------------------- ASSETS (Flat / Search & Backward Compatibility)
def _location_allowed_for_user(
    loc: m.Location,
    user: m.User,
    site_name: str | None = None,
    db: Session | None = None,
    user_scopes: dict | None = None,
) -> bool:
    """Authorize loc from user_access_scopes (no name-based matching on users.locations)."""
    if is_admin_user(user):
        return True
    if user_scopes is None:
        if db is None:
            return False
        from .scopes import get_user_scope_info
        user_scopes = get_user_scope_info(db, user.id)
    site_ids = user_scopes["site_ids"]
    location_ids = user_scopes["location_ids"]
    if not site_ids and not location_ids:
        return not bool(getattr(user, "site_access_review_required", False))
    if loc.id in location_ids:
        return True
    if getattr(loc, "site_id", None) in site_ids:
        loc_name = (loc.name or "").strip().lower()
        return loc_name != "workshop"
    return False


@app.get("/api/locations")
def list_locations(
    assigned_only: bool = False,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    stmt = tenant_scope(select(m.Location), m.Location, user).order_by(m.Location.name)
    locs = db.scalars(stmt).all()
    site_ids = {l.site_id for l in locs if getattr(l, "site_id", None)}
    site_map = (
        {s.id: s.name for s in db.scalars(select(m.Site).where(m.Site.id.in_(site_ids)))}
        if site_ids
        else {}
    )
    if assigned_only:
        from .scopes import get_user_scope_info
        user_scopes = None if is_admin_user(user) else get_user_scope_info(db, user.id)
        locs = [l for l in locs if _location_allowed_for_user(l, user, db=db, user_scopes=user_scopes)]
    return [
        {
            "id": l.id,
            "name": l.name,
            "site_id": l.site_id,
            "site_name": site_map.get(l.site_id),
        }
        for l in locs
    ]


@app.get("/api/assets")
def list_assets(
    response: Response,
    q: str = "",
    tier: str = "",
    utility_type: str = "",
    requires_calibration: bool | None = None,
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    stmt = tenant_scope(
        select(m.Asset).options(joinedload(m.Asset.location), joinedload(m.Asset.cost_centre)),
        m.Asset,
        user,
    ).order_by(m.Asset.code, m.Asset.id)
    if tier:
        stmt = stmt.where(m.Asset.tier == tier)
    if requires_calibration is True:
        stmt = stmt.where(m.Asset.requires_calibration.is_(True))
    elif requires_calibration is False:
        stmt = stmt.where(m.Asset.requires_calibration.is_(False))
    can_details = _has_asset_details(user, db)
    if utility_type and can_details:
        if utility_type == "other":
            stmt = stmt.where(
                m.Asset.utility_type.isnot(None),
                m.Asset.utility_type != "",
                m.Asset.utility_type.notin_(("compressor", "boiler", "chiller", "generator")),
            )
        else:
            stmt = stmt.where(m.Asset.utility_type == utility_type)
    if q:
        like = f"%{q.lower()}%"
        if can_details:
            stmt = stmt.where(
                or_(
                    func.lower(m.Asset.name).like(like),
                    func.lower(m.Asset.code).like(like),
                    func.lower(m.Asset.category).like(like),
                    func.lower(m.Asset.purchased_from).like(like),
                    func.lower(m.Asset.utility_type).like(like),
                )
            )
        else:
            stmt = stmt.where(
                or_(
                    func.lower(m.Asset.name).like(like),
                    func.lower(m.Asset.code).like(like),
                )
            )
    rows = paginate(stmt, db, response, limit, offset, endpoint="/api/assets", unique_results=True)
    if can_details:
        return [asset_dict(db, a) for a in rows]
    return [asset_summary_dict(a) for a in rows]


def _next_unused_asset_code(db: Session) -> str:
    """Return the lowest sequential AST-XXXX code >= max(id, existing AST-N) + 1 that does not exist."""
    max_id = db.scalar(select(func.max(m.Asset.id))) or 0
    max_num = int(max_id)
    for existing_code in db.scalars(select(m.Asset.code)).all():
        m_code = re.match(r"^AST-(\d+)$", (existing_code or "").strip().upper())
        if m_code:
            max_num = max(max_num, int(m_code.group(1)))
    n = max_num + 1
    while db.scalar(select(m.Asset.id).where(m.Asset.code == f"AST-{n:04d}")) is not None:
        n += 1
    return f"AST-{n:04d}"


@app.get("/api/assets/next-code")
def get_next_asset_code(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    require_tenant_org_id(user)
    return {"code": _next_unused_asset_code(db)}


class AssetIn(BaseModel):
    name: str
    category: str = ""
    is_movable: bool = False
    under_warranty: bool = False
    replacement_value: float = 0
    purchase_date: date | None = None
    purchased_from: str = ""
    purchase_cost: float = 0.0
    requires_calibration: bool = True
    location_id: int
    tier: str = "asset"
    criticality: str = "B"
    parent_id: int | None = None
    utility_type: str | None = None
    oee_performance_pct: float | None = None
    oee_quality_pct: float | None = None


class AssetUpdateIn(BaseModel):
    name: str | None = None
    category: str | None = None
    is_movable: bool | None = None
    under_warranty: bool | None = None
    replacement_value: float | None = None
    purchase_date: date | None = None
    purchased_from: str | None = None
    purchase_cost: float | None = None
    requires_calibration: bool | None = None
    location_id: int | None = None
    criticality: str | None = None
    utility_type: str | None = None
    oee_performance_pct: float | None = None
    oee_quality_pct: float | None = None


def _validate_optional_pct(val: float | None, label: str) -> float | None:
    if val is None:
        return None
    try:
        num_val = float(val)
    except (TypeError, ValueError):
        raise HTTPException(422, f"{label} must be a valid percentage between 0 and 100.")
    if num_val < 0.0 or num_val > 100.0:
        raise HTTPException(422, f"{label} must be between 0 and 100.")
    return round(num_val, 2)


@app.post("/api/assets", status_code=201)
def create_asset(body: AssetIn, db: Session = Depends(get_db), user: m.User = Depends(require("asset.create"))):
    if not body.name.strip():
        raise HTTPException(422, "Please enter the asset name.")
    loc = load_in_tenant(db, m.Location, body.location_id, user)
    if not _location_allowed_for_user(loc, user, db=db):
        raise HTTPException(403, f"You are not assigned to register assets at '{loc.name}'.")
    parent = load_in_tenant(db, m.Asset, body.parent_id, user) if body.parent_id else None
    org_id = resolve_create_org(user, parent_org_id=(parent.organization_id if parent else loc.organization_id))
    site_id = resolve_create_site(user, parent_site_id=(parent.site_id if parent else loc.site_id))
    clean_vendor = body.purchased_from.strip()
    clean_utility = body.utility_type.strip() if body.utility_type else None
    perf_pct = _validate_optional_pct(body.oee_performance_pct, "OEE Performance %")
    qual_pct = _validate_optional_pct(body.oee_quality_pct, "OEE Quality %")
    asset = m.Asset(
        code=_next_unused_asset_code(db),
        name=body.name.strip(),
        category=body.category,
        is_movable=body.is_movable,
        under_warranty=body.under_warranty,
        replacement_value=body.replacement_value,
        purchase_date=body.purchase_date,
        purchased_from=clean_vendor,
        purchase_cost=max(0.0, float(body.purchase_cost or 0.0)),
        requires_calibration=bool(body.requires_calibration),
        install_date=body.purchase_date,
        manufacturer=clean_vendor,
        location_id=loc.id,
        site_id=site_id,
        organization_id=org_id,
        tier=body.tier,
        criticality=body.criticality,
        parent_id=parent.id if parent else None,
        utility_type=clean_utility or None,
        oee_performance_pct=perf_pct,
        oee_quality_pct=qual_pct,
    )
    db.add(asset)
    db.flush()
    db.add(m.LocationHistory(organization_id=org_id, site_id=site_id, asset_id=asset.id, from_location="", to_location=loc.name))
    audit(db, user, "create", "asset", asset.id, f"{asset.code} {asset.name} at {loc.name}", organization_id=org_id)
    db.commit()
    db.refresh(asset)
    return asset_dict(db, asset)


@app.put("/api/assets/{asset_id}")
def update_asset(
    asset_id: int,
    body: AssetUpdateIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("asset.edit")),
):
    asset = db.scalar(select(m.Asset).where(m.Asset.id == asset_id).with_for_update())
    assert_same_tenant(user, asset)
    if body.name is not None:
        clean_name = body.name.strip()
        if not clean_name:
            raise HTTPException(422, "Please enter the asset name.")
        asset.name = clean_name
    if body.category is not None:
        asset.category = body.category.strip()
    if body.is_movable is not None:
        asset.is_movable = bool(body.is_movable)
    if body.under_warranty is not None:
        asset.under_warranty = bool(body.under_warranty)
    if body.replacement_value is not None:
        asset.replacement_value = max(0.0, float(body.replacement_value or 0.0))
    if "purchase_date" in body.model_fields_set:
        asset.purchase_date = body.purchase_date
    if body.purchased_from is not None:
        asset.purchased_from = body.purchased_from.strip()
        asset.manufacturer = asset.purchased_from
    if body.purchase_cost is not None:
        asset.purchase_cost = max(0.0, float(body.purchase_cost or 0.0))
    if body.requires_calibration is not None:
        asset.requires_calibration = bool(body.requires_calibration)
    if body.location_id is not None and int(body.location_id) != int(asset.location_id or 0):
        raise HTTPException(409, "Use Transfer to move an asset. Location changes need approval.")
    if body.criticality is not None:
        asset.criticality = body.criticality
    if "utility_type" in body.model_fields_set:
        clean_utility = body.utility_type.strip() if body.utility_type else None
        asset.utility_type = clean_utility or None
    if "oee_performance_pct" in body.model_fields_set:
        asset.oee_performance_pct = _validate_optional_pct(body.oee_performance_pct, "OEE Performance %")
    if "oee_quality_pct" in body.model_fields_set:
        asset.oee_quality_pct = _validate_optional_pct(body.oee_quality_pct, "OEE Quality %")
    audit(db, user, "update", "asset", asset.id, f"Updated {asset.code} {asset.name}", organization_id=asset.organization_id)
    db.commit()
    db.refresh(asset)
    return asset_dict(db, asset)


@app.get("/api/assets/by-code/{code}")
def asset_by_code(code: str, db: Session = Depends(get_db), user: m.User = Depends(require("asset.details"))):
    a = db.scalar(tenant_scope(select(m.Asset).where(func.lower(m.Asset.code) == code.strip().lower()), m.Asset, user))
    if not a:
        raise HTTPException(404, "Asset not found.")
    return asset_detail(a.id, db, user)


@app.get("/api/assets/{asset_id}")
def asset_detail(asset_id: int, db: Session = Depends(get_db), user: m.User = Depends(require("asset.details"))):
    a = load_in_tenant(db, m.Asset, asset_id, user)
    history = db.scalars(
        select(m.LocationHistory).where(m.LocationHistory.asset_id == a.id).order_by(m.LocationHistory.moved_at.desc())
    )
    jobs_stmt = select(m.Job).where(m.Job.asset_id == a.id).order_by(m.Job.created_at.desc())
    if user.role == "contractor":
        jobs_stmt = jobs_stmt.where(m.Job.contractor_id == user.id)
    jobs = db.scalars(jobs_stmt)
    pending = db.scalar(select(m.Transfer).where(m.Transfer.asset_id == a.id, m.Transfer.status == "pending"))

    # Parents hierarchy breadcrumbs
    breadcrumbs = []
    curr = a.parent
    while curr:
        breadcrumbs.append({"id": curr.id, "code": curr.code, "name": curr.name, "tier": curr.tier})
        curr = curr.parent
    breadcrumbs.reverse()

    # Children sub-nodes
    children = [
        {"id": c.id, "code": c.code, "name": c.name, "tier": c.tier, "criticality": c.criticality, "status": c.status}
        for c in a.children
    ]

    # Documents
    docs = [
        {
            "id": d.id,
            "title": d.title,
            "doc_type": d.doc_type,
            "version": d.version,
            "filename": d.filename,
            "url": signed_file_url(d.filename),
            "uploaded_by": d.uploaded_by,
            "uploaded_at": d.uploaded_at.isoformat(),
        }
        for d in a.documents
    ]

    # BOM items
    bom = [
        {
            "id": b.id,
            "part_id": b.part_id,
            "sku": b.part.sku,
            "name": b.part.name,
            "unit": b.part.unit,
            "stock": b.part.stock,
            "qty_recommended": b.qty_recommended,
            "unit_cost": b.part.unit_cost,
        }
        for b in a.boms
    ]

    # Condition readings
    readings = [
        {
            "id": r.id,
            "metric": r.metric,
            "value": r.value,
            "unit": r.unit,
            "status": r.status,
            "recorded_by": r.recorded_by,
            "at": r.recorded_at.isoformat(),
        }
        for r in sorted(a.readings, key=lambda x: x.recorded_at, reverse=True)[:10]
    ]

    return {
        **asset_dict(db, a),
        "pending_transfer": bool(pending),
        "breadcrumbs": breadcrumbs,
        "children": children,
        "documents": docs,
        "bom": bom,
        "recent_readings": readings,
        "history": [{"from": h.from_location, "to": h.to_location, "at": h.moved_at.isoformat()} for h in history],
        "jobs": [
            {
                "id": j.id,
                "wo_number": j.wo_number,
                "title": j.title,
                "type": j.type,
                "din_type": j.din_type,
                "status": j.status,
                "priority": j.priority,
                "due_date": j.due_date.isoformat() if j.due_date else None,
                "created_at": j.created_at.isoformat(),
            }
            for j in jobs
        ],
    }


# ---------------------------------------------------------------- FAILURE CODE LIBRARY (ISO 14224)
@app.get("/api/failure-codes")
def list_failure_codes(category: str = "", db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    stmt = select(m.FailureCode).order_by(m.FailureCode.asset_category, m.FailureCode.failure_mode)
    if category:
        stmt = stmt.where(func.lower(m.FailureCode.asset_category).like(f"%{category.lower()}%"))
    return [
        {
            "id": fc.id,
            "code": fc.code,
            "asset_category": fc.asset_category,
            "failure_mode": fc.failure_mode,
            "failure_cause": fc.failure_cause,
            "failure_effect": fc.failure_effect,
            "detection_method": fc.detection_method,
        }
        for fc in db.scalars(stmt)
    ]


# ---------------------------------------------------------------- MAINTENANCE PLANS (Multi-Trigger DIN 31051)
FREQUENCY_DAYS = {
    "daily": 1,
    "weekly": 7,
    "monthly": 30,
    "quarterly": 90,
    "yearly": 365,
}
VALID_PM_TRIGGERS = ("calendar", "running_hours", "condition", "event")


def resolve_pm_interval_days(frequency_preset: str, interval_days: int | None) -> int | None:
    preset = (frequency_preset or "monthly").strip().lower()
    if interval_days is not None:
        days = _parse_whole_int(interval_days, "Calendar interval days", min_value=1)
        return days
    if preset == "custom":
        raise HTTPException(422, "Custom calendar schedule requires interval_days greater than 0.")
    if preset not in FREQUENCY_DAYS:
        raise HTTPException(422, f"Invalid frequency_preset '{frequency_preset}'.")
    return FREQUENCY_DAYS[preset]


def _validate_pm_plan_config(
    *,
    title: str,
    trigger_type: str,
    frequency_preset: str,
    interval_days: int | None,
    interval_hours: float | None,
    condition_metric: str | None,
    condition_operator: str | None,
    condition_threshold: float | None,
    condition_cooldown_hours: int | None,
    event_trigger: str | None,
    estimated_hours: float | None,
    next_due_date: date | None,
) -> dict:
    """Validate and normalize complete PM plan trigger configuration before persisting."""
    clean_title = (title or "").strip()
    if not clean_title:
        raise HTTPException(422, "Please provide a PM plan title.")

    trig = (trigger_type or "").strip().lower()
    if trig not in VALID_PM_TRIGGERS:
        raise HTTPException(422, f"Invalid trigger_type '{trigger_type}'. Must be one of {VALID_PM_TRIGGERS}.")

    est_h = _parse_nonneg_float(estimated_hours if estimated_hours is not None else 2.0, "Estimated hours", min_value=0.0, allow_min=False)

    preset = (frequency_preset or "monthly").strip().lower()
    res_interval_days: int | None = None
    res_interval_hours: float | None = None
    res_metric: str | None = None
    res_op = (condition_operator or ">=").strip()
    res_threshold: float | None = None
    res_cooldown = _parse_whole_int(condition_cooldown_hours if condition_cooldown_hours is not None else 24, "Condition cooldown hours", min_value=0)
    res_event = ""
    res_due = next_due_date

    if trig == "calendar":
        res_interval_days = resolve_pm_interval_days(preset, interval_days)
        if not res_due:
            res_due = date.today() + timedelta(days=res_interval_days or 30)
    elif trig == "running_hours":
        res_interval_hours = _parse_nonneg_float(interval_hours, "Running hours interval", min_value=0.0, allow_min=False)
        res_due = None
    elif trig == "condition":
        clean_metric = (condition_metric or "").strip()
        if not clean_metric:
            raise HTTPException(422, "Condition trigger requires metric and threshold.")
        if res_op not in (">=", "<="):
            raise HTTPException(422, f"Invalid condition_operator '{res_op}'. Must be '>=' or '<='.")
        res_threshold = _parse_nonneg_float(condition_threshold, "Condition threshold", min_value=-1e12, allow_min=True)
        res_metric = clean_metric
        res_due = None
    elif trig == "event":
        clean_event = (event_trigger or "").strip()
        if not clean_event:
            raise HTTPException(422, "Event trigger requires an event_trigger rule (e.g. post_breakdown, shutdown).")
        res_event = clean_event
        res_due = None

    return {
        "title": clean_title,
        "trigger_type": trig,
        "frequency_preset": preset,
        "interval_days": res_interval_days,
        "interval_hours": res_interval_hours,
        "condition_metric": res_metric,
        "condition_operator": res_op,
        "condition_threshold": res_threshold,
        "condition_cooldown_hours": res_cooldown,
        "event_trigger": res_event,
        "estimated_hours": est_h,
        "next_due_date": res_due,
    }


def open_wo_for_plan(db: Session, plan_id: int) -> m.Job | None:
    return db.scalar(
        select(m.Job)
        .where(m.Job.plan_id == plan_id, m.Job.status.in_(OPEN_STATES))
        .order_by(m.Job.id.desc())
    )


def plan_dict(db: Session, p: m.MaintenancePlan) -> dict:
    asset = p.asset or db.get(m.Asset, p.asset_id)
    loc_name = asset.location.name if asset and asset.location else "Plant"
    today = date.today()
    is_overdue = bool(p.active and p.trigger_type == "calendar" and p.next_due_date and p.next_due_date < today)
    days_overdue = (today - p.next_due_date).days if is_overdue and p.next_due_date else 0

    current_hours = float(asset.running_hours or 0.0) if asset else 0.0
    baseline_hours = float(p.last_reading_value or 0.0)
    hours_since_last = round(max(0.0, current_hours - baseline_hours), 1)
    interval_h = float(p.interval_hours or 0.0)
    hours_until_due = round(interval_h - hours_since_last, 1) if p.trigger_type == "running_hours" and interval_h > 0 else None

    open_wo = open_wo_for_plan(db, p.id)
    last_esc = getattr(p, "last_escalated_at", None)
    return {
        "id": p.id,
        "code": p.code,
        "asset": {
            "id": asset.id if asset else p.asset_id,
            "code": asset.code if asset else "",
            "name": asset.name if asset else "Equipment",
            "location": loc_name,
            "running_hours": current_hours,
        },
        "din_type": p.din_type,
        "title": p.title,
        "description": p.description,
        "trigger_type": p.trigger_type,
        "frequency_preset": getattr(p, "frequency_preset", "monthly") or "monthly",
        "interval_days": p.interval_days,
        "interval_hours": p.interval_hours,
        "condition_metric": p.condition_metric,
        "condition_operator": getattr(p, "condition_operator", ">=") or ">=",
        "condition_threshold": p.condition_threshold,
        "condition_cooldown_hours": int(getattr(p, "condition_cooldown_hours", 24) if getattr(p, "condition_cooldown_hours", None) is not None else 24),
        "last_triggered_at": p.last_triggered_at.isoformat() if getattr(p, "last_triggered_at", None) else None,
        "event_trigger": getattr(p, "event_trigger", "") or "",
        "last_performed_at": p.last_performed_at.isoformat() if p.last_performed_at else None,
        "last_reading_value": p.last_reading_value,
        "next_due_date": p.next_due_date.isoformat() if p.next_due_date else None,
        "last_escalated_at": last_esc.isoformat() if last_esc else None,
        "escalation_count": int(getattr(p, "escalation_count", 0) or 0),
        "is_overdue": is_overdue,
        "days_overdue": days_overdue,
        "hours_since_last": hours_since_last,
        "hours_until_due": hours_until_due,
        "priority": p.priority,
        "estimated_hours": p.estimated_hours,
        "assigned_to": p.assigned_to,
        "assigned_to_name": user_name(db, p.assigned_to),
        "loto_required": p.loto_required,
        "requires_approval": bool(getattr(p, "requires_approval", False)),
        "checklist_template": json.loads(p.checklist_template or "[]"),
        "active": p.active,
        "open_wo_id": open_wo.id if open_wo else None,
        "open_wo_number": open_wo.wo_number if open_wo else None,
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


def _generate_wo_from_plan(
    db: Session,
    plan: m.MaintenancePlan,
    user: m.User,
    trigger_source: str = "manual",
    extra_note: str = "",
) -> m.Job:
    """Create a scheduled PM Work Order from a plan template, copying checklists, BOM parts, and LOTO steps."""
    org_id = plan.organization_id
    desc = plan.description or ""
    if extra_note:
        desc = f"{desc}\n\n[Trigger Engine ({trigger_source})]: {extra_note}".strip()

    site_id = plan.site_id or (plan.asset.site_id if plan.asset else None)
    needs_approval = bool(getattr(plan, "requires_approval", False))
    wo_status = "sent_for_approval" if needs_approval else "approved"
    wo = _insert_job_with_wo_retry(
        db,
        lambda wo_num: m.Job(
            organization_id=org_id,
            site_id=site_id,
            wo_number=wo_num,
            din_type=plan.din_type,
            type="scheduled",
            asset_id=plan.asset_id,
            plan_id=plan.id,
            title=f"[{plan.code}] {plan.title}",
            description=desc,
            priority=plan.priority,
            status=wo_status,
            sent_for_approval_at=utcnow() if wo_status == "sent_for_approval" else None,
            estimated_hours=plan.estimated_hours,
            due_date=plan.next_due_date or date.today(),
            created_by=user.id,
            assigned_to=plan.assigned_to or user.id,
            loto_required=plan.loto_required,
            cost_centre_id=plan.asset.cost_centre_id if plan.asset else None,
        ),
        organization_id=org_id,
    )

    tasks = json.loads(plan.checklist_template or "[]")
    for idx, task in enumerate(tasks, start=1):
        db.add(m.WorkOrderChecklist(organization_id=org_id, job_id=wo.id, step_number=idx, task_description=task, is_mandatory=True))

    if plan.asset:
        for bom_item in plan.asset.boms:
            db.add(
                m.JobPart(
                    organization_id=org_id,
                    job_id=wo.id,
                    part_id=bom_item.part_id,
                    warehouse_id=None,
                    reserved_stock_id=None,
                    reserved_qty=0,
                    is_stock_reserved=False,
                    reservation_source="bom_recommended",
                    qty=bom_item.qty_recommended,
                    unit_cost=bom_item.part.unit_cost,
                    status="recommended",
                )
            )

    if plan.loto_required:
        db.add(m.WorkOrderLOTO(organization_id=org_id, job_id=wo.id, step_number=1, hazard_description="Main 415V electrical switch locked & tagged out", loto_type="electrical"))
        db.add(m.WorkOrderLOTO(organization_id=org_id, job_id=wo.id, step_number=2, hazard_description="Residual hydraulic/pneumatic pressure drained to zero", loto_type="hydraulic"))

    now_ts = utcnow()
    plan.last_triggered_at = now_ts
    if plan.asset:
        plan.last_reading_value = float(plan.asset.running_hours or 0.0)

    audit(db, user, "auto_generate_wo", "job", wo.id, f"Generated {wo.wo_number} from {plan.code} ({trigger_source})", organization_id=org_id)
    if getattr(plan, "requires_approval", False):
        recipient_ids = users_with_role(db, "maintenance_manager", "maintenance_engineer", "admin", organization_id=org_id)
        notify(db, recipient_ids, f"PM Work Order {wo.wo_number} awaiting approval ({plan.code}): {plan.title}", f"/jobs/{wo.id}", organization_id=org_id)
    else:
        recipient_ids = [plan.assigned_to] if plan.assigned_to else users_with_role(db, "maintenance_manager", "maintenance_engineer", organization_id=org_id)
        notify(db, recipient_ids, f"PM Work Order {wo.wo_number} generated from {plan.code}: {plan.title}", f"/jobs/{wo.id}", organization_id=org_id)
    return wo


def _condition_breached(value: float, operator_str: str, threshold: float) -> bool:
    if (operator_str or ">=").strip() == "<=":
        return value <= threshold
    return value >= threshold


def _claim_plan_trigger(db: Session, plan: m.MaintenancePlan) -> bool:
    """Atomically claim a plan trigger slot using trigger_seq CAS to block concurrent duplicate WOs."""
    cur_seq = int(getattr(plan, "trigger_seq", 0) or 0)
    res = db.execute(
        update(m.MaintenancePlan)
        .where(
            m.MaintenancePlan.id == plan.id,
            func.coalesce(m.MaintenancePlan.trigger_seq, 0) == cur_seq,
        )
        .values(trigger_seq=cur_seq + 1)
    )
    if (res.rowcount or 0) == 0:
        return False
    plan.trigger_seq = cur_seq + 1
    if open_wo_for_plan(db, plan.id):
        return False
    return True


def evaluate_pm_plans_logic(
    db: Session,
    user: m.User,
    event_name: str | None = None,
    asset_id: int | None = None,
    include_escalation: bool = True,
    organization_id: int | None = None,
) -> dict:
    """Evaluate all 4 PM triggers (calendar, running_hours, condition, event) and escalate missed PMs (URS-021)."""
    stmt = tenant_scope(
        select(m.MaintenancePlan)
        .options(joinedload(m.MaintenancePlan.asset))
        .where(m.MaintenancePlan.active == True),  # noqa: E712
        m.MaintenancePlan,
        user,
    ).order_by(m.MaintenancePlan.id)
    if organization_id is not None:
        stmt = stmt.where(m.MaintenancePlan.organization_id == organization_id)
    if asset_id:
        load_in_tenant(db, m.Asset, asset_id, user)
        stmt = stmt.where(m.MaintenancePlan.asset_id == asset_id)
    plans = db.scalars(stmt).all()

    today = date.today()
    now = utcnow()
    generated = []
    escalated = []

    for plan in plans:
        asset = plan.asset
        if not asset:
            continue
        existing_open = open_wo_for_plan(db, plan.id)
        trigger = (plan.trigger_type or "calendar").strip().lower()

        if trigger == "calendar" and plan.next_due_date and plan.next_due_date <= today:
            if not existing_open and _claim_plan_trigger(db, plan):
                was_overdue = plan.next_due_date < today
                due_was = plan.next_due_date
                wo = _generate_wo_from_plan(
                    db,
                    plan,
                    user,
                    trigger_source="calendar",
                    extra_note=f"Scheduled due date {due_was.isoformat()} reached.",
                )
                # Preserve exact due date from schedule for overdue PM compliance tracking
                wo.due_date = due_was
                generated.append({"wo_id": wo.id, "wo_number": wo.wo_number, "plan_code": plan.code, "trigger_type": "calendar", "asset_id": asset.id})
                if was_overdue and include_escalation:
                    plan.last_escalated_at = now
                    plan.escalation_count = int(getattr(plan, "escalation_count", 0) or 0) + 1
                    escalated.append({"plan_id": plan.id, "plan_code": plan.code, "wo_number": wo.wo_number, "days_overdue": (today - due_was).days})
                    esc_recips = users_with_role(db, "maintenance_manager", "plant_head", "admin", organization_id=plan.organization_id)
                    notify(db, esc_recips, f"ESCALATION: Missed PM {plan.code} ({wo.wo_number}) overdue since {due_was.isoformat()} on {asset.name}", f"/jobs/{wo.id}", organization_id=plan.organization_id)
                    audit(db, user, "pm_escalated", "maintenance_plan", plan.id, f"Escalated overdue PM {plan.code} due {due_was.isoformat()}", organization_id=plan.organization_id)

        elif trigger == "running_hours" and plan.interval_hours and plan.interval_hours > 0:
            baseline = float(plan.last_reading_value or 0.0)
            elapsed = float(asset.running_hours or 0.0) - baseline
            if elapsed >= float(plan.interval_hours) and not existing_open and _claim_plan_trigger(db, plan):
                wo = _generate_wo_from_plan(
                    db,
                    plan,
                    user,
                    trigger_source="running_hours",
                    extra_note=f"Runtime counter reached {asset.running_hours:.1f}h (+{elapsed:.1f}h since {baseline:.1f}h; interval {plan.interval_hours}h).",
                )
                generated.append({"wo_id": wo.id, "wo_number": wo.wo_number, "plan_code": plan.code, "trigger_type": "running_hours", "asset_id": asset.id})

        elif trigger == "condition" and plan.condition_metric and plan.condition_threshold is not None:
            latest_reading = db.scalar(
                select(m.ConditionReading)
                .where(m.ConditionReading.asset_id == asset.id, m.ConditionReading.metric == plan.condition_metric)
                .order_by(m.ConditionReading.id.desc())
            )
            op = getattr(plan, "condition_operator", ">=") or ">="
            cooldown_h = int(getattr(plan, "condition_cooldown_hours", 24) if getattr(plan, "condition_cooldown_hours", None) is not None else 24)
            last_trig = getattr(plan, "last_triggered_at", None)
            in_cooldown = bool(cooldown_h > 0 and last_trig and (now - last_trig).total_seconds() < cooldown_h * 3600)
            if latest_reading and _condition_breached(float(latest_reading.value), op, float(plan.condition_threshold)) and not existing_open and not in_cooldown and _claim_plan_trigger(db, plan):
                wo = _generate_wo_from_plan(
                    db,
                    plan,
                    user,
                    trigger_source="condition",
                    extra_note=f"Condition {plan.condition_metric}={latest_reading.value} {latest_reading.unit} breached rule ({op} {plan.condition_threshold}).",
                )
                generated.append({"wo_id": wo.id, "wo_number": wo.wo_number, "plan_code": plan.code, "trigger_type": "condition", "asset_id": asset.id})

        elif trigger == "event" and event_name:
            plan_evt = (getattr(plan, "event_trigger", "") or "").strip().lower()
            if plan_evt == event_name.strip().lower() and not existing_open and _claim_plan_trigger(db, plan):
                wo = _generate_wo_from_plan(
                    db,
                    plan,
                    user,
                    trigger_source="event",
                    extra_note=f"Event trigger '{event_name}' fired.",
                )
                generated.append({"wo_id": wo.id, "wo_number": wo.wo_number, "plan_code": plan.code, "trigger_type": "event", "asset_id": asset.id})

    # Also escalate already-open scheduled PM Work Orders past due_date (URS-021)
    if include_escalation:
        overdue_stmt = tenant_scope(
            select(m.Job)
            .options(joinedload(m.Job.asset))
            .where(m.Job.type == "scheduled", m.Job.status.in_(OPEN_STATES), m.Job.due_date < today),
            m.Job,
            user,
        )
        if organization_id is not None:
            overdue_stmt = overdue_stmt.where(m.Job.organization_id == organization_id)
        if asset_id:
            overdue_stmt = overdue_stmt.where(m.Job.asset_id == asset_id)
        for ojob in db.scalars(overdue_stmt).all():
            plan = db.get(m.MaintenancePlan, ojob.plan_id) if ojob.plan_id else None
            last_esc = getattr(plan, "last_escalated_at", None) if plan else None
            recently_escalated = bool(last_esc and (now - last_esc).total_seconds() < 43200)
            if not recently_escalated:
                if plan:
                    plan.last_escalated_at = now
                    plan.escalation_count = int(getattr(plan, "escalation_count", 0) or 0) + 1
                days_late = (today - ojob.due_date).days if ojob.due_date else 0
                aname = ojob.asset.name if ojob.asset else "Equipment"
                escalated.append({"job_id": ojob.id, "wo_number": ojob.wo_number, "plan_code": plan.code if plan else ojob.wo_number, "days_overdue": days_late})
                esc_recips = users_with_role(db, "maintenance_manager", "plant_head", "admin", organization_id=ojob.organization_id)
                notify(db, esc_recips, f"ESCALATION: Scheduled PM {ojob.wo_number} is overdue by {days_late} day(s) on {aname}", f"/jobs/{ojob.id}", organization_id=ojob.organization_id)
                audit(db, user, "pm_escalated", "job", ojob.id, f"Escalated overdue PM {ojob.wo_number} ({days_late}d late)", organization_id=ojob.organization_id)

    return {"checked_plans": len(plans), "generated_wos": generated, "escalated_pms": escalated}


@app.get("/api/plans/summary")
def get_plans_summary(
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """Tenant-wide PM plan counts across all pages and trigger types."""
    plans = db.scalars(
        tenant_scope(select(m.MaintenancePlan), m.MaintenancePlan, user)
    ).all()
    today_d = date.today()
    open_plan_ids = set(
        db.scalars(
            _job_scope(
                select(m.Job.plan_id).where(m.Job.plan_id.is_not(None), m.Job.status.in_(OPEN_STATES)),
                user,
            )
        ).all()
    )
    trigger_counts = {"calendar": 0, "running_hours": 0, "condition": 0, "event": 0}
    active = 0
    overdue = 0
    open_wos = 0
    for p in plans:
        t = getattr(p, "trigger_type", "calendar") or "calendar"
        if t in trigger_counts:
            trigger_counts[t] += 1
        if p.active:
            active += 1
            if t == "calendar" and p.next_due_date and p.next_due_date < today_d:
                overdue += 1
        if p.id in open_plan_ids:
            open_wos += 1
    return {
        "total": len(plans),
        "active": active,
        "overdue": overdue,
        "open_wos": open_wos,
        "trigger_counts": trigger_counts,
    }


@app.get("/api/plans")
def list_maintenance_plans(
    response: Response,
    trigger_type: str = "",
    asset_id: int | None = None,
    active_only: bool = False,
    status: str = "",
    q: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    stmt = tenant_scope(
        select(m.MaintenancePlan)
        .options(joinedload(m.MaintenancePlan.asset).joinedload(m.Asset.location)),
        m.MaintenancePlan,
        user,
    ).outerjoin(m.MaintenancePlan.asset).order_by(m.MaintenancePlan.code, m.MaintenancePlan.id)
    if trigger_type and trigger_type != "all":
        stmt = stmt.where(m.MaintenancePlan.trigger_type == trigger_type)
    if asset_id:
        load_in_tenant(db, m.Asset, asset_id, user)
        stmt = stmt.where(m.MaintenancePlan.asset_id == asset_id)
    if active_only or status == "active":
        stmt = stmt.where(m.MaintenancePlan.active == True)  # noqa: E712
    elif status == "paused":
        stmt = stmt.where(m.MaintenancePlan.active == False)  # noqa: E712
    elif status == "overdue":
        today_d = date.today()
        stmt = stmt.where(
            m.MaintenancePlan.active == True,  # noqa: E712
            m.MaintenancePlan.trigger_type == "calendar",
            m.MaintenancePlan.next_due_date.is_not(None),
            m.MaintenancePlan.next_due_date < today_d,
        )
    ql = q.strip().lower()
    if ql:
        like = f"%{ql}%"
        stmt = stmt.where(
            or_(
                func.lower(m.MaintenancePlan.code).like(like),
                func.lower(m.MaintenancePlan.title).like(like),
                func.lower(m.Asset.name).like(like),
                func.lower(m.Asset.code).like(like),
            )
        )
    plans = paginate(stmt, db, response, limit, offset, endpoint="/api/plans", unique_results=True)
    return [plan_dict(db, p) for p in plans]


@app.get("/api/plans/calendar")
def get_pm_calendar(
    month: str = "",
    asset_id: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """SCR-024: Monthly PM Calendar combining upcoming PM plan schedules and scheduled PM Work Orders."""
    today = date.today()
    if month and len(month) >= 7 and "-" in month:
        try:
            y_str, m_str = month.split("-")[:2]
            year_i, month_i = int(y_str), int(m_str)
            start_d = date(year_i, month_i, 1)
        except Exception as exc:
            logger.warning("Invalid calendar month '%s', defaulting to current month: %s", month, exc)
            start_d = date(today.year, today.month, 1)
    else:
        start_d = date(today.year, today.month, 1)

    if start_d.month == 12:
        end_d = date(start_d.year + 1, 1, 1) - timedelta(days=1)
    else:
        end_d = date(start_d.year, start_d.month + 1, 1) - timedelta(days=1)

    events = []
    if asset_id:
        load_in_tenant(db, m.Asset, asset_id, user)
    # 1. Scheduled Work Orders with due_date in range (or overdue open PM WOs)
    wo_stmt = tenant_scope(
        select(m.Job)
        .options(joinedload(m.Job.asset))
        .where(
            m.Job.type == "scheduled",
            or_(
                (m.Job.due_date >= start_d) & (m.Job.due_date <= end_d),
                m.Job.status.in_(OPEN_STATES),
            ),
        ),
        m.Job,
        user,
    ).order_by(m.Job.due_date.asc())
    if asset_id:
        wo_stmt = wo_stmt.where(m.Job.asset_id == asset_id)

    scheduled_plan_dates = set()
    for wo in db.scalars(wo_stmt).all():
        if not wo.due_date:
            continue
        is_overdue = wo.status in OPEN_STATES and wo.due_date < today
        if wo.plan_id:
            scheduled_plan_dates.add((wo.plan_id, wo.due_date.isoformat()))
        events.append({
            "kind": "work_order",
            "id": wo.id,
            "wo_number": wo.wo_number,
            "plan_id": wo.plan_id,
            "title": wo.title,
            "date": wo.due_date.isoformat(),
            "status": wo.status,
            "priority": wo.priority,
            "is_overdue": is_overdue,
            "asset_id": wo.asset_id,
            "asset_code": wo.asset.code if wo.asset else "",
            "asset_name": wo.asset.name if wo.asset else "Equipment",
            "assigned_to_name": user_name(db, wo.assigned_to) or "Unassigned",
        })

    # 2. Active Calendar PM Plans with next_due_date in range or overdue
    plan_stmt = tenant_scope(
        select(m.MaintenancePlan)
        .options(joinedload(m.MaintenancePlan.asset))
        .where(m.MaintenancePlan.active == True, m.MaintenancePlan.next_due_date.is_not(None)),  # noqa: E712
        m.MaintenancePlan,
        user,
    )
    if asset_id:
        plan_stmt = plan_stmt.where(m.MaintenancePlan.asset_id == asset_id)
    for p in db.scalars(plan_stmt).all():
        d_str = p.next_due_date.isoformat()
        in_month = start_d <= p.next_due_date <= end_d
        is_overdue = p.next_due_date < today
        if (in_month or is_overdue) and (p.id, d_str) not in scheduled_plan_dates:
            events.append({
                "kind": "plan_due",
                "id": p.id,
                "plan_id": p.id,
                "plan_code": p.code,
                "title": f"[{p.code}] {p.title}",
                "date": d_str,
                "status": "overdue" if is_overdue else "upcoming",
                "trigger_type": p.trigger_type,
                "priority": p.priority,
                "is_overdue": is_overdue,
                "asset_id": p.asset_id,
                "asset_code": p.asset.code if p.asset else "",
                "asset_name": p.asset.name if p.asset else "Equipment",
                "assigned_to_name": user_name(db, p.assigned_to) or "Unassigned",
            })

    events.sort(key=lambda x: x["date"])
    return {
        "month": start_d.strftime("%Y-%m"),
        "start_date": start_d.isoformat(),
        "end_date": end_d.isoformat(),
        "summary": {
            "total_events": len(events),
            "overdue_count": sum(1 for e in events if e["is_overdue"]),
            "completed_count": sum(1 for e in events if e["status"] in ("completed", "closed")),
            "upcoming_count": sum(1 for e in events if not e["is_overdue"] and e["status"] not in ("completed", "closed")),
        },
        "events": events,
    }


class EvaluateTriggersIn(BaseModel):
    event_trigger: str | None = None
    asset_id: int | None = None
    include_escalation: bool = True


@app.get("/api/plans/scheduler-status")
def get_pm_scheduler_status(user: m.User = Depends(current_user)):
    """Return status of the automatic background PM trigger, escalation, and plant automations scheduler."""
    return {
        "enabled": (os.getenv("CMMS_PM_SCHEDULER_DISABLED", "") or "").strip() != "1",
        "interval_seconds": _pm_scheduler_interval_seconds(),
        "last_run_at": _PM_SCHEDULER_STATE.get("last_run_at"),
        "last_checked_plans": int(_PM_SCHEDULER_STATE.get("last_checked_plans", 0) or 0),
        "last_generated_wos": int(_PM_SCHEDULER_STATE.get("last_generated_wos", 0) or 0),
        "last_escalated_pms": int(_PM_SCHEDULER_STATE.get("last_escalated_pms", 0) or 0),
        "last_low_stock_prs": int(_PM_SCHEDULER_STATE.get("last_low_stock_prs", 0) or 0),
        "last_calibration_alerts": int(_PM_SCHEDULER_STATE.get("last_calibration_alerts", 0) or 0),
        "last_contract_alerts": int(_PM_SCHEDULER_STATE.get("last_contract_alerts", 0) or 0),
        "last_approval_escalations": int(_PM_SCHEDULER_STATE.get("last_approval_escalations", 0) or 0),
        "last_repeat_breakdown_alerts": int(_PM_SCHEDULER_STATE.get("last_repeat_breakdown_alerts", 0) or 0),
        "last_scheduled_reports_sent": int(_PM_SCHEDULER_STATE.get("last_scheduled_reports_sent", 0) or 0),
        "automations": {
            "low_stock_prs": int(_PM_SCHEDULER_STATE.get("last_low_stock_prs", 0) or 0),
            "calibration_alerts": int(_PM_SCHEDULER_STATE.get("last_calibration_alerts", 0) or 0),
            "contract_alerts": int(_PM_SCHEDULER_STATE.get("last_contract_alerts", 0) or 0),
            "approval_escalations": int(_PM_SCHEDULER_STATE.get("last_approval_escalations", 0) or 0),
            "repeat_breakdown_alerts": int(_PM_SCHEDULER_STATE.get("last_repeat_breakdown_alerts", 0) or 0),
            "scheduled_reports_sent": int(_PM_SCHEDULER_STATE.get("last_scheduled_reports_sent", 0) or 0),
        },
    }


@app.post("/api/plans/evaluate-triggers")
def evaluate_all_pm_triggers(
    body: EvaluateTriggersIn = EvaluateTriggersIn(),
    db: Session = Depends(get_db),
    user: m.User = Depends(require("plan.manage")),
):
    """Run the 4-Trigger PM Engine (Calendar, Running Hours, Condition, Event) + Missed PM Escalation."""
    result = evaluate_pm_plans_logic(
        db,
        user,
        event_name=body.event_trigger,
        asset_id=body.asset_id,
        include_escalation=body.include_escalation,
    )
    db.commit()
    return result


class PlanIn(BaseModel):
    asset_id: int
    din_type: str = "servicing"  # inspection | servicing | repair | improvement
    title: str
    description: str = ""
    trigger_type: str = "calendar"  # calendar | running_hours | condition | event
    frequency_preset: str = "monthly"  # daily | weekly | monthly | quarterly | yearly | custom
    interval_days: int | None = None
    interval_hours: float | None = None
    condition_metric: str | None = None
    condition_operator: str = ">="
    condition_threshold: float | None = None
    condition_cooldown_hours: int = 24
    event_trigger: str = ""
    next_due_date: date | None = None
    priority: str = "medium"
    estimated_hours: float = 2.0
    assigned_to: int | None = None
    loto_required: bool = False
    requires_approval: bool = False
    checklist_template: list[str] = []


class PlanUpdateIn(BaseModel):
    din_type: str | None = None
    title: str | None = None
    description: str | None = None
    trigger_type: str | None = None
    frequency_preset: str | None = None
    interval_days: int | None = None
    interval_hours: float | None = None
    condition_metric: str | None = None
    condition_operator: str | None = None
    condition_threshold: float | None = None
    condition_cooldown_hours: int | None = None
    event_trigger: str | None = None
    next_due_date: date | None = None
    priority: str | None = None
    estimated_hours: float | None = None
    assigned_to: int | None = None
    loto_required: bool | None = None
    requires_approval: bool | None = None
    checklist_template: list[str] | None = None
    active: bool | None = None


@app.post("/api/plans", status_code=201)
def create_plan(body: PlanIn, db: Session = Depends(get_db), user: m.User = Depends(require("plan.manage"))):
    asset = load_in_tenant(db, m.Asset, body.asset_id, user)
    if body.assigned_to:
        load_in_tenant(db, m.User, body.assigned_to, user)

    cfg = _validate_pm_plan_config(
        title=body.title,
        trigger_type=body.trigger_type,
        frequency_preset=body.frequency_preset,
        interval_days=body.interval_days,
        interval_hours=body.interval_hours,
        condition_metric=body.condition_metric,
        condition_operator=body.condition_operator,
        condition_threshold=body.condition_threshold,
        condition_cooldown_hours=body.condition_cooldown_hours,
        event_trigger=body.event_trigger,
        estimated_hours=body.estimated_hours,
        next_due_date=body.next_due_date,
    )

    org_id = resolve_create_org(user, parent_org_id=asset.organization_id)
    n = (db.scalar(select(func.max(m.MaintenancePlan.id))) or 0) + 1
    plan = m.MaintenancePlan(
        organization_id=org_id,
        site_id=asset.site_id,
        code=f"PM-{n:04d}",
        asset_id=body.asset_id,
        din_type=body.din_type,
        title=cfg["title"],
        description=body.description.strip(),
        trigger_type=cfg["trigger_type"],
        frequency_preset=cfg["frequency_preset"],
        interval_days=cfg["interval_days"],
        interval_hours=cfg["interval_hours"],
        condition_metric=cfg["condition_metric"],
        condition_operator=cfg["condition_operator"],
        condition_threshold=cfg["condition_threshold"],
        condition_cooldown_hours=cfg["condition_cooldown_hours"],
        event_trigger=cfg["event_trigger"],
        last_reading_value=float(asset.running_hours or 0.0),
        next_due_date=cfg["next_due_date"],
        priority=body.priority,
        estimated_hours=cfg["estimated_hours"],
        assigned_to=body.assigned_to,
        loto_required=body.loto_required,
        requires_approval=bool(body.requires_approval),
        checklist_template=json.dumps([c.strip() for c in body.checklist_template if c.strip()]),
    )
    db.add(plan)
    db.flush()
    audit(db, user, "create_plan", "maintenance_plan", plan.id, f"Created {plan.code} ({cfg['trigger_type']}) for {asset.name}", organization_id=org_id)
    db.commit()
    db.refresh(plan)
    out = plan_dict(db, plan)
    out["message"] = "Maintenance plan registered."
    return out


@app.put("/api/plans/{plan_id}")
def update_plan(
    plan_id: int,
    body: PlanUpdateIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("plan.manage")),
):
    plan = load_in_tenant(db, m.MaintenancePlan, plan_id, user)
    if body.assigned_to:
        load_in_tenant(db, m.User, body.assigned_to, user)

    fset = body.model_fields_set
    merged_title = body.title if "title" in fset else plan.title
    merged_trig = body.trigger_type if ("trigger_type" in fset and body.trigger_type is not None) else plan.trigger_type
    if "trigger_type" in fset and body.trigger_type is None:
        raise HTTPException(422, "trigger_type cannot be null.")
    merged_preset = body.frequency_preset if ("frequency_preset" in fset and body.frequency_preset is not None) else (plan.frequency_preset or "monthly")
    if "interval_days" in fset:
        merged_interval_days = body.interval_days
    elif "frequency_preset" in fset and body.frequency_preset is not None:
        merged_interval_days = None
    else:
        merged_interval_days = plan.interval_days
    merged_interval_hours = body.interval_hours if "interval_hours" in fset else plan.interval_hours
    merged_metric = body.condition_metric if "condition_metric" in fset else plan.condition_metric
    merged_op = body.condition_operator if ("condition_operator" in fset and body.condition_operator is not None) else (plan.condition_operator or ">=")
    merged_threshold = body.condition_threshold if "condition_threshold" in fset else plan.condition_threshold
    merged_cooldown = body.condition_cooldown_hours if "condition_cooldown_hours" in fset else plan.condition_cooldown_hours
    merged_event = body.event_trigger if ("event_trigger" in fset and body.event_trigger is not None) else (plan.event_trigger or "")
    merged_est_hours = body.estimated_hours if "estimated_hours" in fset else plan.estimated_hours
    merged_due = body.next_due_date if "next_due_date" in fset else plan.next_due_date

    cfg = _validate_pm_plan_config(
        title=merged_title or "",
        trigger_type=merged_trig or "",
        frequency_preset=merged_preset,
        interval_days=merged_interval_days,
        interval_hours=merged_interval_hours,
        condition_metric=merged_metric,
        condition_operator=merged_op,
        condition_threshold=merged_threshold,
        condition_cooldown_hours=merged_cooldown,
        event_trigger=merged_event,
        estimated_hours=merged_est_hours,
        next_due_date=merged_due,
    )

    if body.din_type is not None:
        plan.din_type = body.din_type
    plan.title = cfg["title"]
    if body.description is not None:
        plan.description = body.description.strip()
    plan.trigger_type = cfg["trigger_type"]
    plan.frequency_preset = cfg["frequency_preset"]
    plan.interval_days = cfg["interval_days"]
    plan.interval_hours = cfg["interval_hours"]
    plan.condition_metric = cfg["condition_metric"]
    plan.condition_operator = cfg["condition_operator"]
    plan.condition_threshold = cfg["condition_threshold"]
    plan.condition_cooldown_hours = cfg["condition_cooldown_hours"]
    plan.event_trigger = cfg["event_trigger"]
    plan.next_due_date = cfg["next_due_date"]
    if body.priority is not None:
        plan.priority = body.priority
    plan.estimated_hours = cfg["estimated_hours"]
    if body.assigned_to is not None:
        plan.assigned_to = body.assigned_to or None
    if body.loto_required is not None:
        plan.loto_required = body.loto_required
    if body.requires_approval is not None:
        plan.requires_approval = bool(body.requires_approval)
    if body.checklist_template is not None:
        plan.checklist_template = json.dumps([c.strip() for c in body.checklist_template if c.strip()])
    if body.active is not None:
        plan.active = body.active

    audit(db, user, "update_plan", "maintenance_plan", plan.id, f"Updated {plan.code}", organization_id=plan.organization_id)
    db.commit()
    db.refresh(plan)
    return plan_dict(db, plan)


@app.get("/api/plans/{plan_id}/history")
def get_plan_history(plan_id: int, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    """SCR-025 / URS-023: PM execution history and checklist completion for a specific plan."""
    plan = load_in_tenant(db, m.MaintenancePlan, plan_id, user)
    wos = db.scalars(
        _job_scope(
            select(m.Job).options(selectinload(m.Job.checklists)).where(m.Job.plan_id == plan.id),
            user,
        ).order_by(m.Job.created_at.desc())
    ).all()
    return [
        {
            "id": j.id,
            "wo_number": j.wo_number,
            "title": j.title,
            "status": j.status,
            "due_date": j.due_date.isoformat() if j.due_date else None,
            "created_at": j.created_at.isoformat() if j.created_at else None,
            "completed_at": j.end_time.isoformat() if j.end_time else None,
            "on_time": bool(j.end_time and j.due_date and j.end_time.date() <= j.due_date) if j.status in ("completed", "closed") else None,
            "assigned_to_name": user_name(db, j.assigned_to) or "Unassigned",
            "checklist_total": len(j.checklists),
            "checklist_done": sum(1 for c in j.checklists if c.is_completed),
        }
        for j in wos
    ]


@app.get("/api/assets/{asset_id}/pm-history")
def get_asset_pm_history(asset_id: int, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    """URS-023: Equipment-wise PM history and compliance summary."""
    asset = load_in_tenant(db, m.Asset, asset_id, user)
    wos = db.scalars(
        _job_scope(
            select(m.Job).options(selectinload(m.Job.checklists)).where(m.Job.asset_id == asset.id, m.Job.type == "scheduled"),
            user,
        ).order_by(m.Job.created_at.desc())
    ).all()
    closed = [j for j in wos if j.status in ("completed", "closed")]
    on_time = sum(1 for j in closed if j.due_date and j.end_time and j.end_time.date() <= j.due_date)
    compliance_pct = round((on_time / len(closed)) * 100.0, 1) if closed else 100.0
    return {
        "asset_id": asset.id,
        "asset_code": asset.code,
        "asset_name": asset.name,
        "running_hours": float(asset.running_hours or 0.0),
        "total_pm_wos": len(wos),
        "completed_pm_wos": len(closed),
        "on_time_count": on_time,
        "compliance_pct": compliance_pct,
        "items": [
            {
                "id": j.id,
                "wo_number": j.wo_number,
                "plan_id": j.plan_id,
                "title": j.title,
                "status": j.status,
                "due_date": j.due_date.isoformat() if j.due_date else None,
                "completed_at": j.end_time.isoformat() if j.end_time else None,
                "on_time": bool(j.end_time and j.due_date and j.end_time.date() <= j.due_date) if j.status in ("completed", "closed") else None,
                "checklist_total": len(j.checklists),
                "checklist_done": sum(1 for c in j.checklists if c.is_completed),
            }
            for j in wos
        ],
    }


class RunningHoursIn(BaseModel):
    running_hours: float | None = None
    delta_hours: float | None = None
    notes: str = ""


@app.post("/api/assets/{asset_id}/running-hours")
def update_asset_running_hours(
    asset_id: int,
    body: RunningHoursIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("reading.log")),
):
    """Update equipment runtime meter hours and auto-trigger any due running_hours PM plans."""
    asset = load_in_tenant(db, m.Asset, asset_id, user)

    current = float(asset.running_hours or 0.0)
    if body.running_hours is not None:
        if body.running_hours < 0:
            raise HTTPException(422, "Running hours cannot be negative.")
        new_hours = float(body.running_hours)
    elif body.delta_hours is not None:
        if body.delta_hours <= 0:
            raise HTTPException(422, "Delta hours must be positive.")
        new_hours = current + float(body.delta_hours)
    else:
        raise HTTPException(422, "Provide running_hours or delta_hours.")

    asset.running_hours = round(new_hours, 2)
    reading = m.ConditionReading(
        organization_id=asset.organization_id,
        site_id=asset.site_id,
        asset_id=asset.id,
        metric="running_hours",
        value=asset.running_hours,
        unit="h",
        status="normal",
        recorded_by=user.name,
        notes=body.notes or f"Meter updated from {current:.1f}h to {asset.running_hours:.1f}h",
    )
    db.add(reading)
    db.flush()

    trig_res = evaluate_pm_plans_logic(db, user, asset_id=asset.id, include_escalation=False)
    audit(db, user, "update_running_hours", "asset", asset.id, f"Updated {asset.code} runtime to {asset.running_hours}h", organization_id=asset.organization_id)
    db.commit()
    return {
        "asset_id": asset.id,
        "running_hours": asset.running_hours,
        "auto_wo_created": len(trig_res["generated_wos"]) > 0,
        "generated_wos": trig_res["generated_wos"],
    }


@app.post("/api/plans/{plan_id}/trigger")
def trigger_plan_work_order(plan_id: int, db: Session = Depends(get_db), user: m.User = Depends(require("job.create"))):
    """Generates an official Work Order from a maintenance plan template."""
    plan = db.scalar(
        select(m.MaintenancePlan)
        .options(joinedload(m.MaintenancePlan.asset).selectinload(m.Asset.boms).joinedload(m.BOMItem.part))
        .where(m.MaintenancePlan.id == plan_id)
    )
    assert_same_tenant(user, plan)

    existing_open = open_wo_for_plan(db, plan.id)
    if existing_open or not _claim_plan_trigger(db, plan):
        existing = existing_open or open_wo_for_plan(db, plan.id)
        wo_ref = existing.wo_number if existing else f"plan #{plan.id}"
        raise HTTPException(409, f"An open work order already exists for this plan: {wo_ref}.")

    wo = _generate_wo_from_plan(db, plan, user, trigger_source="manual")
    db.commit()
    db.refresh(wo)
    return job_dict(db, wo, user)


# ---------------------------------------------------------------- WORK ORDERS (Lifecycle & Views)
class JobIn(BaseModel):
    type: str = "repair"
    din_type: str = "repair"
    asset_id: int
    title: str
    description: str = ""
    priority: str = "medium"
    estimated_cost: Any = 0
    estimated_hours: Any = 2.0
    due_date: date | None = None
    assigned_to: int | None = None
    contractor_id: int | None = None
    loto_required: bool = False
    cost_centre_id: int | None = None
    checklists: list[str] = []


@app.get("/api/jobs")
def list_jobs(
    response: Response,
    status: str = "",
    din_type: str = "",
    job_type: str = "",
    priority: str = "",
    asset_id: int | None = None,
    assigned_to: int | None = None,
    warranty: bool = False,
    q: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    stmt = _job_scope(
        select(m.Job).options(
            joinedload(m.Job.asset).joinedload(m.Asset.location),
            joinedload(m.Job.cost_centre),
            selectinload(m.Job.parts),
            selectinload(m.Job.checklists),
            selectinload(m.Job.loto_steps),
        ),
        user,
    ).order_by(m.Job.created_at.desc(), m.Job.id.desc())

    if status == "open":
        stmt = stmt.where(m.Job.status.in_(OPEN_STATES))
    elif status:
        stmt = stmt.where(m.Job.status == status)
    if din_type:
        stmt = stmt.where(m.Job.din_type == din_type)
    if job_type:
        stmt = stmt.where(m.Job.type == job_type)
    if priority:
        stmt = stmt.where(m.Job.priority == priority)
    if asset_id:
        load_in_tenant(db, m.Asset, asset_id, user)
        stmt = stmt.where(m.Job.asset_id == asset_id)
    if assigned_to is not None:
        stmt = stmt.where(m.Job.assigned_to == assigned_to)
    if warranty:
        stmt = stmt.where(m.Job.type == "repair", m.Job.asset.has(m.Asset.under_warranty == True))  # noqa: E712
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(or_(func.lower(m.Job.title).like(like), func.lower(m.Job.wo_number).like(like)))

    rows = paginate(stmt, db, response, limit, offset, endpoint="/api/jobs", unique_results=True)
    return [job_dict(db, j, user) for j in rows]


@app.get("/api/jobs/kanban")
def get_kanban_board(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    """Kanban board categorized by work order lifecycle columns."""
    columns = ["created", "planned", "sent_for_approval", "approved", "in_progress", "review", "closed"]
    board = {col: [] for col in columns}

    stmt = _job_scope(
        select(m.Job).options(
            joinedload(m.Job.asset).joinedload(m.Asset.location),
            joinedload(m.Job.cost_centre),
            selectinload(m.Job.parts),
            selectinload(m.Job.checklists),
            selectinload(m.Job.loto_steps),
        ),
        user,
    ).order_by(m.Job.created_at.desc())

    for j in db.scalars(stmt).unique():
        if j.status in ("completed", "closed"):
            col = "closed"
        elif j.status in board:
            col = j.status
        elif j.status in ("rejected", "cancelled"):
            continue
        else:
            col = "created"
        board[col].append(job_dict(db, j, user))
    return board


@app.get("/api/jobs/gantt")
def get_gantt_schedule(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    """Timeline data for drag-and-drop Gantt scheduler."""
    stmt = _job_scope(
        select(m.Job).where(m.Job.status.in_(OPEN_STATES)),
        user,
    ).order_by(m.Job.due_date)
    items = []
    for j in db.scalars(stmt):
        start = j.scheduled_start or j.created_at
        est_h = float(j.estimated_hours) if (j.estimated_hours and j.estimated_hours > 0) else 3.0
        end = j.scheduled_end or (start + timedelta(hours=est_h))
        items.append({
            "id": j.id,
            "wo_number": j.wo_number or f"WO-{j.id}",
            "title": j.title,
            "asset": j.asset.name,
            "criticality": j.asset.criticality,
            "priority": j.priority,
            "status": j.status,
            "assigned_to": j.assigned_to,
            "assigned_to_name": user_name(db, j.assigned_to),
            "start": _utc_iso(start),
            "end": _utc_iso(end),
            "estimated_hours": j.estimated_hours,
        })
    return items


@app.put("/api/jobs/{job_id}/reschedule")
def reschedule_job(
    job_id: int,
    body: dict,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """Drag-to-reschedule endpoint for Gantt view."""
    job = _lock_job_in_tenant(db, job_id, user)
    _require_any_perm(user, db, "job.plan")
    if job.status in CLOSED_JOB_PART_STATUSES:
        raise HTTPException(409, f"Cannot reschedule a work order in '{job.status}' status.")

    has_start = "scheduled_start" in body or "start" in body
    raw_start = body["scheduled_start"] if "scheduled_start" in body else body.get("start")
    new_start = _parse_utc_datetime(raw_start, "Scheduled start") if has_start else job.scheduled_start
    start_changed = has_start and new_start != job.scheduled_start

    has_est = "estimated_hours" in body
    if has_est:
        new_est = _parse_nonneg_float(body["estimated_hours"], "Estimated hours", min_value=0.0, allow_min=False)
        est_changed = job.estimated_hours is None or abs(float(new_est) - float(job.estimated_hours)) > 1e-9
    else:
        new_est = float(job.estimated_hours or 0.0)
        est_changed = False

    has_end = "scheduled_end" in body or "end" in body
    if has_end:
        raw_end = body["scheduled_end"] if "scheduled_end" in body else body.get("end")
        new_end = _parse_utc_datetime(raw_end, "Scheduled end")
    elif est_changed and new_start is not None and new_est > 0:
        new_end = new_start + timedelta(hours=new_est)
    elif start_changed and new_start is not None:
        if job.scheduled_start is not None and job.scheduled_end is not None and job.scheduled_end > job.scheduled_start:
            new_end = new_start + (job.scheduled_end - job.scheduled_start)
        elif new_est > 0:
            new_end = new_start + timedelta(hours=new_est)
        else:
            new_end = job.scheduled_end
    else:
        new_end = job.scheduled_end

    if new_start is not None and new_end is not None and new_end <= new_start:
        raise HTTPException(422, "Scheduled end must be later than scheduled start.")

    new_due = job.due_date
    if "due_date" in body:
        raw_due = body["due_date"]
        if raw_due is None:
            new_due = None
        elif not isinstance(raw_due, str) or not raw_due.strip():
            raise HTTPException(422, "Due date must be a valid YYYY-MM-DD string.")
        else:
            try:
                new_due = date.fromisoformat(raw_due.strip())
            except ValueError:
                raise HTTPException(422, "Due date must be a valid YYYY-MM-DD string.")

    lock_res = db.execute(
        update(m.Job)
        .where(m.Job.id == job.id, m.Job.status.notin_(CLOSED_JOB_PART_STATUSES))
        .values(status=m.Job.status)
    )
    if (lock_res.rowcount or 0) == 0:
        db.rollback()
        raise HTTPException(409, "Work order is closed and cannot be rescheduled.")

    _apply_job_assignment_update(
        db,
        job,
        user,
        assigned_to=body["assigned_to"] if "assigned_to" in body else _UNSET,
        contractor_id=body["contractor_id"] if "contractor_id" in body else _UNSET,
        record_audit=False,
    )
    job.scheduled_start = new_start
    job.estimated_hours = new_est
    job.scheduled_end = new_end
    job.due_date = new_due

    audit(db, user, "reschedule", "job", job.id, f"Rescheduled {job.wo_number} to {_utc_iso(job.scheduled_start)}", organization_id=job.organization_id)
    db.commit()
    db.refresh(job)
    return job_dict(db, job, user)


@app.post("/api/jobs", status_code=201)
def create_job(body: JobIn, db: Session = Depends(get_db), user: m.User = Depends(require("job.create"))):
    if not body.title.strip():
        raise HTTPException(422, "Please enter the work order title.")
    if body.type == "scheduled" and not body.due_date:
        raise HTTPException(422, "Please set a due date for scheduled service.")
    est_cost = _parse_nonneg_float(body.estimated_cost if body.estimated_cost is not None else 0.0, "Estimated cost", min_value=0.0)
    est_hours = _parse_nonneg_float(body.estimated_hours if body.estimated_hours is not None else 2.0, "Estimated hours", min_value=0.0)
    asset = load_in_tenant(db, m.Asset, body.asset_id, user)
    cc = load_in_tenant(db, m.CostCentre, body.cost_centre_id, user) if body.cost_centre_id else None
    if body.assigned_to:
        load_in_tenant(db, m.User, body.assigned_to, user)
    if body.contractor_id:
        load_in_tenant(db, m.User, body.contractor_id, user)
    org_id = resolve_create_org(user, parent_org_id=asset.organization_id)
    site_id = asset.site_id

    # Rule: Check if open job already exists for this asset
    existing = open_job_for(db, asset.id)
    if existing:
        raise HTTPException(409, f"Asset already has an open work order (#{existing.id}: {existing.title}).")

    # Auto-flag LOTO requirement for critical assets or high-voltage/press machines
    loto_req = body.loto_required or asset.criticality == "A" or "press" in asset.name.lower()

    job = _insert_job_with_wo_retry(
        db,
        lambda wo_num: m.Job(
            organization_id=org_id,
            site_id=site_id,
            wo_number=wo_num,
            type=body.type,
            din_type=body.din_type,
            asset_id=asset.id,
            title=body.title.strip(),
            description=body.description.strip(),
            priority=body.priority,
            status="created",
            estimated_cost=est_cost,
            estimated_hours=est_hours,
            due_date=body.due_date,
            cost_centre_id=cc.id if cc else asset.cost_centre_id,
            created_by=user.id,
            assigned_to=body.assigned_to,
            assigned_by_id=user.id if (body.assigned_to or body.contractor_id) else None,
            contractor_id=body.contractor_id,
            loto_required=loto_req,
            warranty_at_creation=asset.under_warranty,
            breakdown_start_at=utcnow() if (body.type == "repair" or body.din_type == "repair") else None,
            downtime_type="unplanned" if (body.type == "repair" or body.din_type == "repair") else "planned",
        ),
        organization_id=org_id,
    )

    # Pre-fill parts from asset Bill of Materials (BOM) as unreserved recommendations
    for b in asset.boms:
        db.add(
            m.JobPart(
                organization_id=org_id,
                job_id=job.id,
                part_id=b.part_id,
                warehouse_id=None,
                reserved_stock_id=None,
                reserved_qty=0,
                is_stock_reserved=False,
                reservation_source="bom_recommended",
                qty=b.qty_recommended,
                unit_cost=b.part.unit_cost,
                status="recommended",
            )
        )

    # Checklists
    tasks = body.checklists or [
        "Inspect component for physical damage or wear",
        "Perform DIN 31051 compliance checks & functional test",
        "Clean work area & restore safety guards",
    ]
    for idx, t in enumerate(tasks, start=1):
        db.add(m.WorkOrderChecklist(organization_id=org_id, job_id=job.id, step_number=idx, task_description=t, is_mandatory=True))

    # LOTO checklist if required
    if loto_req:
        db.add(m.WorkOrderLOTO(organization_id=org_id, job_id=job.id, step_number=1, hazard_description="Main breaker 415V isolated & padlock locked", loto_type="electrical"))
        db.add(m.WorkOrderLOTO(organization_id=org_id, job_id=job.id, step_number=2, hazard_description="Hydraulic / pressure lines depressurized & gauge reads 0", loto_type="hydraulic"))
        db.add(m.WorkOrderLOTO(organization_id=org_id, job_id=job.id, step_number=3, hazard_description="PPE verified (Safety glasses, insulated gloves, steel-cap boots)", loto_type="ppe"))

    audit(db, user, "create", "job", job.id, f"Created {job.wo_number}: {job.title} on {asset.name}", organization_id=org_id)
    db.commit()
    db.refresh(job)
    return job_dict(db, job, user)


@app.get("/api/jobs/{job_id}")
def get_job_detail(job_id: int, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    stmt = (
        select(m.Job)
        .options(
            joinedload(m.Job.asset).joinedload(m.Asset.location),
            joinedload(m.Job.cost_centre),
            selectinload(m.Job.parts),
            selectinload(m.Job.checklists),
            selectinload(m.Job.loto_steps),
        )
        .where(m.Job.id == job_id)
    )
    job = db.scalar(stmt)
    _assert_job_access(user, job)
    return job_dict(db, job, user)


@app.patch("/api/jobs/{job_id}")
def patch_job(
    job_id: int,
    body: dict,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    job = load_in_tenant(db, m.Job, job_id, user)
    _assert_job_access(user, job)
    _require_any_perm(user, db, "job.create", "job.approve")
    perms = set(get_user_permissions(user, db))
    can_approve = user.role == "super_admin" or "*" in perms or "job.approve" in perms or "job.decide" in perms
    if job.created_by != user.id and not can_approve:
        raise HTTPException(403, "Only the work order creator or an authorized approver can edit this work order.")
    if job.status != "created":
        raise HTTPException(409, "Jobs can only be edited before they are sent for approval.")
    if "title" in body:
        job.title = body["title"]
    if "description" in body:
        job.description = body["description"]
    if "priority" in body:
        job.priority = body["priority"]
    if "due_date" in body:
        job.due_date = date.fromisoformat(body["due_date"]) if body["due_date"] else None
    if "estimated_cost" in body:
        job.estimated_cost = _parse_nonneg_float(body["estimated_cost"], "Estimated cost", min_value=0.0)
    if "estimated_hours" in body:
        job.estimated_hours = _parse_nonneg_float(body["estimated_hours"], "Estimated hours", min_value=0.0)
    db.commit()
    return job_dict(db, job, user)


# ---------------------------------------------------------------- LOTO SAFETY PERMIT SIGN-OFF
@app.post("/api/jobs/{job_id}/loto/sign")
def sign_loto_permit(
    job_id: int,
    body: dict | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """Mandatory safety permit sign-off. Technicians verify each physical lockout with 21 CFR Part 11 e-signature."""
    job = load_in_tenant(db, m.Job, job_id, user)
    _assert_job_access(user, job)
    _require_any_perm(user, db, "job.loto_sign")
    esig = verify_and_record_esig(
        db,
        user,
        "job",
        job.id,
        "loto_sign",
        body,
        "Verified physical Lockout/Tagout zero-energy isolation",
        organization_id=job.organization_id,
    )

    for step in job.loto_steps:
        step.verified = True
        step.verified_by = user.name
        step.verified_at = utcnow()

    job.loto_signed = True
    job.loto_signed_by = user.name
    job.loto_signed_at = utcnow()

    audit(db, user, "loto_signoff", "job", job.id, f"LOTO permit signed off by {user.name}", organization_id=job.organization_id)
    db.commit()
    return {
        "message": "Safety Permit to Work / LOTO signed off successfully.",
        "loto_signed": True,
        "electronic_signature": {
            "id": esig.id,
            "signer_name": esig.signer_name,
            "meaning": esig.meaning,
            "signature_hash": esig.signature_hash,
            "signed_at": esig.signed_at.isoformat() if esig.signed_at else None,
        } if esig else None,
    }


# ---------------------------------------------------------------- DIGITAL CHECKLIST STEP TOGGLE
@app.post("/api/jobs/{job_id}/checklists/{step_id}/toggle")
def toggle_checklist_step(
    job_id: int,
    step_id: int,
    body: dict | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    payload = body or {}
    job = load_in_tenant(db, m.Job, job_id, user)
    _assert_job_access(user, job)
    _require_any_perm(user, db, "job.work")
    if job.status in ("completed", "closed", "rejected", "cancelled"):
        raise HTTPException(409, "This work order is closed; its checklist can no longer be changed.")
    step = load_in_tenant(db, m.WorkOrderChecklist, step_id, user)
    if step.job_id != job_id:
        raise HTTPException(404, "Checklist step not found.")

    step.is_completed = payload.get("completed", not step.is_completed)
    step.completed_by = user.name if step.is_completed else ""
    step.completed_at = utcnow() if step.is_completed else None
    if "notes" in payload:
        step.notes = payload["notes"]

    db.commit()
    return {"step_id": step.id, "is_completed": step.is_completed, "completed_by": step.completed_by}


# ---------------------------------------------------------------- WORK ORDER ACTIONS (State Machine)
ACTION_PERMS = {
    "send": ("job.send",),
    "plan": ("job.plan", "job.decide", "job.approve"),
    "approve": ("job.decide", "job.approve"),
    "reject": ("job.decide", "job.approve"),
    "assign": ("job.decide", "job.approve", "job.plan"),
    "start": ("job.work", "job.start"),
    "review": ("job.work", "job.review"),
    "close": ("job.work", "job.close"),
    "revise": ("job.send",),
}


_UNSET = object()


def _parse_optional_user_id(raw_val) -> int | None:
    if raw_val is None or raw_val == "":
        return None
    if isinstance(raw_val, bool):
        raise HTTPException(422, "Invalid user ID.")
    try:
        uid = int(raw_val)
    except (TypeError, ValueError):
        raise HTTPException(422, "Invalid user ID.")
    if uid <= 0:
        return None
    return uid


def _load_assignable_user(db: Session, target_user_id: int, actor: m.User) -> m.User:
    target = load_in_tenant(db, m.User, target_user_id, actor)
    if (getattr(target, "status", None) or "active") == "inactive":
        raise HTTPException(400, "Cannot assign work to an inactive user.")
    return target


def _apply_job_assignment_update(
    db: Session,
    job: m.Job,
    actor: m.User,
    *,
    assigned_to=_UNSET,
    contractor_id=_UNSET,
    record_audit: bool = True,
) -> tuple[bool, list[int]]:
    """Validate and update job assignees while preserving assigner SoD accountability."""
    changed = False
    newly_assigned_ids: list[int] = []
    newly_assigned_names: list[str] = []

    if assigned_to is not _UNSET:
        next_uid = _parse_optional_user_id(assigned_to)
        if next_uid is not None:
            target = _load_assignable_user(db, next_uid, actor)
            if next_uid != job.assigned_to:
                job.assigned_to = next_uid
                job.assigned_by_id = actor.id
                changed = True
                newly_assigned_ids.append(next_uid)
                newly_assigned_names.append(target.name)
            elif job.assigned_by_id is None:
                job.assigned_by_id = actor.id
                changed = True

            # Keep WorkOrderAssignment lead row consistent with Job.assigned_to (single lead, promote existing helper if needed)
            db.execute(
                update(m.WorkOrderAssignment)
                .where(
                    m.WorkOrderAssignment.job_id == job.id,
                    m.WorkOrderAssignment.user_id != next_uid,
                    m.WorkOrderAssignment.role_in_job == "lead",
                )
                .values(role_in_job="helper")
            )
            existing_target_row = db.scalar(
                select(m.WorkOrderAssignment).where(
                    m.WorkOrderAssignment.job_id == job.id,
                    m.WorkOrderAssignment.user_id == next_uid,
                )
            )
            if existing_target_row:
                if existing_target_row.role_in_job != "lead":
                    existing_target_row.role_in_job = "lead"
                    existing_target_row.assigned_by = actor.name
                    existing_target_row.assigned_at = utcnow()
            else:
                prof = db.scalar(select(m.TechnicianProfile).where(m.TechnicianProfile.user_id == next_uid))
                db.add(
                    m.WorkOrderAssignment(
                        organization_id=job.organization_id,
                        job_id=job.id,
                        user_id=next_uid,
                        shift_id=prof.shift_id if prof else None,
                        role_in_job="lead",
                        assigned_by=actor.name,
                    )
                )
        elif job.assigned_to is not None:
            # Unassigning must never clear assigned_by_id so approval restrictions remain intact
            job.assigned_to = None
            changed = True
            db.execute(
                delete(m.WorkOrderAssignment).where(
                    m.WorkOrderAssignment.job_id == job.id,
                    m.WorkOrderAssignment.role_in_job == "lead",
                )
            )

    if contractor_id is not _UNSET:
        next_cid = _parse_optional_user_id(contractor_id)
        if next_cid is not None:
            target_c = _load_assignable_user(db, next_cid, actor)
            if next_cid != job.contractor_id:
                job.contractor_id = next_cid
                job.assigned_by_id = actor.id
                changed = True
                newly_assigned_ids.append(next_cid)
                newly_assigned_names.append(target_c.name)
        elif job.contractor_id is not None:
            job.contractor_id = None
            changed = True

    if record_audit and newly_assigned_names:
        audit(
            db,
            actor,
            "assign",
            "job",
            job.id,
            f"Assigned #{job.id} to {', '.join(newly_assigned_names)}",
            organization_id=job.organization_id,
        )
    return changed, newly_assigned_ids


def _is_genuine_job_part_reservation(jp: m.JobPart) -> bool:
    """Return True only when explicit warehouse stock reservation provenance & quantity exist."""
    return (
        bool(getattr(jp, "is_stock_reserved", False))
        and (getattr(jp, "reservation_source", "") or "") == "warehouse_reservation"
        and getattr(jp, "reserved_stock_id", None) is not None
        and int(getattr(jp, "reserved_qty", 0) or 0) > 0
        and (getattr(jp, "status", "") or "") == "reserved"
    )


def _release_genuine_job_part(
    db: Session,
    job: m.Job,
    jp: m.JobPart,
    actor: m.User,
    *,
    target_status: str,
    tx_notes: str,
) -> bool:
    """
    Safely release only genuine warehouse reservations belonging to this job part.
    Unreserved BOM recommendations update status without touching InventoryStock.
    Inconsistent or ambiguous legacy reservations fail with HTTP 409 for rollback.
    """
    src = (getattr(jp, "reservation_source", "bom_recommended") or "bom_recommended")
    cur_status = (getattr(jp, "status", "reserved") or "reserved")

    if cur_status in ("returned", "issued"):
        return False

    if src == "legacy_ambiguous" and cur_status == "reserved":
        raise HTTPException(
            409,
            f"Job part #{jp.id} has an ambiguous historical reservation requiring manual inventory reconciliation.",
        )

    if not _is_genuine_job_part_reservation(jp):
        # Unreserved BOM recommendation: never touch warehouse reserved_qty or on_hand
        db.execute(
            update(m.JobPart)
            .where(
                m.JobPart.id == jp.id,
                m.JobPart.job_id == job.id,
                m.JobPart.is_stock_reserved == False,  # noqa: E712
                m.JobPart.status.in_(("recommended", "reserved")),
            )
            .values(status=target_status, reserved_qty=0)
        )
        return False

    qty_to_release = int(jp.reserved_qty or 0)
    stock_row = db.get(m.InventoryStock, jp.reserved_stock_id)
    if (
        stock_row is None
        or stock_row.organization_id != job.organization_id
        or stock_row.part_id != jp.part_id
        or (jp.warehouse_id is not None and stock_row.warehouse_id != jp.warehouse_id)
    ):
        raise HTTPException(409, "Inconsistent warehouse reservation ownership; release refused.")

    jp_res = db.execute(
        update(m.JobPart)
        .where(
            m.JobPart.id == jp.id,
            m.JobPart.job_id == job.id,
            m.JobPart.is_stock_reserved == True,  # noqa: E712
            m.JobPart.reservation_source == "warehouse_reservation",
            m.JobPart.reserved_stock_id == stock_row.id,
            m.JobPart.reserved_qty == qty_to_release,
            m.JobPart.reserved_qty > 0,
            m.JobPart.status == "reserved",
        )
        .values(
            status=target_status,
            reserved_qty=0,
            is_stock_reserved=False,
        )
    )
    if (jp_res.rowcount or 0) == 0:
        raise HTTPException(409, "Reservation state changed concurrently; release refused.")

    now_ts = utcnow()
    stock_res = db.execute(
        update(m.InventoryStock)
        .where(
            m.InventoryStock.id == stock_row.id,
            m.InventoryStock.organization_id == job.organization_id,
            m.InventoryStock.reserved_qty >= qty_to_release,
        )
        .values(
            reserved_qty=m.InventoryStock.reserved_qty - qty_to_release,
            updated_at=now_ts,
        )
    )
    if (stock_res.rowcount or 0) == 0:
        raise HTTPException(
            409,
            f"Warehouse reserved stock ({stock_row.reserved_qty}) is less than job reservation ({qty_to_release}); inventory reconciliation required.",
        )

    db.refresh(stock_row)
    db.refresh(jp)
    if jp.part:
        sync_part_total_stock(db, jp.part)
    record_inventory_tx(
        db,
        "unreserve",
        jp.part_id,
        stock_row.warehouse_id,
        qty_to_release,
        actor.name,
        job_id=job.id,
        reference=job.wo_number or f"WO-{job.id}",
        notes=tx_notes,
        organization_id=job.organization_id,
    )
    return True


def _missing_mandatory_checklist_steps(job: m.Job) -> list[int]:
    return sorted(
        int(c.step_number)
        for c in (job.checklists or [])
        if getattr(c, "is_mandatory", False) and not getattr(c, "is_completed", False)
    )


@app.post("/api/jobs/{job_id}/action/{action}")
def perform_job_action(
    job_id: int,
    action: str,
    body: dict = {},
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    job = _lock_job_in_tenant(db, job_id, user)

    req_perms = ACTION_PERMS.get(action)
    user_perms = set(get_user_permissions(user, db))
    if req_perms and not any(p in user_perms for p in req_perms) and "*" not in user_perms and user.role != "super_admin":
        raise HTTPException(403, f"Your role ({user.role}) is not allowed to '{action}' jobs.")

    if action == "approve" and (job.created_by == user.id or getattr(job, "assigned_by_id", None) == user.id):
        raise HTTPException(403, "Another authorized approver must approve this work order.")

    if action == "start" and not _is_assigned_worker_or_supervisor(db, job, user, user_perms):
        raise HTTPException(403, "Only the assigned technician or a supervisor can start this work order.")

    if action == "cancel":
        has_approve = "job.approve" in user_perms or "job.decide" in user_perms or "*" in user_perms or user.role == "super_admin"
        if job.created_by != user.id and not has_approve:
            raise HTTPException(403, "Only the work order creator or an authorized approver can cancel this work order.")
        if job.status not in ("created", "planned"):
            raise HTTPException(409, f"Cannot cancel a work order in '{job.status}' status.")

    allowed = job_actions(job, user, db)
    if action not in allowed and "*" not in user_perms and user.role != "super_admin":
        raise HTTPException(409, f"Cannot '{action}' a job that is in '{job.status}'.")

    now = utcnow()

    if action == "send":
        job.status = "sent_for_approval"
        job.sent_for_approval_at = now
        notify(db, users_with_role(db, "maintenance_manager", "maintenance_engineer", "admin", organization_id=job.organization_id), f"Job #{job.id} awaiting approval: {job.title}", f"/jobs/{job.id}", organization_id=job.organization_id)

    elif action == "plan":
        if job.status != "created":
            raise HTTPException(409, f"Cannot 'plan' a job that is in '{job.status}'.")
        job.status = "planned"
        _apply_job_assignment_update(
            db,
            job,
            user,
            assigned_to=body["assigned_to"] if "assigned_to" in body else _UNSET,
            contractor_id=body["contractor_id"] if "contractor_id" in body else _UNSET,
        )
        if "scheduled_start" in body and body["scheduled_start"]:
            start_str = body["scheduled_start"]
            job.scheduled_start = datetime.fromisoformat(start_str.replace("Z", "+00:00") if isinstance(start_str, str) else start_str)

    elif action == "approve":
        allowed_approve_statuses = (
            ("created", "planned", "sent_for_approval")
            if (user.role == "super_admin" or "*" in user_perms)
            else ("planned", "sent_for_approval")
        )
        app_res = db.execute(
            update(m.Job)
            .where(
                m.Job.id == job.id,
                m.Job.status.in_(allowed_approve_statuses),
                or_(m.Job.created_by.is_(None), m.Job.created_by != user.id),
                or_(m.Job.assigned_by_id.is_(None), m.Job.assigned_by_id != user.id),
            )
            .values(status="approved")
        )
        if (app_res.rowcount or 0) == 0:
            db.rollback()
            fresh_job = db.get(m.Job, job.id)
            if fresh_job and (fresh_job.created_by == user.id or getattr(fresh_job, "assigned_by_id", None) == user.id):
                raise HTTPException(403, "Another authorized approver must approve this work order.")
            raise HTTPException(409, f"Cannot 'approve' a job that is in '{fresh_job.status if fresh_job else job.status}'.")
        db.refresh(job)
        notify(db, [job.assigned_to, job.contractor_id], f"Job #{job.id} approved: {job.title}", f"/jobs/{job.id}", organization_id=job.organization_id)

    elif action == "reject":
        reason = body.get("reason", "").strip()
        if not reason:
            raise HTTPException(422, "Please state the reason for rejecting.")
        job.status = "rejected"
        job.rejection_reason = reason
        notify(db, [job.created_by], f"Job #{job.id} was rejected: {reason}", f"/jobs/{job.id}", organization_id=job.organization_id)

    elif action == "assign":
        _, newly_assigned = _apply_job_assignment_update(
            db,
            job,
            user,
            assigned_to=body["assigned_to"] if "assigned_to" in body else _UNSET,
            contractor_id=body["contractor_id"] if "contractor_id" in body else _UNSET,
        )
        for uid in newly_assigned:
            notify(db, [uid], f"Work order #{job.id} assigned to you: {job.title}", f"/jobs/{job.id}", organization_id=job.organization_id)

    elif action == "start":
        if job.loto_required and not job.loto_signed:
            raise HTTPException(400, "Safety violation: Cannot start work until Permit to Work / LOTO steps are signed off.")
        job.status = "in_progress"
        job.start_time = now

    elif action == "review":
        missing_steps = _missing_mandatory_checklist_steps(job)
        if missing_steps:
            steps_str = ", ".join(str(n) for n in missing_steps)
            raise HTTPException(
                409,
                f"Complete all mandatory checklist steps before submitting for review. Missing step(s): {steps_str}.",
            )
        job.status = "review"
        if "contractor_invoice_amount" in body and body["contractor_invoice_amount"] is not None:
            job.contractor_invoice_amount = _parse_nonneg_float(
                body["contractor_invoice_amount"], "Contractor invoice amount", min_value=0.0
            )
        if "contractor_invoice_ref" in body and body["contractor_invoice_ref"] is not None:
            raw_ref = body["contractor_invoice_ref"]
            if not isinstance(raw_ref, str):
                raise HTTPException(422, "Contractor invoice reference must be text.")
            job.contractor_invoice_ref = raw_ref.strip()[:80]
        notify(db, users_with_role(db, "maintenance_manager", "maintenance_engineer", "admin", organization_id=job.organization_id), f"Job #{job.id} submitted for review: {job.title}", f"/jobs/{job.id}", organization_id=job.organization_id)

    elif action == "close":
        missing_steps = _missing_mandatory_checklist_steps(job)
        if missing_steps:
            steps_str = ", ".join(str(n) for n in missing_steps)
            raise HTTPException(
                409,
                f"Complete all mandatory checklist steps before closing. Missing step(s): {steps_str}.",
            )
        if job.type == "repair" and not (job.breakdown_reason or body.get("breakdown_reason")):
            raise HTTPException(422, "Please record why it broke before closing.")

        verify_and_record_esig(
            db,
            user,
            "job",
            job.id,
            "job_close",
            body,
            "Verified work order completion and closure",
            organization_id=job.organization_id,
        )

        pre_close_status = job.status
        close_res = db.execute(
            update(m.Job)
            .where(
                m.Job.id == job.id,
                m.Job.status == pre_close_status,
                m.Job.status.notin_(CLOSED_JOB_PART_STATUSES),
            )
            .values(status="completed", end_time=now)
        )
        if (close_res.rowcount or 0) == 0:
            db.rollback()
            raise HTTPException(409, "Work order status changed concurrently; cannot close.")
        db.expire(job, ["parts", "checklists"])
        db.refresh(job)
        if job.type == "repair" or job.din_type == "repair":
            if not job.breakdown_start_at:
                job.breakdown_start_at = job.start_time or job.created_at or now
            if not job.breakdown_end_at:
                job.breakdown_end_at = now
            job.downtime_minutes = compute_job_downtime_minutes(job)

        if "action_taken" in body:
            job.action_taken = body["action_taken"]
        if "breakdown_reason" in body:
            job.breakdown_reason = body["breakdown_reason"]
        if "failure_mode" in body:
            job.failure_mode = body["failure_mode"]
        if "failure_cause" in body:
            job.failure_cause = body["failure_cause"]
        if "failure_effect" in body:
            job.failure_effect = body["failure_effect"]
        if "root_cause_analysis" in body:
            job.root_cause_analysis = body["root_cause_analysis"]
        if "corrective_action" in body:
            job.corrective_action = body["corrective_action"]
        if "preventive_action" in body:
            job.preventive_action = body["preventive_action"]

        default_wh = ensure_inventory_warehouses(db, organization_id=job.organization_id, site_id=job.site_id, create_if_missing=True)
        low_alert_recipients = users_with_role(db, "store_manager", "maintenance_manager", "admin", organization_id=job.organization_id)
        for jp in job.parts:
            part = jp.part
            cur_status = getattr(jp, "status", "reserved") or "reserved"
            if not part or cur_status in ("returned", "issued"):
                continue
            if (getattr(jp, "reservation_source", "") or "") == "legacy_ambiguous" and cur_status == "reserved":
                raise HTTPException(
                    409,
                    f"Job part #{jp.id} has an ambiguous historical reservation requiring manual inventory reconciliation.",
                )

            was_genuine = _is_genuine_job_part_reservation(jp)
            if not was_genuine and (
                cur_status == "recommended"
                or (getattr(jp, "reservation_source", "") or "") == "bom_recommended"
            ):
                # Unreserved BOM recommendations never reserved stock and must not deduct physical inventory on close.
                continue

            wh_id = getattr(jp, "warehouse_id", None) or default_wh.id
            stock_row = (
                db.get(m.InventoryStock, jp.reserved_stock_id)
                if was_genuine
                else db.scalar(
                    select(m.InventoryStock).where(
                        m.InventoryStock.warehouse_id == wh_id,
                        m.InventoryStock.part_id == part.id,
                    )
                )
            )
            if stock_row:
                issue_now = utcnow()
                qty_to_release = int(jp.reserved_qty or 0) if was_genuine else 0
                if was_genuine:
                    jp_issue_res = db.execute(
                        update(m.JobPart)
                        .where(
                            m.JobPart.id == jp.id,
                            m.JobPart.is_stock_reserved == True,  # noqa: E712
                            m.JobPart.reserved_qty == qty_to_release,
                            m.JobPart.status == "reserved",
                        )
                        .values(status="issued", reserved_qty=0, is_stock_reserved=False)
                    )
                else:
                    jp_issue_res = db.execute(
                        update(m.JobPart)
                        .where(
                            m.JobPart.id == jp.id,
                            m.JobPart.is_stock_reserved == False,  # noqa: E712
                            m.JobPart.status == cur_status,
                        )
                        .values(status="issued", reserved_qty=0)
                    )
                if (jp_issue_res.rowcount or 0) == 0:
                    raise HTTPException(
                        409,
                        f"Job part #{jp.id} reservation state changed concurrently; cannot complete closure.",
                    )
                qty_i = int(jp.qty or 0)
                if was_genuine:
                    st_res = db.execute(
                        update(m.InventoryStock)
                        .where(
                            m.InventoryStock.id == stock_row.id,
                            m.InventoryStock.reserved_qty >= qty_to_release,
                            m.InventoryStock.on_hand >= qty_i,
                            (m.InventoryStock.on_hand - qty_i) >= (m.InventoryStock.reserved_qty - qty_to_release),
                        )
                        .values(
                            reserved_qty=m.InventoryStock.reserved_qty - qty_to_release,
                            on_hand=m.InventoryStock.on_hand - qty_i,
                            updated_at=issue_now,
                        )
                    )
                    if (st_res.rowcount or 0) == 0:
                        raise HTTPException(
                            409,
                            f"Warehouse stock conflict for {part.name} (on_hand={stock_row.on_hand}, reserved={stock_row.reserved_qty}); inventory reconciliation required.",
                        )
                else:
                    st_res = db.execute(
                        update(m.InventoryStock)
                        .where(
                            m.InventoryStock.id == stock_row.id,
                            m.InventoryStock.on_hand >= qty_i,
                            (m.InventoryStock.on_hand - m.InventoryStock.reserved_qty) >= qty_i,
                        )
                        .values(
                            on_hand=m.InventoryStock.on_hand - qty_i,
                            updated_at=issue_now,
                        )
                    )
                    if (st_res.rowcount or 0) == 0:
                        raise HTTPException(
                            409,
                            f"Insufficient unreserved stock for {part.name} in warehouse (available {max(0, stock_row.on_hand - stock_row.reserved_qty)} < {qty_i}); cannot consume stock reserved for another work order.",
                        )
                db.refresh(stock_row)
                db.refresh(jp)
                sync_part_total_stock(db, part)
                record_inventory_tx(
                    db,
                    "issue",
                    part.id,
                    stock_row.warehouse_id,
                    jp.qty,
                    user.name,
                    job_id=job.id,
                    reference=job.wo_number or f"WO-{job.id}",
                    notes="Issued upon Work Order closure",
                    organization_id=job.organization_id,
                )
            else:
                part.stock = max(0, part.stock - jp.qty)

            if part.stock <= part.min_level:
                notify(
                    db,
                    low_alert_recipients,
                    f"Low stock alert: {part.name} ({part.sku}) down to {part.stock} {part.unit} (Min: {part.min_level})",
                    "/parts",
                    organization_id=job.organization_id,
                )

        if job.cost_centre:
            parts_cost = _job_parts_cost(job)
            labour_cost = job.labour_hours * job.labour_rate
            contractor_cost = job.contractor_invoice_amount or 0.0
            job.cost_centre.budget_spent += (parts_cost + labour_cost + contractor_cost)
            for jp in (job.parts or []):
                if (getattr(jp, "status", "reserved") or "reserved") not in ("returned", "recommended"):
                    jp.budget_charged_amount = float(jp.qty or 0) * float(jp.unit_cost or 0.0)

        # Update linked PM plan metrics upon PM WO completion
        if job.plan_id:
            linked_plan = db.get(m.MaintenancePlan, job.plan_id)
            if linked_plan:
                linked_plan.last_performed_at = now
                if job.asset:
                    linked_plan.last_reading_value = float(job.asset.running_hours or 0.0)
                if linked_plan.trigger_type == "calendar" and linked_plan.interval_days:
                    linked_plan.next_due_date = date.today() + timedelta(days=linked_plan.interval_days)

        # Trigger any post_breakdown event PM plans when a repair breakdown closes
        if job.type == "repair" or job.din_type == "repair":
            evaluate_pm_plans_logic(db, user, event_name="post_breakdown", asset_id=job.asset_id, include_escalation=False)

    elif action == "revise":
        job.status = "created"

    elif action == "cancel":
        reason = (body.get("reason") or "").strip()
        if not reason:
            raise HTTPException(422, "Please state the reason for cancelling.")
        cancel_res = db.execute(
            update(m.Job)
            .where(
                m.Job.id == job.id,
                m.Job.status.in_(("created", "planned")),
            )
            .values(status="cancelled", rejection_reason=reason)
        )
        if (cancel_res.rowcount or 0) == 0:
            db.rollback()
            raise HTTPException(409, "Work order has already been cancelled or moved to another status.")
        db.refresh(job)
        for jp in job.parts:
            _release_genuine_job_part(
                db,
                job,
                jp,
                user,
                target_status="returned",
                tx_notes=f"Released upon work order cancellation: {reason}",
            )
        notify(
            db,
            [job.assigned_to, job.contractor_id],
            f"Work order {job.wo_number or f'#{job.id}'} was cancelled: {reason}",
            f"/jobs/{job.id}",
            organization_id=job.organization_id,
        )

    audit_detail = f"Transitioned {job.wo_number} to {job.status}"
    if action in ("reject", "cancel") and job.rejection_reason:
        audit_detail = f"{audit_detail}: {job.rejection_reason}"
    audit(db, user, f"job_{action}", "job", job.id, audit_detail, organization_id=job.organization_id)
    db.commit()
    return job_dict(db, job, user)


@app.put("/api/jobs/{job_id}/assign")
def assign_job_direct(
    job_id: int,
    body: dict,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    job = load_in_tenant(db, m.Job, job_id, user)
    _assert_job_access(user, job)
    _require_any_perm(user, db, "workforce.dispatch")
    if job.status in ("completed", "closed", "rejected", "cancelled"):
        raise HTTPException(409, f"Cannot assign a work order in '{job.status}' status.")

    _, newly_assigned = _apply_job_assignment_update(
        db,
        job,
        user,
        assigned_to=body["assigned_to"] if "assigned_to" in body else _UNSET,
        contractor_id=body["contractor_id"] if "contractor_id" in body else _UNSET,
    )
    if job.assigned_to and job.assigned_to in newly_assigned:
        existing_lead = db.scalar(
            select(m.WorkOrderAssignment).where(
                m.WorkOrderAssignment.job_id == job.id,
                m.WorkOrderAssignment.user_id == job.assigned_to,
            )
        )
        if not existing_lead:
            prof = db.scalar(select(m.TechnicianProfile).where(m.TechnicianProfile.user_id == job.assigned_to))
            db.add(m.WorkOrderAssignment(
                organization_id=job.organization_id,
                job_id=job.id,
                user_id=job.assigned_to,
                shift_id=prof.shift_id if prof else None,
                role_in_job="lead",
                assigned_by=user.name,
            ))
    for uid in newly_assigned:
        notify(db, [uid], f"Work order #{job.id} assigned to you: {job.title}", f"/jobs/{job.id}", organization_id=job.organization_id)
    db.commit()
    db.refresh(job)
    return job_dict(db, job, user)


# ---------------------------------------------------------------- WORKFORCE, SHIFTS & SKILL ALLOCATION (SCR-034 to SCR-036)
def ensure_workforce_seeded(db: Session):
    """Lazily create blank workforce profiles for active technicians/engineers missing one."""
    created = False
    existing_uids = set(db.scalars(select(m.TechnicianProfile.user_id)).all())
    tech_users = db.scalars(
        select(m.User).where(
            m.User.role.in_(("technician", "maintenance_engineer")),
            func.coalesce(m.User.status, "active") != "inactive",
        )
    ).all()
    for u in tech_users:
        if u.id not in existing_uids:
            is_eng = u.role == "maintenance_engineer"
            u_org = getattr(u, "organization_id", None) or 1
            db.add(
                m.TechnicianProfile(
                    organization_id=u_org,
                    site_id=getattr(u, "site_id", None),
                    user_id=u.id,
                    employee_code=f"{'ENG' if is_eng else 'TECH'}-{u.id:03d}",
                    primary_trade="",
                    skills=[],
                    certifications=[],
                    shift_id=None,
                    availability="available",
                    hourly_rate=0.0,
                    phone=u.phone or "",
                )
            )
            created = True
    if created:
        db.flush()


@app.get("/api/shifts")
def list_shifts(
    response: Response,
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    stmt = tenant_scope(select(m.Shift), m.Shift, user).order_by(m.Shift.code, m.Shift.id)
    shifts = paginate(stmt, db, response, limit, offset, endpoint="/api/shifts")
    profiles = db.scalars(
        tenant_scope(
            select(m.TechnicianProfile).options(joinedload(m.TechnicianProfile.user)),
            m.TechnicianProfile,
            user,
        )
    ).all()
    active_profiles = [
        p for p in profiles if p.user and (getattr(p.user, "status", None) or "active") != "inactive"
    ]
    perms = set(get_user_permissions(user, db))
    can_view_all = user.role == "super_admin" or "*" in perms or "workforce.manage" in perms or "workforce.dispatch" in perms
    if not can_view_all:
        my_shift_ids = {p.shift_id for p in active_profiles if p.user_id == user.id and p.shift_id}
        shifts = [s for s in shifts if s.id in my_shift_ids]
    return [
        {
            "id": s.id,
            "code": s.code,
            "name": s.name,
            "start_time": s.start_time,
            "end_time": s.end_time,
            "site_id": s.site_id,
            "supervisor_name": s.supervisor_name,
            "active": s.active,
            "technician_count": (
                sum(1 for p in active_profiles if p.shift_id == s.id)
                if can_view_all
                else sum(1 for p in active_profiles if p.user_id == user.id and p.shift_id == s.id)
            ),
        }
        for s in shifts
    ]


class ShiftIn(BaseModel):
    code: str
    name: str
    start_time: str = "06:00"
    end_time: str = "14:00"
    site_id: int | None = None
    supervisor_name: str = ""
    active: bool = True


@app.post("/api/shifts", status_code=201)
def create_shift(body: ShiftIn, db: Session = Depends(get_db), user: m.User = Depends(require("workforce.manage"))):
    code = body.code.strip().upper()
    if not code or not body.name.strip():
        raise HTTPException(422, "Shift code and name are required.")
    if db.scalar(select(m.Shift).where(m.Shift.code == code)):
        raise HTTPException(409, f"Shift code '{code}' already exists.")
    site = load_in_tenant(db, m.Site, body.site_id, user) if body.site_id else None
    org_id = resolve_create_org(user, parent_org_id=(site.organization_id if site else None))
    sh = m.Shift(
        organization_id=org_id,
        code=code,
        name=body.name.strip(),
        start_time=body.start_time.strip(),
        end_time=body.end_time.strip(),
        site_id=body.site_id or getattr(user, "site_id", None),
        supervisor_name=body.supervisor_name.strip(),
        active=body.active,
    )
    db.add(sh)
    db.flush()
    audit(db, user, "create_shift", "shift", sh.id, f"Created shift {sh.code}: {sh.name}", organization_id=org_id)
    db.commit()
    db.refresh(sh)
    return {
        "id": sh.id,
        "code": sh.code,
        "name": sh.name,
        "start_time": sh.start_time,
        "end_time": sh.end_time,
        "supervisor_name": sh.supervisor_name,
        "active": sh.active,
        "technician_count": 0,
    }


@app.get("/api/technicians")
def list_technicians(
    skill: str = "",
    shift_id: int | None = None,
    availability: str = "",
    job_id: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """SCR-034: List technicians with skills, certifications, shift, open WO load & optional job skill match."""
    ensure_workforce_seeded(db)
    db.commit()

    if shift_id:
        load_in_tenant(db, m.Shift, shift_id, user)
    target_job = load_in_tenant(db, m.Job, job_id, user) if job_id else None
    if target_job is not None:
        _assert_job_access(user, target_job)

    profiles = db.scalars(
        tenant_scope(
            select(m.TechnicianProfile)
            .options(joinedload(m.TechnicianProfile.user), joinedload(m.TechnicianProfile.shift)),
            m.TechnicianProfile,
            user,
        ).order_by(m.TechnicianProfile.employee_code, m.TechnicianProfile.id)
    ).all()

    open_jobs = db.scalars(tenant_scope(select(m.Job).where(m.Job.status.in_(OPEN_STATES)), m.Job, user)).all()
    closed_jobs = db.scalars(tenant_scope(select(m.Job).where(m.Job.status.in_(("completed", "closed"))), m.Job, user)).all()
    job_text = f"{target_job.title} {target_job.description} {target_job.asset.category if target_job.asset else ''}".lower() if target_job else ""

    perms = set(get_user_permissions(user, db))
    can_view_all = user.role == "super_admin" or "*" in perms or "workforce.manage" in perms or "workforce.dispatch" in perms

    out = []
    for p in profiles:
        if not p.user or (getattr(p.user, "status", None) or "active") == "inactive":
            continue
        if not can_view_all and p.user_id != user.id:
            continue
        if shift_id and p.shift_id != shift_id:
            continue
        if availability and availability != "all" and p.availability != availability:
            continue
        skills_list = list(p.skills or [])
        certs_list = list(p.certifications or [])
        loto_certified = any("loto" in c.lower() for c in certs_list)
        if skill and not any(skill.lower() in s.lower() for s in skills_list + [p.primary_trade]):
            continue

        open_count = sum(1 for j in open_jobs if j.assigned_to == p.user_id)
        done_count = sum(1 for j in closed_jobs if j.assigned_to == p.user_id)

        match_score = 0
        if target_job:
            for s in skills_list + [p.primary_trade]:
                if s and s.lower() in job_text:
                    match_score += 2
            if getattr(target_job, "loto_required", False) and loto_certified:
                match_score += 2
            if p.availability == "available":
                match_score += 2
            match_score = max(0, match_score - open_count)

        out.append({
            "id": p.id,
            "user_id": p.user_id,
            "name": p.user.name,
            "email": p.user.email,
            "role": p.user.role,
            "employee_code": p.employee_code,
            "primary_trade": p.primary_trade,
            "skills": skills_list,
            "certifications": certs_list,
            "loto_certified": loto_certified,
            "shift_id": p.shift_id,
            "shift_code": p.shift.code if p.shift else None,
            "shift_name": p.shift.name if p.shift else "Unassigned",
            "availability": p.availability,
            "hourly_rate": p.hourly_rate,
            "phone": p.phone or p.user.phone or "",
            "open_wo_count": open_count,
            "completed_wo_count": done_count,
            "match_score": match_score,
        })

    if target_job:
        out.sort(key=lambda x: (-x["match_score"], x["open_wo_count"]))
    return out


class TechnicianProfileUpdateIn(BaseModel):
    employee_code: str | None = None
    primary_trade: str | None = None
    skills: list[str] | None = None
    certifications: list[str] | None = None
    shift_id: int | None = None
    availability: str | None = None
    hourly_rate: float | None = None
    phone: str | None = None


@app.put("/api/technicians/{user_id}")
def update_technician_profile(
    user_id: int,
    body: TechnicianProfileUpdateIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    user_perms = set(get_user_permissions(user, db))
    is_manager = user.role == "super_admin" or "*" in user_perms or "workforce.manage" in user_perms
    is_self = user.id == user_id
    if not is_manager and not is_self:
        raise HTTPException(403, "Not authorized to edit technician profile.")
    if not is_manager and is_self and any(
        v is not None for v in (body.employee_code, body.primary_trade, body.skills, body.certifications, body.shift_id, body.hourly_rate)
    ):
        raise HTTPException(403, "You may only update your own availability or phone.")

    target_user = load_in_tenant(db, m.User, user_id, user)
    if body.shift_id:
        load_in_tenant(db, m.Shift, body.shift_id, user)

    prof = db.scalar(select(m.TechnicianProfile).where(m.TechnicianProfile.user_id == user_id))
    if not prof:
        prof = m.TechnicianProfile(
            organization_id=target_user.organization_id or resolve_create_org(user),
            site_id=target_user.site_id,
            user_id=user_id,
            employee_code=f"{'ENG' if target_user.role == 'maintenance_engineer' else 'TECH'}-{user_id:03d}",
            primary_trade="",
            skills=[],
            certifications=[],
            shift_id=None,
            availability="available",
            hourly_rate=0.0,
            phone=target_user.phone or "",
        )
        db.add(prof)
        db.flush()

    if body.employee_code is not None:
        prof.employee_code = body.employee_code.strip()
    if body.primary_trade is not None:
        prof.primary_trade = body.primary_trade.strip()
    if body.skills is not None:
        prof.skills = [s.strip() for s in body.skills if s.strip()]
    if body.certifications is not None:
        prof.certifications = [c.strip() for c in body.certifications if c.strip()]
    if body.shift_id is not None:
        prof.shift_id = body.shift_id or None
    if body.availability is not None:
        if body.availability not in ("available", "busy", "off_shift", "on_leave"):
            raise HTTPException(422, "Invalid availability state.")
        prof.availability = body.availability
    if body.hourly_rate is not None:
        prof.hourly_rate = float(body.hourly_rate)
    if body.phone is not None:
        prof.phone = body.phone.strip()
    prof.updated_at = utcnow()

    audit(db, user, "update_technician_profile", "technician_profile", prof.id, f"Updated workforce profile for {target_user.name}", organization_id=prof.organization_id)
    db.commit()
    return {"message": "Technician profile updated.", "user_id": user_id, "availability": prof.availability, "shift_id": prof.shift_id}


class AssignmentIn(BaseModel):
    user_id: int
    role_in_job: str = "lead"  # lead | helper | inspector
    shift_id: int | None = None
    notes: str = ""


@app.get("/api/jobs/{job_id}/assignments")
def list_job_assignments(job_id: int, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    job = load_in_tenant(db, m.Job, job_id, user)
    _assert_job_access(user, job)
    is_contractor = user.role == "contractor"
    rows = db.scalars(
        tenant_scope(
            select(m.WorkOrderAssignment)
            .options(joinedload(m.WorkOrderAssignment.user))
            .where(m.WorkOrderAssignment.job_id == job_id),
            m.WorkOrderAssignment,
            user,
        ).order_by(m.WorkOrderAssignment.id.asc())
    ).all()
    return [
        {
            "id": a.id,
            "job_id": a.job_id,
            "user_id": a.user_id,
            "user_name": a.user.name if a.user else user_name(db, a.user_id),
            "role_in_job": a.role_in_job,
            "shift_id": a.shift_id,
            "assigned_by": "" if is_contractor else a.assigned_by,
            "assigned_at": a.assigned_at.isoformat() if a.assigned_at else None,
            "notes": a.notes,
        }
        for a in rows
    ]


@app.post("/api/jobs/{job_id}/assignments", status_code=201)
def assign_technician_to_job(
    job_id: int,
    body: AssignmentIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """SCR-035 / TC-005: Assign technician(s) to Work Order with shift tracking and instant notification."""
    job = _lock_job_in_tenant(db, job_id, user)
    _require_any_perm(user, db, "workforce.dispatch")
    if job.status in CLOSED_JOB_PART_STATUSES:
        raise HTTPException(409, f"Cannot assign a work order in '{job.status}' status.")
    clean_role = (body.role_in_job or "").strip().lower()
    if not clean_role:
        raise HTTPException(422, "Assignment role_in_job is required.")
    tech_user = _load_assignable_user(db, body.user_id, user)
    if body.shift_id:
        load_in_tenant(db, m.Shift, body.shift_id, user)

    lock_res = db.execute(
        update(m.Job)
        .where(m.Job.id == job.id, m.Job.status.notin_(CLOSED_JOB_PART_STATUSES))
        .values(status=m.Job.status)
    )
    if (lock_res.rowcount or 0) == 0:
        db.rollback()
        raise HTTPException(409, f"Cannot assign a work order in '{job.status}' status.")

    prof = db.scalar(select(m.TechnicianProfile).where(m.TechnicianProfile.user_id == body.user_id))
    shift_id = body.shift_id or (prof.shift_id if prof else None)

    if clean_role == "lead":
        # Prevent conflicting lead assignments by demoting any other existing lead to helper
        db.execute(
            update(m.WorkOrderAssignment)
            .where(
                m.WorkOrderAssignment.job_id == job_id,
                m.WorkOrderAssignment.user_id != body.user_id,
                m.WorkOrderAssignment.role_in_job == "lead",
            )
            .values(role_in_job="helper")
        )

    existing = db.scalar(
        select(m.WorkOrderAssignment).where(
            m.WorkOrderAssignment.job_id == job_id,
            m.WorkOrderAssignment.user_id == body.user_id,
        )
    )
    if existing:
        existing.role_in_job = clean_role
        existing.shift_id = shift_id
        existing.notes = body.notes.strip()
        existing.assigned_by = user.name
        existing.assigned_at = utcnow()
    else:
        db.add(
            m.WorkOrderAssignment(
                organization_id=job.organization_id,
                job_id=job_id,
                user_id=body.user_id,
                shift_id=shift_id,
                role_in_job=clean_role,
                assigned_by=user.name,
                notes=body.notes.strip(),
            )
        )
    db.flush()

    if clean_role == "lead":
        if job.assigned_to != body.user_id or job.assigned_by_id is None:
            job.assigned_to = body.user_id
            job.assigned_by_id = user.id
    else:
        if job.assigned_by_id is None or not existing:
            job.assigned_by_id = user.id
        if existing and job.assigned_to == body.user_id:
            # User was demoted from lead to helper; resync Job.assigned_to with remaining lead (or None)
            _sync_job_lead_assignment(db, job)

    notify(db, [body.user_id], f"Work order {job.wo_number or '#' + str(job.id)} assigned to you ({clean_role}): {job.title}", f"/jobs/{job.id}", organization_id=job.organization_id)
    audit(db, user, "assign_technician", "job", job.id, f"Assigned {tech_user.name} ({clean_role}) to {job.wo_number}", organization_id=job.organization_id)
    db.commit()
    db.refresh(job)
    return job_dict(db, job, user)


@app.delete("/api/jobs/{job_id}/assignments/{assign_id}")
def remove_job_assignment(
    job_id: int,
    assign_id: int,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    job = _lock_job_in_tenant(db, job_id, user)
    _require_any_perm(user, db, "workforce.dispatch")
    if job.status in CLOSED_JOB_PART_STATUSES:
        raise HTTPException(409, f"Cannot remove assignments on a work order in '{job.status}' status.")
    row = load_in_tenant(db, m.WorkOrderAssignment, assign_id, user)
    if row.job_id != job_id:
        raise HTTPException(404, "Assignment not found for this work order.")

    lock_res = db.execute(
        update(m.Job)
        .where(m.Job.id == job.id, m.Job.status.notin_(CLOSED_JOB_PART_STATUSES))
        .values(status=m.Job.status)
    )
    if (lock_res.rowcount or 0) == 0:
        db.rollback()
        raise HTTPException(409, f"Cannot remove assignments on a work order in '{job.status}' status.")

    prev_assigned_to = job.assigned_to
    removed_uid = row.user_id
    removed_role = row.role_in_job
    removed_name = user_name(db, removed_uid) or f"User #{removed_uid}"

    db.delete(row)
    db.flush()

    if removed_role == "lead" or prev_assigned_to == removed_uid:
        _sync_job_lead_assignment(db, job)

    new_assigned_to = job.assigned_to
    new_name = user_name(db, new_assigned_to) if new_assigned_to else "Unassigned"
    audit(
        db,
        user,
        "remove_assignment",
        "job",
        job.id,
        f"Removed {removed_name} ({removed_role}) from {job.wo_number}; lead assigned_to changed from {prev_assigned_to} to {new_assigned_to} ({new_name})",
        before_state={
            "assigned_to": prev_assigned_to,
            "removed_assignment_id": assign_id,
            "removed_user_id": removed_uid,
            "removed_role": removed_role,
        },
        after_state={"assigned_to": new_assigned_to},
        organization_id=job.organization_id,
    )
    db.commit()
    return {"message": "Assignment removed.", "assigned_to": new_assigned_to}


# ---------------------------------------------------------------- WORK DETAILS & PARTS
@app.put("/api/jobs/{job_id}/work")
def update_work_details(
    job_id: int,
    body: dict,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    job = load_in_tenant(db, m.Job, job_id, user)
    _assert_job_access(user, job)
    _require_any_perm(user, db, "job.work")
    if job.status not in ("in_progress", "review"):
        raise HTTPException(409, "This work order is closed and cannot be edited.")

    if "breakdown_reason" in body:
        job.breakdown_reason = body["breakdown_reason"]
    if "failure_mode" in body:
        job.failure_mode = body["failure_mode"]
    if "failure_cause" in body:
        job.failure_cause = body["failure_cause"]
    if "failure_effect" in body:
        job.failure_effect = body["failure_effect"]
    if "action_taken" in body:
        job.action_taken = body["action_taken"]
    if "labour_hours" in body:
        job.labour_hours = _parse_nonneg_float(body["labour_hours"], "Labour hours", min_value=0.0)
    if "labour_rate" in body:
        job.labour_rate = _parse_nonneg_float(body["labour_rate"], "Labour rate", min_value=0.0)
    if "contractor_invoice_amount" in body:
        job.contractor_invoice_amount = _parse_nonneg_float(
            body["contractor_invoice_amount"], "Contractor invoice amount", min_value=0.0
        )
    if "contractor_invoice_ref" in body:
        raw_ref = body["contractor_invoice_ref"]
        if raw_ref is None:
            job.contractor_invoice_ref = ""
        elif not isinstance(raw_ref, str):
            raise HTTPException(422, "Contractor invoice reference must be text.")
        else:
            job.contractor_invoice_ref = raw_ref.strip()[:80]

    db.commit()
    return job_dict(db, job, user)


def ensure_inventory_warehouses(
    db: Session,
    organization_id: int = 1,
    site_id: int | None = None,
    create_if_missing: bool = False,
) -> m.Warehouse | None:
    """Guarantee default warehouse(s) exist for the target organization and backfill SparePart stock."""
    wh_main = db.scalar(
        select(m.Warehouse)
        .where(m.Warehouse.organization_id == int(organization_id))
        .order_by(m.Warehouse.id.asc())
    )
    created = False
    if not wh_main:
        if int(organization_id) == 1:
            wh_main = m.Warehouse(
                organization_id=1,
                code="WH-MAIN",
                name="Central Maintenance Store",
                location_area="Plant A",
                manager_name="Meena Store",
                active=True,
            )
            wh_b = m.Warehouse(
                organization_id=1,
                code="WH-PLANT-B",
                name="Plant B Tool & Electrical Crib",
                location_area="Plant B",
                manager_name="Meena Store",
                active=True,
            )
            db.add_all([wh_main, wh_b])
            db.flush()
            created = True
        elif create_if_missing:
            wh_main = m.Warehouse(
                organization_id=int(organization_id),
                site_id=site_id,
                code=f"WH-ORG{int(organization_id)}-MAIN",
                name="Main Plant Store",
                location_area="Main Plant Store",
                manager_name="Store Manager",
                active=True,
            )
            db.add(wh_main)
            db.flush()
            created = True

    if wh_main:
        parts_with_stock = set(db.scalars(select(m.InventoryStock.part_id)).all())
        for p in db.scalars(select(m.SparePart).where(m.SparePart.organization_id == int(organization_id))).all():
            if p.id not in parts_with_stock:
                db.add(
                    m.InventoryStock(
                        organization_id=int(organization_id),
                        site_id=wh_main.site_id,
                        warehouse_id=wh_main.id,
                        part_id=p.id,
                        on_hand=int(p.stock or 0),
                        reserved_qty=0,
                        bin_code=p.location_bin or "A-1",
                    )
                )
                created = True
    if created:
        db.flush()
    return wh_main


def get_or_create_stock_row(db: Session, warehouse_id: int, part_id: int, bin_code: str = "A-1", organization_id: int | None = None) -> m.InventoryStock:
    row = db.scalar(
        select(m.InventoryStock).where(
            m.InventoryStock.warehouse_id == warehouse_id,
            m.InventoryStock.part_id == part_id,
        )
    )
    if not row:
        wh = db.get(m.Warehouse, warehouse_id)
        org_id = int(organization_id or (wh.organization_id if wh else 1))
        row = m.InventoryStock(
            organization_id=org_id,
            site_id=wh.site_id if wh else None,
            warehouse_id=warehouse_id,
            part_id=part_id,
            on_hand=0,
            reserved_qty=0,
            bin_code=bin_code or "A-1",
        )
        db.add(row)
        db.flush()
    return row


def sync_part_total_stock(db: Session, part: m.SparePart) -> tuple[int, int]:
    rows = db.scalars(select(m.InventoryStock).where(m.InventoryStock.part_id == part.id)).all()
    if not rows:
        return int(part.stock or 0), 0
    total_on_hand = sum(max(0, int(r.on_hand or 0)) for r in rows)
    total_reserved = sum(max(0, int(r.reserved_qty or 0)) for r in rows)
    part.stock = total_on_hand
    return total_on_hand, total_reserved


def record_inventory_tx(
    db: Session,
    tx_type: str,
    part_id: int,
    warehouse_id: int,
    qty: int,
    performed_by: str,
    job_id: int | None = None,
    to_warehouse_id: int | None = None,
    reference: str = "",
    notes: str = "",
    organization_id: int | None = None,
):
    wh = db.get(m.Warehouse, warehouse_id)
    org_id = int(organization_id or (wh.organization_id if wh else 1))
    db.add(
        m.InventoryTransaction(
            organization_id=org_id,
            site_id=wh.site_id if wh else None,
            tx_type=tx_type,
            part_id=part_id,
            warehouse_id=warehouse_id,
            to_warehouse_id=to_warehouse_id,
            qty=int(qty),
            job_id=job_id,
            reference=reference,
            notes=notes,
            performed_by=performed_by,
        )
    )


@app.post("/api/jobs/{job_id}/parts", status_code=201)
def add_job_part(
    job_id: int,
    body: dict,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    job = _lock_job_in_tenant(db, job_id, user)
    _require_any_perm(user, db, "job.work")
    if job.status in CLOSED_JOB_PART_STATUSES:
        raise HTTPException(409, f"Cannot add spare parts to a work order in '{job.status}' status.")
    part_id = _parse_whole_int(body.get("part_id"), "Part ID", min_value=1)
    qty = _parse_whole_int(body["qty"] if "qty" in body else 1, "Quantity", min_value=1)
    part = load_in_tenant(db, m.SparePart, part_id, user)

    lock_res = db.execute(
        update(m.Job)
        .where(m.Job.id == job.id, m.Job.status.notin_(CLOSED_JOB_PART_STATUSES))
        .values(status=m.Job.status)
    )
    if (lock_res.rowcount or 0) == 0:
        db.rollback()
        raise HTTPException(409, "Cannot add spare parts; work order is already closed.")

    wh_main = ensure_inventory_warehouses(db, organization_id=job.organization_id, site_id=job.site_id, create_if_missing=True)
    wh_id_raw = body.get("warehouse_id")
    if wh_id_raw:
        wh = load_in_tenant(db, m.Warehouse, int(wh_id_raw), user)
        stock_row = get_or_create_stock_row(db, wh.id, part.id, part.location_bin or "A-1", organization_id=job.organization_id)
    else:
        rows = db.scalars(
            select(m.InventoryStock).where(
                m.InventoryStock.part_id == part.id,
                m.InventoryStock.organization_id == job.organization_id,
            )
        ).all()
        stock_row = max(rows, key=lambda r: (r.on_hand - r.reserved_qty), default=None)
        if not stock_row:
            stock_row = get_or_create_stock_row(db, wh_main.id, part.id, part.location_bin or "A-1", organization_id=job.organization_id)

    now_ts = utcnow()
    res = db.execute(
        update(m.InventoryStock)
        .where(
            m.InventoryStock.id == stock_row.id,
            (m.InventoryStock.on_hand - m.InventoryStock.reserved_qty) >= qty,
        )
        .values(
            reserved_qty=m.InventoryStock.reserved_qty + qty,
            updated_at=now_ts,
        )
    )
    if (res.rowcount or 0) == 0:
        db.rollback()
        db.refresh(stock_row)
        avail = max(0, int(stock_row.on_hand or 0) - int(stock_row.reserved_qty or 0))
        raise HTTPException(409, f"Only {avail} available in stock.")
    db.refresh(stock_row)
    jp = m.JobPart(
        organization_id=job.organization_id,
        job_id=job.id,
        part_id=part.id,
        warehouse_id=stock_row.warehouse_id,
        reserved_stock_id=stock_row.id,
        reserved_qty=qty,
        is_stock_reserved=True,
        reservation_source="warehouse_reservation",
        qty=qty,
        unit_cost=part.unit_cost,
        status="reserved",
    )
    db.add(jp)
    record_inventory_tx(
        db,
        "reserve",
        part.id,
        stock_row.warehouse_id,
        qty,
        user.name,
        job_id=job.id,
        reference=job.wo_number or f"WO-{job.id}",
        notes=f"Reserved for {job.wo_number or job.title}",
        organization_id=job.organization_id,
    )
    db.commit()
    return job_dict(db, job, user)


@app.delete("/api/jobs/{job_id}/parts/{jp_id}")
def remove_job_part(
    job_id: int,
    jp_id: int,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    job = _lock_job_in_tenant(db, job_id, user)
    _require_any_perm(user, db, "job.work")
    if job.status in CLOSED_JOB_PART_STATUSES:
        raise HTTPException(409, f"Cannot remove spare parts from a work order in '{job.status}' status.")
    jp = load_in_tenant(db, m.JobPart, jp_id, user)
    if jp.job_id != job_id:
        raise HTTPException(404, "Work order part allocation not found.")
    cur_status = (getattr(jp, "status", "reserved") or "reserved").strip().lower()
    if cur_status in ("issued", "returned"):
        raise HTTPException(409, f"Cannot delete a spare part in '{cur_status}' status. Use the part return endpoint instead.")
    lock_res = db.execute(
        update(m.Job)
        .where(m.Job.id == job.id, m.Job.status.notin_(CLOSED_JOB_PART_STATUSES))
        .values(status=m.Job.status)
    )
    if (lock_res.rowcount or 0) == 0:
        db.rollback()
        raise HTTPException(409, "Cannot remove spare parts; work order is already closed.")
    if cur_status == "reserved" or getattr(jp, "reservation_source", "") == "legacy_ambiguous":
        _release_genuine_job_part(
            db,
            job,
            jp,
            user,
            target_status="returned",
            tx_notes="Reservation released",
        )
    db.delete(jp)
    db.commit()
    return {"message": "Part removed."}


@app.post("/api/jobs/{job_id}/parts/{jp_id}/return")
def return_job_part(
    job_id: int,
    jp_id: int,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """Return reserved or issued spare parts back to warehouse store (SCR-031)."""
    job = _lock_job_in_tenant(db, job_id, user)
    _require_any_perm(user, db, "job.work")
    jp = load_in_tenant(db, m.JobPart, jp_id, user)
    if jp.job_id != job_id:
        raise HTTPException(404, "Work order part allocation not found.")
    prev_status = getattr(jp, "status", "reserved") or "reserved"
    if prev_status == "returned":
        raise HTTPException(409, "Parts already returned to warehouse.")

    if prev_status == "issued":
        wh_main = ensure_inventory_warehouses(db, organization_id=job.organization_id, site_id=job.site_id, create_if_missing=True)
        wh_id = getattr(jp, "warehouse_id", None) or wh_main.id
        stock_row = (
            db.get(m.InventoryStock, jp.reserved_stock_id)
            if getattr(jp, "reserved_stock_id", None)
            else get_or_create_stock_row(db, wh_id, jp.part_id, organization_id=job.organization_id)
        )
        jp_res = db.execute(
            update(m.JobPart)
            .where(m.JobPart.id == jp.id, m.JobPart.status == "issued")
            .values(status="returned", reserved_qty=0, is_stock_reserved=False)
        )
        if (jp_res.rowcount or 0) == 0:
            raise HTTPException(409, "Parts already returned to warehouse.")
        now_ts = utcnow()
        qty_i = int(jp.qty or 0)
        db.execute(
            update(m.InventoryStock)
            .where(m.InventoryStock.id == stock_row.id)
            .values(
                on_hand=m.InventoryStock.on_hand + qty_i,
                updated_at=now_ts,
            )
        )
        db.refresh(stock_row)
        db.refresh(jp)
        if jp.part:
            sync_part_total_stock(db, jp.part)
        record_inventory_tx(
            db,
            "return",
            jp.part_id,
            stock_row.warehouse_id,
            jp.qty,
            user.name,
            job_id=job_id,
            reference=f"WO-{job_id}",
            notes="Returned unused material to store",
            organization_id=job.organization_id,
        )
        recorded_charged = float(getattr(jp, "budget_charged_amount", None) or 0.0)
        raw_return_val = float(jp.qty or 0) * float(jp.unit_cost or 0.0)
        credit_amt = min(recorded_charged, raw_return_val) if recorded_charged > 0 else 0.0
        if job.status in ("completed", "closed") and job.cost_centre_id and credit_amt > 0:
            credit_claim = db.execute(
                update(m.JobPart)
                .where(
                    m.JobPart.id == jp.id,
                    m.JobPart.status == "returned",
                    m.JobPart.budget_credited_on_return == False,  # noqa: E712
                )
                .values(budget_credited_on_return=True)
            )
            if (credit_claim.rowcount or 0) > 0:
                db.execute(
                    update(m.CostCentre)
                    .where(m.CostCentre.id == job.cost_centre_id)
                    .values(
                        budget_spent=case(
                            (m.CostCentre.budget_spent >= credit_amt, m.CostCentre.budget_spent - credit_amt),
                            else_=0.0,
                        )
                    )
                )
                audit(
                    db,
                    user,
                    "cost_centre_credit_return",
                    "cost_centre",
                    job.cost_centre_id,
                    f"Credited {credit_amt:.2f} back for returned part #{jp.id} on closed {job.wo_number or f'WO-{job.id}'}",
                    organization_id=job.organization_id,
                )
    else:
        _release_genuine_job_part(
            db,
            job,
            jp,
            user,
            target_status="returned",
            tx_notes="Returned unused material to store",
        )
    db.commit()
    db.refresh(job)
    return job_dict(db, job, user)


@app.get("/api/inventory/reconciliation")
def list_inventory_reconciliation(
    db: Session = Depends(get_db),
    user: m.User = Depends(require_any("part.view", "part.manage")),
):
    """Report legacy or ambiguous job_part reservations requiring manual reconciliation."""
    rows = db.scalars(
        tenant_scope(
            select(m.JobPart)
            .options(joinedload(m.JobPart.part), joinedload(m.JobPart.warehouse))
            .where(m.JobPart.reservation_source == "legacy_ambiguous"),
            m.JobPart,
            user,
        ).order_by(m.JobPart.id.asc())
    ).all()
    return {
        "ambiguous_count": len(rows),
        "items": [
            {
                "id": jp.id,
                "job_id": jp.job_id,
                "part_id": jp.part_id,
                "part_sku": jp.part.sku if jp.part else "",
                "part_name": jp.part.name if jp.part else "",
                "warehouse_id": jp.warehouse_id,
                "warehouse_name": jp.warehouse.name if jp.warehouse else None,
                "qty": jp.qty,
                "status": jp.status,
                "reservation_source": jp.reservation_source,
            }
            for jp in rows
        ],
    }


@app.post("/api/jobs/{job_id}/photos")
def upload_job_photo(
    job_id: int,
    file: UploadFile = File(...),
    note: str = Form(""),
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    job = load_in_tenant(db, m.Job, job_id, user)
    _assert_job_access(user, job)
    _require_any_perm(user, db, "job.work")

    filename, _ = save_validated_upload(file, f"wo_{job.id}", PHOTO_EXTENSIONS)

    p = m.JobPhoto(organization_id=job.organization_id, job_id=job.id, filename=filename, note=note)
    db.add(p)
    db.commit()
    return job_dict(db, job, user)


# ---------------------------------------------------------------- MULTI-WAREHOUSE INVENTORY & SPARE PARTS (SCR-029 to SCR-033)
@app.get("/api/warehouses")
def list_warehouses(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    ensure_inventory_warehouses(db, organization_id=getattr(user, "organization_id", None) or 1)
    db.commit()
    whs = db.scalars(tenant_scope(select(m.Warehouse), m.Warehouse, user).order_by(m.Warehouse.code)).all()
    stocks = db.scalars(tenant_scope(select(m.InventoryStock).options(joinedload(m.InventoryStock.part)), m.InventoryStock, user)).all()
    out = []
    for w in whs:
        wh_stocks = [s for s in stocks if s.warehouse_id == w.id]
        out.append({
            "id": w.id,
            "code": w.code,
            "name": w.name,
            "site_id": w.site_id,
            "location_area": w.location_area,
            "manager_name": w.manager_name,
            "active": w.active,
            "sku_count": sum(1 for s in wh_stocks if s.on_hand > 0),
            "total_units": sum(int(s.on_hand or 0) for s in wh_stocks),
            "total_reserved": sum(int(s.reserved_qty or 0) for s in wh_stocks),
            "inventory_value": round(sum((s.on_hand or 0) * (s.part.unit_cost if s.part else 0.0) for s in wh_stocks), 2),
        })
    return out


class WarehouseIn(BaseModel):
    code: str
    name: str
    site_id: int | None = None
    location_area: str = "Main Plant Store"
    manager_name: str = ""
    active: bool = True


@app.post("/api/warehouses", status_code=201)
def create_warehouse(body: WarehouseIn, db: Session = Depends(get_db), user: m.User = Depends(require("part.manage"))):
    code = body.code.strip().upper()
    if not code or not body.name.strip():
        raise HTTPException(422, "Warehouse code and name are required.")
    if db.scalar(select(m.Warehouse).where(m.Warehouse.code == code)):
        raise HTTPException(409, f"Warehouse code '{code}' already exists.")
    site = load_in_tenant(db, m.Site, body.site_id, user) if body.site_id else None
    org_id = resolve_create_org(user, parent_org_id=(site.organization_id if site else None))
    wh = m.Warehouse(
        organization_id=org_id,
        code=code,
        name=body.name.strip(),
        site_id=body.site_id or getattr(user, "site_id", None),
        location_area=body.location_area.strip() or "Main Plant",
        manager_name=body.manager_name.strip(),
        active=body.active,
    )
    db.add(wh)
    db.flush()
    audit(db, user, "create_warehouse", "warehouse", wh.id, f"Registered warehouse {wh.code}: {wh.name}", organization_id=org_id)
    db.commit()
    db.refresh(wh)
    return {"id": wh.id, "code": wh.code, "name": wh.name, "location_area": wh.location_area, "manager_name": wh.manager_name, "active": wh.active}


@app.get("/api/inventory/stock")
def list_inventory_stock(
    response: Response,
    warehouse_id: int | None = None,
    part_id: int | None = None,
    low_only: bool = False,
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    ensure_inventory_warehouses(db, organization_id=getattr(user, "organization_id", None) or 1)
    db.commit()
    stmt = (
        tenant_scope(
            select(m.InventoryStock).options(joinedload(m.InventoryStock.warehouse), joinedload(m.InventoryStock.part)),
            m.InventoryStock,
            user,
        )
        .join(m.InventoryStock.part)
        .join(m.InventoryStock.warehouse)
        .order_by(m.InventoryStock.warehouse_id, m.InventoryStock.part_id)
    )
    if warehouse_id:
        load_in_tenant(db, m.Warehouse, warehouse_id, user)
        stmt = stmt.where(m.InventoryStock.warehouse_id == warehouse_id)
    if part_id:
        load_in_tenant(db, m.SparePart, part_id, user)
        stmt = stmt.where(m.InventoryStock.part_id == part_id)
    if low_only:
        stmt = stmt.where(m.SparePart.stock <= m.SparePart.min_level)

    rows = paginate(stmt, db, response, limit, offset, endpoint="/api/inventory/stock")
    out = []
    for s in rows:
        avail = max(0, int(s.on_hand or 0) - int(s.reserved_qty or 0))
        is_low = s.part.stock <= s.part.min_level
        out.append({
            "id": s.id,
            "warehouse_id": s.warehouse_id,
            "warehouse_code": s.warehouse.code,
            "warehouse_name": s.warehouse.name,
            "part_id": s.part_id,
            "sku": s.part.sku,
            "part_name": s.part.name,
            "category": getattr(s.part, "category", "General") or "General",
            "unit": s.part.unit,
            "on_hand": int(s.on_hand or 0),
            "reserved_qty": int(s.reserved_qty or 0),
            "available_qty": avail,
            "min_level": s.part.min_level,
            "unit_cost": s.part.unit_cost,
            "bin_code": s.bin_code,
            "low": is_low,
        })
    return out


@app.get("/api/inventory/transactions")
def list_inventory_transactions(
    response: Response,
    warehouse_id: int | None = None,
    part_id: int | None = None,
    tx_type: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    stmt = tenant_scope(
        select(m.InventoryTransaction).options(
            joinedload(m.InventoryTransaction.part),
            joinedload(m.InventoryTransaction.warehouse),
            joinedload(m.InventoryTransaction.to_warehouse),
        ),
        m.InventoryTransaction,
        user,
    ).order_by(m.InventoryTransaction.created_at.desc(), m.InventoryTransaction.id.desc())
    if warehouse_id:
        load_in_tenant(db, m.Warehouse, warehouse_id, user)
        stmt = stmt.where(
            or_(
                m.InventoryTransaction.warehouse_id == warehouse_id,
                m.InventoryTransaction.to_warehouse_id == warehouse_id,
            )
        )
    if part_id:
        load_in_tenant(db, m.SparePart, part_id, user)
        stmt = stmt.where(m.InventoryTransaction.part_id == part_id)
    if tx_type and tx_type != "all":
        stmt = stmt.where(m.InventoryTransaction.tx_type == tx_type)
    if user.role == "contractor":
        own_job_ids = _contractor_own_job_ids(db, user)
        if not own_job_ids:
            return []
        stmt = stmt.where(m.InventoryTransaction.job_id.in_(own_job_ids))

    txs = paginate(stmt, db, response, limit, offset, default=500, endpoint="/api/inventory/transactions")
    is_contractor = user.role == "contractor"
    return [
        {
            "id": t.id,
            "tx_type": t.tx_type,
            "part_id": t.part_id,
            "part_sku": t.part.sku if t.part else "",
            "part_name": t.part.name if t.part else "Part",
            "warehouse_id": t.warehouse_id,
            "warehouse_name": t.warehouse.name if t.warehouse else "",
            "to_warehouse_id": t.to_warehouse_id,
            "to_warehouse_name": t.to_warehouse.name if t.to_warehouse else None,
            "qty": t.qty,
            "job_id": t.job_id,
            "reference": t.reference,
            "notes": t.notes,
            "performed_by": (t.performed_by if (not is_contractor or t.performed_by == user.name) else ""),
            "created_at": t.created_at.isoformat() if t.created_at else None,
        }
        for t in txs
    ]


class StockTransferIn(BaseModel):
    part_id: int
    from_warehouse_id: int
    to_warehouse_id: int
    qty: int
    bin_code: str = "A-1"
    notes: str = ""


@app.post("/api/inventory/transfer")
def transfer_inventory_stock(
    body: StockTransferIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("part.manage")),
):
    """Inter-warehouse spare parts stock transfer (SCR-031)."""
    if body.from_warehouse_id == body.to_warehouse_id:
        raise HTTPException(422, "Source and destination warehouses must be different.")
    if body.qty <= 0:
        raise HTTPException(422, "Transfer quantity must be positive.")

    part = load_in_tenant(db, m.SparePart, body.part_id, user)
    src_wh = load_in_tenant(db, m.Warehouse, body.from_warehouse_id, user)
    dst_wh = load_in_tenant(db, m.Warehouse, body.to_warehouse_id, user)

    src_stock = get_or_create_stock_row(db, src_wh.id, part.id, part.location_bin or "A-1", organization_id=src_wh.organization_id)
    dst_stock = get_or_create_stock_row(db, dst_wh.id, part.id, body.bin_code or part.location_bin or "A-1", organization_id=dst_wh.organization_id)

    now_ts = utcnow()
    res = db.execute(
        update(m.InventoryStock)
        .where(
            m.InventoryStock.id == src_stock.id,
            (m.InventoryStock.on_hand - m.InventoryStock.reserved_qty) >= body.qty,
        )
        .values(
            on_hand=m.InventoryStock.on_hand - body.qty,
            updated_at=now_ts,
        )
    )
    if (res.rowcount or 0) == 0:
        db.refresh(src_stock)
        avail = max(0, int(src_stock.on_hand or 0) - int(src_stock.reserved_qty or 0))
        raise HTTPException(409, f"Only {avail} available to transfer from {src_wh.name}.")

    dst_vals = {"on_hand": m.InventoryStock.on_hand + body.qty, "updated_at": now_ts}
    if body.bin_code:
        dst_vals["bin_code"] = body.bin_code.strip()
    db.execute(
        update(m.InventoryStock)
        .where(m.InventoryStock.id == dst_stock.id)
        .values(**dst_vals)
    )
    db.refresh(src_stock)
    db.refresh(dst_stock)

    sync_part_total_stock(db, part)
    record_inventory_tx(
        db,
        "transfer",
        part.id,
        src_wh.id,
        body.qty,
        user.name,
        to_warehouse_id=dst_wh.id,
        reference=f"{src_wh.code} -> {dst_wh.code}",
        notes=body.notes.strip() or f"Transferred {body.qty} {part.unit}",
        organization_id=part.organization_id,
    )
    audit(db, user, "stock_transfer", "spare_part", part.id, f"Transferred {body.qty} {part.unit} of {part.sku} from {src_wh.code} to {dst_wh.code}", organization_id=part.organization_id)
    db.commit()
    return {
        "message": f"Transferred {body.qty} {part.unit} from {src_wh.name} to {dst_wh.name}.",
        "part_id": part.id,
        "from_on_hand": src_stock.on_hand,
        "to_on_hand": dst_stock.on_hand,
        "total_stock": part.stock,
    }


def _serialize_spare_parts(db: Session, user: m.User, parts: list[m.SparePart]) -> list[dict]:
    all_stocks = db.scalars(tenant_scope(select(m.InventoryStock).options(joinedload(m.InventoryStock.warehouse)), m.InventoryStock, user)).all()
    by_part: dict[int, list[m.InventoryStock]] = {}
    for s in all_stocks:
        by_part.setdefault(s.part_id, []).append(s)

    out = []
    for p in parts:
        rows = by_part.get(p.id, [])
        reserved = sum(max(0, int(r.reserved_qty or 0)) for r in rows)
        available = max(0, int(p.stock or 0) - reserved)
        out.append({
            "id": p.id,
            "sku": p.sku,
            "name": p.name,
            "category": getattr(p, "category", "General") or "General",
            "unit": p.unit,
            "stock": p.stock,
            "reserved": reserved,
            "available": available,
            "min_level": p.min_level,
            "max_level": p.max_level,
            "vendor": p.vendor,
            "unit_cost": p.unit_cost,
            "location_bin": p.location_bin,
            "low": p.stock <= p.min_level,
            "order_qty": max(0, p.max_level - p.stock),
            "warehouses": [
                {
                    "warehouse_id": r.warehouse_id,
                    "warehouse_code": r.warehouse.code if r.warehouse else "",
                    "warehouse_name": r.warehouse.name if r.warehouse else "",
                    "on_hand": int(r.on_hand or 0),
                    "reserved": int(r.reserved_qty or 0),
                    "available": max(0, int(r.on_hand or 0) - int(r.reserved_qty or 0)),
                    "bin_code": r.bin_code,
                }
                for r in rows
            ],
        })
    return out


def _all_spare_parts_serialized(db: Session, user: m.User) -> list[dict]:
    ensure_inventory_warehouses(db, organization_id=getattr(user, "organization_id", None) or 1)
    db.commit()
    parts = db.scalars(tenant_scope(select(m.SparePart), m.SparePart, user).order_by(m.SparePart.name, m.SparePart.id)).all()
    return _serialize_spare_parts(db, user, parts)


@app.get("/api/spare_parts")
@app.get("/api/parts")
def list_spare_parts(
    response: Response,
    q: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    ensure_inventory_warehouses(db, organization_id=getattr(user, "organization_id", None) or 1)
    db.commit()
    stmt = tenant_scope(select(m.SparePart), m.SparePart, user).order_by(m.SparePart.name, m.SparePart.id)
    ql = q.strip().lower()
    if ql:
        like = f"%{ql}%"
        stmt = stmt.where(
            or_(
                func.lower(m.SparePart.name).like(like),
                func.lower(m.SparePart.sku).like(like),
                func.lower(m.SparePart.vendor).like(like),
            )
        )
    parts = paginate(stmt, db, response, limit, offset, endpoint="/api/parts")
    return _serialize_spare_parts(db, user, parts)


@app.post("/api/parts", status_code=201)
def create_spare_part(body: dict, db: Session = Depends(get_db), user: m.User = Depends(require("part.manage"))):
    clean_sku = str(body.get("sku") or "").strip()
    clean_name = str(body.get("name") or "").strip()
    if not clean_sku:
        raise HTTPException(422, "Spare part SKU is required.")
    if not clean_name:
        raise HTTPException(422, "Spare part name is required.")
    init_stock = _parse_whole_int(body["stock"] if "stock" in body else 0, "Opening stock", min_value=0)
    min_level = _parse_whole_int(body["min_level"] if "min_level" in body else 0, "Minimum level", min_value=0)
    max_level = _parse_whole_int(body["max_level"] if "max_level" in body else 0, "Maximum level", min_value=0)
    if max_level > 0 and max_level < min_level:
        raise HTTPException(422, "Maximum level cannot be less than minimum level.")
    unit_cost = _parse_nonneg_float(body["unit_cost"] if "unit_cost" in body else 0.0, "Unit cost", min_value=0.0)

    wh_arg = body.get("warehouse_id")
    wh = load_in_tenant(db, m.Warehouse, int(wh_arg), user) if wh_arg else None
    org_id = resolve_create_org(user, body.get("organization_id"), parent_org_id=(wh.organization_id if wh else None))
    wh_main = wh or ensure_inventory_warehouses(db, organization_id=org_id, site_id=getattr(user, "site_id", None), create_if_missing=True)
    wh_id = wh_main.id
    bin_loc = body.get("location_bin", "Warehouse A-1")
    p = m.SparePart(
        organization_id=org_id,
        sku=clean_sku,
        name=clean_name,
        category=body.get("category", "General"),
        unit=body.get("unit", "pcs"),
        stock=init_stock,
        min_level=min_level,
        max_level=max_level,
        vendor=body.get("vendor", ""),
        unit_cost=unit_cost,
        location_bin=bin_loc,
    )
    db.add(p)
    db.flush()
    db.add(m.InventoryStock(organization_id=org_id, site_id=wh_main.site_id, warehouse_id=wh_id, part_id=p.id, on_hand=init_stock, reserved_qty=0, bin_code=bin_loc))
    if init_stock > 0:
        record_inventory_tx(db, "stock_in", p.id, wh_id, init_stock, user.name, reference="INITIAL", notes="Opening spare part balance", organization_id=org_id)
    db.commit()
    db.refresh(p)
    return p


@app.post("/api/parts/{part_id}/stock")
def adjust_part_stock(part_id: int, body: dict, db: Session = Depends(get_db), user: m.User = Depends(require("part.manage"))):
    part = db.scalar(select(m.SparePart).where(m.SparePart.id == part_id).with_for_update())
    assert_same_tenant(user, part)
    if "qty" not in body:
        raise HTTPException(422, "Quantity is required and must be a whole number.")
    qty = _parse_whole_int(body["qty"], "Quantity")
    wh_arg = body.get("warehouse_id")
    if wh_arg:
        wh = load_in_tenant(db, m.Warehouse, int(wh_arg), user)
        wh_id = wh.id
    else:
        wh_main = ensure_inventory_warehouses(db, organization_id=part.organization_id, create_if_missing=True)
        wh_id = wh_main.id
    stock_row = get_or_create_stock_row(db, wh_id, part.id, part.location_bin or "A-1", organization_id=part.organization_id)
    now_ts = utcnow()
    adj_res = db.execute(
        update(m.InventoryStock)
        .where(
            m.InventoryStock.id == stock_row.id,
            (m.InventoryStock.on_hand + qty) >= 0,
            (m.InventoryStock.on_hand + qty) >= m.InventoryStock.reserved_qty,
        )
        .values(
            on_hand=m.InventoryStock.on_hand + qty,
            updated_at=now_ts,
        )
    )
    if (adj_res.rowcount or 0) == 0:
        db.rollback()
        fresh_row = db.get(m.InventoryStock, stock_row.id)
        cur_hand = int(fresh_row.on_hand or 0) if fresh_row else 0
        cur_res = int(fresh_row.reserved_qty or 0) if fresh_row else 0
        if cur_hand + qty < cur_res and cur_hand + qty >= 0:
            raise HTTPException(409, f"Cannot reduce stock below reserved quantity ({cur_res}).")
        raise HTTPException(409, f"Cannot adjust stock by {qty:+d}; current on-hand is {cur_hand} with {cur_res} reserved.")
    db.refresh(stock_row)
    sync_part_total_stock(db, part)
    record_inventory_tx(
        db,
        "stock_in" if qty >= 0 else "adjustment",
        part.id,
        wh_id,
        abs(qty),
        user.name,
        reference="MANUAL",
        notes=body.get("notes", f"Manual stock adjustment ({qty:+d})"),
        organization_id=part.organization_id,
    )
    audit(db, user, "stock_in", "spare_part", part.id, f"Adjusted {qty:+d} {part.unit} for {part.name}. Stock now {part.stock}", organization_id=part.organization_id)
    db.commit()
    return {"id": part.id, "name": part.name, "stock": part.stock}


# ---------------------------------------------------------------- ASSET BILL OF MATERIALS (BOM)
@app.get("/api/assets/{asset_id}/bom")
def get_asset_bom(asset_id: int, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    load_in_tenant(db, m.Asset, asset_id, user)
    items = db.scalars(tenant_scope(select(m.BOMItem).where(m.BOMItem.asset_id == asset_id), m.BOMItem, user)).all()
    return [
        {
            "id": b.id,
            "part_id": b.part_id,
            "sku": b.part.sku,
            "name": b.part.name,
            "unit": b.part.unit,
            "stock": b.part.stock,
            "qty_recommended": b.qty_recommended,
            "unit_cost": b.part.unit_cost,
            "notes": b.notes,
        }
        for b in items
    ]


@app.post("/api/assets/{asset_id}/bom", status_code=201)
def add_asset_bom_item(asset_id: int, body: dict, db: Session = Depends(get_db), user: m.User = Depends(require("bom.manage"))):
    asset = load_in_tenant(db, m.Asset, asset_id, user)
    part = load_in_tenant(db, m.SparePart, int(body["part_id"]), user)
    qty = int(body.get("qty_recommended", 1))
    notes = body.get("notes", "")

    bom = m.BOMItem(organization_id=asset.organization_id, asset_id=asset.id, part_id=part.id, qty_recommended=qty, notes=notes)
    db.add(bom)
    db.commit()
    return {"message": "Part added to asset Bill of Materials."}


# ---------------------------------------------------------------- PROCUREMENT WORKFLOW
@app.get("/api/procurement/requests")
def list_purchase_requests(
    response: Response,
    status: str = "",
    q: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("procurement.view")),
):
    stmt = (
        tenant_scope(select(m.PurchaseRequest).options(joinedload(m.PurchaseRequest.part)), m.PurchaseRequest, user)
        .outerjoin(m.PurchaseRequest.part)
        .order_by(m.PurchaseRequest.created_at.desc(), m.PurchaseRequest.id.desc())
    )
    if status and status != "all":
        stmt = stmt.where(m.PurchaseRequest.status == status)
    ql = q.strip().lower()
    if ql:
        like = f"%{ql}%"
        stmt = stmt.where(
            or_(
                func.lower(m.PurchaseRequest.pr_number).like(like),
                func.lower(m.PurchaseRequest.vendor).like(like),
                func.lower(m.SparePart.name).like(like),
                func.lower(m.SparePart.sku).like(like),
            )
        )
    reqs = paginate(stmt, db, response, limit, offset, endpoint="/api/procurement/requests", unique_results=True)
    return [
        {
            "id": r.id,
            "pr_number": r.pr_number,
            "part": {"id": r.part.id, "name": r.part.name, "sku": r.part.sku, "stock": r.part.stock},
            "qty": r.qty,
            "estimated_cost": r.estimated_cost,
            "vendor": r.vendor,
            "status": r.status,
            "rejection_reason": getattr(r, "rejection_reason", "") or "",
            "requested_by": user_name(db, r.requested_by),
            "approved_by": user_name(db, r.approved_by),
            "created_at": r.created_at.isoformat(),
        }
        for r in reqs
    ]


@app.post("/api/procurement/requests", status_code=201)
def create_purchase_request(body: dict, db: Session = Depends(get_db), user: m.User = Depends(require("procurement.manage"))):
    raw_part_id = body.get("part_id")
    if isinstance(raw_part_id, bool) or raw_part_id is None:
        raise HTTPException(422, "Valid part_id is required.")
    try:
        part_id = int(raw_part_id)
    except (TypeError, ValueError):
        raise HTTPException(422, "Valid part_id is required.")

    raw_qty = body.get("qty")
    if isinstance(raw_qty, bool) or raw_qty is None:
        raise HTTPException(422, "Quantity must be a whole number of at least 1")
    if isinstance(raw_qty, int):
        qty = raw_qty
    elif isinstance(raw_qty, str):
        q_str = raw_qty.strip()
        if not q_str or not (q_str.isascii() and q_str.isdigit()):
            raise HTTPException(422, "Quantity must be a whole number of at least 1")
        qty = int(q_str)
    else:
        raise HTTPException(422, "Quantity must be a whole number of at least 1")
    if qty < 1:
        raise HTTPException(422, "Quantity must be a whole number of at least 1")
    part = load_in_tenant(db, m.SparePart, part_id, user)
    org_id = resolve_create_org(user, parent_org_id=part.organization_id)

    n = (db.scalar(select(func.max(m.PurchaseRequest.id))) or 0) + 1
    pr = m.PurchaseRequest(
        organization_id=org_id,
        site_id=getattr(user, "site_id", None),
        pr_number=f"PR-{date.today().year}-{n:04d}",
        part_id=part.id,
        qty=qty,
        estimated_cost=qty * part.unit_cost,
        vendor=part.vendor or body.get("vendor", ""),
        requested_by=user.id,
        status="requested",
    )
    db.add(pr)
    db.flush()
    audit(
        db,
        user,
        "create_pr",
        "purchase_request",
        pr.id,
        f"Created {pr.pr_number} for {part.name} (qty {qty})",
        organization_id=org_id,
    )
    notify(
        db,
        users_with_role(db, "purchase_manager", "admin", "super_admin", organization_id=org_id),
        f"New Purchase Request {pr.pr_number} raised for {part.name} (qty: {qty})",
        "/procurement",
        organization_id=org_id,
    )
    db.commit()
    return {"id": pr.id, "pr_number": pr.pr_number, "message": "Purchase request created."}


@app.post("/api/procurement/requests/{pr_id}/action/{action}")
def procurement_action(
    pr_id: int,
    action: str,
    body: dict | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    if action not in ("approve", "reject", "order", "receive"):
        raise HTTPException(422, f"Unknown procurement action '{action}'.")

    pr = load_in_tenant(db, m.PurchaseRequest, pr_id, user)

    user_perms = set(get_user_permissions(user, db))
    has_all = "*" in user_perms or user.role == "super_admin"

    if action == "approve":
        if not (has_all or "procurement.approve" in user_perms):
            raise HTTPException(403, "Permission denied: procurement.approve required.")
        if pr.status not in ("requested", "pending", "submitted"):
            raise HTTPException(409, f"Cannot approve purchase request in status '{pr.status}'.")
        if pr.requested_by == user.id and user.role not in ("admin", "super_admin"):
            raise HTTPException(403, "Requester cannot approve their own purchase request.")
        pr.status = "approved"
        pr.approved_by = user.id
        audit(db, user, "approve_pr", "purchase_request", pr.id, f"Approved {pr.pr_number}", organization_id=pr.organization_id)
        notify(db, [pr.requested_by], f"Purchase Request {pr.pr_number} approved", "/procurement", organization_id=pr.organization_id)
    elif action == "reject":
        if not (has_all or "procurement.approve" in user_perms):
            raise HTTPException(403, "Permission denied: procurement.approve required.")
        if pr.status not in ("requested", "pending", "submitted"):
            raise HTTPException(409, f"Cannot reject purchase request in status '{pr.status}'.")
        if pr.requested_by == user.id and user.role not in ("admin", "super_admin"):
            raise HTTPException(403, "Requester cannot reject their own purchase request.")
        raw_reason = (body or {}).get("reason")
        if raw_reason is None:
            reason = ""
        elif not isinstance(raw_reason, str):
            raise HTTPException(422, "Rejection reason must be text.")
        else:
            reason = raw_reason.strip()[:300]
        pr.status = "rejected"
        pr.approved_by = user.id
        pr.rejection_reason = reason
        audit(db, user, "reject_pr", "purchase_request", pr.id, f"Rejected {pr.pr_number}" + (f": {reason}" if reason else ""), organization_id=pr.organization_id)
        notify(db, [pr.requested_by], f"Purchase Request {pr.pr_number} was rejected" + (f" ({reason})" if reason else ""), "/procurement", organization_id=pr.organization_id)
    elif action == "order":
        if not (has_all or "procurement.order" in user_perms):
            raise HTTPException(403, "Permission denied: procurement.order required.")
        if pr.status != "approved":
            raise HTTPException(409, f"Cannot order purchase request in status '{pr.status}'; must be 'approved'.")
        pr.status = "ordered"
        pr.ordered_at = utcnow()
        audit(db, user, "order_pr", "purchase_request", pr.id, f"Ordered {pr.pr_number}", organization_id=pr.organization_id)
        notify(db, [pr.requested_by], f"Purchase Request {pr.pr_number} has been ordered", "/procurement", organization_id=pr.organization_id)
    elif action == "receive":
        if not (has_all or "procurement.receive" in user_perms):
            raise HTTPException(403, "Permission denied: procurement.receive required.")
        if pr.status != "ordered":
            raise HTTPException(409, f"Cannot receive purchase request in status '{pr.status}'; must be 'ordered'.")
        now = utcnow()
        res = db.execute(
            update(m.PurchaseRequest)
            .where(m.PurchaseRequest.id == pr.id, m.PurchaseRequest.status == "ordered")
            .values(status="received", received_at=now)
        )
        if res.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Purchase request has already been received.")
        db.expire(pr)
        part_obj = db.get(m.SparePart, pr.part_id)
        wh_main = ensure_inventory_warehouses(db, organization_id=pr.organization_id, site_id=pr.site_id, create_if_missing=True)
        stock_row = get_or_create_stock_row(db, wh_main.id, part_obj.id, part_obj.location_bin or "A-1", organization_id=pr.organization_id)
        db.execute(
            update(m.InventoryStock)
            .where(m.InventoryStock.id == stock_row.id)
            .values(on_hand=m.InventoryStock.on_hand + pr.qty, updated_at=now)
        )
        db.refresh(stock_row)
        sync_part_total_stock(db, part_obj)
        record_inventory_tx(
            db,
            "stock_in",
            part_obj.id,
            wh_main.id,
            pr.qty,
            user.name,
            reference=pr.pr_number,
            notes=f"Received via {pr.pr_number}",
            organization_id=pr.organization_id,
        )
        audit(db, user, "receive_pr", "purchase_request", pr.id, f"Received {pr.qty} {part_obj.unit} of {part_obj.name}", organization_id=pr.organization_id)

    db.commit()
    db.refresh(pr)
    return {"id": pr.id, "status": pr.status}


# ---------------------------------------------------------------- CONDITION MONITORING & AUTO-WORK ORDERS
@app.get("/api/condition/readings")
def list_condition_readings(
    response: Response,
    asset_id: int | None = None,
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("reading.view")),
):
    stmt = tenant_scope(select(m.ConditionReading), m.ConditionReading, user).order_by(m.ConditionReading.recorded_at.desc())
    if asset_id:
        load_in_tenant(db, m.Asset, asset_id, user)
        stmt = stmt.where(m.ConditionReading.asset_id == asset_id)
    rows = paginate(stmt, db, response, limit, offset, default=50, endpoint="/api/condition/readings")
    return [
        {
            "id": r.id,
            "asset": {"id": r.asset.id, "code": r.asset.code, "name": r.asset.name},
            "metric": r.metric,
            "value": r.value,
            "unit": r.unit,
            "threshold_warning": r.threshold_warning,
            "threshold_critical": r.threshold_critical,
            "status": r.status,
            "recorded_by": r.recorded_by,
            "recorded_at": r.recorded_at.isoformat(),
            "notes": r.notes,
        }
        for r in rows
    ]


@app.post("/api/condition/readings", status_code=201)
def log_condition_reading(body: dict, db: Session = Depends(get_db), user: m.User = Depends(require("reading.log"))):
    asset_id = int(body["asset_id"])
    asset = load_in_tenant(db, m.Asset, asset_id, user)

    metric = body["metric"]
    val = _validate_reading_value(float(body["value"]))
    unit = body.get("unit", "")
    warn_th = float(body.get("threshold_warning", 0)) or None
    crit_th = float(body.get("threshold_critical", 0)) or None

    reading_status = "normal"
    if crit_th and val >= crit_th:
        reading_status = "critical"
    elif warn_th and val >= warn_th:
        reading_status = "warning"

    reading = m.ConditionReading(
        organization_id=asset.organization_id,
        site_id=asset.site_id,
        asset_id=asset.id,
        metric=metric,
        value=val,
        unit=unit,
        threshold_warning=warn_th,
        threshold_critical=crit_th,
        status=reading_status,
        recorded_by=user.name,
        notes=body.get("notes", ""),
    )
    db.add(reading)
    db.flush()

    if metric == "running_hours":
        asset.running_hours = val

    # Evaluate any condition or running_hours PM plans configured for this asset
    pm_eval = evaluate_pm_plans_logic(db, user, asset_id=asset.id, include_escalation=False)

    # Automatic Emergency Work Order Generation on Critical Threshold Breach (if no PM WO already opened)
    auto_wo = None
    if reading_status == "critical":
        existing = open_job_for(db, asset.id)
        if not existing:
            auto_wo = _insert_job_with_wo_retry(
                db,
                lambda wo_num: m.Job(
                    organization_id=asset.organization_id,
                    site_id=asset.site_id,
                    wo_number=wo_num,
                    type="repair",
                    din_type="repair",
                    asset_id=asset.id,
                    title=f"[Condition Alert] Critical {metric}: {val} {unit}",
                    description=f"Auto-generated work order triggered by threshold breach: {metric} reached {val} {unit} (Critical limit: {crit_th} {unit}).",
                    priority="critical",
                    status="approved",
                    due_date=date.today(),
                    created_by=user.id,
                    loto_required=True,
                ),
                organization_id=asset.organization_id,
            )
            audit(db, user, "auto_condition_wo", "job", auto_wo.id, f"Threshold breach: auto-created emergency WO {auto_wo.wo_number} on {asset.name}", organization_id=asset.organization_id)

    audit(db, user, "condition_reading", "condition_reading", reading.id, f"Logged {metric}={val} {unit} ({reading_status}) on {asset.name}", organization_id=asset.organization_id)
    db.commit()
    return {
        "id": reading.id,
        "status": reading_status,
        "auto_wo_created": bool(auto_wo) or len(pm_eval["generated_wos"]) > 0,
        "generated_pm_wos": pm_eval["generated_wos"],
        "message": "Reading recorded." + (" Work order generated!" if (auto_wo or pm_eval["generated_wos"]) else ""),
    }


# ---------------------------------------------------------------- UTILITIES & IOT TELEMETRY (SCR-043 to SCR-047)
MAX_SENSOR_MAGNITUDE = 1e9


def _validate_reading_value(value: float, sensor: m.IoTSensor | None = None) -> float:
    """Reject NaN/inf and absurd sensor magnitudes with HTTP 422."""
    try:
        val = float(value)
    except (TypeError, ValueError):
        raise HTTPException(422, "Sensor value must be a valid number.")
    if not math.isfinite(val) or abs(val) > MAX_SENSOR_MAGNITUDE:
        raise HTTPException(
            422,
            f"Sensor reading value out of valid range: must be finite and within [-{MAX_SENSOR_MAGNITUDE:g}, {MAX_SENSOR_MAGNITUDE:g}].",
        )
    min_v = getattr(sensor, "min_value", None) if sensor is not None else None
    max_v = getattr(sensor, "max_value", None) if sensor is not None else None
    if min_v is not None and val < float(min_v):
        raise HTTPException(422, f"Sensor reading {val} is below minimum allowed {min_v}.")
    if max_v is not None and val > float(max_v):
        raise HTTPException(422, f"Sensor reading {val} exceeds maximum allowed {max_v}.")
    return val


def _eval_sensor_status(value: float, operator: str, warn_th: float | None, crit_th: float | None) -> tuple[str, float | None]:
    op = (operator or ">=").strip()
    if op == "<=":
        if crit_th is not None and value <= crit_th:
            return "critical", crit_th
        if warn_th is not None and value <= warn_th:
            return "warning", warn_th
        return "normal", None
    if crit_th is not None and value >= crit_th:
        return "critical", crit_th
    if warn_th is not None and value >= warn_th:
        return "warning", warn_th
    return "normal", None


def ensure_iot_telemetry_seeded(db: Session):
    """Ensure utility asset tags, default IoT sensors, and initial meter readings exist."""
    created = False
    assets = db.scalars(select(m.Asset).order_by(m.Asset.id.asc())).all()
    for a in assets:
        if not a.utility_type:
            lname = (a.name or "").lower()
            if "compressor" in lname:
                a.utility_type = "compressor"
                created = True
            elif "generator" in lname:
                a.utility_type = "generator"
                created = True
            elif "boiler" in lname:
                a.utility_type = "boiler"
                created = True
            elif "chiller" in lname:
                a.utility_type = "chiller"
                created = True

    if not db.scalar(select(m.IoTSensor.id)) and assets:
        now = utcnow()
        comp = next((a for a in assets if a.utility_type == "compressor"), assets[0])
        gen = next((a for a in assets if a.utility_type == "generator"), assets[0])
        seed_sensors = [
            ("SNS-COMP-VIB", "Compressor Bearing Vibration", comp.id, "vibration", "mm/s", ">=", 4.5, 7.1, "GW-PLANT-A-01", 2.8),
            ("SNS-COMP-TEMP", "Compressor Discharge Temp", comp.id, "temperature", "°C", ">=", 75.0, 90.0, "GW-PLANT-A-01", 62.5),
            ("SNS-GEN-OIL", "Generator Lube Oil Pressure", gen.id, "oil_pressure", "bar", "<=", 2.5, 1.5, "GW-POWER-01", 3.8),
        ]
        for code, name, aid, metric, unit, op, wth, cth, gw, val in seed_sensors:
            tgt_a = next((x for x in assets if x.id == aid), None)
            a_org = tgt_a.organization_id if tgt_a else 1
            a_site = tgt_a.site_id if tgt_a else None
            db.add(
                m.IoTSensor(
                    organization_id=a_org,
                    site_id=a_site,
                    sensor_code=code,
                    name=name,
                    asset_id=aid,
                    metric=metric,
                    unit=unit,
                    operator=op,
                    warning_threshold=wth,
                    critical_threshold=cth,
                    gateway_id=gw,
                    last_value=val,
                    last_status="normal",
                    last_seen_at=now,
                    active=True,
                )
            )
            db.add(
                m.ConditionReading(
                    organization_id=a_org,
                    site_id=a_site,
                    asset_id=aid,
                    metric=metric,
                    value=val,
                    unit=unit,
                    threshold_warning=wth,
                    threshold_critical=cth,
                    status="normal",
                    recorded_by=gw,
                    recorded_at=now,
                    notes=f"Initial gateway baseline ({code})",
                )
            )
        created = True

    if not db.scalar(select(m.UtilityMeterReading.id)) and assets:
        util_assets = [a for a in assets if a.utility_type] or assets[:1]
        for a in util_assets[:2]:
            db.add(
                m.UtilityMeterReading(
                    organization_id=a.organization_id,
                    site_id=a.site_id,
                    asset_id=a.id,
                    utility_type=a.utility_type or "compressor",
                    meter_name="Main kWh Energy Meter",
                    reading_value=14250.0,
                    delta_consumption=185.0,
                    unit="kWh",
                    recorded_by="Shift Operator",
                    notes="Initial shift meter baseline",
                )
            )
        created = True

    if created:
        db.flush()


@app.get("/api/utilities/overview")
def get_utilities_overview(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    """SCR-043 & SCR-044: Utility Asset Register & Monitoring overview."""
    ensure_iot_telemetry_seeded(db)
    db.commit()

    util_assets = db.scalars(
        tenant_scope(
            select(m.Asset).options(joinedload(m.Asset.location)).where(m.Asset.utility_type.is_not(None)),
            m.Asset,
            user,
        ).order_by(m.Asset.code)
    ).all()
    sensors = db.scalars(tenant_scope(select(m.IoTSensor), m.IoTSensor, user)).all()
    alerts = db.scalars(tenant_scope(select(m.SensorAlert).where(m.SensorAlert.status == "active"), m.SensorAlert, user)).all()
    meters = db.scalars(
        tenant_scope(
            select(m.UtilityMeterReading).options(joinedload(m.UtilityMeterReading.asset)),
            m.UtilityMeterReading,
            user,
        ).order_by(m.UtilityMeterReading.recorded_at.desc(), m.UtilityMeterReading.id.desc()).limit(30)
    ).all()

    utilities_out = []
    for a in util_assets:
        a_sensors = [s for s in sensors if s.asset_id == a.id]
        a_alerts = [al for al in alerts if al.asset_id == a.id]
        latest_m = next((mr for mr in meters if mr.asset_id == a.id), None)
        utilities_out.append({
            "id": a.id,
            "code": a.code,
            "name": a.name,
            "utility_type": a.utility_type,
            "status": a.status,
            "criticality": a.criticality,
            "location": a.location.name if a.location else "Plant",
            "running_hours": float(a.running_hours or 0.0),
            "sensor_count": len(a_sensors),
            "active_alerts": len(a_alerts),
            "latest_meter": {
                "meter_name": latest_m.meter_name,
                "reading_value": latest_m.reading_value,
                "delta_consumption": latest_m.delta_consumption,
                "unit": latest_m.unit,
                "recorded_at": latest_m.recorded_at.isoformat(),
            } if latest_m else None,
        })

    return {
        "summary": {
            "total_utilities": len(utilities_out),
            "active_sensors": sum(1 for s in sensors if s.active),
            "active_alerts": len(alerts),
            "critical_alerts": sum(1 for al in alerts if al.severity == "critical"),
        },
        "utilities": utilities_out,
        "meter_readings": [
            {
                "id": mr.id,
                "asset_id": mr.asset_id,
                "asset_code": mr.asset.code if mr.asset else "",
                "asset_name": mr.asset.name if mr.asset else "Utility",
                "utility_type": mr.utility_type,
                "meter_name": mr.meter_name,
                "reading_value": mr.reading_value,
                "delta_consumption": mr.delta_consumption,
                "unit": mr.unit,
                "recorded_by": mr.recorded_by,
                "recorded_at": mr.recorded_at.isoformat() if mr.recorded_at else None,
                "notes": mr.notes,
            }
            for mr in meters
        ],
    }


class UtilityMeterIn(BaseModel):
    asset_id: int
    meter_name: str = "Main kWh Energy Meter"
    reading_value: float
    unit: str = "kWh"
    notes: str = ""


@app.post("/api/utilities/meters", status_code=201)
def log_utility_meter(
    body: UtilityMeterIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("reading.log")),
):
    asset = load_in_tenant(db, m.Asset, body.asset_id, user)
    if body.reading_value < 0:
        raise HTTPException(422, "Meter reading cannot be negative.")

    prev = db.scalar(
        select(m.UtilityMeterReading)
        .where(
            m.UtilityMeterReading.asset_id == asset.id,
            m.UtilityMeterReading.meter_name == body.meter_name.strip(),
        )
        .order_by(m.UtilityMeterReading.id.desc())
    )
    delta = round(max(0.0, float(body.reading_value) - float(prev.reading_value)), 2) if prev else 0.0
    mr = m.UtilityMeterReading(
        organization_id=asset.organization_id,
        site_id=asset.site_id,
        asset_id=asset.id,
        utility_type=asset.utility_type or "utility",
        meter_name=body.meter_name.strip(),
        reading_value=float(body.reading_value),
        delta_consumption=delta,
        unit=body.unit.strip() or "kWh",
        recorded_by=user.name,
        notes=body.notes.strip(),
    )
    db.add(mr)
    db.flush()
    audit(db, user, "utility_meter_log", "utility_meter", mr.id, f"Logged {mr.meter_name}={mr.reading_value} {mr.unit} (+{delta}) on {asset.code}", organization_id=asset.organization_id)
    db.commit()
    return {
        "id": mr.id,
        "asset_id": mr.asset_id,
        "meter_name": mr.meter_name,
        "reading_value": mr.reading_value,
        "delta_consumption": mr.delta_consumption,
        "unit": mr.unit,
    }


@app.get("/api/iot/sensors")
def list_iot_sensors(
    asset_id: int | None = None,
    status: str = "",
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    ensure_iot_telemetry_seeded(db)
    db.commit()
    stmt = tenant_scope(select(m.IoTSensor).options(joinedload(m.IoTSensor.asset)), m.IoTSensor, user).order_by(m.IoTSensor.sensor_code)
    if asset_id:
        load_in_tenant(db, m.Asset, asset_id, user)
        stmt = stmt.where(m.IoTSensor.asset_id == asset_id)
    if status and status != "all":
        stmt = stmt.where(m.IoTSensor.last_status == status)
    return [
        {
            "id": s.id,
            "sensor_code": s.sensor_code,
            "name": s.name,
            "asset_id": s.asset_id,
            "asset_code": s.asset.code if s.asset else "",
            "asset_name": s.asset.name if s.asset else "Equipment",
            "metric": s.metric,
            "unit": s.unit,
            "operator": s.operator,
            "warning_threshold": s.warning_threshold,
            "critical_threshold": s.critical_threshold,
            "gateway_id": s.gateway_id,
            "polling_interval_sec": s.polling_interval_sec,
            "last_value": s.last_value,
            "last_status": s.last_status,
            "last_seen_at": s.last_seen_at.isoformat() if s.last_seen_at else None,
            "active": s.active,
        }
        for s in db.scalars(stmt).all()
    ]


class IoTSensorIn(BaseModel):
    sensor_code: str
    name: str
    asset_id: int
    metric: str
    unit: str = ""
    operator: str = ">="
    warning_threshold: float | None = None
    critical_threshold: float | None = None
    gateway_id: str = "GW-PLANT-A-01"
    polling_interval_sec: int = 60


@app.post("/api/iot/sensors", status_code=201)
def create_iot_sensor(
    body: IoTSensorIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("reading.log")),
):
    code = body.sensor_code.strip().upper()
    if not code or not body.name.strip():
        raise HTTPException(422, "Sensor code and name are required.")
    asset = load_in_tenant(db, m.Asset, body.asset_id, user)
    org_id = resolve_create_org(user, parent_org_id=asset.organization_id)
    if db.scalar(
        select(m.IoTSensor).where(
            m.IoTSensor.organization_id == org_id,
            m.IoTSensor.sensor_code == code,
        )
    ):
        raise HTTPException(409, f"Sensor '{code}' already exists.")
    sns = m.IoTSensor(
        organization_id=org_id,
        site_id=asset.site_id,
        sensor_code=code,
        name=body.name.strip(),
        asset_id=asset.id,
        metric=body.metric.strip(),
        unit=body.unit.strip(),
        operator=(body.operator or ">=").strip(),
        warning_threshold=body.warning_threshold,
        critical_threshold=body.critical_threshold,
        gateway_id=body.gateway_id.strip() or "GW-PLANT-A-01",
        polling_interval_sec=max(5, int(body.polling_interval_sec or 60)),
    )
    db.add(sns)
    db.flush()
    audit(db, user, "create_sensor", "iot_sensor", sns.id, f"Registered IoT sensor {sns.sensor_code} on {asset.code}", organization_id=org_id)
    db.commit()
    db.refresh(sns)
    return {"id": sns.id, "sensor_code": sns.sensor_code, "name": sns.name, "asset_id": sns.asset_id}


class IoTSensorUpdateIn(BaseModel):
    warning_threshold: float | None = None
    critical_threshold: float | None = None
    operator: str | None = None
    gateway_id: str | None = None
    active: bool | None = None


@app.put("/api/iot/sensors/{sensor_id}")
def update_iot_sensor(
    sensor_id: int,
    body: IoTSensorUpdateIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    if user.role not in ("admin", "super_admin", "maintenance_manager", "maintenance_engineer"):
        raise HTTPException(403, "Only Maintenance Managers or Engineers can modify sensor thresholds.")
    sns = load_in_tenant(db, m.IoTSensor, sensor_id, user)
    if body.warning_threshold is not None:
        sns.warning_threshold = body.warning_threshold
    if body.critical_threshold is not None:
        sns.critical_threshold = body.critical_threshold
    if body.operator is not None:
        sns.operator = body.operator.strip()
    if body.gateway_id is not None:
        sns.gateway_id = body.gateway_id.strip()
    if body.active is not None:
        sns.active = body.active
    audit(db, user, "update_sensor", "iot_sensor", sns.id, f"Updated thresholds for {sns.sensor_code}", organization_id=sns.organization_id)
    db.commit()
    return {"id": sns.id, "sensor_code": sns.sensor_code, "active": sns.active}


class IoTIngestIn(BaseModel):
    sensor_code: str
    value: float
    notes: str = ""


@app.post("/api/iot/ingest", status_code=201)
def ingest_iot_telemetry(
    body: IoTIngestIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("reading.log")),
):
    """SCR-046 & SCR-047: Ingest IoT gateway reading, validate range, dedup/auto-resolve alerts, and trigger WOs."""
    code = body.sensor_code.strip().upper()
    sns_stmt = (
        tenant_scope(
            select(m.IoTSensor)
            .options(joinedload(m.IoTSensor.asset))
            .where(m.IoTSensor.sensor_code == code),
            m.IoTSensor,
            user,
        )
        .order_by(
            case((m.IoTSensor.organization_id == (getattr(user, "organization_id", None) or 1), 0), else_=1),
            m.IoTSensor.id.asc(),
        )
    )
    sns = db.scalars(sns_stmt).first()
    assert_same_tenant(user, sns)
    val = _validate_reading_value(body.value, sns)
    asset = sns.asset or db.get(m.Asset, sns.asset_id)
    now = utcnow()
    status_str, breached_th = _eval_sensor_status(val, sns.operator, sns.warning_threshold, sns.critical_threshold)

    sns.last_value = val
    sns.last_status = status_str
    sns.last_seen_at = now

    reading = m.ConditionReading(
        organization_id=sns.organization_id,
        site_id=sns.site_id,
        asset_id=sns.asset_id,
        metric=sns.metric,
        value=val,
        unit=sns.unit,
        threshold_warning=sns.warning_threshold,
        threshold_critical=sns.critical_threshold,
        status=status_str,
        recorded_by=sns.gateway_id or user.name,
        recorded_at=now,
        notes=body.notes.strip() or f"IoT gateway {sns.sensor_code}",
    )
    db.add(reading)
    db.flush()

    pm_eval = evaluate_pm_plans_logic(db, user, asset_id=sns.asset_id, include_escalation=False)

    alert = None
    auto_wo = None
    aname = asset.name if asset else "Equipment"
    if status_str in ("warning", "critical"):
        if status_str == "critical":
            existing_job = open_job_for(db, sns.asset_id)
            if not existing_job:
                auto_wo = _insert_job_with_wo_retry(
                    db,
                    lambda wo_num: m.Job(
                        organization_id=sns.organization_id,
                        site_id=sns.site_id,
                        wo_number=wo_num,
                        type="repair",
                        din_type="repair",
                        asset_id=sns.asset_id,
                        title=f"[IoT Alert] {sns.sensor_code}: {sns.metric} = {val} {sns.unit}",
                        description=f"Auto-created from IoT sensor {sns.sensor_code} ({sns.gateway_id}). Value {val} {sns.unit} breached critical limit {breached_th} {sns.unit}.",
                        priority="critical",
                        status="approved",
                        due_date=date.today(),
                        created_by=user.id,
                        loto_required=True,
                    ),
                    organization_id=sns.organization_id,
                )
                audit(db, user, "auto_iot_wo", "job", auto_wo.id, f"IoT critical breach on {sns.sensor_code} created {auto_wo.wo_number}", organization_id=sns.organization_id)

        msg = f"{sns.sensor_code} ({aname}): {sns.metric} reached {val} {sns.unit} ({status_str.upper()} threshold: {breached_th})"
        existing_active = db.scalar(
            select(m.SensorAlert)
            .where(m.SensorAlert.sensor_id == sns.id, m.SensorAlert.status == "active")
            .order_by(m.SensorAlert.id.desc())
        )
        if existing_active:
            escalated = existing_active.severity == "warning" and status_str == "critical"
            existing_active.value = val
            existing_active.last_seen_at = now
            existing_active.occurrence_count = int(getattr(existing_active, "occurrence_count", 1) or 1) + 1
            if escalated:
                existing_active.severity = "critical"
                existing_active.threshold = breached_th
                existing_active.message = msg
            elif existing_active.severity == status_str:
                existing_active.threshold = breached_th
                existing_active.message = msg
            if auto_wo and not existing_active.job_id:
                existing_active.job_id = auto_wo.id
            alert = existing_active
            db.flush()
            if escalated:
                recips = users_with_role(db, "maintenance_manager", "maintenance_engineer", "technician", "admin", organization_id=sns.organization_id)
                notify(db, recips, f"IoT CRITICAL Alert (Escalated): {sns.sensor_code} on {aname} ({val} {sns.unit})", "/utilities", organization_id=sns.organization_id)
        else:
            alert = m.SensorAlert(
                organization_id=sns.organization_id,
                site_id=sns.site_id,
                sensor_id=sns.id,
                asset_id=sns.asset_id,
                severity=status_str,
                metric=sns.metric,
                value=val,
                threshold=breached_th,
                unit=sns.unit,
                message=msg,
                status="active",
                occurrence_count=1,
                last_seen_at=now,
                job_id=auto_wo.id if auto_wo else None,
            )
            db.add(alert)
            db.flush()
            recips = users_with_role(db, "maintenance_manager", "maintenance_engineer", "technician", "admin", organization_id=sns.organization_id)
            notify(db, recips, f"IoT {status_str.upper()} Alert: {sns.sensor_code} on {aname} ({val} {sns.unit})", "/utilities", organization_id=sns.organization_id)
    else:
        active_alerts = db.scalars(
            select(m.SensorAlert).where(
                m.SensorAlert.sensor_id == sns.id,
                m.SensorAlert.status == "active",
            )
        ).all()
        for act_alert in active_alerts:
            act_alert.status = "resolved"
            act_alert.resolved_by = sns.gateway_id or user.name or "Auto-Resolve"
            act_alert.resolved_at = now
            act_alert.last_seen_at = now
            audit(
                db,
                user,
                "sensor_alert_auto_resolve",
                "sensor_alert",
                act_alert.id,
                f"Auto-resolved alert #{act_alert.id} when {sns.sensor_code} returned to normal ({val} {sns.unit})",
                organization_id=sns.organization_id,
            )

    audit(db, user, "iot_ingest", "iot_sensor", sns.id, f"Ingested {sns.sensor_code}={val} {sns.unit} ({status_str})", organization_id=sns.organization_id)
    db.commit()
    return {
        "reading_id": reading.id,
        "sensor_code": sns.sensor_code,
        "value": val,
        "status": status_str,
        "alert_id": alert.id if alert else None,
        "auto_wo_id": auto_wo.id if auto_wo else None,
        "auto_wo_number": auto_wo.wo_number if auto_wo else None,
        "generated_pm_wos": pm_eval["generated_wos"],
    }


@app.get("/api/iot/dashboard")
def get_iot_dashboard(
    sensor_id: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """SCR-046: Live IoT telemetry dashboard with time-series history."""
    ensure_iot_telemetry_seeded(db)
    db.commit()

    if sensor_id:
        load_in_tenant(db, m.IoTSensor, sensor_id, user)
    sensors = db.scalars(tenant_scope(select(m.IoTSensor).options(joinedload(m.IoTSensor.asset)), m.IoTSensor, user).order_by(m.IoTSensor.sensor_code)).all()
    selected = next((s for s in sensors if s.id == sensor_id), None) if sensor_id else (sensors[0] if sensors else None)
    history = []
    if selected:
        rows = db.scalars(
            tenant_scope(
                select(m.ConditionReading).where(m.ConditionReading.asset_id == selected.asset_id, m.ConditionReading.metric == selected.metric),
                m.ConditionReading,
                user,
            ).order_by(m.ConditionReading.recorded_at.desc(), m.ConditionReading.id.desc()).limit(30)
        ).all()
        history = [
            {
                "id": r.id,
                "time": r.recorded_at.strftime("%H:%M") if r.recorded_at else "",
                "recorded_at": r.recorded_at.isoformat() if r.recorded_at else None,
                "value": r.value,
                "status": r.status,
            }
            for r in reversed(rows)
        ]

    active_alerts = db.scalar(tenant_scope(select(func.count(m.SensorAlert.id)).where(m.SensorAlert.status == "active"), m.SensorAlert, user)) or 0
    return {
        "summary": {
            "total_sensors": len(sensors),
            "healthy_sensors": sum(1 for s in sensors if s.last_status == "normal"),
            "warning_sensors": sum(1 for s in sensors if s.last_status == "warning"),
            "critical_sensors": sum(1 for s in sensors if s.last_status == "critical"),
            "active_alerts": active_alerts,
        },
        "selected_sensor": {
            "id": selected.id,
            "sensor_code": selected.sensor_code,
            "name": selected.name,
            "metric": selected.metric,
            "unit": selected.unit,
            "warning_threshold": selected.warning_threshold,
            "critical_threshold": selected.critical_threshold,
        } if selected else None,
        "history": history,
    }


@app.get("/api/iot/alerts")
def list_iot_alerts(
    response: Response,
    status: str = "",
    severity: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """SCR-047: Sensor Alerts list."""
    stmt = tenant_scope(
        select(m.SensorAlert).options(joinedload(m.SensorAlert.sensor), joinedload(m.SensorAlert.asset)),
        m.SensorAlert,
        user,
    ).order_by(m.SensorAlert.created_at.desc(), m.SensorAlert.id.desc())
    if status and status != "all":
        stmt = stmt.where(m.SensorAlert.status == status)
    if severity and severity != "all":
        stmt = stmt.where(m.SensorAlert.severity == severity)
    alerts = paginate(stmt, db, response, limit, offset, default=100, endpoint="/api/iot/alerts")
    return [
        {
            "id": a.id,
            "sensor_id": a.sensor_id,
            "sensor_code": a.sensor.sensor_code if a.sensor else "",
            "asset_id": a.asset_id,
            "asset_code": a.asset.code if a.asset else "",
            "asset_name": a.asset.name if a.asset else "Equipment",
            "severity": a.severity,
            "metric": a.metric,
            "value": a.value,
            "threshold": a.threshold,
            "unit": a.unit,
            "message": a.message,
            "status": a.status,
            "occurrence_count": int(getattr(a, "occurrence_count", 1) or 1),
            "last_seen_at": a.last_seen_at.isoformat() if getattr(a, "last_seen_at", None) else None,
            "acknowledged_by": a.acknowledged_by,
            "acknowledged_at": a.acknowledged_at.isoformat() if a.acknowledged_at else None,
            "resolved_by": a.resolved_by,
            "resolved_at": a.resolved_at.isoformat() if a.resolved_at else None,
            "job_id": a.job_id,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        }
        for a in alerts
    ]


@app.post("/api/iot/alerts/{alert_id}/action/{action}")
def sensor_alert_action(
    alert_id: int,
    action: str,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    if user.role not in ("admin", "super_admin", "maintenance_manager", "maintenance_engineer", "technician", "production_manager"):
        raise HTTPException(403, "Not authorized to update sensor alerts.")
    alert = load_in_tenant(db, m.SensorAlert, alert_id, user)
    now = utcnow()
    if action == "acknowledge":
        alert.status = "acknowledged"
        alert.acknowledged_by = user.name
        alert.acknowledged_at = now
    elif action == "resolve":
        alert.status = "resolved"
        alert.resolved_by = user.name
        alert.resolved_at = now
    else:
        raise HTTPException(422, "Invalid alert action. Use acknowledge or resolve.")
    audit(db, user, f"sensor_alert_{action}", "sensor_alert", alert.id, f"{action.title()}d alert #{alert.id}", organization_id=alert.organization_id)
    db.commit()
    return {"id": alert.id, "status": alert.status}


# ---------------------------------------------------------------- DOCUMENT MANAGEMENT (Version History)
@app.get("/api/assets/{asset_id}/documents")
def list_asset_documents(asset_id: int, db: Session = Depends(get_db), user: m.User = Depends(require("doc.view"))):
    load_in_tenant(db, m.Asset, asset_id, user)
    docs = db.scalars(tenant_scope(select(m.AssetDocument).where(m.AssetDocument.asset_id == asset_id), m.AssetDocument, user).order_by(m.AssetDocument.uploaded_at.desc())).all()
    return [
        {
            "id": d.id,
            "title": d.title,
            "doc_type": d.doc_type,
            "version": d.version,
            "filename": d.filename,
            "url": signed_file_url(d.filename),
            "file_size_bytes": d.file_size_bytes,
            "uploaded_by": d.uploaded_by,
            "uploaded_at": d.uploaded_at.isoformat(),
            "notes": d.notes,
        }
        for d in docs
    ]


@app.post("/api/assets/{asset_id}/documents", status_code=201)
def upload_asset_document(
    asset_id: int,
    file: UploadFile = File(...),
    title: str = Form(...),
    doc_type: str = Form("manual"),
    version: str = Form("1.0"),
    notes: str = Form(""),
    db: Session = Depends(get_db),
    user: m.User = Depends(require("doc.manage")),
):
    asset = load_in_tenant(db, m.Asset, asset_id, user)

    safe_name, size = save_validated_upload(file, f"doc_{asset.id}", DOCUMENT_EXTENSIONS)

    doc = m.AssetDocument(
        organization_id=asset.organization_id,
        site_id=asset.site_id,
        asset_id=asset.id,
        title=title.strip(),
        doc_type=doc_type,
        version=version.strip(),
        filename=safe_name,
        file_size_bytes=size,
        uploaded_by=user.name,
        notes=notes.strip(),
    )
    db.add(doc)
    audit(db, user, "upload_document", "asset_document", doc.id, f"Uploaded {doc.title} (v{doc.version}) for {asset.name}", organization_id=asset.organization_id)
    db.commit()
    return {"id": doc.id, "title": doc.title, "version": doc.version, "url": signed_file_url(safe_name)}


# ---------------------------------------------------------------- DOCUMENT REGISTER & SOP VAULT (SCR-053, SCR-054)
def ensure_sops_seeded(db: Session):
    """Guarantee default industrial SOPs exist in the Document & SOP Vault."""
    if db.scalar(select(m.SOPDocument.id)):
        return
    now = utcnow()
    today = date.today()
    sops_seed = [
        (
            "SOP-LOTO-001",
            "415V Electrical & Hydraulic Lockout/Tagout (LOTO) Procedure",
            "Safety & LOTO",
            None,
            "1.0",
            "Ensure zero-energy mechanical, electrical, and hydraulic isolation prior to invasive maintenance.",
            "Wear insulated arc-flash gloves (Class 0), safety goggles, and verify zero voltage with calibrated multimeter.",
            [
                "Notify Production Supervisor and halt equipment cleanly.",
                "Isolate main 415V MCC breaker and apply personal padlock & danger tag.",
                "Bleed residual hydraulic/pneumatic accumulator pressure to 0 bar.",
                "Perform try-start verification before opening guards or enclosures.",
            ],
            "approved",
            "Anita Manager",
            "Vikram Quality",
            now,
            today + timedelta(days=180),
        ),
        (
            "SOP-COMP-002",
            "Rotary Screw Compressor 500h Filter & Separator Servicing",
            "Maintenance",
            None,
            "1.2",
            "Standardize air intake filter, oil separator, and lubricant inspection on plant compressors.",
            "Allow sump oil temperature to drop below 45°C before draining; depower and tag out starter panel.",
            [
                "Record pre-service differential pressure across air/oil separator.",
                "Inspect and replace intake air filter element if ΔP > 0.5 bar.",
                "Check synthetic oil sight glass and top up to full mark.",
                "Verify belt tension, run 10-minute trial load, and inspect for leaks.",
            ],
            "approved",
            "Kiran Engineer",
            "Anita Manager",
            now,
            today + timedelta(days=120),
        ),
        (
            "SOP-CAL-003",
            "CNC High-Speed Spindle Runout & Vibration Verification",
            "Quality / GMP",
            None,
            "1.0",
            "Verify ISO 17025 spindle concentricity and bearing vibration limits after overhaul.",
            "Use certified test arbor; lock spindle jog speed under 300 RPM during dial gauge setup.",
            [
                "Mount certified 300mm test mandrel cleanly in HSK-63 taper.",
                "Measure radial runout at nose (< 2 µm) and 300mm tip (< 5 µm).",
                "Log vibration spectrum at 6,000 RPM and attach certificate to Asset Vault.",
            ],
            "draft",
            "Kiran Engineer",
            "",
            None,
            today + timedelta(days=30),
        ),
    ]
    for code, title, cat, aid, ver, purp, safe, steps, st, auth, app_by, app_at, rev_d in sops_seed:
        sop_row = m.SOPDocument(
            sop_code=code,
            title=title,
            category=cat,
            asset_id=aid,
            version=ver,
            purpose=purp,
            safety_precautions=safe,
            procedure_steps=steps,
            status=st,
            author_name=auth,
            approved_by=app_by,
            approved_at=app_at,
            review_due_date=rev_d,
        )
        db.add(sop_row)
        db.flush()
        _snapshot_sop_version(db, sop_row, change_notes="Initial controlled SOP baseline")
    db.flush()


def _snapshot_sop_version(db: Session, sop: m.SOPDocument, change_notes: str = "") -> m.SOPVersion:
    """Persist an immutable SOPVersion revision snapshot."""
    snap = m.SOPVersion(
        organization_id=sop.organization_id,
        sop_id=sop.id,
        version=sop.version,
        title=sop.title,
        category=sop.category,
        purpose=sop.purpose,
        safety_precautions=sop.safety_precautions,
        procedure_steps=list(sop.procedure_steps or []),
        status=sop.status,
        author_name=sop.author_name,
        approved_by=sop.approved_by or "",
        approved_at=sop.approved_at,
        change_notes=change_notes[:240],
        created_at=utcnow(),
    )
    db.add(snap)
    db.flush()
    return snap


@app.get("/api/documents")
def list_all_documents(
    response: Response,
    doc_type: str = "",
    asset_id: int | None = None,
    q: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("doc.view")),
):
    """SCR-053: Plant-wide Document Register across all equipment manuals, certificates, and schematics."""
    ensure_sops_seeded(db)
    db.commit()

    stmt = (
        tenant_scope(
            select(m.AssetDocument).options(joinedload(m.AssetDocument.asset)),
            m.AssetDocument,
            user,
        )
        .outerjoin(m.AssetDocument.asset)
        .order_by(m.AssetDocument.uploaded_at.desc(), m.AssetDocument.id.desc())
    )
    if doc_type and doc_type != "all":
        stmt = stmt.where(m.AssetDocument.doc_type == doc_type)
    if asset_id:
        load_in_tenant(db, m.Asset, asset_id, user)
        stmt = stmt.where(m.AssetDocument.asset_id == asset_id)
    ql = q.strip().lower()
    if ql:
        like = f"%{ql}%"
        stmt = stmt.where(
            or_(
                func.lower(m.AssetDocument.title).like(like),
                func.lower(m.AssetDocument.notes).like(like),
                func.lower(m.Asset.name).like(like),
            )
        )

    docs = paginate(stmt, db, response, limit, offset, endpoint="/api/documents")
    items = [
        {
            "id": d.id,
            "asset_id": d.asset_id,
            "asset_code": d.asset.code if d.asset else "",
            "asset_name": d.asset.name if d.asset else "Equipment",
            "title": d.title,
            "doc_type": d.doc_type,
            "version": d.version,
            "filename": d.filename,
            "url": signed_file_url(d.filename),
            "file_size_bytes": d.file_size_bytes,
            "uploaded_by": d.uploaded_by,
            "uploaded_at": d.uploaded_at.isoformat() if d.uploaded_at else None,
            "notes": d.notes,
        }
        for d in docs
    ]

    all_docs = db.scalars(tenant_scope(select(m.AssetDocument), m.AssetDocument, user)).all()
    all_sops = db.scalars(tenant_scope(select(m.SOPDocument), m.SOPDocument, user)).all()
    return {
        "summary": {
            "total_docs": len(all_docs),
            "manuals_count": sum(1 for d in all_docs if d.doc_type in ("manual", "schematic")),
            "certs_count": sum(1 for d in all_docs if d.doc_type in ("ce_certificate", "calibration")),
            "total_sops": len(all_sops),
            "approved_sops": sum(1 for s in all_sops if s.status == "approved"),
        },
        "items": items,
    }


@app.post("/api/documents", status_code=201)
def upload_central_document(
    file: UploadFile = File(...),
    asset_id: int = Form(...),
    title: str = Form(...),
    doc_type: str = Form("manual"),
    version: str = Form("1.0"),
    notes: str = Form(""),
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    perms = get_user_permissions(user, db)
    if "doc.manage" not in perms and "*" not in perms:
        raise HTTPException(403, "Not authorized to upload controlled documents.")
    asset = load_in_tenant(db, m.Asset, asset_id, user)

    safe_name, size = save_validated_upload(file, f"doc_{asset.id}", DOCUMENT_EXTENSIONS)

    doc = m.AssetDocument(
        organization_id=asset.organization_id,
        site_id=asset.site_id,
        asset_id=asset.id,
        title=title.strip(),
        doc_type=doc_type.strip(),
        version=version.strip() or "1.0",
        filename=safe_name,
        file_size_bytes=size,
        uploaded_by=user.name,
        notes=notes.strip(),
    )
    db.add(doc)
    db.flush()
    audit(db, user, "upload_document", "asset_document", doc.id, f"Uploaded {doc.title} (v{doc.version}) for {asset.code}", organization_id=asset.organization_id)
    db.commit()
    return {"id": doc.id, "title": doc.title, "version": doc.version, "url": signed_file_url(safe_name)}


def _next_sop_version(version_str: str) -> str:
    parts = (version_str or "1.0").split(".")
    try:
        minor = int(parts[-1]) + 1
        return f"{'.'.join(parts[:-1])}.{minor}" if len(parts) > 1 else f"{parts[0]}.{minor}"
    except Exception:
        return f"{version_str or '1.0'}.1"


def _record_sop_contributor(
    db: Session,
    organization_id: int,
    user_id: int | None,
    *,
    sop_id: int | None = None,
    revision_id: int | None = None,
) -> None:
    """Idempotently record a contributor on a draft SOP or draft revision."""
    if not user_id:
        return
    if revision_id is not None:
        exists = db.scalar(
            select(m.SOPContributor.id).where(
                m.SOPContributor.revision_id == revision_id,
                m.SOPContributor.user_id == user_id,
            )
        )
        target_sop_id = None
    elif sop_id is not None:
        exists = db.scalar(
            select(m.SOPContributor.id).where(
                m.SOPContributor.sop_id == sop_id,
                m.SOPContributor.revision_id.is_(None),
                m.SOPContributor.user_id == user_id,
            )
        )
        target_sop_id = sop_id
    else:
        return
    if exists is not None:
        return
    try:
        with db.begin_nested():
            db.add(
                m.SOPContributor(
                    organization_id=organization_id,
                    sop_id=target_sop_id,
                    revision_id=revision_id,
                    user_id=user_id,
                    first_edited_at=utcnow(),
                )
            )
            db.flush()
    except IntegrityError:
        pass


@app.get("/api/sops")
def list_sops(
    response: Response,
    status: str = "",
    category: str = "",
    asset_id: int | None = None,
    q: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("doc.view")),
):
    """SCR-054: List Standard Operating Procedures (SOPs)."""
    ensure_sops_seeded(db)
    db.commit()
    stmt = tenant_scope(select(m.SOPDocument).options(joinedload(m.SOPDocument.asset)), m.SOPDocument, user).order_by(m.SOPDocument.sop_code, m.SOPDocument.id)
    if category and category != "all":
        stmt = stmt.where(m.SOPDocument.category == category)
    if asset_id:
        load_in_tenant(db, m.Asset, asset_id, user)
        stmt = stmt.where(m.SOPDocument.asset_id == asset_id)
    if status and status != "all":
        if status in ("draft", "rejected"):
            rev_match_sids = tenant_scope(
                select(m.SOPRevision.sop_id).where(m.SOPRevision.status == status),
                m.SOPRevision,
                user,
            )
            stmt = stmt.where(or_(m.SOPDocument.status == status, m.SOPDocument.id.in_(rev_match_sids)))
        else:
            stmt = stmt.where(m.SOPDocument.status == status)
    ql = q.strip().lower()
    if ql:
        like = f"%{ql}%"
        rev_q_sids = tenant_scope(
            select(m.SOPRevision.sop_id).where(
                m.SOPRevision.status.in_(("draft", "rejected")),
                func.lower(m.SOPRevision.title).like(like),
            ),
            m.SOPRevision,
            user,
        )
        stmt = stmt.where(
            or_(
                func.lower(m.SOPDocument.sop_code).like(like),
                func.lower(m.SOPDocument.title).like(like),
                func.lower(m.SOPDocument.category).like(like),
                m.SOPDocument.id.in_(rev_q_sids),
            )
        )

    sops = paginate(stmt, db, response, limit, offset, endpoint="/api/sops")
    sop_ids = [s.id for s in sops]
    rev_by_sop: dict[int, m.SOPRevision] = {}
    sop_contrib_map: dict[int, list[int]] = {}
    rev_contrib_map: dict[int, list[int]] = {}
    if sop_ids:
        rev_rows = db.scalars(
            tenant_scope(
                select(m.SOPRevision).where(
                    m.SOPRevision.sop_id.in_(sop_ids),
                    m.SOPRevision.status.in_(("draft", "rejected")),
                ),
                m.SOPRevision,
                user,
            ).order_by(m.SOPRevision.id.desc())
        ).all()
        for rv in rev_rows:
            if rv.sop_id not in rev_by_sop:
                rev_by_sop[rv.sop_id] = rv

        for c_sid, c_uid in db.execute(
            select(m.SOPContributor.sop_id, m.SOPContributor.user_id).where(
                m.SOPContributor.sop_id.in_(sop_ids),
                m.SOPContributor.revision_id.is_(None),
            )
        ).all():
            if c_sid is not None:
                sop_contrib_map.setdefault(int(c_sid), []).append(int(c_uid))

        rev_ids = [rv.id for rv in rev_by_sop.values()]
        if rev_ids:
            for c_rid, c_uid in db.execute(
                select(m.SOPContributor.revision_id, m.SOPContributor.user_id).where(
                    m.SOPContributor.revision_id.in_(rev_ids),
                )
            ).all():
                if c_rid is not None:
                    rev_contrib_map.setdefault(int(c_rid), []).append(int(c_uid))

    out = []
    for s in sops:
        rev = rev_by_sop.get(s.id)
        if status and status != "all":
            if status in ("draft", "rejected"):
                if s.status != status and (not rev or rev.status != status):
                    continue
            elif s.status != status:
                continue
        s_contribs = set(sop_contrib_map.get(s.id, []))
        if s.author_id is not None:
            s_contribs.add(int(s.author_id))
        if getattr(s, "last_edited_by_id", None) is not None:
            s_contribs.add(int(s.last_edited_by_id))
        r_contribs = set()
        if rev:
            r_contribs = set(rev_contrib_map.get(rev.id, []))
            if rev.author_id is not None:
                r_contribs.add(int(rev.author_id))
            if getattr(rev, "last_edited_by_id", None) is not None:
                r_contribs.add(int(rev.last_edited_by_id))
        out.append({
            "id": s.id,
            "sop_code": s.sop_code,
            "title": s.title,
            "category": s.category,
            "asset_id": s.asset_id,
            "asset_code": s.asset.code if s.asset else None,
            "asset_name": s.asset.name if s.asset else "Plant-Wide Standard",
            "version": s.version,
            "purpose": s.purpose,
            "safety_precautions": s.safety_precautions,
            "procedure_steps": list(s.procedure_steps or []),
            "status": s.status,
            "author_id": s.author_id,
            "last_edited_by_id": getattr(s, "last_edited_by_id", None),
            "contributor_ids": sorted(s_contribs),
            "author_name": s.author_name,
            "content_rev": int(getattr(s, "content_rev", 1) or 1),
            "legacy_review_required": bool(getattr(s, "legacy_review_required", False)),
            "legacy_review_notes": getattr(s, "legacy_review_notes", "") or "",
            "approved_by": s.approved_by,
            "approved_at": s.approved_at.isoformat() if s.approved_at else None,
            "rejected_by": getattr(s, "rejected_by", "") or "",
            "rejection_reason": getattr(s, "rejection_reason", "") or "",
            "review_due_date": s.review_due_date.isoformat() if s.review_due_date else None,
            "updated_at": s.updated_at.isoformat() if s.updated_at else None,
            "pending_revision": (
                {
                    "id": rev.id,
                    "sop_id": rev.sop_id,
                    "version": rev.version,
                    "title": rev.title,
                    "category": rev.category,
                    "asset_id": rev.asset_id,
                    "purpose": rev.purpose,
                    "safety_precautions": rev.safety_precautions,
                    "procedure_steps": list(rev.procedure_steps or []),
                    "status": rev.status,
                    "author_id": rev.author_id,
                    "last_edited_by_id": getattr(rev, "last_edited_by_id", None),
                    "contributor_ids": sorted(r_contribs),
                    "author_name": rev.author_name,
                    "content_rev": int(getattr(rev, "content_rev", 1) or 1),
                    "legacy_review_required": bool(getattr(rev, "legacy_review_required", False)),
                    "legacy_review_notes": getattr(rev, "legacy_review_notes", "") or "",
                    "rejected_by": rev.rejected_by or "",
                    "rejection_reason": rev.rejection_reason or "",
                    "review_due_date": rev.review_due_date.isoformat() if rev.review_due_date else None,
                    "created_at": rev.created_at.isoformat() if rev.created_at else None,
                    "updated_at": rev.updated_at.isoformat() if rev.updated_at else None,
                }
                if rev
                else None
            ),
        })
    return out


class SOPIn(BaseModel):
    sop_code: str
    title: str
    category: str = "Maintenance"
    asset_id: int | None = None
    version: str = "1.0"
    purpose: str = ""
    safety_precautions: str = ""
    procedure_steps: list[str] = []
    review_due_date: date | None = None


@app.post("/api/sops", status_code=201)
def create_sop(body: SOPIn, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    perms = get_user_permissions(user, db)
    if "doc.manage" not in perms and "*" not in perms:
        raise HTTPException(403, "Not authorized to author SOPs.")
    code = body.sop_code.strip().upper()
    if not code or not body.title.strip():
        raise HTTPException(422, "SOP code and title are required.")
    asset = load_in_tenant(db, m.Asset, body.asset_id, user) if body.asset_id else None
    org_id = resolve_create_org(user, parent_org_id=(asset.organization_id if asset else None))
    if db.scalar(
        select(m.SOPDocument).where(
            m.SOPDocument.organization_id == org_id,
            m.SOPDocument.sop_code == code,
        )
    ):
        raise HTTPException(409, f"SOP code '{code}' already exists.")

    sop = m.SOPDocument(
        organization_id=org_id,
        site_id=(asset.site_id if asset else getattr(user, "site_id", None)),
        sop_code=code,
        title=body.title.strip(),
        category=body.category.strip() or "Maintenance",
        asset_id=body.asset_id or None,
        version=body.version.strip() or "1.0",
        purpose=body.purpose.strip(),
        safety_precautions=body.safety_precautions.strip(),
        procedure_steps=[st.strip() for st in body.procedure_steps if st.strip()],
        status="draft",
        author_id=user.id,
        author_name=user.name,
        review_due_date=body.review_due_date or (date.today() + timedelta(days=180)),
    )
    db.add(sop)
    db.flush()
    _record_sop_contributor(db, org_id, user.id, sop_id=sop.id)
    _snapshot_sop_version(db, sop, change_notes=f"Authored initial draft v{sop.version} by {user.name}")
    audit(db, user, "create_sop", "sop_document", sop.id, f"Created {sop.sop_code} v{sop.version}", organization_id=org_id)
    db.commit()
    return {
        "id": sop.id,
        "sop_code": sop.sop_code,
        "status": sop.status,
        "version": sop.version,
        "content_rev": int(getattr(sop, "content_rev", 1) or 1),
    }


class SOPDraftUpdateIn(BaseModel):
    title: str | None = None
    category: str | None = None
    asset_id: int | None = None
    purpose: str | None = None
    safety_precautions: str | None = None
    procedure_steps: list[str] | None = None
    review_due_date: date | None = None
    content_rev: Any = None


def _apply_sop_draft_edits(
    db: Session,
    user: m.User,
    target: m.SOPDocument | m.SOPRevision,
    body: SOPDraftUpdateIn,
) -> None:
    model_cls = type(target)
    expected_rev: int | None = None
    if "content_rev" in body.model_fields_set and body.content_rev is not None:
        expected_rev = _parse_positive_content_rev({"content_rev": body.content_rev})
        if int(getattr(target, "content_rev", 1) or 1) != expected_rev:
            raise HTTPException(409, "This SOP was changed by someone else. Reload and try again.")

    updates: dict[str, object] = {
        "last_edited_by_id": user.id,
        "updated_at": utcnow(),
        "content_rev": model_cls.content_rev + 1,
    }
    if body.title is not None:
        clean_title = body.title.strip()
        if not clean_title:
            raise HTTPException(422, "SOP title cannot be empty.")
        updates["title"] = clean_title
    if body.category is not None:
        updates["category"] = body.category.strip() or "Maintenance"
    if "asset_id" in body.model_fields_set:
        if body.asset_id is not None:
            asset = load_in_tenant(db, m.Asset, body.asset_id, user)
            if asset.organization_id != target.organization_id:
                raise HTTPException(404, "Asset not found.")
            updates["asset_id"] = asset.id
            if hasattr(target, "site_id"):
                updates["site_id"] = asset.site_id
        else:
            updates["asset_id"] = None
    if body.purpose is not None:
        updates["purpose"] = body.purpose.strip()
    if body.safety_precautions is not None:
        updates["safety_precautions"] = body.safety_precautions.strip()
    if body.procedure_steps is not None:
        updates["procedure_steps"] = [str(st).strip() for st in body.procedure_steps if str(st).strip()]
    if "review_due_date" in body.model_fields_set:
        updates["review_due_date"] = body.review_due_date

    where_clauses = [model_cls.id == target.id, model_cls.status == "draft"]
    if expected_rev is not None:
        where_clauses.append(model_cls.content_rev == expected_rev)

    res = db.execute(
        update(model_cls)
        .where(*where_clauses)
        .values(**updates)
    )
    if (res.rowcount or 0) == 0:
        db.rollback()
        fresh = db.get(model_cls, target.id)
        if expected_rev is not None and fresh and fresh.status == "draft" and int(getattr(fresh, "content_rev", 1) or 1) != expected_rev:
            raise HTTPException(409, "This SOP was changed by someone else. Reload and try again.")
        raise HTTPException(409, "This SOP is no longer a draft.")
    db.expire(target)
    db.refresh(target)
    if isinstance(target, m.SOPRevision):
        _record_sop_contributor(db, target.organization_id, user.id, revision_id=target.id)
    else:
        _record_sop_contributor(db, target.organization_id, user.id, sop_id=target.id)


@app.put("/api/sops/{sop_id}")
def update_sop_draft(
    sop_id: int,
    body: SOPDraftUpdateIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """Edit an SOP that is currently in initial/unapproved draft status."""
    perms = get_user_permissions(user, db)
    if "doc.manage" not in perms and "*" not in perms:
        raise HTTPException(403, "Not authorized to edit SOPs.")
    sop = load_in_tenant(db, m.SOPDocument, sop_id, user)
    if sop.status != "draft":
        raise HTTPException(409, f"SOP in status '{sop.status}' is read-only; create and edit a working draft revision instead.")
    _apply_sop_draft_edits(db, user, sop, body)
    audit(db, user, "sop_edit_draft", "sop_document", sop.id, f"Edited draft {sop.sop_code} (v{sop.version})", organization_id=sop.organization_id)
    db.commit()
    db.refresh(sop)
    return {
        "id": sop.id,
        "sop_code": sop.sop_code,
        "version": sop.version,
        "title": sop.title,
        "category": sop.category,
        "asset_id": sop.asset_id,
        "purpose": sop.purpose,
        "safety_precautions": sop.safety_precautions,
        "procedure_steps": list(sop.procedure_steps or []),
        "review_due_date": sop.review_due_date.isoformat() if sop.review_due_date else None,
        "status": sop.status,
        "last_edited_by_id": sop.last_edited_by_id,
        "content_rev": sop.content_rev,
    }


@app.put("/api/sops/{sop_id}/revisions/{revision_id}")
def update_sop_revision(
    sop_id: int,
    revision_id: int,
    body: SOPDraftUpdateIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """Edit a working draft SOP revision without disturbing the active approved version."""
    perms = get_user_permissions(user, db)
    if "doc.manage" not in perms and "*" not in perms:
        raise HTTPException(403, "Not authorized to edit SOP revisions.")
    sop = load_in_tenant(db, m.SOPDocument, sop_id, user)
    rev = db.get(m.SOPRevision, revision_id)
    if not rev or rev.sop_id != sop.id or rev.organization_id != sop.organization_id:
        raise HTTPException(404, "SOP revision not found.")
    if rev.status != "draft":
        raise HTTPException(409, f"Cannot edit SOP revision in status '{rev.status}'; only draft SOP revisions can be edited.")
    _apply_sop_draft_edits(db, user, rev, body)
    audit(db, user, "sop_edit_revision", "sop_document", sop.id, f"Edited draft revision v{rev.version} of {sop.sop_code}", organization_id=sop.organization_id)
    db.commit()
    db.refresh(rev)
    return {
        "id": rev.id,
        "sop_id": rev.sop_id,
        "sop_code": sop.sop_code,
        "version": rev.version,
        "title": rev.title,
        "category": rev.category,
        "asset_id": rev.asset_id,
        "purpose": rev.purpose,
        "safety_precautions": rev.safety_precautions,
        "procedure_steps": list(rev.procedure_steps or []),
        "review_due_date": rev.review_due_date.isoformat() if rev.review_due_date else None,
        "status": rev.status,
        "author_id": rev.author_id,
        "last_edited_by_id": rev.last_edited_by_id,
        "author_name": rev.author_name,
        "content_rev": rev.content_rev,
        "updated_at": rev.updated_at.isoformat() if rev.updated_at else None,
    }


@app.get("/api/sops/{sop_id}/versions")
def list_sop_versions(sop_id: int, db: Session = Depends(get_db), user: m.User = Depends(require("doc.view"))):
    """Return immutable revision history snapshots for a controlled SOP."""
    sop = load_in_tenant(db, m.SOPDocument, sop_id, user)
    rows = db.scalars(
        tenant_scope(select(m.SOPVersion).where(m.SOPVersion.sop_id == sop.id), m.SOPVersion, user)
        .order_by(m.SOPVersion.id.desc())
    ).all()
    if not rows:
        snap = _snapshot_sop_version(db, sop, change_notes="Baseline revision snapshot")
        db.commit()
        rows = [snap]
    return [
        {
            "id": v.id,
            "sop_id": v.sop_id,
            "version": v.version,
            "title": v.title,
            "category": v.category,
            "purpose": v.purpose,
            "safety_precautions": v.safety_precautions,
            "procedure_steps": list(v.procedure_steps or []),
            "status": v.status,
            "author_name": v.author_name,
            "approved_by": v.approved_by,
            "approved_at": v.approved_at.isoformat() if v.approved_at else None,
            "change_notes": v.change_notes,
            "created_at": v.created_at.isoformat() if v.created_at else None,
        }
        for v in rows
    ]


def _parse_positive_content_rev(payload: dict) -> int:
    raw = payload.get("content_rev")
    if type(raw) is int and raw > 0:
        return raw
    raise HTTPException(422, "Valid positive integer content_rev is required.")


@app.post("/api/sops/{sop_id}/action/{action}")
def sop_workflow_action(
    sop_id: int,
    action: str,
    body: dict | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    sop = load_in_tenant(db, m.SOPDocument, sop_id, user)
    perms = get_user_permissions(user, db)
    now = utcnow()
    payload = body or {}
    rev_id_raw = payload.get("revision_id")
    target_rev: m.SOPRevision | None = None
    if rev_id_raw is not None:
        try:
            rev_id = int(rev_id_raw)
        except (TypeError, ValueError):
            raise HTTPException(422, "Invalid revision_id.")
        target_rev = db.get(m.SOPRevision, rev_id)
        if not target_rev or target_rev.sop_id != sop.id or target_rev.organization_id != sop.organization_id:
            raise HTTPException(404, "SOP revision not found.")

    esig = None
    res_revision_id: int | None = None
    res_status = sop.status
    res_version = sop.version
    res_rejected_by = getattr(sop, "rejected_by", "") or ""
    res_rejection_reason = getattr(sop, "rejection_reason", "") or ""
    res_content_rev = int(getattr(sop, "content_rev", 1) or 1)

    if action == "approve":
        if "sop.approve" not in perms and "*" not in perms:
            raise HTTPException(403, "Not authorized to approve SOPs.")
        if target_rev is not None:
            if target_rev.status != "draft":
                raise HTTPException(
                    409,
                    f"Cannot approve SOP revision in status '{target_rev.status}'; only draft SOP revisions can be approved.",
                )
        elif sop.status == "approved":
            has_draft_rev = (
                db.scalar(
                    select(m.SOPRevision.id).where(
                        m.SOPRevision.sop_id == sop.id,
                        m.SOPRevision.status == "draft",
                    )
                )
                is not None
            )
            if has_draft_rev:
                raise HTTPException(422, "Explicit revision_id is required to approve a working draft revision.")
            raise HTTPException(409, f"Cannot approve SOP in status '{sop.status}'; only draft SOPs can be approved.")
        elif sop.status != "draft":
            raise HTTPException(409, f"Cannot approve SOP in status '{sop.status}'; only draft SOPs can be approved.")

        auth_obj = target_rev if target_rev is not None else sop
        if bool(getattr(auth_obj, "legacy_review_required", False)):
            raise HTTPException(
                409,
                "Legacy SOP draft requires manual QA review or re-authoring before approval.",
            )
        current_content_rev = int(getattr(auth_obj, "content_rev", 1) or 1)
        author_id = getattr(auth_obj, "author_id", None)
        last_edited_by_id = getattr(auth_obj, "last_edited_by_id", None)
        if target_rev is not None:
            is_contributor = (
                db.scalar(
                    select(m.SOPContributor.id).where(
                        m.SOPContributor.revision_id == target_rev.id,
                        m.SOPContributor.user_id == user.id,
                    )
                )
                is not None
            )
        else:
            is_contributor = (
                db.scalar(
                    select(m.SOPContributor.id).where(
                        m.SOPContributor.sop_id == sop.id,
                        m.SOPContributor.revision_id.is_(None),
                        m.SOPContributor.user_id == user.id,
                    )
                )
                is not None
            )
        norm = lambda s: " ".join((s or "").split()).lower()
        user_names = {norm(n) for n in (user.name, getattr(user, "full_name", None)) if norm(n)}
        is_self_author = (
            (author_id is not None and author_id == user.id)
            or (last_edited_by_id is not None and last_edited_by_id == user.id)
            or is_contributor
            or (author_id is None and norm(auth_obj.author_name) in user_names)
        )
        if is_self_author:
            raise HTTPException(403, "You cannot approve an SOP that you authored or revised. Another authorized approver must sign off.")

        seen_content_rev = _parse_positive_content_rev(payload)
        if seen_content_rev != current_content_rev:
            raise HTTPException(
                409,
                "This SOP was changed since you opened it. Review the latest version and try again.",
            )

        target_ver = target_rev.version if target_rev is not None else sop.version
        esig = verify_and_record_esig(
            db,
            user,
            "sop_document",
            sop.id,
            "sop_approve",
            payload,
            f"Approved controlled SOP {sop.sop_code} v{target_ver} (rev {seen_content_rev})",
            organization_id=sop.organization_id,
        )

        if target_rev is not None:
            upd_rev = db.execute(
                update(m.SOPRevision)
                .where(
                    m.SOPRevision.id == target_rev.id,
                    m.SOPRevision.status == "draft",
                    m.SOPRevision.content_rev == seen_content_rev,
                )
                .values(status="promoted", updated_at=now)
            )
            if (upd_rev.rowcount or 0) == 0:
                db.rollback()
                still_rev = db.get(m.SOPRevision, target_rev.id)
                if still_rev and still_rev.status == "draft":
                    raise HTTPException(
                        409,
                        "This SOP was changed while you were approving it. Review the latest version and approve again.",
                    )
                raise HTTPException(409, "SOP revision is no longer in draft status.")
            db.refresh(target_rev)

            prev_version = sop.version
            archived_snap = m.SOPVersion(
                organization_id=sop.organization_id,
                sop_id=sop.id,
                version=prev_version,
                title=sop.title,
                category=sop.category,
                purpose=sop.purpose,
                safety_precautions=sop.safety_precautions,
                procedure_steps=list(sop.procedure_steps or []),
                status="archived",
                author_name=sop.author_name,
                approved_by=sop.approved_by or "",
                approved_at=sop.approved_at,
                change_notes=f"Archived v{prev_version} upon approval of v{target_rev.version} by {user.name}"[:240],
                created_at=now,
            )
            db.add(archived_snap)
            db.flush()

            sop.version = target_rev.version
            sop.title = target_rev.title
            sop.category = target_rev.category
            sop.asset_id = target_rev.asset_id
            sop.purpose = target_rev.purpose
            sop.safety_precautions = target_rev.safety_precautions
            sop.procedure_steps = list(target_rev.procedure_steps or [])
            sop.author_id = target_rev.author_id
            sop.last_edited_by_id = target_rev.last_edited_by_id
            sop.author_name = target_rev.author_name
            sop.review_due_date = target_rev.review_due_date
            sop.content_rev = target_rev.content_rev
            sop.status = "approved"
            sop.approved_by = user.name
            sop.approved_at = now
            sop.rejected_by = ""
            sop.rejection_reason = ""
            sop.legacy_review_required = False
            sop.legacy_review_notes = ""
            sop.updated_at = now
            _snapshot_sop_version(db, sop, change_notes=f"Approved v{sop.version} by {user.name}")
            audit(
                db,
                user,
                "sop_archive_superseded",
                "sop_document",
                sop.id,
                f"Archived {sop.sop_code} (v{prev_version}) superseded by v{sop.version}",
                organization_id=sop.organization_id,
            )
            if target_rev.author_id and target_rev.author_id != user.id:
                notify(db, [target_rev.author_id], f"SOP {sop.sop_code} (v{sop.version}) was approved by {user.name}", "/documents", organization_id=sop.organization_id)
            res_revision_id = target_rev.id
            res_status = sop.status
            res_version = sop.version
            res_rejected_by = ""
            res_rejection_reason = ""
            res_content_rev = int(target_rev.content_rev or 1)
        else:
            upd_sop = db.execute(
                update(m.SOPDocument)
                .where(
                    m.SOPDocument.id == sop.id,
                    m.SOPDocument.status == "draft",
                    m.SOPDocument.content_rev == seen_content_rev,
                )
                .values(
                    status="approved",
                    approved_by=user.name,
                    approved_at=now,
                    rejected_by="",
                    rejection_reason="",
                    updated_at=now,
                )
            )
            if (upd_sop.rowcount or 0) == 0:
                db.rollback()
                still_sop = db.get(m.SOPDocument, sop.id)
                if still_sop and still_sop.status == "draft":
                    raise HTTPException(
                        409,
                        "This SOP was changed while you were approving it. Review the latest version and approve again.",
                    )
                raise HTTPException(409, "SOP is no longer in draft status.")
            db.refresh(sop)
            _snapshot_sop_version(db, sop, change_notes=f"Approved v{sop.version} by {user.name}")
            if getattr(sop, "author_id", None) and sop.author_id != user.id:
                notify(db, [sop.author_id], f"SOP {sop.sop_code} (v{sop.version}) was approved by {user.name}", "/documents", organization_id=sop.organization_id)
            res_status = sop.status
            res_version = sop.version
            res_rejected_by = ""
            res_rejection_reason = ""
            res_content_rev = int(sop.content_rev or 1)
    elif action == "reject":
        if "sop.approve" not in perms and "*" not in perms:
            raise HTTPException(403, "Not authorized to reject SOPs.")
        if target_rev is not None:
            if target_rev.status != "draft":
                raise HTTPException(409, f"Cannot reject SOP revision in status '{target_rev.status}'; only draft SOP revisions can be rejected.")
        elif sop.status == "approved":
            has_draft_rev = (
                db.scalar(
                    select(m.SOPRevision.id).where(
                        m.SOPRevision.sop_id == sop.id,
                        m.SOPRevision.status == "draft",
                    )
                )
                is not None
            )
            if has_draft_rev:
                raise HTTPException(422, "Explicit revision_id is required to reject a working draft revision.")
            raise HTTPException(409, f"Cannot reject SOP in status '{sop.status}'; only draft SOPs can be rejected.")
        elif sop.status != "draft":
            raise HTTPException(409, f"Cannot reject SOP in status '{sop.status}'; only draft SOPs can be rejected.")

        auth_obj = target_rev if target_rev is not None else sop
        current_content_rev = int(getattr(auth_obj, "content_rev", 1) or 1)
        seen_content_rev = _parse_positive_content_rev(payload)
        if seen_content_rev != current_content_rev:
            raise HTTPException(
                409,
                "This SOP was changed since you opened it. Review the latest version and try again.",
            )
        raw_reason = payload.get("reason")
        if raw_reason is None:
            reason = ""
        elif isinstance(raw_reason, str):
            reason = raw_reason.strip()[:300]
        else:
            raise HTTPException(422, "Please provide a valid text reason for rejecting this SOP.")
        if not reason:
            raise HTTPException(422, "Please provide a reason for rejecting this SOP.")
        if target_rev is not None:
            upd_rev = db.execute(
                update(m.SOPRevision)
                .where(
                    m.SOPRevision.id == target_rev.id,
                    m.SOPRevision.status == "draft",
                    m.SOPRevision.content_rev == seen_content_rev,
                )
                .values(status="rejected", rejected_by=user.name, rejection_reason=reason, updated_at=now)
            )
            if (upd_rev.rowcount or 0) == 0:
                db.rollback()
                still_rev = db.get(m.SOPRevision, target_rev.id)
                if still_rev and still_rev.status == "draft":
                    raise HTTPException(
                        409,
                        "This SOP was changed while you were rejecting it. Review the latest version and try again.",
                    )
                raise HTTPException(409, "SOP revision is no longer in draft status.")
            db.refresh(target_rev)
            db.add(
                m.SOPVersion(
                    organization_id=sop.organization_id,
                    sop_id=sop.id,
                    version=target_rev.version,
                    title=target_rev.title,
                    category=target_rev.category,
                    purpose=target_rev.purpose,
                    safety_precautions=target_rev.safety_precautions,
                    procedure_steps=list(target_rev.procedure_steps or []),
                    status="rejected",
                    author_name=target_rev.author_name,
                    approved_by="",
                    approved_at=None,
                    change_notes=(f"Rejected v{target_rev.version} by {user.name}" + (f": {reason}" if reason else ""))[:240],
                    created_at=now,
                )
            )
            db.flush()
            if target_rev.author_id and target_rev.author_id != user.id:
                notify(db, [target_rev.author_id], f"SOP {sop.sop_code} (v{target_rev.version}) was rejected by {user.name}" + (f" ({reason})" if reason else ""), "/documents", organization_id=sop.organization_id)
            res_revision_id = target_rev.id
            res_status = target_rev.status
            res_version = target_rev.version
            res_rejected_by = target_rev.rejected_by
            res_rejection_reason = target_rev.rejection_reason
            res_content_rev = int(target_rev.content_rev or 1)
        else:
            rej_sop = db.execute(
                update(m.SOPDocument)
                .where(
                    m.SOPDocument.id == sop.id,
                    m.SOPDocument.status == "draft",
                    m.SOPDocument.content_rev == seen_content_rev,
                )
                .values(
                    status="rejected",
                    approved_by="",
                    approved_at=None,
                    rejected_by=user.name,
                    rejection_reason=reason,
                    updated_at=now,
                )
            )
            if (rej_sop.rowcount or 0) == 0:
                db.rollback()
                still_sop = db.get(m.SOPDocument, sop.id)
                if still_sop and still_sop.status == "draft":
                    raise HTTPException(
                        409,
                        "This SOP was changed while you were rejecting it. Review the latest version and try again.",
                    )
                raise HTTPException(409, "SOP is no longer in draft status.")
            db.refresh(sop)
            _snapshot_sop_version(db, sop, change_notes=f"Rejected v{sop.version} by {user.name}" + (f": {reason}" if reason else ""))
            if getattr(sop, "author_id", None) and sop.author_id != user.id:
                notify(db, [sop.author_id], f"SOP {sop.sop_code} (v{sop.version}) was rejected by {user.name}" + (f" ({reason})" if reason else ""), "/documents", organization_id=sop.organization_id)
            res_status = sop.status
            res_version = sop.version
            res_rejected_by = sop.rejected_by
            res_rejection_reason = sop.rejection_reason
            res_content_rev = int(sop.content_rev or 1)
    elif action == "revise":
        if "doc.manage" not in perms and "*" not in perms:
            raise HTTPException(403, "Not authorized to revise SOPs.")
        if sop.status == "approved":
            existing_cur = db.scalar(
                select(m.SOPVersion).where(m.SOPVersion.sop_id == sop.id, m.SOPVersion.version == sop.version)
            )
            if not existing_cur:
                _snapshot_sop_version(db, sop, change_notes=f"Snapshot prior to revision from v{sop.version}")

            existing_draft = db.scalar(
                select(m.SOPRevision).where(m.SOPRevision.sop_id == sop.id, m.SOPRevision.status == "draft")
            )
            if existing_draft:
                raise HTTPException(409, f"Draft revision v{existing_draft.version} already exists for {sop.sop_code}.")

            latest_rev = db.scalar(
                select(m.SOPRevision)
                .where(m.SOPRevision.sop_id == sop.id, m.SOPRevision.status == "rejected")
                .order_by(m.SOPRevision.id.desc())
            )
            src = latest_rev if latest_rev is not None else sop
            base_ver = latest_rev.version if latest_rev is not None else sop.version
            if latest_rev is not None:
                latest_rev.status = "superseded"
                latest_rev.updated_at = now

            new_ver = _next_sop_version(base_ver)
            new_rev = m.SOPRevision(
                organization_id=sop.organization_id,
                sop_id=sop.id,
                version=new_ver,
                title=src.title,
                category=src.category,
                asset_id=src.asset_id,
                purpose=src.purpose,
                safety_precautions=src.safety_precautions,
                procedure_steps=list(src.procedure_steps or []),
                status="draft",
                author_id=user.id,
                author_name=user.name,
                rejected_by="",
                rejection_reason="",
                review_due_date=src.review_due_date,
                created_at=now,
                updated_at=now,
            )
            db.add(new_rev)
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                raise HTTPException(409, f"Draft revision already exists for {sop.sop_code}.")

            _record_sop_contributor(db, sop.organization_id, user.id, revision_id=new_rev.id)
            db.add(
                m.SOPVersion(
                    organization_id=sop.organization_id,
                    sop_id=sop.id,
                    version=new_ver,
                    title=new_rev.title,
                    category=new_rev.category,
                    purpose=new_rev.purpose,
                    safety_precautions=new_rev.safety_precautions,
                    procedure_steps=list(new_rev.procedure_steps or []),
                    status="draft",
                    author_name=new_rev.author_name,
                    approved_by="",
                    approved_at=None,
                    change_notes=f"Opened draft revision v{new_ver} by {user.name}"[:240],
                    created_at=now,
                )
            )
            db.flush()
            res_revision_id = new_rev.id
            res_status = new_rev.status
            res_version = new_rev.version
            res_rejected_by = ""
            res_rejection_reason = ""
            res_content_rev = int(new_rev.content_rev or 1)
        elif sop.status == "rejected":
            existing_cur = db.scalar(
                select(m.SOPVersion).where(m.SOPVersion.sop_id == sop.id, m.SOPVersion.version == sop.version)
            )
            if not existing_cur:
                _snapshot_sop_version(db, sop, change_notes=f"Snapshot prior to revision from v{sop.version}")
            sop.version = _next_sop_version(sop.version)
            sop.status = "draft"
            sop.author_id = user.id
            sop.last_edited_by_id = None
            sop.author_name = user.name
            sop.content_rev = int(getattr(sop, "content_rev", 1) or 1) + 1
            sop.approved_by = ""
            sop.approved_at = None
            sop.rejected_by = ""
            sop.rejection_reason = ""
            sop.legacy_review_required = False
            sop.legacy_review_notes = ""
            sop.updated_at = now
            db.execute(
                delete(m.SOPContributor).where(
                    m.SOPContributor.sop_id == sop.id,
                    m.SOPContributor.revision_id.is_(None),
                )
            )
            _record_sop_contributor(db, sop.organization_id, user.id, sop_id=sop.id)
            _snapshot_sop_version(db, sop, change_notes=f"Opened draft revision v{sop.version} by {user.name}")
            res_status = sop.status
            res_version = sop.version
            res_rejected_by = ""
            res_rejection_reason = ""
            res_content_rev = int(sop.content_rev or 1)
        else:
            raise HTTPException(409, f"Cannot revise SOP in status '{sop.status}'.")
    elif action == "archive":
        if "sop.approve" not in perms and "*" not in perms:
            raise HTTPException(403, "Not authorized to archive SOPs.")
        sop.status = "archived"
        sop.updated_at = now
        db.execute(
            update(m.SOPRevision)
            .where(m.SOPRevision.sop_id == sop.id, m.SOPRevision.status.in_(("draft", "rejected")))
            .values(status="superseded", updated_at=now)
        )
        _snapshot_sop_version(db, sop, change_notes=f"Archived v{sop.version} by {user.name}")
        res_status = sop.status
        res_version = sop.version
    else:
        raise HTTPException(422, "Invalid SOP action. Use approve, reject, revise, or archive.")

    audit(db, user, f"sop_{action}", "sop_document", sop.id, f"{action.title()} {sop.sop_code} (v{res_version})", organization_id=sop.organization_id)
    db.commit()
    return {
        "id": sop.id,
        "revision_id": res_revision_id,
        "sop_code": sop.sop_code,
        "status": res_status,
        "version": res_version,
        "content_rev": res_content_rev,
        "effective_status": sop.status,
        "effective_version": sop.version,
        "approved_by": sop.approved_by,
        "rejected_by": res_rejected_by,
        "rejection_reason": res_rejection_reason,
        "electronic_signature": {
            "id": esig.id,
            "signer_name": esig.signer_name,
            "meaning": esig.meaning,
            "signature_hash": esig.signature_hash,
            "signed_at": esig.signed_at.isoformat() if esig.signed_at else None,
        } if esig else None,
    }


@app.post("/api/sops/{sop_id}/resolve-legacy-review")
def resolve_sop_legacy_review(
    sop_id: int,
    body: dict | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("sop.approve")),
):
    """Authorized QA resolution or re-authoring of an unresolved legacy SOP draft."""
    sop = load_in_tenant(db, m.SOPDocument, sop_id, user)
    payload = {} if body is None else body
    if not isinstance(payload, dict):
        raise HTTPException(422, "Request body must be a JSON object.")

    target_rev: m.SOPRevision | None = None
    if "revision_id" in payload:
        rev_id_raw = payload["revision_id"]
        if type(rev_id_raw) is not int or rev_id_raw <= 0:
            raise HTTPException(422, "revision_id must be a positive integer.")
        target_rev = db.get(m.SOPRevision, rev_id_raw)
        if not target_rev or target_rev.sop_id != sop.id or target_rev.organization_id != sop.organization_id:
            raise HTTPException(404, "SOP revision not found.")

    if "resolution" in payload:
        raw_resolution = payload["resolution"]
        if type(raw_resolution) is not str:
            raise HTTPException(422, "Resolution must be 'reauthor' or 'verified'.")
        resolution = raw_resolution.strip().lower()
        if not resolution or resolution not in ("reauthor", "verified"):
            raise HTTPException(422, "Resolution must be 'reauthor' or 'verified'.")
    else:
        resolution = "reauthor"

    notes = payload.get("notes")
    if type(notes) is not str or not notes.strip():
        raise HTTPException(422, "Review rationale notes are required.")
    clean_notes = notes.strip()[:300]

    if "verified_author_id" in payload:
        raw_va = payload["verified_author_id"]
        if type(raw_va) is not int or raw_va <= 0:
            raise HTTPException(422, "verified_author_id must be a positive integer user ID.")
    if "verified_contributor_ids" in payload:
        raw_vcs = payload["verified_contributor_ids"]
        if not isinstance(raw_vcs, list) or not all(type(cid) is int and cid > 0 for cid in raw_vcs):
            raise HTTPException(422, "verified_contributor_ids must be a list of positive integer user IDs.")

    target = target_rev if target_rev is not None else sop
    if target.status != "draft":
        raise HTTPException(409, f"Cannot resolve legacy review for SOP in status '{target.status}'; only drafts require draft review.")
    if not bool(getattr(target, "legacy_review_required", False)):
        raise HTTPException(409, "SOP draft does not require legacy review.")

    # Pre-validate referenced users before mutating any state.
    resolved_verified_author: m.User | None = None
    resolved_verified_contributors: list[int] = []
    if resolution == "verified":
        if "verified_author_id" in payload:
            v_author = db.get(m.User, payload["verified_author_id"])
            if not v_author or int(v_author.organization_id or 1) != int(sop.organization_id or 1):
                raise HTTPException(422, "Verified author must belong to the SOP organization.")
            resolved_verified_author = v_author
        elif target.author_id is None:
            raise HTTPException(422, "Verified resolution requires a resolved author_id or verified_author_id.")
        if "verified_contributor_ids" in payload:
            for cid in payload["verified_contributor_ids"]:
                cu = db.get(m.User, cid)
                if not cu or int(cu.organization_id or 1) != int(sop.organization_id or 1):
                    raise HTTPException(422, "All verified contributors must belong to the SOP organization.")
                if cid not in resolved_verified_contributors:
                    resolved_verified_contributors.append(cid)

    now = utcnow()
    seen_crev = int(getattr(target, "content_rev", 1) or 1)
    before_state = {
        "author_id": target.author_id,
        "last_edited_by_id": getattr(target, "last_edited_by_id", None),
        "legacy_review_required": True,
        "content_rev": seen_crev,
    }

    if resolution == "reauthor":
        new_author_id = user.id
        new_author_name = user.name
        new_last_edited_by_id = user.id
        contrib_to_add = [user.id]
    else:
        new_author_id = resolved_verified_author.id if resolved_verified_author is not None else int(target.author_id)
        new_author_name = resolved_verified_author.name if resolved_verified_author is not None else target.author_name
        new_last_edited_by_id = getattr(target, "last_edited_by_id", None)
        contrib_to_add = [int(new_author_id), *resolved_verified_contributors]

    next_crev = seen_crev + 1
    model_cls = m.SOPRevision if target_rev is not None else m.SOPDocument
    upd = db.execute(
        update(model_cls)
        .where(
            model_cls.id == target.id,
            model_cls.status == "draft",
            model_cls.legacy_review_required == True,
            model_cls.content_rev == seen_crev,
        )
        .values(
            author_id=new_author_id,
            author_name=new_author_name,
            last_edited_by_id=new_last_edited_by_id,
            legacy_review_required=False,
            legacy_review_notes="",
            content_rev=next_crev,
            updated_at=now,
        )
    )
    if (upd.rowcount or 0) == 0:
        db.rollback()
        raise HTTPException(
            409,
            "SOP draft was modified or already resolved concurrently. Refresh and try again.",
        )

    db.expire(target)
    db.refresh(target)

    for cid in dict.fromkeys(contrib_to_add):
        _record_sop_contributor(
            db,
            sop.organization_id,
            int(cid),
            sop_id=(None if target_rev is not None else sop.id),
            revision_id=(target_rev.id if target_rev is not None else None),
        )

    db.add(
        m.AuditLog(
            organization_id=sop.organization_id,
            at=now,
            user_name=user.name,
            action="sop_resolve_legacy_review",
            entity="sop_document",
            entity_id=sop.id,
            before_state=json.dumps(before_state),
            after_state=json.dumps({
                "sop_id": sop.id,
                "revision_id": target_rev.id if target_rev is not None else None,
                "version": target.version,
                "resolution": resolution,
                "author_id": target.author_id,
                "last_edited_by_id": getattr(target, "last_edited_by_id", None),
                "legacy_review_required": False,
                "content_rev": int(target.content_rev),
                "notes": clean_notes,
            }),
            detail=f"Resolved legacy review for {sop.sop_code} v{target.version} ({resolution}): {clean_notes}",
        )
    )
    db.commit()
    return {
        "id": sop.id,
        "revision_id": target_rev.id if target_rev is not None else None,
        "sop_code": sop.sop_code,
        "version": target.version,
        "status": target.status,
        "author_id": target.author_id,
        "legacy_review_required": False,
        "content_rev": int(target.content_rev),
    }


@app.post("/api/admin/reconcile/sops")
def admin_reconcile_sops(
    apply: bool = False,
    organization_id: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """Run safe historical SOP contributor reconciliation (dry-run by default)."""
    if not is_admin_user(user):
        raise HTTPException(403, "Admin role required to reconcile historical SOPs.")
    from .reconcile import reconcile_historical_sops

    report = reconcile_historical_sops(
        db,
        apply=bool(apply),
        organization_id=organization_id,
        actor=user,
    )
    if apply:
        db.commit()
    return report


@app.get("/api/signatures")
def list_electronic_signatures(
    response: Response,
    entity_type: str = "",
    entity_id: int | None = None,
    action: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """21 CFR Part 11 Electronic Signature audit ledger."""
    stmt = tenant_scope(select(m.ElectronicSignature), m.ElectronicSignature, user).order_by(
        m.ElectronicSignature.signed_at.desc(), m.ElectronicSignature.id.desc()
    )
    if entity_type:
        stmt = stmt.where(m.ElectronicSignature.entity_type == entity_type)
    if entity_id is not None:
        stmt = stmt.where(m.ElectronicSignature.entity_id == entity_id)
    if action:
        stmt = stmt.where(m.ElectronicSignature.action == action)
    is_contractor = user.role == "contractor"
    if is_contractor:
        own_job_ids = _contractor_own_job_ids(db, user)
        if not own_job_ids:
            return []
        stmt = stmt.where(
            m.ElectronicSignature.entity_type == "job",
            m.ElectronicSignature.entity_id.in_(own_job_ids),
        )
    rows = paginate(stmt, db, response, limit, offset, default=500, endpoint="/api/signatures")
    return [
        {
            "id": es.id,
            "entity_type": es.entity_type,
            "entity_id": es.entity_id,
            "action": es.action,
            "meaning": es.meaning,
            "signer_user_id": es.signer_user_id if (not is_contractor or es.signer_user_id == user.id) else None,
            "signer_name": es.signer_name if (not is_contractor or es.signer_user_id == user.id) else "Internal Verifier",
            "signer_email": es.signer_email if (not is_contractor or es.signer_user_id == user.id) else "",
            "signer_role": es.signer_role,
            "auth_method": es.auth_method,
            "signature_hash": es.signature_hash,
            "notes": es.notes,
            "signed_at": es.signed_at.isoformat() if es.signed_at else None,
        }
        for es in rows
    ]


# ---------------------------------------------------------------- VENDOR REGISTER, AMC, WARRANTY & COSTING (SCR-048 to SCR-052)
DEFAULT_VENDORS_SEED = (
    ("VND-001", "Siemens Energy Service GmbH", "Electrical & PLC", "Markus Weber", "+49 711 5500-101", "service@siemens-partner.test", 4.8),
    ("VND-002", "Atlas Copco Airpower", "AMC Service", "Rohan Deshmukh", "+91 20 6700-220", "amc@atlascopco-partner.test", 4.7),
    ("VND-003", "SKF Reliability Services", "Calibration", "Dr. Elena Klein", "+49 9721 560-44", "reliability@skf-partner.test", 4.9),
    ("VND-004", "Schuler Press Service", "OEM", "Thomas Becker", "+49 7161 660-12", "press@schuler-partner.test", 4.6),
)


def ensure_vendors_seeded(db: Session, *, organization_id: int | None = None) -> bool:
    """Concurrency-safe, idempotent vendor seeding and contract-number backfill.

    Returns True when rows were inserted or modified so callers decide when to commit.
    """
    changed = False
    target_org_id = int(organization_id) if organization_id is not None else 1

    # Demo default vendors belong to org 1 and are omitted in production unless CMMS_SEED_DEMO=1.
    if _should_seed_demo_data() and target_org_id == 1:
        has_org_vendors = db.scalar(
            select(m.Vendor.id).where(m.Vendor.organization_id == 1).limit(1)
        )
        if not has_org_vendors:
            vendor_rows = [
                {
                    "organization_id": 1,
                    "code": code,
                    "name": name,
                    "service_category": cat,
                    "contact_person": contact,
                    "phone": phone,
                    "email": email,
                    "sla_rating": rating,
                    "active": True,
                }
                for code, name, cat, contact, phone, email, rating in DEFAULT_VENDORS_SEED
            ]
            dialect_name = db.bind.dialect.name if db.bind is not None else engine.dialect.name
            if dialect_name == "postgresql":
                res = db.execute(
                    pg_insert(m.Vendor)
                    .values(vendor_rows)
                    .on_conflict_do_nothing(index_elements=["code"])
                )
                if getattr(res, "rowcount", 0):
                    changed = True
            elif dialect_name == "sqlite":
                res = db.execute(
                    sqlite_insert(m.Vendor)
                    .values(vendor_rows)
                    .on_conflict_do_nothing(index_elements=["code"])
                )
                if getattr(res, "rowcount", 0):
                    changed = True
            else:
                with db.begin_nested():
                    existing_codes = set(
                        db.scalars(
                            select(m.Vendor.code).where(
                                m.Vendor.code.in_([r["code"] for r in vendor_rows])
                            )
                        ).all()
                    )
                    for row in vendor_rows:
                        if row["code"] not in existing_codes:
                            db.add(m.Vendor(**row))
                            changed = True

    contract_stmt = select(m.Contract).where(
        or_(m.Contract.contract_number.is_(None), m.Contract.contract_number == "")
    )
    if organization_id is not None:
        contract_stmt = contract_stmt.where(m.Contract.organization_id == target_org_id)
    missing_contracts = db.scalars(contract_stmt.order_by(m.Contract.id)).all()
    if missing_contracts:
        year = date.today().year
        for c in missing_contracts:
            prefix = "WRT" if c.contract_type == "warranty" else "AMC"
            c.contract_number = f"{prefix}-{year}-{c.id:04d}"
            changed = True

    if changed:
        db.flush()
    return changed


@app.get("/api/vendors")
def list_vendors(
    response: Response,
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """SCR-048: Vendor Register."""
    if ensure_vendors_seeded(db, organization_id=resolve_create_org(user)):
        db.commit()
    stmt = tenant_scope(select(m.Vendor), m.Vendor, user).order_by(m.Vendor.code, m.Vendor.id)
    vendors = paginate(stmt, db, response, limit, offset, endpoint="/api/vendors")
    contracts = db.scalars(tenant_scope(select(m.Contract), m.Contract, user)).all()
    return [
        {
            "id": v.id,
            "code": v.code,
            "name": v.name,
            "service_category": v.service_category,
            "contact_person": v.contact_person,
            "phone": v.phone,
            "email": v.email,
            "tax_id": v.tax_id,
            "address": v.address,
            "sla_rating": v.sla_rating,
            "active": v.active,
            "contract_count": sum(1 for c in contracts if c.vendor_id == v.id or c.vendor_name.lower() == v.name.lower()),
        }
        for v in vendors
    ]


class VendorIn(BaseModel):
    code: str
    name: str
    service_category: str = "AMC Service"
    contact_person: str = ""
    phone: str = ""
    email: str = ""
    tax_id: str = ""
    address: str = ""
    sla_rating: float = 4.5
    active: bool = True


@app.post("/api/vendors", status_code=201)
def create_vendor(body: VendorIn, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    if user.role not in ("admin", "super_admin", "maintenance_manager", "purchase_manager", "store_manager"):
        raise HTTPException(403, "Not authorized to register vendors.")
    code = body.code.strip().upper()
    if not code or not body.name.strip():
        raise HTTPException(422, "Vendor code and name are required.")
    if db.scalar(select(m.Vendor).where(m.Vendor.code == code)):
        raise HTTPException(409, f"Vendor code '{code}' already exists.")
    org_id = resolve_create_org(user)
    v = m.Vendor(
        organization_id=org_id,
        code=code,
        name=body.name.strip(),
        service_category=body.service_category.strip() or "AMC Service",
        contact_person=body.contact_person.strip(),
        phone=body.phone.strip(),
        email=body.email.strip(),
        tax_id=body.tax_id.strip(),
        address=body.address.strip(),
        sla_rating=float(body.sla_rating or 4.5),
        active=body.active,
    )
    db.add(v)
    db.flush()
    audit(db, user, "create_vendor", "vendor", v.id, f"Registered vendor {v.code}: {v.name}", organization_id=org_id)
    db.commit()
    db.refresh(v)
    return {"id": v.id, "code": v.code, "name": v.name, "service_category": v.service_category, "sla_rating": v.sla_rating, "active": v.active}


@app.put("/api/vendors/{vendor_id}")
def update_vendor(vendor_id: int, body: dict, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    if user.role not in ("admin", "super_admin", "maintenance_manager", "purchase_manager", "store_manager"):
        raise HTTPException(403, "Not authorized to update vendors.")
    v = load_in_tenant(db, m.Vendor, vendor_id, user)
    for fld in ("name", "service_category", "contact_person", "phone", "email", "tax_id", "address"):
        if fld in body and body[fld] is not None:
            setattr(v, fld, str(body[fld]).strip())
    if "sla_rating" in body and body["sla_rating"] is not None:
        v.sla_rating = float(body["sla_rating"])
    if "active" in body and body["active"] is not None:
        v.active = bool(body["active"])
    audit(db, user, "update_vendor", "vendor", v.id, f"Updated vendor {v.code}", organization_id=v.organization_id)
    db.commit()
    return {"id": v.id, "code": v.code, "name": v.name, "active": v.active}


@app.get("/api/contracts")
def list_contracts(
    response: Response,
    contract_type: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("contract.view")),
):
    if ensure_vendors_seeded(db, organization_id=resolve_create_org(user)):
        db.commit()
    stmt = tenant_scope(select(m.Contract).options(joinedload(m.Contract.asset)), m.Contract, user).order_by(m.Contract.end_date, m.Contract.id)
    if contract_type and contract_type != "all":
        stmt = stmt.where(m.Contract.contract_type == contract_type)
    contracts = paginate(stmt, db, response, limit, offset, endpoint="/api/contracts")
    today = date.today()
    out = []
    for c in contracts:
        days_left = (c.end_date - today).days
        status = "expired" if days_left < 0 else "warning" if days_left <= 30 else "active"
        out.append({
            "id": c.id,
            "contract_number": getattr(c, "contract_number", "") or f"AMC-{c.id:04d}",
            "asset": {"id": c.asset.id, "code": c.asset.code, "name": c.asset.name},
            "vendor_id": getattr(c, "vendor_id", None),
            "vendor_name": c.vendor_name,
            "contract_type": c.contract_type,
            "start_date": c.start_date.isoformat(),
            "end_date": c.end_date.isoformat(),
            "days_left": days_left,
            "sla_response_hours": c.sla_response_hours,
            "visit_frequency": getattr(c, "visit_frequency", "quarterly") or "quarterly",
            "auto_renew": bool(getattr(c, "auto_renew", False)),
            "cost": c.cost,
            "status": status,
            "terms": c.terms,
        })
    return out


@app.post("/api/contracts", status_code=201)
def create_contract(body: dict, db: Session = Depends(get_db), user: m.User = Depends(require("contract.manage"))):
    asset = load_in_tenant(db, m.Asset, int(body["asset_id"]), user)
    vendor_id = int(body["vendor_id"]) if body.get("vendor_id") else None
    v = load_in_tenant(db, m.Vendor, vendor_id, user) if vendor_id else None
    vname = body.get("vendor_name", "").strip()
    if v and not vname:
        vname = v.name
    if not vname:
        raise HTTPException(422, "Vendor name is required.")
    ctype = body.get("contract_type", "warranty")
    n = (db.scalar(select(func.max(m.Contract.id))) or 0) + 1
    prefix = "WRT" if ctype == "warranty" else "AMC"
    cnum = body.get("contract_number", "").strip() or f"{prefix}-{date.today().year}-{n:04d}"
    org_id = resolve_create_org(user, parent_org_id=asset.organization_id)

    c = m.Contract(
        organization_id=org_id,
        site_id=asset.site_id,
        contract_number=cnum,
        asset_id=asset.id,
        vendor_id=vendor_id,
        vendor_name=vname,
        contract_type=ctype,
        start_date=date.fromisoformat(body["start_date"]),
        end_date=date.fromisoformat(body["end_date"]),
        sla_response_hours=float(body.get("sla_response_hours", 4.0)),
        visit_frequency=body.get("visit_frequency", "quarterly"),
        auto_renew=bool(body.get("auto_renew", False)),
        cost=float(body.get("cost", 0.0)),
        terms=body.get("terms", ""),
    )
    db.add(c)
    db.flush()
    audit(db, user, "create_contract", "contract", c.id, f"Registered {c.contract_number} ({c.contract_type}) for asset #{asset.id}", organization_id=org_id)
    db.commit()
    return {"id": c.id, "contract_number": c.contract_number, "message": "Contract saved."}


@app.post("/api/contracts/check-expiry")
def check_expiring_contracts(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    """SCR-049 / SCR-050: Detect expiring/expired AMC & Warranty contracts and notify management."""
    if user.role not in ("admin", "super_admin", "maintenance_manager", "purchase_manager", "plant_head"):
        raise HTTPException(403, "Not authorized to run contract expiry checks.")
    today = date.today()
    now = utcnow()
    contracts = db.scalars(tenant_scope(select(m.Contract).options(joinedload(m.Contract.asset)), m.Contract, user)).all()
    alerts = []
    for c in contracts:
        days_left = (c.end_date - today).days
        if days_left <= 30:
            c.status = "expired" if days_left < 0 else "warning"
            c.last_alert_sent_at = now
            aname = c.asset.name if c.asset else "Equipment"
            cnum = getattr(c, "contract_number", "") or f"AMC-{c.id:04d}"
            alerts.append({"id": c.id, "contract_number": cnum, "asset_name": aname, "days_left": days_left, "status": c.status})
            msg = f"Contract {cnum} ({c.vendor_name} - {aname}) {'EXPIRED' if days_left < 0 else f'expires in {days_left} day(s)'}."
            recipients = users_with_role(db, "maintenance_manager", "purchase_manager", "plant_head", "admin", organization_id=c.organization_id)
            notify(db, recipients, msg, "/contracts", organization_id=c.organization_id)
    db.commit()
    return {"checked": len(contracts), "expiring_or_expired": len(alerts), "items": alerts}


# ---------------------------------------------------------------- MAINTENANCE COSTING & BUDGET CONTROL (SCR-051, SCR-052)
@app.get("/api/cost-centres")
def list_cost_centres(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    ccs = db.scalars(tenant_scope(select(m.CostCentre), m.CostCentre, user).order_by(m.CostCentre.code)).all()
    return [
        {
            "id": c.id,
            "code": c.code,
            "name": c.name,
            "budget_annual": c.budget_annual,
            "budget_spent": round(c.budget_spent, 2),
            "variance": round(c.budget_annual - c.budget_spent, 2),
            "utilization_pct": round((c.budget_spent / c.budget_annual * 100), 1) if c.budget_annual > 0 else 0,
            "over_budget": c.budget_annual > 0 and c.budget_spent > c.budget_annual,
        }
        for c in ccs
    ]


class CostCentreIn(BaseModel):
    code: str
    name: str
    budget_annual: float = 0.0


@app.post("/api/cost-centres", status_code=201)
def create_cost_centre(body: CostCentreIn, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    if user.role not in ("admin", "super_admin", "plant_head", "maintenance_manager"):
        raise HTTPException(403, "Not authorized to manage maintenance budgets.")
    code = body.code.strip().upper()
    if not code or not body.name.strip():
        raise HTTPException(422, "Cost centre code and name are required.")
    if db.scalar(select(m.CostCentre).where(m.CostCentre.code == code)):
        raise HTTPException(409, f"Cost centre '{code}' already exists.")
    org_id = resolve_create_org(user)
    cc = m.CostCentre(organization_id=org_id, code=code, name=body.name.strip(), budget_annual=float(body.budget_annual or 0.0), budget_spent=0.0)
    db.add(cc)
    db.flush()
    audit(db, user, "create_cost_centre", "cost_centre", cc.id, f"Created budget cost centre {cc.code}: {cc.budget_annual}", organization_id=org_id)
    db.commit()
    return {"id": cc.id, "code": cc.code, "name": cc.name, "budget_annual": cc.budget_annual}


@app.put("/api/cost-centres/{cc_id}")
def update_cost_centre(cc_id: int, body: dict, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    if user.role not in ("admin", "super_admin", "plant_head", "maintenance_manager"):
        raise HTTPException(403, "Not authorized to update maintenance budgets.")
    cc = load_in_tenant(db, m.CostCentre, cc_id, user)
    if "name" in body and body["name"]:
        cc.name = str(body["name"]).strip()
    if "budget_annual" in body and body["budget_annual"] is not None:
        cc.budget_annual = float(body["budget_annual"])
    audit(db, user, "update_cost_centre", "cost_centre", cc.id, f"Updated budget for {cc.code} to {cc.budget_annual}", organization_id=cc.organization_id)
    db.commit()
    return {"id": cc.id, "code": cc.code, "name": cc.name, "budget_annual": cc.budget_annual}


@app.get("/api/costing/summary")
def get_maintenance_costing_summary(db: Session = Depends(get_db), user: m.User = Depends(require_any("report.view", "kpi.view"))):
    """SCR-051 & SCR-052: Plant-wide and per-asset Maintenance Costing (Parts + Labour + Vendor + AMC) & Budgets."""
    jobs = db.scalars(
        tenant_scope(select(m.Job).options(joinedload(m.Job.asset), selectinload(m.Job.parts)), m.Job, user)
    ).all()
    contracts = db.scalars(tenant_scope(select(m.Contract).options(joinedload(m.Contract.asset)), m.Contract, user)).all()
    ccs = list_cost_centres(db, user)

    asset_map: dict[int, dict] = {}
    total_parts = 0.0
    total_labour = 0.0
    total_vendor = 0.0

    for j in jobs:
        p_cost = _job_parts_cost(j)
        l_cost = (j.labour_hours or 0.0) * (j.labour_rate or 0.0)
        v_cost = j.contractor_invoice_amount or 0.0
        total_parts += p_cost
        total_labour += l_cost
        total_vendor += v_cost

        if j.asset_id not in asset_map:
            asset_map[j.asset_id] = {
                "asset_id": j.asset_id,
                "asset_code": j.asset.code if j.asset else "",
                "asset_name": j.asset.name if j.asset else f"Asset #{j.asset_id}",
                "wo_count": 0,
                "parts_cost": 0.0,
                "labour_cost": 0.0,
                "vendor_cost": 0.0,
                "amc_cost": 0.0,
                "total_cost": 0.0,
            }
        row = asset_map[j.asset_id]
        row["wo_count"] += 1
        row["parts_cost"] += p_cost
        row["labour_cost"] += l_cost
        row["vendor_cost"] += v_cost

    total_amc = 0.0
    for c in contracts:
        ccost = float(c.cost or 0.0)
        total_amc += ccost
        if c.asset_id not in asset_map:
            asset_map[c.asset_id] = {
                "asset_id": c.asset_id,
                "asset_code": c.asset.code if c.asset else "",
                "asset_name": c.asset.name if c.asset else f"Asset #{c.asset_id}",
                "wo_count": 0,
                "parts_cost": 0.0,
                "labour_cost": 0.0,
                "vendor_cost": 0.0,
                "amc_cost": 0.0,
                "total_cost": 0.0,
            }
        asset_map[c.asset_id]["amc_cost"] += ccost

    by_asset = []
    for row in asset_map.values():
        row["parts_cost"] = round(row["parts_cost"], 2)
        row["labour_cost"] = round(row["labour_cost"], 2)
        row["vendor_cost"] = round(row["vendor_cost"], 2)
        row["amc_cost"] = round(row["amc_cost"], 2)
        row["total_cost"] = round(row["parts_cost"] + row["labour_cost"] + row["vendor_cost"] + row["amc_cost"], 2)
        by_asset.append(row)
    by_asset.sort(key=lambda x: -x["total_cost"])

    total_maint = round(total_parts + total_labour + total_vendor + total_amc, 2)
    total_budget = round(sum(cc["budget_annual"] for cc in ccs), 2)
    total_spent = round(sum(cc["budget_spent"] for cc in ccs), 2)
    return {
        "summary": {
            "total_parts_cost": round(total_parts, 2),
            "total_labour_cost": round(total_labour, 2),
            "total_vendor_cost": round(total_vendor, 2),
            "total_amc_spend": round(total_amc, 2),
            "total_maintenance_cost": total_maint,
            "total_budget_annual": total_budget,
            "total_budget_spent": total_spent,
            "budget_utilization_pct": round((total_spent / total_budget * 100), 1) if total_budget > 0 else 0.0,
        },
        "by_asset": by_asset,
        "cost_centres": ccs,
    }


# ---------------------------------------------------------------- CONTRACTOR PORTAL (External Limited Access)
@app.get("/api/contractor/jobs")
def contractor_assigned_jobs(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    """Contractor portal endpoint: shows ONLY work orders assigned to this contractor user."""
    stmt = tenant_scope(select(m.Job).where(m.Job.contractor_id == user.id), m.Job, user).order_by(m.Job.due_date)
    return [job_dict(db, j, user) for j in db.scalars(stmt)]


# ---------------------------------------------------------------- USER MANAGEMENT & ROLES (Admin)
@app.get("/api/admin/users")
def admin_list_users(
    response: Response,
    q: str = "",
    role: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("user.manage")),
):
    stmt = tenant_scope(select(m.User), m.User, user).order_by(m.User.name, m.User.id)
    if role:
        stmt = stmt.where(m.User.role == role)
    ql = q.strip().lower()
    if ql:
        like = f"%{ql}%"
        stmt = stmt.where(
            or_(
                func.lower(m.User.name).like(like),
                func.lower(m.User.full_name).like(like),
                func.lower(m.User.username).like(like),
                func.lower(m.User.email).like(like),
                func.lower(m.User.contractor_company).like(like),
            )
        )
    from .scopes import load_user_scopes_map
    users = paginate(stmt, db, response, limit, offset, endpoint="/api/admin/users")
    scopes_map = load_user_scopes_map(db, [u.id for u in users])
    return [
        {
            "id": u.id,
            "name": u.name,
            "full_name": u.full_name or u.name,
            "username": u.username,
            "email": u.email,
            "role": u.role,
            "locations": list(scopes_map[u.id]["locations"]),
            "site_ids": list(scopes_map[u.id]["ordered_site_ids"]),
            "inactive_plants": list(scopes_map[u.id]["inactive_plants"]),
            "site_access_review_required": bool(getattr(u, "site_access_review_required", False)),
            "units": list(u.units or []),
            "departments": list(u.departments or []),
            "status": u.status or "active",
            "contractor_company": u.contractor_company,
            "phone": u.phone,
            "is_locked": bool(u.locked_until and u.locked_until > utcnow()),
            "must_reset_password": bool(getattr(u, "must_reset_password", False)),
            "created_at": u.created_at.isoformat(),
        }
        for u in users
    ]


class UserCreateIn(BaseModel):
    name: str | None = None
    full_name: str | None = None
    username: str | None = None
    email: str
    password: str
    role: Any
    locations: Any = None
    site_ids: Any = None
    units: list[str] = []
    departments: list[str] = []
    status: Any = "active"
    contractor_company: str = ""
    phone: str = ""
    organization_id: int | None = None
    site_id: int | None = None


class UserUpdateIn(BaseModel):
    name: str | None = None
    full_name: str | None = None
    username: str | None = None
    email: str | None = None
    role: Any = None
    password: str | None = None
    locations: Any = None
    site_ids: Any = None
    units: list[str] | None = None
    departments: list[str] | None = None
    status: Any = None
    contractor_company: str | None = None
    phone: str | None = None


def _validate_exact_user_status(raw_status: object) -> str:
    if type(raw_status) is not str or raw_status not in ("active", "inactive"):
        raise HTTPException(422, "Account status must be exact string 'active' or 'inactive'.")
    return raw_status


def _validate_user_role_assignment(
    db: Session,
    acting_user: m.User,
    raw_role: object,
    target_org_id: int,
) -> str:
    if type(raw_role) is not str:
        raise HTTPException(422, "Role must be a valid non-empty string.")
    if not raw_role or raw_role != raw_role.strip():
        raise HTTPException(422, "Role cannot be empty or contain leading/trailing whitespace.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,59}", raw_role):
        raise HTTPException(422, f"Malformed role '{raw_role}'.")

    clean_role = raw_role
    is_builtin = clean_role in SYSTEM_BUILTIN_ROLES
    cr = db.scalar(select(m.CustomRole).where(m.CustomRole.name == clean_role))
    if not is_builtin and cr is None:
        raise HTTPException(422, f"Invalid or nonexistent role '{clean_role}'.")

    if not is_builtin and cr is not None:
        if cr.organization_id is None and not bool(getattr(cr, "is_global", False)):
            raise HTTPException(
                409,
                f"Custom role '{clean_role}' lacks organization ownership and requires ownership resolution before assignment.",
            )
        if bool(getattr(cr, "review_required", False)):
            raise HTTPException(
                409,
                f"Custom role '{clean_role}' requires admin ownership review before assigning users.",
            )
        if cr.organization_id is not None and int(cr.organization_id) != int(target_org_id):
            if not is_admin_user(acting_user):
                raise HTTPException(
                    403,
                    f"Not authorized to assign custom role '{clean_role}' from another organization.",
                )
            raise HTTPException(
                422,
                f"Custom role '{clean_role}' does not belong to the target organization.",
            )

    if not is_admin_user(acting_user):
        cr_privs = set(cr.privileges or []) if cr is not None else set()
        if clean_role in PRIVILEGED_ROLES or "*" in cr_privs or "user.manage" in cr_privs:
            raise HTTPException(403, "Only an administrator may assign privileged roles.")

    return clean_role


@app.post("/api/users", status_code=201)
@app.post("/api/admin/users", status_code=201)
def admin_create_user(body: UserCreateIn, db: Session = Depends(get_db), user: m.User = Depends(require("user.manage"))):
    from .scopes import get_user_scope_info, resolve_user_scope_targets, set_user_access_scopes
    clean_email = body.email.strip().lower()
    if not clean_email:
        raise HTTPException(422, "Email address is required.")
    existing = db.scalar(select(m.User).where(func.lower(m.User.email) == clean_email))
    if existing:
        raise HTTPException(409, "User email already registered.")

    clean_username = (body.username or "").strip() or None
    if clean_username:
        existing_u = db.scalar(select(m.User).where(func.lower(m.User.username) == clean_username.lower()))
        if existing_u:
            raise HTTPException(409, "Username already registered.")

    org_id = resolve_create_org(user, body.organization_id)
    clean_role = _validate_user_role_assignment(db, user, body.role, org_id)
    has_loc_arg = "locations" in body.model_fields_set and body.locations is not None
    has_sid_arg = "site_ids" in body.model_fields_set and body.site_ids is not None
    if has_loc_arg or has_sid_arg:
        resolved_scopes = resolve_user_scope_targets(
            db,
            org_id,
            raw_locations=body.locations if has_loc_arg else None,
            raw_site_ids=body.site_ids if has_sid_arg else None,
        )
    else:
        resolved_scopes = []
    if "status" in body.model_fields_set:
        clean_status = _validate_exact_user_status(body.status)
    else:
        clean_status = "active"

    valid_pw = validate_new_password_strength(body.password)
    raw_full = (body.full_name or "").strip()
    raw_name = (body.name or "").strip()
    name = raw_full or raw_name or clean_username or clean_email.split("@")[0]
    full_name = raw_full or raw_name or name
    site_id = getattr(user, "site_id", None)
    if body.site_id and is_admin_user(user):
        site_obj = db.get(m.Site, body.site_id)
        if not site_obj:
            raise HTTPException(404, "Site not found.")
        if int(site_obj.organization_id) != int(org_id):
            raise HTTPException(422, "Site does not belong to the target organization.")
        site_id = site_obj.id
    now = _db.utcnow()

    new_u = m.User(
        name=name,
        full_name=full_name,
        username=clean_username,
        email=clean_email,
        password_hash=hash_password(valid_pw),
        role=clean_role,
        organization_id=org_id,
        site_id=site_id,
        locations=[nm for _, _, nm in resolved_scopes],
        units=body.units or [],
        departments=body.departments or [],
        status=clean_status,
        contractor_company=(body.contractor_company or "").strip(),
        phone=(body.phone or "").strip(),
        must_reset_password=True,
        password_changed_at=now,
        last_activity_at=now,
    )
    db.add(new_u)
    db.flush()
    set_user_access_scopes(db, new_u, resolved_scopes, clear_review_required=True)
    scope_names = [nm for _, _, nm in resolved_scopes]
    audit(
        db,
        user,
        "create_user",
        "user",
        new_u.id,
        f"Created {new_u.name} ({new_u.role}); scopes={'unrestricted' if not scope_names else ', '.join(scope_names)}",
        organization_id=org_id,
    )
    db.commit()
    db.refresh(new_u)
    scope_info = get_user_scope_info(db, new_u.id)
    return {
        "id": new_u.id,
        "name": new_u.name,
        "full_name": new_u.full_name,
        "username": new_u.username,
        "email": new_u.email,
        "role": new_u.role,
        "locations": list(scope_info["locations"]),
        "site_ids": list(scope_info["ordered_site_ids"]),
        "inactive_plants": list(scope_info["inactive_plants"]),
        "units": list(new_u.units or []),
        "departments": list(new_u.departments or []),
        "status": new_u.status,
        "must_reset_password": True,
        "message": "User created successfully."
    }


@app.put("/api/admin/users/{user_id}")
def admin_update_user(
    user_id: int,
    body: UserUpdateIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("user.manage")),
):
    from .scopes import get_user_scope_info, resolve_user_scope_targets, set_user_access_scopes
    target = load_in_tenant(db, m.User, user_id, user)
    if not is_admin_user(user) and target.role in PRIVILEGED_ROLES:
        raise HTTPException(403, "Only an administrator may modify a privileged user account.")

    target_org_id = int(target.organization_id or 1)
    if "role" in body.model_fields_set:
        clean_role = _validate_user_role_assignment(db, user, body.role, target_org_id)
    else:
        clean_role = None

    if "status" in body.model_fields_set:
        clean_status = _validate_exact_user_status(body.status)
        if target.id == user.id and clean_status == "inactive":
            raise HTTPException(400, "You cannot deactivate your own account.")
    else:
        clean_status = None

    has_loc_update = "locations" in body.model_fields_set and body.locations is not None
    has_sid_update = "site_ids" in body.model_fields_set and body.site_ids is not None
    if ("locations" in body.model_fields_set and body.locations is None and not has_sid_update):
        has_loc_update = False
    if ("site_ids" in body.model_fields_set and body.site_ids is None and not has_loc_update):
        has_sid_update = False

    resolved_targets = None
    if has_loc_update or has_sid_update:
        cur_scope = get_user_scope_info(db, target.id)
        resolved_targets = resolve_user_scope_targets(
            db,
            target_org_id,
            raw_locations=body.locations if has_loc_update else None,
            raw_site_ids=body.site_ids if has_sid_update else None,
            existing_site_ids=cur_scope["site_ids"],
            existing_location_ids=cur_scope["location_ids"],
        )

    if body.email and body.email.strip():
        clean_email = body.email.strip().lower()
        if clean_email != target.email.lower():
            existing = db.scalar(select(m.User).where(func.lower(m.User.email) == clean_email, m.User.id != target.id))
            if existing:
                raise HTTPException(409, "User email already registered by another account.")
            target.email = clean_email

    if body.username is not None:
        clean_username = body.username.strip() if body.username.strip() else None
        if clean_username:
            existing_u = db.scalar(select(m.User).where(func.lower(m.User.username) == clean_username.lower(), m.User.id != target.id))
            if existing_u:
                raise HTTPException(409, "Username already registered by another account.")
        target.username = clean_username

    if body.full_name is not None or body.name is not None:
        new_name = (body.full_name or body.name or target.name).strip()
        target.name = new_name
        target.full_name = (body.full_name or target.full_name or new_name).strip()

    if clean_role is not None:
        target.role = clean_role

    if body.password is not None and body.password.strip():
        new_pw = validate_new_password_strength(body.password)
        push_password_history(db, target.id, target.password_hash)
        target.password_hash = hash_password(new_pw)
        target.password_changed_at = _db.utcnow()
        target.must_reset_password = True
        target.locked_until = None
        target.failed_logins = 0

    scope_audit_suffix = ""
    after_state_dict: dict | None = None
    if resolved_targets is not None:
        old_names, added_names, removed_names = set_user_access_scopes(
            db, target, resolved_targets, clear_review_required=True
        )
        new_names = [nm for _, _, nm in resolved_targets]
        if not new_names:
            scope_audit_suffix = (
                f"; plant_scopes=unrestricted (added=[]; removed={removed_names})"
            )
        else:
            scope_audit_suffix = (
                f"; plant_scopes_updated (added={added_names}; removed={removed_names})"
            )
        after_state_dict = {"locations": new_names, "unrestricted": len(new_names) == 0}

    if body.units is not None:
        target.units = list(body.units)
    if body.departments is not None:
        target.departments = list(body.departments)

    if clean_status is not None:
        target.status = clean_status

    if body.contractor_company is not None:
        target.contractor_company = body.contractor_company.strip()
    if body.phone is not None:
        target.phone = body.phone.strip()

    audit(
        db,
        user,
        "update_user",
        "user",
        target.id,
        f"Updated user {target.email} ({target.role}){scope_audit_suffix}",
        after_state=after_state_dict,
    )
    db.commit()
    db.refresh(target)
    scope_info = get_user_scope_info(db, target.id)
    return {
        "id": target.id,
        "name": target.name,
        "full_name": target.full_name,
        "username": target.username,
        "email": target.email,
        "role": target.role,
        "locations": list(scope_info["locations"]),
        "site_ids": list(scope_info["ordered_site_ids"]),
        "inactive_plants": list(scope_info["inactive_plants"]),
        "site_access_review_required": bool(getattr(target, "site_access_review_required", False)),
        "units": list(target.units or []),
        "departments": list(target.departments or []),
        "status": target.status,
        "contractor_company": target.contractor_company,
        "phone": target.phone,
        "message": "User updated successfully.",
    }


@app.put("/api/admin/users/{user_id}/unlock")
def admin_unlock_user(user_id: int, db: Session = Depends(get_db), user: m.User = Depends(require("user.manage"))):
    target = load_in_tenant(db, m.User, user_id, user)
    target.locked_until = None
    target.failed_logins = 0
    audit(db, user, "unlock_user", "user", target.id, f"Unlocked account {target.email}", organization_id=target.organization_id)
    db.commit()
    return {"message": "User account unlocked."}


@app.put("/api/admin/users/{user_id}/status")
def admin_toggle_user_status(
    user_id: int,
    body: dict = {},
    db: Session = Depends(get_db),
    user: m.User = Depends(require("user.manage")),
):
    target = load_in_tenant(db, m.User, user_id, user)
    if target.id == user.id:
        raise HTTPException(400, "You cannot change the status of your own account.")
    if not is_admin_user(user) and target.role in PRIVILEGED_ROLES:
        raise HTTPException(403, "Only an administrator may change the status of a privileged user account.")

    if "status" in body:
        target.status = _validate_exact_user_status(body["status"])
    else:
        target.status = "inactive" if target.status == "active" else "active"

    audit(db, user, "update_user_status", "user", target.id, f"Changed status of {target.email} to {target.status}")
    db.commit()
    return {"message": f"User status updated to {target.status}.", "status": target.status}


@app.delete("/api/admin/users/{user_id}")
def admin_delete_user(
    user_id: int,
    permanent: bool = False,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("user.manage")),
):
    raw_target = db.scalar(select(m.User).where(m.User.id == user_id).with_for_update())
    target = assert_same_tenant(user, raw_target)
    if target.id == user.id:
        raise HTTPException(400, "You cannot delete your own account.")
    if not is_admin_user(user) and target.role in PRIVILEGED_ROLES:
        raise HTTPException(403, "Only an administrator may delete a privileged user account.")

    clean_email = target.email.lower()
    if clean_email in ("superadmin@cmms.test", "admin@cmms.test") and target.role in ("admin", "super_admin"):
        raise HTTPException(400, "Cannot delete primary system administrator account.")

    name = target.name
    email = target.email
    uid = target.id

    has_wo_history = bool(
        db.scalar(select(m.Job.id).where(m.Job.created_by == uid).limit(1))
        or db.scalar(
            select(m.Job.id)
            .where(
                m.Job.status.in_(("completed", "closed")),
                or_(m.Job.assigned_to == uid, m.Job.contractor_id == uid),
            )
            .limit(1)
        )
        or db.scalar(select(m.WorkOrderAssignment.id).where(m.WorkOrderAssignment.user_id == uid).limit(1))
    )

    has_esig_history = bool(
        db.scalar(select(m.ElectronicSignature.id).where(m.ElectronicSignature.signer_user_id == uid).limit(1))
    )
    has_request_history = bool(
        db.scalar(select(m.Transfer.id).where(or_(m.Transfer.requested_by == uid, m.Transfer.decided_by == uid)).limit(1))
        or db.scalar(
            select(m.PurchaseRequest.id)
            .where(or_(m.PurchaseRequest.requested_by == uid, m.PurchaseRequest.approved_by == uid))
            .limit(1)
        )
        or db.scalar(
            select(m.MaintenanceRequest.id)
            .where(or_(m.MaintenanceRequest.requested_by == uid, m.MaintenanceRequest.reviewed_by == uid))
            .limit(1)
        )
    )
    actor_names = {n for n in (target.name, getattr(target, "full_name", None), target.email) if n}
    has_sop_history = bool(
        db.scalar(
            select(m.SOPDocument.id)
            .where(or_(m.SOPDocument.author_id == uid, m.SOPDocument.last_edited_by_id == uid))
            .limit(1)
        )
        or db.scalar(
            select(m.SOPRevision.id)
            .where(or_(m.SOPRevision.author_id == uid, m.SOPRevision.last_edited_by_id == uid))
            .limit(1)
        )
        or db.scalar(select(m.SOPContributor.id).where(m.SOPContributor.user_id == uid).limit(1))
        or (
            actor_names
            and (
                db.scalar(
                    select(m.SOPDocument.id)
                    .where(
                        m.SOPDocument.organization_id == target.organization_id,
                        or_(
                            m.SOPDocument.approved_by.in_(list(actor_names)),
                            m.SOPDocument.rejected_by.in_(list(actor_names)),
                        ),
                    )
                    .limit(1)
                )
                or db.scalar(
                    select(m.SOPRevision.id)
                    .where(
                        m.SOPRevision.organization_id == target.organization_id,
                        m.SOPRevision.rejected_by.in_(list(actor_names)),
                    )
                    .limit(1)
                )
                or db.scalar(
                    select(m.SOPVersion.id)
                    .where(
                        m.SOPVersion.organization_id == target.organization_id,
                        m.SOPVersion.approved_by.in_(list(actor_names)),
                    )
                    .limit(1)
                )
            )
        )
    )
    has_audit_history = bool(
        actor_names
        and db.scalar(
            select(m.AuditLog.id)
            .where(
                m.AuditLog.organization_id == target.organization_id,
                m.AuditLog.user_name.in_(list(actor_names)),
            )
            .limit(1)
        )
    )

    if permanent:
        if has_esig_history:
            raise HTTPException(
                409,
                f"Cannot permanently delete '{name}' because this user has signed 21 CFR Part 11 electronic signature records. Keep the account deactivated/archived to preserve compliance.",
            )
        if has_sop_history:
            raise HTTPException(
                409,
                f"Cannot permanently delete '{name}' because this user has SOP authoring, review, approval, or contributor history. Keep the account deactivated/archived to preserve controlled document records.",
            )
        if has_wo_history or has_request_history:
            raise HTTPException(
                409,
                f"Cannot permanently delete '{name}' because this user owns historical work orders, transfers, purchase requests, or maintenance requests. Keep the account deactivated/archived to preserve audit integrity.",
            )
    else:
        if has_wo_history:
            target.status = "inactive"
            audit(
                db,
                user,
                "archive_user",
                "user",
                target.id,
                f"Deactivated user {name} ({email}) with historical work order records.",
            )
            db.commit()
            return {
                "archived": True,
                "message": f"User '{name}' has historical work order records and has been deactivated/archived to preserve audit history.",
            }

        if has_esig_history or has_sop_history or has_request_history or has_audit_history:
            target.status = "inactive"
            audit(
                db,
                user,
                "archive_user",
                "user",
                target.id,
                f"Deactivated user {name} ({email}) to preserve compliance and audit records.",
            )
            db.commit()
            return {
                "archived": True,
                "message": f"User '{name}' has compliance or audit records and has been deactivated/archived to preserve audit history.",
            }

    try:
        # Clear only non-protected nullable references & derived per-user rows
        db.execute(update(m.Job).where(m.Job.assigned_to == uid).values(assigned_to=None))
        db.execute(update(m.Job).where(m.Job.contractor_id == uid).values(contractor_id=None))
        db.execute(update(m.Job).where(m.Job.assigned_by_id == uid).values(assigned_by_id=None))
        db.execute(update(m.MaintenancePlan).where(m.MaintenancePlan.assigned_to == uid).values(assigned_to=None))
        db.execute(update(m.ReportSchedule).where(m.ReportSchedule.created_by == uid).values(created_by=None))
        db.execute(delete(m.TechnicianProfile).where(m.TechnicianProfile.user_id == uid))
        db.execute(delete(m.Notification).where(m.Notification.user_id == uid))
        db.execute(delete(m.IdempotencyKey).where(m.IdempotencyKey.user_id == uid))
        db.execute(delete(m.PasswordHistory).where(m.PasswordHistory.user_id == uid))

        audit(
            db,
            user,
            "delete_user",
            "user",
            target.id,
            f"Permanently deleted user account {name} ({email})" if permanent else f"Deleted user account {name} ({email})",
        )
        db.delete(target)
        db.commit()
        return {
            "archived": False,
            "message": f"User '{name}' permanently deleted." if permanent else f"User '{name}' deleted successfully.",
        }
    except IntegrityError as e:
        db.rollback()
        logger.warning("Delete user blocked by concurrent FK reference for user_id=%s: %s", user_id, e)
        raise HTTPException(
            409,
            f"Cannot permanently delete '{name}' because active or historical records reference this user. Deactivate/archive the account instead.",
        )
    except Exception as e:
        db.rollback()
        logger.exception("Failed to delete user_id=%s: %s", user_id, e)
        raise HTTPException(500, "Failed to delete user due to an unexpected database error.")


# ---------------------------------------------------------------- CUSTOM ROLES MANAGEMENT (Admin)
def ensure_builtin_roles(db: Session):
    sync_privs = (
        "plan.view",
        "plan.manage",
        "reading.view",
        "reading.log",
        "contract.view",
        "procurement.view",
        "procurement.receive",
        "calibration.view",
        "part.view",
        "job.view",
        "job.loto_sign",
        "workforce.manage",
        "workforce.dispatch",
        "doc.view",
        "doc.manage",
        "sop.approve",
        "report.schedule",
    )
    for r in DEFAULT_BUILTIN_ROLES:
        existing = db.scalar(select(m.CustomRole).where(m.CustomRole.name == r["name"]))
        if not existing:
            cr = m.CustomRole(
                organization_id=None,
                name=r["name"],
                display_name=r["display_name"],
                privileges=r["privileges"],
                revoked_defaults=[],
                is_global=True,
                review_required=False,
                review_notes="",
                created_by="System Built-in",
                created_at=utcnow(),
            )
            db.add(cr)
        else:
            if not bool(getattr(existing, "is_global", False)) or existing.organization_id is not None:
                existing.is_global = True
                existing.organization_id = None
            cur = list(existing.privileges or [])
            revoked = set(getattr(existing, "revoked_defaults", None) or [])
            if "*" not in cur:
                changed = False
                for p in sync_privs:
                    if p in r["privileges"] and p not in cur and p not in revoked:
                        cur.append(p)
                        changed = True
                if changed:
                    existing.privileges = cur
    db.commit()


@app.get("/api/roles")
def list_custom_roles(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    if not _can_manage_roles(user, db):
        raise HTTPException(403, "Admin access required.")
    ensure_builtin_roles(db)
    stmt = select(m.CustomRole)
    if not is_admin_user(user):
        org_id = require_tenant_org_id(user)
        stmt = stmt.where(
            or_(
                m.CustomRole.is_global == True,
                m.CustomRole.name.in_(SYSTEM_BUILTIN_ROLES),
                m.CustomRole.organization_id == org_id,
            )
        )
    roles = db.scalars(stmt).all()
    canonical = [r["name"] for r in DEFAULT_BUILTIN_ROLES]
    order_map = {name: i for i, name in enumerate(canonical)}
    sorted_roles = sorted(roles, key=lambda r: (0 if r.name in order_map else 1, order_map.get(r.name, 999), r.name))
    return [
        {
            "id": r.id,
            "organization_id": r.organization_id,
            "name": r.name,
            "display_name": r.display_name,
            "privileges": r.privileges or [],
            "is_builtin": r.name in m.VALID_ROLES or r.name in ("admin", "super_admin"),
            "is_global": bool(getattr(r, "is_global", False) or r.name in SYSTEM_BUILTIN_ROLES),
            "review_required": bool(getattr(r, "review_required", False)),
            "review_notes": getattr(r, "review_notes", "") or "",
            "created_by": r.created_by,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in sorted_roles
    ]


class RoleCreateIn(BaseModel):
    name: str
    display_name: str
    privileges: list[str] = []
    organization_id: int | None = None


@app.post("/api/roles", status_code=201)
def create_custom_role(body: RoleCreateIn, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    if not _can_manage_roles(user, db):
        raise HTTPException(403, "Admin access required.")

    clean_name = (body.name or "").strip().lower().replace(" ", "_")
    if not clean_name:
        raise HTTPException(400, "Role name cannot be empty.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,59}", clean_name):
        raise HTTPException(422, f"Malformed role name '{clean_name}'.")
    if clean_name in SYSTEM_BUILTIN_ROLES:
        raise HTTPException(400, "Cannot use a built-in role name. Edit the built-in role instead.")

    privs = list(body.privileges or [])
    if not is_admin_user(user) and ("*" in privs or "user.manage" in privs):
        raise HTTPException(403, "Only an administrator may grant administrative privileges to a custom role.")

    existing = db.scalar(select(m.CustomRole).where(m.CustomRole.name == clean_name))
    if existing:
        raise HTTPException(409, "A role with this name already exists.")

    org_id = resolve_create_org(user, body.organization_id)
    new_role = m.CustomRole(
        organization_id=org_id,
        name=clean_name,
        display_name=body.display_name.strip() or clean_name,
        privileges=privs,
        is_global=False,
        review_required=False,
        review_notes="",
        created_by=user.name or user.email,
        created_at=utcnow(),
    )
    db.add(new_role)
    db.flush()
    audit(db, user, "create_role", "custom_role", new_role.id, f"Created custom role {new_role.name}", organization_id=org_id)
    db.commit()
    db.refresh(new_role)
    return {
        "id": new_role.id,
        "organization_id": new_role.organization_id,
        "name": new_role.name,
        "display_name": new_role.display_name,
        "privileges": new_role.privileges,
        "is_builtin": False,
        "is_global": False,
        "review_required": False,
        "review_notes": "",
        "created_by": new_role.created_by,
        "created_at": new_role.created_at.isoformat() if new_role.created_at else None,
    }


class RoleUpdateIn(BaseModel):
    display_name: str | None = None
    privileges: list[str] = []


@app.put("/api/roles/{role_id}")
def update_custom_role(role_id: str, body: RoleUpdateIn, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    if not _can_manage_roles(user, db):
        raise HTTPException(403, "Admin access required.")

    ensure_builtin_roles(db)
    role = None
    if role_id.isdigit():
        role = db.get(m.CustomRole, int(role_id))
    if not role:
        role = db.scalar(select(m.CustomRole).where(m.CustomRole.name == role_id))

    if not role:
        raise HTTPException(404, "Role not found.")

    is_builtin = role.name in m.VALID_ROLES or role.name in ("admin", "super_admin")
    is_global_role = is_builtin or bool(getattr(role, "is_global", False))
    if not is_admin_user(user):
        if is_builtin or is_global_role:
            raise HTTPException(403, "Only an administrator may modify built-in system roles.")
        if role.organization_id is None or int(role.organization_id) != require_tenant_org_id(user):
            raise HTTPException(404, "Role not found.")
        if "*" in (body.privileges or []) or "user.manage" in (body.privileges or []):
            raise HTTPException(403, "Only an administrator may grant administrative privileges.")

    if body.display_name:
        role.display_name = body.display_name.strip()
    role.privileges = body.privileges
    default_privs = next((r["privileges"] for r in DEFAULT_BUILTIN_ROLES if r["name"] == role.name), None)
    if default_privs is not None:
        chosen = set(body.privileges or [])
        role.revoked_defaults = [p for p in default_privs if p != "*" and p not in chosen]
    audit(db, user, "update_role", "custom_role", role.id, f"Updated privileges for {role.name}")
    db.commit()
    db.refresh(role)
    return {
        "id": role.id,
        "organization_id": role.organization_id,
        "name": role.name,
        "display_name": role.display_name,
        "privileges": role.privileges,
        "is_builtin": is_builtin,
        "created_by": role.created_by,
        "created_at": role.created_at.isoformat() if role.created_at else None,
    }


@app.delete("/api/roles/{role_id}")
def delete_custom_role(role_id: str, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    if not _can_manage_roles(user, db):
        raise HTTPException(403, "Admin access required.")

    if role_id.isdigit():
        role = db.get(m.CustomRole, int(role_id))
    else:
        role = db.scalar(select(m.CustomRole).where(m.CustomRole.name == role_id))

    if not role:
        raise HTTPException(404, "Role not found.")

    if not is_admin_user(user) and not (role.name in SYSTEM_BUILTIN_ROLES or bool(getattr(role, "is_global", False))):
        if role.organization_id is None or int(role.organization_id) != require_tenant_org_id(user):
            raise HTTPException(404, "Role not found.")

    if role.name in m.VALID_ROLES or role.name in ("admin", "super_admin"):
        raise HTTPException(400, "Cannot delete built-in system roles.")

    user_count = db.scalar(select(func.count(m.User.id)).where(m.User.role == role.name))
    if user_count and user_count > 0:
        raise HTTPException(400, f"Cannot delete role '{role.display_name}' because {user_count} user(s) are assigned to it.")

    role_name = role.name
    role_org = role.organization_id or require_tenant_org_id(user)
    db.delete(role)
    audit(db, user, "delete_role", "custom_role", role.id, f"Deleted custom role {role_name}", organization_id=role_org)
    db.commit()
    return {"ok": True, "message": f"Role '{role_name}' deleted."}


@app.post("/api/admin/roles/{role_id}/resolve-ownership")
def resolve_custom_role_ownership(
    role_id: str,
    body: dict | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """Assign unambiguous organization ownership or split a multi-tenant legacy custom role per org."""
    if not is_admin_user(user):
        raise HTTPException(403, "Admin role required to resolve role ownership.")
    role = db.get(m.CustomRole, int(role_id)) if role_id.isdigit() else db.scalar(select(m.CustomRole).where(m.CustomRole.name == role_id))
    if not role:
        raise HTTPException(404, "Role not found.")
    if role.name in SYSTEM_BUILTIN_ROLES or bool(getattr(role, "is_global", False)):
        raise HTTPException(409, "Built-in global roles do not require organization ownership resolution.")

    payload = {} if body is None else body
    if not isinstance(payload, dict):
        raise HTTPException(422, "Request body must be a JSON object.")

    if "action" in payload:
        raw_action = payload["action"]
        if type(raw_action) is not str:
            raise HTTPException(422, "Action must be 'assign' or 'split'.")
        action = raw_action.strip().lower()
        if not action or action not in ("assign", "split"):
            raise HTTPException(422, "Action must be 'assign' or 'split'.")
    else:
        action = "assign"

    assigned_users = db.scalars(select(m.User).where(m.User.role == role.name)).all()
    assigned_orgs = sorted({int(u.organization_id) for u in assigned_users if u.organization_id is not None})

    if action == "assign":
        if "organization_id" not in payload:
            raise HTTPException(422, "Valid positive integer organization_id is required.")
        target_org = payload["organization_id"]
        if type(target_org) is not int or target_org <= 0:
            raise HTTPException(422, "Valid positive integer organization_id is required.")
        org = db.get(m.Organization, target_org)
        if not org:
            raise HTTPException(422, "Target organization not found.")
        other_orgs = [oid for oid in assigned_orgs if oid != target_org]
        if other_orgs:
            raise HTTPException(
                409,
                f"Role is assigned to users in multiple organizations ({assigned_orgs}); use split resolution instead.",
            )
        before_state = {
            "organization_id": role.organization_id,
            "review_required": bool(getattr(role, "review_required", False)),
        }
        role.organization_id = target_org
        role.is_global = False
        role.review_required = False
        role.review_notes = ""
        audit(
            db,
            user,
            "role_resolve_ownership",
            "custom_role",
            role.id,
            f"Assigned custom role '{role.name}' to organization {target_org}",
            before_state=before_state,
            after_state={"organization_id": target_org, "review_required": False},
            organization_id=target_org,
        )
        db.commit()
        return {
            "id": role.id,
            "name": role.name,
            "organization_id": role.organization_id,
            "review_required": False,
        }

    # Split multi-tenant legacy role into separate per-organization custom roles
    if len(assigned_orgs) < 2:
        raise HTTPException(409, "Split resolution is only applicable when users span multiple organizations.")

    created_roles: list[dict] = []
    old_name = role.name
    old_privs = list(role.privileges or [])
    for oid in assigned_orgs:
        base_slug = f"{old_name[:48]}_org{oid}"
        candidate = base_slug
        suffix = 1
        while db.scalar(select(m.CustomRole.id).where(m.CustomRole.name == candidate)) is not None:
            candidate = f"{base_slug[:55]}_{suffix}"
            suffix += 1
        scoped = m.CustomRole(
            organization_id=oid,
            name=candidate,
            display_name=f"{role.display_name} (Org {oid})"[:100],
            privileges=old_privs,
            revoked_defaults=[],
            is_global=False,
            review_required=False,
            review_notes="",
            created_by=user.name or user.email,
            created_at=utcnow(),
        )
        db.add(scoped)
        db.flush()
        reassigned = 0
        for u in assigned_users:
            if int(u.organization_id or 0) == oid:
                u.role = candidate
                reassigned += 1
        audit(
            db,
            user,
            "role_resolve_ownership",
            "custom_role",
            scoped.id,
            f"Split legacy role '{old_name}' into org-scoped '{candidate}' ({reassigned} user(s))",
            organization_id=oid,
        )
        created_roles.append({
            "id": scoped.id,
            "name": candidate,
            "organization_id": oid,
            "reassigned_users": reassigned,
        })

    db.delete(role)
    db.commit()
    return {"action": "split", "retired_role": old_name, "created_roles": created_roles}


@app.post("/api/admin/reconcile/roles")
def admin_reconcile_roles(
    apply: bool = False,
    organization_id: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    """Run safe legacy custom-role ownership reconciliation (dry-run by default)."""
    if not is_admin_user(user):
        raise HTTPException(403, "Admin role required to reconcile custom roles.")
    from .reconcile import reconcile_legacy_custom_roles

    report = reconcile_legacy_custom_roles(
        db,
        apply=bool(apply),
        organization_id=organization_id,
        actor=user,
    )
    if apply:
        db.commit()
    return report


@app.get("/api/roles/privileges")
def get_privilege_groups(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    if not _can_manage_roles(user, db):
        raise HTTPException(403, "Admin access required.")
    return PRIVILEGE_GROUPS


# ---------------------------------------------------------------- SECURITY SETTINGS (Admin)
@app.get("/api/security-settings")
def get_security_settings(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    s = db.get(m.SecuritySettings, 1)
    if not s:
        s = m.SecuritySettings(
            id=1,
            password_expiry_days=90,
            session_timeout_minutes=30,
            max_login_attempts=5,
            lockout_minutes=30,
            require_part11_esig=True,
            updated_by="System",
            updated_at=_db.utcnow(),
        )
        db.add(s)
        db.commit()
        db.refresh(s)
    if user.role in ("admin", "super_admin"):
        return {
            "id": s.id,
            "password_expiry_days": s.password_expiry_days,
            "session_timeout_minutes": s.session_timeout_minutes,
            "max_login_attempts": s.max_login_attempts,
            "lockout_minutes": 30 if getattr(s, "lockout_minutes", None) is None else s.lockout_minutes,
            "require_part11_esig": True if getattr(s, "require_part11_esig", None) is None else bool(s.require_part11_esig),
            "updated_by": s.updated_by,
            "updated_at": s.updated_at.isoformat() if s.updated_at else None,
        }
    return {
        "session_timeout_minutes": s.session_timeout_minutes,
        "password_expiry_days": s.password_expiry_days,
        "password_min_length": 10,
    }


@app.get("/api/security-settings/impact")
def get_security_settings_impact(
    password_expiry_days: int = Query(..., ge=0, le=3650),
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    if user.role not in ("admin", "super_admin"):
        raise HTTPException(403, "Admin access required.")
    if password_expiry_days == 0:
        return {"password_expiry_days": 0, "affected_users": 0}
    now = _db.utcnow()
    cutoff = now - timedelta(days=password_expiry_days)
    users = db.scalars(
        select(m.User).where(func.coalesce(m.User.status, "active") != "inactive")
    ).all()
    affected = 0
    for u in users:
        changed_at = getattr(u, "password_changed_at", None) or getattr(u, "created_at", None) or now
        if changed_at < cutoff:
            affected += 1
    return {"password_expiry_days": password_expiry_days, "affected_users": affected}


class SecuritySettingsUpdateIn(BaseModel):
    password_expiry_days: int = Field(default=90, ge=0, le=3650)
    session_timeout_minutes: int = Field(default=30, ge=5, le=1440)
    max_login_attempts: int = Field(default=5, ge=0, le=100)
    lockout_minutes: int | None = Field(default=None, ge=0, le=10080)
    require_part11_esig: bool | None = None


@app.put("/api/security-settings")
def update_security_settings(
    body: SecuritySettingsUpdateIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    if user.role not in ("admin", "super_admin"):
        raise HTTPException(403, "Admin access required.")

    s = db.get(m.SecuritySettings, 1)
    if not s:
        s = m.SecuritySettings(id=1, lockout_minutes=30, require_part11_esig=True)
        db.add(s)

    s.password_expiry_days = body.password_expiry_days
    s.session_timeout_minutes = body.session_timeout_minutes
    s.max_login_attempts = body.max_login_attempts
    if body.lockout_minutes is not None:
        s.lockout_minutes = body.lockout_minutes
    elif getattr(s, "lockout_minutes", None) is None:
        s.lockout_minutes = 30
    if body.require_part11_esig is not None:
        s.require_part11_esig = bool(body.require_part11_esig)
    elif getattr(s, "require_part11_esig", None) is None:
        s.require_part11_esig = True
    s.updated_by = user.name or user.email
    s.updated_at = _db.utcnow()
    audit(db, user, "update_security_settings", "security_settings", 1, "Updated enterprise security settings")
    db.commit()
    invalidate_security_settings_cache()
    db.refresh(s)
    if user.role in ("admin", "super_admin"):
        return {
            "id": s.id,
            "password_expiry_days": s.password_expiry_days,
            "session_timeout_minutes": s.session_timeout_minutes,
            "max_login_attempts": s.max_login_attempts,
            "lockout_minutes": 30 if getattr(s, "lockout_minutes", None) is None else s.lockout_minutes,
            "require_part11_esig": True if getattr(s, "require_part11_esig", None) is None else bool(s.require_part11_esig),
            "updated_by": s.updated_by,
            "updated_at": s.updated_at.isoformat() if s.updated_at else None,
        }
    return {
        "session_timeout_minutes": s.session_timeout_minutes,
        "password_expiry_days": s.password_expiry_days,
        "password_min_length": 10,
    }


# ---------------------------------------------------------------- GDPR COMPLIANCE
@app.get("/api/gdpr/export/{user_id}")
def gdpr_export_user_data(user_id: int, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    if user.id != user_id and user.role not in ("admin", "super_admin"):
        raise HTTPException(403, "Access denied to export data.")
    target = load_in_tenant(db, m.User, user_id, user)

    audits = db.scalars(tenant_scope(select(m.AuditLog).where(m.AuditLog.user_name == target.name), m.AuditLog, user)).all()
    jobs_assigned = db.scalars(tenant_scope(select(m.Job).where(m.Job.assigned_to == target.id), m.Job, user)).all()

    return {
        "user_profile": {"id": target.id, "name": target.name, "email": target.email, "role": target.role},
        "audit_logs": [{"action": a.action, "at": a.at.isoformat(), "detail": a.detail} for a in audits],
        "assigned_work_orders": [{"id": j.id, "wo_number": j.wo_number, "title": j.title} for j in jobs_assigned],
    }


# ---------------------------------------------------------------- EN 13306 REPORTING & KPIs
def _repair_event_interval(
    job: m.Job,
    win_start: datetime,
    win_end: datetime,
    *,
    now: datetime | None = None,
    allow_ongoing: bool = False,
) -> tuple[datetime, datetime] | None:
    """Return clipped repair downtime interval (start, end) within [win_start, win_end), or None."""
    if win_end <= win_start:
        return None
    dt_type = (getattr(job, "downtime_type", None) or "unplanned").strip().lower()
    if dt_type == "none":
        return None

    if allow_ongoing and job.status in OPEN_STATES:
        s = getattr(job, "breakdown_start_at", None) or getattr(job, "start_time", None)
        if not s:
            return None
        e = getattr(job, "breakdown_end_at", None) or getattr(job, "end_time", None)
        if e is None:
            if now is None:
                return None
            e = min(now, win_end)
    else:
        s = getattr(job, "breakdown_start_at", None)
        e = getattr(job, "breakdown_end_at", None)
        if not (s and e):
            if job.start_time and job.end_time:
                s, e = job.start_time, job.end_time
            else:
                mins = float(getattr(job, "downtime_minutes", 0.0) or 0.0)
                if mins > 0:
                    anchor = min(win_end, job.end_time or job.created_at or win_end)
                    s = anchor - timedelta(minutes=mins)
                    e = anchor
                else:
                    return None
    sc = max(win_start, s)
    ec = min(win_end, e)
    return (sc, ec) if ec > sc else None


def _has_measurable_repair_duration(job: m.Job) -> bool:
    if getattr(job, "breakdown_start_at", None) and getattr(job, "breakdown_end_at", None):
        return True
    if job.start_time and job.end_time:
        return True
    if getattr(job, "downtime_minutes", None) is not None and (getattr(job, "end_time", None) is not None or float(job.downtime_minutes or 0) > 0):
        return True
    return False


def _merge_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    merged: list[tuple[datetime, datetime]] = []
    for s, e in sorted(intervals):
        if s >= e:
            continue
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def _is_planned_maintenance_job(job: m.Job) -> bool:
    """True only for genuine planned/preventive servicing or inspection work orders (never repairs)."""
    j_type = (getattr(job, "type", None) or "").strip().lower()
    j_din = (getattr(job, "din_type", None) or "").strip().lower()
    if j_type == "repair" or j_din == "repair":
        return False
    return (
        j_type == "scheduled"
        or j_din in ("servicing", "inspection")
        or getattr(job, "plan_id", None) is not None
    )


def _compute_en13306_kpis(
    db: Session,
    user: m.User | None,
    *,
    year: int | None = None,
    organization_id: int | None = None,
    as_of: datetime | None = None,
) -> dict:
    """Compute EN 13306 Maintenance KPIs from actual fleet exposure, crew hours, and PM obligations."""
    now = as_of or utcnow()
    target_year = year or now.year
    y_start, y_end = datetime(target_year, 1, 1), datetime(target_year + 1, 1, 1)
    if target_year < now.year:
        period_end = y_end
    elif target_year == now.year:
        period_end = max(y_start, now)
    else:
        period_end = y_start

    def _scope(q, model):
        if organization_id is not None:
            return q.where(model.organization_id == int(organization_id))
        if model is m.Job and user is not None:
            return _job_scope(q, user)
        return tenant_scope(q, model, user)

    event_ts = func.coalesce(m.Job.breakdown_start_at, m.Job.created_at)
    completed_jobs = db.scalars(
        _scope(
            select(m.Job)
            .options(selectinload(m.Job.parts))
            .where(
                m.Job.status.in_(["completed", "closed"]),
                event_ts >= y_start,
                event_ts < y_end,
            ),
            m.Job,
        )
    ).all()

    # D. PM Compliance: On-time completed PM obligations / Total eligible PM obligations due in period
    pm_compliance: float | None = None
    pm_on_time = 0
    pm_total = 0
    if target_year <= now.year:
        p_start_date = y_start.date()
        eff_end_date = date(target_year, 12, 31) if target_year < now.year else min(now.date(), date(target_year, 12, 31))
        overdue_cutoff = eff_end_date if target_year < now.year else eff_end_date - timedelta(days=1)

        completed_pm_due = db.scalars(
            _scope(
                select(m.Job).where(
                    m.Job.status.in_(["completed", "closed"]),
                    or_(m.Job.type == "scheduled", m.Job.din_type.in_(["servicing", "inspection"])),
                    m.Job.due_date.is_not(None),
                    m.Job.due_date >= p_start_date,
                    m.Job.due_date <= eff_end_date,
                ),
                m.Job,
            )
        ).all()
        overdue_open_pm = (
            db.scalars(
                _scope(
                    select(m.Job).where(
                        m.Job.status.in_(OPEN_STATES),
                        or_(m.Job.type == "scheduled", m.Job.din_type.in_(["servicing", "inspection"])),
                        m.Job.due_date.is_not(None),
                        m.Job.due_date >= p_start_date,
                        m.Job.due_date <= overdue_cutoff,
                    ),
                    m.Job,
                )
            ).all()
            if overdue_cutoff >= p_start_date
            else []
        )
        pm_on_time = sum(1 for j in completed_pm_due if j.end_time and j.due_date and j.end_time.date() <= j.due_date)
        pm_total = len(completed_pm_due) + len(overdue_open_pm)

        if user is None or user.role != "contractor":
            tracked_plan_due = {
                (j.plan_id, j.due_date)
                for j in (completed_pm_due + overdue_open_pm)
                if j.plan_id and j.due_date
            }
            cancelled_plan_due = set(
                db.execute(
                    _scope(
                        select(m.Job.plan_id, m.Job.due_date).where(
                            m.Job.plan_id.is_not(None),
                            m.Job.due_date.is_not(None),
                            m.Job.status == "cancelled",
                            m.Job.due_date >= p_start_date,
                            m.Job.due_date <= overdue_cutoff,
                        ),
                        m.Job,
                    )
                ).all()
            )
            if overdue_cutoff >= p_start_date:
                overdue_plans = db.scalars(
                    _scope(
                        select(m.MaintenancePlan).where(
                            m.MaintenancePlan.active == True,  # noqa: E712
                            m.MaintenancePlan.trigger_type == "calendar",
                            m.MaintenancePlan.next_due_date.is_not(None),
                            m.MaintenancePlan.next_due_date >= p_start_date,
                            m.MaintenancePlan.next_due_date <= overdue_cutoff,
                        ),
                        m.MaintenancePlan,
                    )
                ).all()
                for pl in overdue_plans:
                    if (pl.id, pl.next_due_date) not in tracked_plan_due and (pl.id, pl.next_due_date) not in cancelled_plan_due:
                        pm_total += 1

        if pm_total > 0:
            pm_compliance = round((pm_on_time / pm_total) * 100.0, 1)

    # Backlog Hours: remaining estimated hours of open work orders
    open_jobs = db.scalars(_scope(select(m.Job).where(m.Job.status.in_(OPEN_STATES)), m.Job)).all()
    backlog_hours = round(sum(float(j.estimated_hours or 0.0) for j in open_jobs), 1)

    # C. Wrench Time %: hands-on recorded labour hours vs crew-weighted active elapsed hours
    measurable_jobs = [j for j in completed_jobs if j.start_time and j.end_time and j.end_time > j.start_time]
    wrench_time_pct: float | None = None
    if measurable_jobs:
        m_job_ids = [j.id for j in measurable_jobs]
        assign_rows = db.execute(
            select(m.WorkOrderAssignment.job_id, m.WorkOrderAssignment.user_id).where(m.WorkOrderAssignment.job_id.in_(m_job_ids))
        ).all()
        crew_by_job: dict[int, set[int]] = {}
        for jid_val, uid_val in assign_rows:
            if uid_val is not None:
                crew_by_job.setdefault(int(jid_val), set()).add(int(uid_val))
        total_person_elapsed = 0.0
        total_recorded_labour = 0.0
        for j in measurable_jobs:
            elapsed_h = max(0.0, (j.end_time - j.start_time).total_seconds() / 3600.0)
            crew = set(crew_by_job.get(j.id, set()))
            if j.assigned_to is not None:
                crew.add(int(j.assigned_to))
            crew_count = max(1, len(crew))
            total_person_elapsed += elapsed_h * crew_count
            total_recorded_labour += max(0.0, float(j.labour_hours or 0.0))
        if total_person_elapsed > 0.0:
            wrench_time_pct = min(100.0, round((total_recorded_labour / total_person_elapsed) * 100.0, 1))

    # Qualifying repairs for MTTR / MTBF
    repairs = [j for j in completed_jobs if j.type == "repair" or j.din_type == "repair"]
    measurable_repairs = [j for j in repairs if _has_measurable_repair_duration(j)]
    failure_count = len(repairs)
    total_repair_event_hours = sum(compute_job_downtime_hours(j) for j in measurable_repairs)
    mttr: float | None = round(total_repair_event_hours / len(measurable_repairs), 1) if measurable_repairs else None

    # A & E. Asset-level scheduled operating exposure and merged downtime (no double-counting overlaps)
    # Include cross-year completed repairs AND ongoing genuine equipment downtime overlapping [y_start, period_end)
    assets = db.scalars(
        _scope(
            select(m.Asset).where(
                m.Asset.tier.in_(["asset", "system"]),
                func.coalesce(m.Asset.status, "operational") != "decommissioned",
            ),
            m.Asset,
        )
    ).all()

    downtime_repairs: list[m.Job] = []
    if period_end > y_start:
        completed_overlap_filter = and_(
            m.Job.status.in_(["completed", "closed"]),
            func.coalesce(m.Job.breakdown_start_at, m.Job.start_time, m.Job.created_at) < period_end,
            or_(
                m.Job.breakdown_end_at >= y_start,
                m.Job.end_time >= y_start,
                event_ts >= y_start,
            ),
        )
        ongoing_overlap_filter = and_(
            m.Job.status.in_(OPEN_STATES),
            or_(m.Job.breakdown_start_at.is_not(None), m.Job.start_time.is_not(None)),
            func.coalesce(m.Job.breakdown_start_at, m.Job.start_time) < period_end,
            or_(m.Job.breakdown_end_at.is_(None), m.Job.breakdown_end_at >= y_start),
        )
        downtime_repairs = db.scalars(
            _scope(
                select(m.Job).where(
                    or_(m.Job.type == "repair", m.Job.din_type == "repair"),
                    func.coalesce(m.Job.downtime_type, "unplanned") != "none",
                    or_(completed_overlap_filter, ongoing_overlap_filter),
                ),
                m.Job,
            )
        ).all()

    repairs_by_asset: dict[int, list[m.Job]] = {}
    seen_dt_job_ids: set[int] = set()
    for j in downtime_repairs:
        if j.id not in seen_dt_job_ids:
            seen_dt_job_ids.add(j.id)
            repairs_by_asset.setdefault(int(j.asset_id), []).append(j)
    for j in repairs:
        if j.id not in seen_dt_job_ids and (getattr(j, "downtime_type", None) or "unplanned").strip().lower() != "none":
            seen_dt_job_ids.add(j.id)
            repairs_by_asset.setdefault(int(j.asset_id), []).append(j)

    total_scheduled_exposure = 0.0
    total_merged_downtime = 0.0
    eligible_asset_ids: list[int] = []

    if period_end > y_start and assets:
        for a in assets:
            if a.install_date is not None:
                life_start = datetime(a.install_date.year, a.install_date.month, a.install_date.day)
            else:
                life_start = a.created_at or y_start
                for j in repairs_by_asset.get(a.id, []):
                    iv_raw = _repair_event_interval(
                        j,
                        y_start,
                        period_end,
                        now=now,
                        allow_ongoing=(j.status in OPEN_STATES),
                    )
                    if iv_raw and iv_raw[0] < life_start:
                        life_start = iv_raw[0]
                    elif j.created_at and j.created_at < life_start:
                        life_start = j.created_at

            asset_start = max(y_start, life_start)
            asset_end = period_end
            if asset_end <= asset_start:
                continue

            eligible_asset_ids.append(a.id)
            asset_sched_h = (asset_end - asset_start).total_seconds() / 3600.0
            intervals = []
            for j in repairs_by_asset.get(a.id, []):
                iv = _repair_event_interval(
                    j,
                    asset_start,
                    asset_end,
                    now=now,
                    allow_ongoing=(j.status in OPEN_STATES),
                )
                if iv is not None:
                    intervals.append(iv)
            merged_ivs = _merge_intervals(intervals)
            asset_dt_h = sum((e - s).total_seconds() / 3600.0 for s, e in merged_ivs)
            asset_dt_h = min(asset_sched_h, asset_dt_h)

            total_scheduled_exposure += asset_sched_h
            total_merged_downtime += asset_dt_h

    availability: float | None = None
    scheduled_uptime_hours = max(0.0, total_scheduled_exposure - total_merged_downtime)
    if total_scheduled_exposure > 0.0:
        availability = max(0.0, min(100.0, round((scheduled_uptime_hours / total_scheduled_exposure) * 100.0, 1)))

    # Prefer recorded ConditionReading(metric='running_hours') deltas when available across active assets
    recorded_operating_hours = 0.0
    use_recorded_hours = False
    if eligible_asset_ids and period_end > y_start:
        rh_readings = db.scalars(
            _scope(
                select(m.ConditionReading)
                .where(
                    m.ConditionReading.asset_id.in_(eligible_asset_ids),
                    m.ConditionReading.metric == "running_hours",
                    m.ConditionReading.recorded_at >= y_start,
                    m.ConditionReading.recorded_at < period_end,
                )
                .order_by(m.ConditionReading.recorded_at.asc(), m.ConditionReading.id.asc()),
                m.ConditionReading,
            )
        ).all()
        by_aid_rh: dict[int, list[float]] = {}
        for r in rh_readings:
            if r.value is not None:
                v = float(r.value)
                if math.isfinite(v) and v >= 0.0:
                    by_aid_rh.setdefault(int(r.asset_id), []).append(v)
                else:
                    by_aid_rh.setdefault(int(r.asset_id), []).append(-1.0)
        if len(by_aid_rh) == len(eligible_asset_ids) and all(
            len(vals) >= 2
            and all(v >= 0.0 for v in vals)
            and all(vals[i] >= vals[i - 1] for i in range(1, len(vals)))
            for vals in by_aid_rh.values()
        ):
            recorded_operating_hours = sum(vals[-1] - vals[0] for vals in by_aid_rh.values())
            use_recorded_hours = True

    operating_hours_basis: str | None = None
    operating_time: float | None = None
    if use_recorded_hours:
        operating_time = recorded_operating_hours
        operating_hours_basis = "recorded"
    elif total_scheduled_exposure > 0.0:
        operating_time = scheduled_uptime_hours
        operating_hours_basis = "estimated"

    mtbf: float | None = None
    if failure_count > 0 and operating_time is not None:
        mtbf = round(operating_time / failure_count, 1)

    # MTTA: Mean Time To Acknowledge (created_at -> start_time)
    started_jobs = [j for j in completed_jobs if j.start_time and j.created_at and j.start_time >= j.created_at]
    mtta_hours: float | None = (
        round(sum((j.start_time - j.created_at).total_seconds() / 3600.0 for j in started_jobs) / len(started_jobs), 1)
        if started_jobs
        else None
    )

    maintenance_hours = round(sum(max(0.0, float(j.labour_hours or 0.0)) for j in completed_jobs), 1)
    eligible_labour_jobs = db.scalars(
        _scope(
            select(m.Job).where(
                m.Job.status.notin_(("cancelled", "rejected")),
                event_ts >= y_start,
                event_ts < y_end,
            ),
            m.Job,
        )
    ).all()
    total_eligible_labour = sum(max(0.0, float(j.labour_hours or 0.0)) for j in eligible_labour_jobs)
    planned_labour = sum(
        max(0.0, float(j.labour_hours or 0.0))
        for j in eligible_labour_jobs
        if _is_planned_maintenance_job(j)
    )
    planned_share_pct: float | None = (
        round((planned_labour / total_eligible_labour) * 100.0, 1)
        if total_eligible_labour > 0.0
        else None
    )
    reactive_share_pct: float | None = (
        round(100.0 - planned_share_pct, 1)
        if planned_share_pct is not None
        else None
    )
    total_cost = sum(
        _job_parts_cost(j) + (float(j.labour_hours or 0.0) * float(j.labour_rate or 0.0)) + (j.contractor_invoice_amount or 0.0)
        for j in completed_jobs
    )

    return {
        "year": target_year,
        "pm_compliance_pct": pm_compliance,
        "pm_on_time": pm_on_time,
        "pm_total": pm_total,
        "backlog_hours": backlog_hours,
        "open_orders_count": len(open_jobs),
        "wrench_time_pct": wrench_time_pct,
        "mtbf_hours": mtbf,
        "mttr_hours": mttr,
        "mtta_hours": mtta_hours,
        "total_cost": round(total_cost, 2),
        "failure_count": failure_count,
        "maintenance_hours": maintenance_hours,
        "planned_labour_hours": round(planned_labour, 1),
        "operating_hours": round(operating_time, 1) if operating_time is not None else None,
        "operating_hours_basis": operating_hours_basis,
        "mtbf_basis": operating_hours_basis if mtbf is not None else None,
        "scheduled_exposure_hours": round(total_scheduled_exposure, 1),
        "downtime_hours": round(total_merged_downtime, 1),
        "availability": availability,
        "availability_basis": "scheduled_calendar" if availability is not None else None,
        "planned_pct": planned_share_pct,
        "reactive_pct": reactive_share_pct,
        "pm_compliance": pm_compliance,
    }


@app.get("/api/reports/kpis")
def get_en13306_kpis(year: int | None = None, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    """EN 13306 Maintenance Standard KPIs."""
    return _compute_en13306_kpis(db, user, year=year)


def _compute_oee_metrics(
    db: Session,
    user: m.User | None,
    *,
    year: int | None = None,
    organization_id: int | None = None,
) -> list[dict]:
    """Compute OEE = Availability x Performance x Quality per asset for a tenant user or organization."""
    now = utcnow()
    y = year or now.year
    y_start, y_end = datetime(y, 1, 1), datetime(y + 1, 1, 1)
    if y == now.year:
        end_window = now
    elif y < now.year:
        end_window = y_end
    else:
        end_window = y_start
    operating_window = max(1.0, (end_window - y_start).total_seconds() / 3600.0)

    def _scope(q, model):
        if organization_id is not None:
            return q.where(model.organization_id == int(organization_id))
        if model is m.Job and user is not None:
            return _job_scope(q, user)
        return tenant_scope(q, model, user)

    assets = db.scalars(_scope(select(m.Asset).where(m.Asset.tier.in_(["asset", "system"])), m.Asset)).all()
    res = []
    for a in assets:
        # Calculate availability from logged downtime in the selected year
        jobs = db.scalars(
            _scope(
                select(m.Job).where(
                    m.Job.asset_id == a.id,
                    m.Job.status.in_(["completed", "closed"]),
                    m.Job.created_at >= y_start,
                    m.Job.created_at < y_end,
                ),
                m.Job,
            )
        ).all()
        downtime = sum(compute_job_downtime_hours(j) for j in jobs)
        availability = max(0.0, round((operating_window - min(operating_window, downtime)) / operating_window, 3))
        raw_perf = getattr(a, "oee_performance_pct", None)
        raw_qual = getattr(a, "oee_quality_pct", None)
        perf_pct = float(raw_perf) if raw_perf is not None else 94.0
        qual_pct = float(raw_qual) if raw_qual is not None else 98.5
        performance = perf_pct / 100.0
        quality = qual_pct / 100.0
        oee = round(availability * performance * quality * 100, 1)
        basis = "recorded" if (raw_perf is not None and raw_qual is not None) else "assumed"
        res.append({
            "asset_id": a.id,
            "asset_name": a.name,
            "code": a.code,
            "criticality": a.criticality,
            "availability_pct": round(availability * 100, 1),
            "performance_pct": round(perf_pct, 1),
            "quality_pct": round(qual_pct, 1),
            "oee_pct": oee,
            "downtime_hours": round(downtime, 1),
            "performance_quality_basis": basis,
        })
    return res


@app.get("/api/reports/oee")
def get_oee_metrics(year: int | None = None, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    """OEE = Availability x Performance x Quality per asset."""
    return _compute_oee_metrics(db, user, year=year)


@app.get("/api/reports/failure-heatmap")
def get_failure_frequency_heatmap(year: int | None = None, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    """ISO 14224 Failure Frequency & Mode Heatmap."""
    y = year or utcnow().year
    y_start, y_end = datetime(y, 1, 1), datetime(y + 1, 1, 1)
    repairs = db.scalars(
        _job_scope(
            select(m.Job).where(
                m.Job.type == "repair",
                m.Job.status.in_(["completed", "closed"]),
                m.Job.created_at >= y_start,
                m.Job.created_at < y_end,
            ),
            user,
        ).order_by(m.Job.id)
    ).all()

    fc_rows = db.scalars(select(m.FailureCode)).all()
    fc_map = {
        (fc.asset_category.strip().lower(), fc.failure_mode.strip().lower()): fc.failure_cause.strip()
        for fc in fc_rows
        if fc.asset_category and fc.failure_mode and (fc.failure_cause or "").strip()
    }

    matrix: dict[tuple[str, str], dict] = {}
    for r in repairs:
        cat = (r.asset.category if r.asset and r.asset.category else None) or "General"
        mode = (r.failure_mode or r.breakdown_reason or "Unclassified").strip() or "Unclassified"
        key = (cat, mode)
        bucket = matrix.setdefault(key, {"count": 0, "causes": {}})
        bucket["count"] += 1
        cause = (r.failure_cause or "").strip()
        if cause:
            bucket["causes"][cause] = bucket["causes"].get(cause, 0) + 1

    cells = []
    for (cat, mode), bucket in matrix.items():
        if bucket["causes"]:
            typical_cause = max(bucket["causes"].items(), key=lambda kv: (kv[1], kv[0]))[0]
        else:
            typical_cause = fc_map.get((cat.strip().lower(), mode.strip().lower())) or None
        cells.append({
            "asset_category": cat,
            "failure_mode": mode,
            "typical_cause": typical_cause,
            "count": bucket["count"],
        })
    return sorted(cells, key=lambda x: (-x["count"], x["asset_category"], x["failure_mode"]))


@app.get("/api/reports/downtime")
def get_downtime_report(asset_id: int | None = None, year: int | None = None, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    y = year or utcnow().year
    y_start, y_end = datetime(y, 1, 1), datetime(y + 1, 1, 1)
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    monthly = {m_name: {"month": m_name, "repair": 0.0, "scheduled": 0.0, "total": 0.0} for m_name in months}

    stmt = _job_scope(
        select(m.Job).where(
            m.Job.status.in_(["completed", "closed"]),
            m.Job.created_at >= y_start,
            m.Job.created_at < y_end,
        ),
        user,
    )
    if asset_id:
        load_in_tenant(db, m.Asset, asset_id, user)
        stmt = stmt.where(m.Job.asset_id == asset_id)

    for m_name in months:
        monthly[m_name]["pm_completed"] = 0
        monthly[m_name]["downtime_hours"] = 0.0

    for j in db.scalars(stmt):
        m_idx = j.created_at.month - 1
        m_name = months[m_idx]
        dt = compute_job_downtime_hours(j)
        if j.type == "repair" or j.din_type == "repair":
            monthly[m_name]["repair"] += dt
            monthly[m_name]["downtime_hours"] += dt
        else:
            monthly[m_name]["scheduled"] += dt
            monthly[m_name]["pm_completed"] += 1
        monthly[m_name]["total"] += dt

    for m_name in months:
        monthly[m_name]["repair"] = round(monthly[m_name]["repair"], 1)
        monthly[m_name]["scheduled"] = round(monthly[m_name]["scheduled"], 1)
        monthly[m_name]["total"] = round(monthly[m_name]["total"], 1)

    return {"year": y, "months": list(monthly.values())}


@app.get("/api/reports/mtbf")
def get_mtbf_report(asset_id: int | None = None, year: int | None = None, db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    now = utcnow()
    y = year or now.year
    start_of_year = datetime(y, 1, 1)
    next_year_start = datetime(y + 1, 1, 1)
    end_window = min(now, datetime(y, 12, 31, 23, 59, 59))
    elapsed_hours = max(1.0, (end_window - start_of_year).total_seconds() / 3600)

    stmt = _job_scope(
        select(m.Job).where(
            m.Job.type == "repair",
            m.Job.status.in_(["completed", "closed"]),
            m.Job.created_at >= start_of_year,
            m.Job.created_at < next_year_start,
        ),
        user,
    )
    if asset_id:
        load_in_tenant(db, m.Asset, asset_id, user)
        stmt = stmt.where(m.Job.asset_id == asset_id)
    repairs = db.scalars(stmt).all()
    failures = len(repairs)
    downtime = sum(compute_job_downtime_hours(j) for j in repairs)
    uptime = max(0.0, elapsed_hours - downtime)
    mtbf = round(uptime / max(1, failures), 1)
    mttr = round(downtime / max(1, failures), 1)

    return {
        "uptime_hours": round(uptime, 1),
        "failures": failures,
        "mtbf": mtbf,
        "mtbf_hours": mtbf,
        "mttr": mttr,
        "mttr_hours": mttr,
    }


def _compute_breakdown_analysis(
    db: Session,
    user: m.User | None,
    *,
    year: int | None = None,
    asset_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    organization_id: int | None = None,
    recent_limit: int | None = 20,
) -> dict:
    now = utcnow()
    target_year = year or now.year
    try:
        start_dt = datetime.fromisoformat(date_from.strip()) if date_from and date_from.strip() else datetime(target_year, 1, 1)
        if date_to and date_to.strip():
            parsed_to = datetime.fromisoformat(date_to.strip())
            end_dt = parsed_to + timedelta(days=1) if len(date_to.strip()) <= 10 else parsed_to
        else:
            end_dt = datetime(target_year + 1, 1, 1)
    except ValueError:
        raise HTTPException(422, "Invalid date filter format. Use YYYY-MM-DD.")

    def _scope(q, model):
        if organization_id is not None:
            return q.where(model.organization_id == int(organization_id))
        if model is m.Job and user is not None:
            return _job_scope(q, user)
        return tenant_scope(q, model, user)

    if asset_id is not None:
        if user is not None:
            load_in_tenant(db, m.Asset, asset_id, user)
        elif organization_id is not None:
            a_obj = db.get(m.Asset, asset_id)
            if not a_obj or a_obj.organization_id != int(organization_id):
                raise HTTPException(404, "Resource not found.")

    closed_stmt = _scope(
        select(m.Job)
        .options(joinedload(m.Job.asset))
        .where(
            m.Job.status.in_(["completed", "closed"]),
            or_(m.Job.type == "repair", m.Job.din_type == "repair"),
            m.Job.created_at >= start_dt,
            m.Job.created_at < end_dt,
        )
        .order_by(m.Job.created_at.desc()),
        m.Job,
    )
    open_stmt = _scope(
        select(m.Job)
        .options(joinedload(m.Job.asset))
        .where(
            m.Job.status.in_(OPEN_STATES),
            or_(m.Job.type == "repair", m.Job.din_type == "repair"),
        )
        .order_by(m.Job.created_at.desc()),
        m.Job,
    )
    if asset_id is not None:
        closed_stmt = closed_stmt.where(m.Job.asset_id == asset_id)
        open_stmt = open_stmt.where(m.Job.asset_id == asset_id)

    closed_repairs = db.scalars(closed_stmt).all()
    open_repairs = db.scalars(open_stmt).all()

    total_dt = sum(compute_job_downtime_hours(j) for j in closed_repairs)
    breakdown_count = len(closed_repairs)
    open_count = len(open_repairs)

    asset_count = 1
    if asset_id is None:
        asset_count = max(1, int(db.scalar(_scope(select(func.count(m.Asset.id)), m.Asset)) or 0))
    elapsed_hours = max(1.0, (min(now, end_dt) - start_dt).total_seconds() / 3600.0)
    mttr = round(total_dt / breakdown_count, 1) if breakdown_count > 0 else 0.0
    mtbf = round(max(0.0, elapsed_hours * asset_count - total_dt) / breakdown_count, 1) if breakdown_count > 0 else 0.0

    # Pareto: top 10 assets by downtime hours
    by_asset: dict[int, dict] = {}
    cause_counts: dict[str, int] = {}
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    monthly = [{"month": m_name, "breakdown_count": 0, "downtime_hours": 0.0, "mttr_hours": None} for m_name in months]
    heatmap_map: dict[int, dict] = {}

    for j in closed_repairs:
        dt = compute_job_downtime_hours(j)
        aid = j.asset_id
        aname = j.asset.name if j.asset else f"Asset #{aid}"
        acode = j.asset.code if j.asset else str(aid)

        bucket = by_asset.setdefault(aid, {"asset_id": aid, "asset_name": aname, "asset_code": acode, "hours": 0.0, "count": 0})
        bucket["hours"] += dt
        bucket["count"] += 1

        cause_label = (getattr(j, "failure_cause", "") or "").strip() or "Not recorded"
        cause_counts[cause_label] = cause_counts.get(cause_label, 0) + 1

        m_idx = (j.created_at.month - 1) if j.created_at else 0
        monthly[m_idx]["breakdown_count"] += 1
        monthly[m_idx]["downtime_hours"] += dt

        hm_row = heatmap_map.setdefault(
            aid,
            {"asset_id": aid, "asset_code": acode, "asset_name": aname, "counts": [0] * 12, "total": 0},
        )
        hm_row["counts"][m_idx] += 1
        hm_row["total"] += 1

    for row in monthly:
        cnt = row["breakdown_count"]
        row["downtime_hours"] = round(row["downtime_hours"], 1)
        row["mttr_hours"] = round(row["downtime_hours"] / cnt, 1) if cnt > 0 else None

    pareto_sorted = sorted(by_asset.values(), key=lambda x: x["hours"], reverse=True)[:10]
    cum_hours = 0.0
    pareto = []
    for p in pareto_sorted:
        h = round(p["hours"], 1)
        cum_hours += p["hours"]
        pareto.append({
            "asset_id": p["asset_id"],
            "asset_name": p["asset_name"],
            "asset_code": p["asset_code"],
            "hours": h,
            "count": p["count"],
            "cumulative_pct": round(cum_hours / total_dt * 100.0, 1) if total_dt > 0 else 0.0,
        })

    causes = [
        {
            "cause": c,
            "count": cnt,
            "pct": round(cnt / breakdown_count * 100.0, 1) if breakdown_count > 0 else 0.0,
        }
        for c, cnt in sorted(cause_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    heatmap_rows = sorted(heatmap_map.values(), key=lambda r: (-r["total"], r["asset_name"]))

    # Recent: last 20 breakdowns in filtered range by default (or all matching rows when recent_limit=None for CSV export)
    recent_pool = [j for j in open_repairs if start_dt <= j.created_at < end_dt] + closed_repairs
    recent_pool.sort(key=lambda j: (j.created_at, j.id), reverse=True)
    recent_slice = recent_pool if recent_limit is None else recent_pool[:recent_limit]
    recent = []
    for j in recent_slice:
        rca_done = bool(
            (getattr(j, "root_cause_analysis", "") or j.breakdown_reason or j.failure_cause)
            and (getattr(j, "corrective_action", "") or j.action_taken)
        )
        recent.append({
            "id": j.id,
            "wo_number": j.wo_number or f"WO-#{j.id}",
            "asset_id": j.asset_id,
            "asset_name": j.asset.name if j.asset else f"Asset #{j.asset_id}",
            "asset_code": j.asset.code if j.asset else "",
            "date": j.created_at.date().isoformat() if j.created_at else "",
            "downtime_hours": round(compute_job_downtime_hours(j), 1),
            "cause": (getattr(j, "failure_cause", "") or "").strip() or "Not recorded",
            "rca_status": "Completed" if rca_done else "Pending",
            "status": j.status,
        })

    return {
        "year": target_year,
        "from": start_dt.date().isoformat(),
        "to": (end_dt - timedelta(days=1)).date().isoformat(),
        "kpi": {
            "total_downtime_hours": round(total_dt, 1),
            "mttr_hours": mttr,
            "mtbf_hours": mtbf,
            "open_breakdowns": open_count,
            "breakdown_count": breakdown_count,
        },
        "pareto": pareto,
        "causes": causes,
        "monthly": monthly,
        "heatmap": {
            "months": months,
            "rows": heatmap_rows,
        },
        "recent": recent,
    }


_BREAKDOWN_STATUS_LABELS = {
    "created": "Created",
    "planned": "Planned",
    "sent_for_approval": "Sent for approval",
    "approved": "Approved",
    "in_progress": "In progress",
    "review": "In review",
    "completed": "Completed",
    "closed": "Closed",
    "rejected": "Rejected",
    "cancelled": "Cancelled",
}


def _breakdown_status_label(status: str | None) -> str:
    raw = (status or "").strip()
    if not raw:
        return ""
    return _BREAKDOWN_STATUS_LABELS.get(raw, raw.replace("_", " ").capitalize())


def _build_breakdown_csv(analysis: dict) -> str:
    headers = ["WO Number", "Asset Code", "Asset Name", "Date", "Downtime (h)", "Failure Cause", "RCA Status", "Status"]
    rows = [headers] + [
        [
            r["wo_number"],
            r["asset_code"],
            r["asset_name"],
            r["date"],
            r["downtime_hours"],
            r["cause"],
            r["rca_status"],
            _breakdown_status_label(r.get("status")),
        ]
        for r in analysis.get("recent", [])
    ]
    return "\n".join([",".join([f'"{str(cell).replace(chr(34), chr(34) * 2)}"' for cell in row]) for row in rows])


@app.get("/api/reports/breakdown-analysis")
def get_breakdown_analysis_report(
    year: int | None = None,
    asset_id: int | None = None,
    date_from: str | None = Query(None, alias="from"),
    date_to: str | None = Query(None, alias="to"),
    db: Session = Depends(get_db),
    user: m.User = Depends(require("report.view")),
):
    """Graphical Breakdown Analysis KPIs, Pareto, failure causes, monthly trends, heatmap, and recent failures."""
    return _compute_breakdown_analysis(db, user, year=year, asset_id=asset_id, date_from=date_from, date_to=date_to)


@app.get("/api/reports/export")
def export_reports_csv(
    report_type: str = "kpis",
    year: int | None = None,
    asset_id: int | None = None,
    date_from: str | None = Query(None, alias="from"),
    date_to: str | None = Query(None, alias="to"),
    db: Session = Depends(get_db),
    user: m.User = Depends(require("report.view")),
):
    """Export standard report data in CSV format."""
    if report_type == "breakdown":
        analysis = _compute_breakdown_analysis(
            db, user, year=year, asset_id=asset_id, date_from=date_from, date_to=date_to, recent_limit=None
        )
        csv_text = _build_breakdown_csv(analysis)
        return PlainTextResponse(csv_text, media_type="text/csv", headers={"Content-Disposition": "attachment; filename=cmms_breakdown.csv"})
    if report_type == "oee":
        csv_text = _build_oee_csv(get_oee_metrics(year, db, user))
        return PlainTextResponse(csv_text, media_type="text/csv", headers={"Content-Disposition": "attachment; filename=cmms_oee.csv"})
    csv_text = _build_kpis_csv(get_en13306_kpis(year, db, user))
    return PlainTextResponse(csv_text, media_type="text/csv", headers={"Content-Disposition": f"attachment; filename=cmms_{report_type}.csv"})


@app.get("/api/reports/schedules")
def list_report_schedules(db: Session = Depends(get_db), user: m.User = Depends(require("report.view"))):
    rows = db.scalars(
        tenant_scope(select(m.ReportSchedule), m.ReportSchedule, user).order_by(m.ReportSchedule.id.desc())
    ).all()
    return [
        {
            "id": r.id,
            "organization_id": r.organization_id,
            "recipient_email": r.recipient_email,
            "frequency": r.frequency,
            "report_type": r.report_type,
            "created_by": r.created_by,
            "created_by_name": user_name(db, r.created_by),
            "last_sent_at": r.last_sent_at.isoformat() if r.last_sent_at else None,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@app.post("/api/reports/schedule-email")
async def schedule_report_email(body: dict, db: Session = Depends(get_db), user: m.User = Depends(require("report.schedule"))):
    """Save a persistent scheduled report delivery entry for automatic periodic dispatch."""
    email = (body.get("recipient_email") or body.get("email") or user.email or "").strip()
    if not email or "@" not in email:
        raise HTTPException(422, "Valid recipient email is required.")
    freq = (body.get("frequency") or "weekly").strip().lower()
    if freq not in ("daily", "weekly", "monthly"):
        raise HTTPException(422, "Frequency must be daily, weekly, or monthly.")
    report_type = (body.get("report_type") or "breakdown").strip().lower()
    if report_type not in ("breakdown", "summary", "kpis", "oee"):
        raise HTTPException(422, "Invalid report_type.")

    org_id = resolve_create_org(user)
    sched = m.ReportSchedule(
        organization_id=org_id,
        recipient_email=email,
        frequency=freq,
        report_type=report_type,
        created_by=user.id,
        last_sent_at=None,
    )
    db.add(sched)
    db.flush()
    audit(db, user, "schedule_report", "report_schedule", sched.id, f"Scheduled {freq} {report_type} report to {email}", organization_id=org_id)
    db.commit()
    db.refresh(sched)
    return {
        "id": sched.id,
        "organization_id": sched.organization_id,
        "recipient_email": sched.recipient_email,
        "frequency": sched.frequency,
        "report_type": sched.report_type,
        "created_by": sched.created_by,
        "last_sent_at": None,
        "created_at": sched.created_at.isoformat() if sched.created_at else None,
        "message": f"Report scheduled for delivery to {email} ({freq}).",
    }


@app.delete("/api/reports/schedules/{schedule_id}")
def delete_report_schedule(schedule_id: int, db: Session = Depends(get_db), user: m.User = Depends(require("report.schedule"))):
    sched = load_in_tenant(db, m.ReportSchedule, schedule_id, user)
    if user.role not in ("admin", "super_admin") and sched.created_by != user.id:
        raise HTTPException(403, "Only the user who created this schedule or Admin can delete it.")
    org_id = sched.organization_id
    email = sched.recipient_email
    freq = sched.frequency
    db.delete(sched)
    audit(db, user, "delete_report_schedule", "report_schedule", schedule_id, f"Deleted {freq} report schedule for {email}", organization_id=org_id)
    db.commit()
    return {"message": "Schedule deleted."}


# ---------------------------------------------------------------- DASHBOARD DATA
@app.get("/api/dashboard")
def dashboard(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    now = utcnow()
    cur_year = now.year
    cur_month = now.month

    # General KPIs
    kpis = get_en13306_kpis(cur_year, db, user)
    downtime_data = get_downtime_report(None, cur_year, db, user)["months"]

    # Month cost
    m_start = datetime(cur_year, cur_month, 1)
    m_end = datetime(cur_year + 1, 1, 1) if cur_month == 12 else datetime(cur_year, cur_month + 1, 1)
    month_jobs = db.scalars(
        _job_scope(
            select(m.Job).where(
                m.Job.status.in_(["completed", "closed"]),
                m.Job.created_at >= m_start,
                m.Job.created_at < m_end,
            ),
            user,
        )
    ).all()
    month_cost = sum(
        _job_parts_cost(j) + (j.labour_hours * j.labour_rate) + (j.contractor_invoice_amount or 0.0)
        for j in month_jobs
    )

    open_jobs = db.scalars(_job_scope(select(m.Job).where(m.Job.status.in_(OPEN_STATES)), user)).all()
    closed_jobs_month = len(month_jobs)
    warranty_month = sum(1 for j in month_jobs if j.warranty_at_creation)
    breakdown_month = sum(1 for j in month_jobs if j.type == "repair")

    # Manager view specific
    pending_approvals = [
        job_dict(db, j, user)
        for j in db.scalars(_job_scope(select(m.Job).where(m.Job.status.in_(["sent_for_approval", "review"])), user).order_by(m.Job.created_at))
    ]
    pending_transfers = db.scalar(tenant_scope(select(func.count(m.Transfer.id)).where(m.Transfer.status == "pending"), m.Transfer, user)) or 0

    ten_days = date.today() + timedelta(days=10)
    due_soon = [
        job_dict(db, j, user)
        for j in db.scalars(
            _job_scope(select(m.Job).where(m.Job.status.in_(OPEN_STATES), m.Job.due_date <= ten_days), user).order_by(m.Job.due_date)
        )
    ]
    ongoing = [
        job_dict(db, j, user)
        for j in db.scalars(_job_scope(select(m.Job).where(m.Job.status == "in_progress"), user).order_by(m.Job.start_time.desc()))
    ]

    parts_all = _all_spare_parts_serialized(db, user)
    low_stock = [p for p in parts_all if p["low"]]

    # Technician view specific
    my_tasks = [
        job_dict(db, j, user)
        for j in db.scalars(
            _job_scope(
                select(m.Job).where(
                    or_(m.Job.assigned_to == user.id, m.Job.contractor_id == user.id),
                    m.Job.status.in_(OPEN_STATES),
                ),
                user,
            ).order_by(m.Job.priority, m.Job.due_date)
        )
    ]
    due_today_count = sum(1 for t in my_tasks if t["due_date"] and date.fromisoformat(t["due_date"]) <= date.today())
    waiting_approval_count = sum(1 for t in my_tasks if t["status"] == "sent_for_approval")

    # Equipment status distribution for donut chart
    all_assets = db.scalars(tenant_scope(select(m.Asset), m.Asset, user)).all()
    bd_asset_ids = set(db.scalars(
        _job_scope(
            select(m.Job.asset_id).where(
                or_(m.Job.din_type == "repair", m.Job.type == "repair"),
                m.Job.status.in_(["in_progress", "approved"]),
            ),
            user,
        )
    ).all())
    pm_asset_ids = set(db.scalars(
        _job_scope(
            select(m.Job.asset_id).where(
                or_(m.Job.din_type.in_(["inspection", "servicing"]), m.Job.type == "scheduled"),
                m.Job.status.in_(OPEN_STATES),
            ),
            user,
        )
    ).all()) - bd_asset_ids
    maint_asset_ids = set(db.scalars(
        _job_scope(select(m.Job.asset_id).where(m.Job.status.in_(OPEN_STATES)), user)
    ).all()) - bd_asset_ids - pm_asset_ids

    total_assets = len(all_assets)
    breakdown_count = 0
    pm_count = 0
    in_maint_count = 0
    for a in all_assets:
        if a.id in bd_asset_ids or a.status == "degraded":
            breakdown_count += 1
        elif a.id in pm_asset_ids:
            pm_count += 1
        elif a.id in maint_asset_ids or a.status == "in_maintenance":
            in_maint_count += 1
    active_count = max(0, total_assets - breakdown_count - pm_count - in_maint_count)

    equipment_status = {
        "total": total_assets,
        "active": active_count,
        "in_pm": pm_count,
        "in_maintenance": in_maint_count,
        "breakdown": breakdown_count,
    }

    # Recent 8 jobs
    recent_jobs = [
        job_dict(db, j, user)
        for j in db.scalars(_job_scope(select(m.Job), user).order_by(m.Job.created_at.desc()).limit(8))
    ]

    return {
        "kpis": kpis,
        "downtime": downtime_data,
        "month_cost": round(month_cost, 2),
        "open_jobs": len(open_jobs),
        "closed_jobs_month": closed_jobs_month,
        "warranty_repairs_month": warranty_month,
        "breakdown_repairs_month": breakdown_month,
        "pending_approvals": pending_approvals,
        "pending_transfers": pending_transfers,
        "due_soon": due_soon,
        "ongoing": ongoing,
        "low_stock": low_stock,
        "my_tasks": my_tasks,
        "due_today": due_today_count,
        "waiting_approval": waiting_approval_count,
        "equipment_status": equipment_status,
        "recent_jobs": recent_jobs,
    }


# ---------------------------------------------------------------- TRANSFERS
@app.get("/api/transfers")
def list_transfers(
    response: Response,
    status: str = "",
    q: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    stmt = (
        tenant_scope(select(m.Transfer), m.Transfer, user)
        .options(
            joinedload(m.Transfer.asset).joinedload(m.Asset.location),
            joinedload(m.Transfer.from_location),
            joinedload(m.Transfer.to_location),
        )
        .outerjoin(m.Transfer.asset)
        .order_by(m.Transfer.created_at.desc(), m.Transfer.id.desc())
    )
    if status and status != "all":
        stmt = stmt.where(m.Transfer.status == status)
    ql = q.strip().lower()
    if ql:
        like = f"%{ql}%"
        stmt = stmt.where(
            or_(
                func.lower(m.Asset.name).like(like),
                func.lower(m.Asset.code).like(like),
                func.lower(m.Transfer.reason).like(like),
            )
        )
    unresolved_cnt = int(
        db.scalar(
            tenant_scope(
                select(func.count(m.Transfer.id)).where(
                    or_(
                        and_(m.Transfer.from_location_id.is_(None), m.Transfer.from_location_name.is_(None)),
                        m.Transfer.to_location_name.is_(None),
                    )
                ),
                m.Transfer,
                user,
            )
        )
        or 0
    )
    rows = paginate(stmt, db, response, limit, offset, endpoint="/api/transfers")
    response.headers["X-Unresolved-Legacy-Transfers"] = str(unresolved_cnt)
    out = []
    for t in rows:
        from_name = (
            getattr(t, "from_location_name", None)
            or (t.from_location.name if getattr(t, "from_location", None) else None)
            or "Unknown"
        )
        to_name = getattr(t, "to_location_name", None) or "Unknown"
        out.append({
            "id": t.id,
            "asset": {
                "id": t.asset.id,
                "code": t.asset.code,
                "name": t.asset.name,
                "from": from_name,
            },
            "from_location_id": getattr(t, "from_location_id", None),
            "from_location": from_name,
            "to_location_id": t.to_location_id,
            "to": to_name,
            "status": t.status,
            "reason": t.reason,
            "requested_by": user_name(db, t.requested_by),
            "requested_by_id": t.requested_by,
            "created_at": t.created_at.isoformat(),
        })
    return out


@app.post("/api/assets/{asset_id}/transfer", status_code=201)
def request_transfer(asset_id: int, body: dict, db: Session = Depends(get_db), user: m.User = Depends(require("asset.transfer"))):
    asset = load_in_tenant(db, m.Asset, asset_id, user)
    if not asset.is_movable:
        raise HTTPException(409, "This asset is fixed in place and cannot be moved.")
    existing = db.scalar(select(m.Transfer).where(m.Transfer.asset_id == asset.id, m.Transfer.status == "pending"))
    if existing:
        raise HTTPException(409, "A transfer is already waiting for approval.")
    to_loc = load_in_tenant(db, m.Location, int(body["to_location_id"]), user)
    if to_loc.id == asset.location_id:
        raise HTTPException(422, f"{asset.name} is already at {to_loc.name}.")

    from_loc_name = asset.location.name if asset.location else ""
    t = m.Transfer(
        organization_id=asset.organization_id,
        site_id=asset.site_id,
        asset_id=asset.id,
        from_location_id=asset.location_id,
        from_location_name=from_loc_name,
        to_location_id=to_loc.id,
        to_location_name=to_loc.name,
        requested_by=user.id,
        reason=body.get("reason", ""),
    )
    db.add(t)
    notify(db, users_with_role(db, "maintenance_manager", "admin", organization_id=asset.organization_id), f"Transfer requested for {asset.name} to {to_loc.name}", "/transfers", organization_id=asset.organization_id)
    audit(db, user, "request_transfer", "asset", asset.id, f"Requested transfer from {from_loc_name} to {to_loc.name}", organization_id=asset.organization_id)
    db.commit()
    return {"id": t.id, "message": "Transfer requested."}


@app.post("/api/transfers/{transfer_id}/{decision}")
def decide_transfer(transfer_id: int, decision: str, body: dict = {}, db: Session = Depends(get_db), user: m.User = Depends(require("transfer.decide"))):
    if decision not in ("approve", "reject"):
        raise HTTPException(400, "Decision must be approve or reject.")
    t_initial = load_in_tenant(db, m.Transfer, transfer_id, user)
    if t_initial.status != "pending":
        raise HTTPException(404, "Transfer not pending.")
    if t_initial.requested_by == user.id:
        raise HTTPException(403, "Another authorized approver must decide this transfer.")

    if decision == "approve":
        # Lock in consistent order (Asset -> Transfer) to serialize with update_asset(is_movable=...)
        asset = db.scalar(select(m.Asset).where(m.Asset.id == t_initial.asset_id).with_for_update())
        t = db.scalar(select(m.Transfer).where(m.Transfer.id == transfer_id).with_for_update())
        if not t or t.status != "pending":
            db.rollback()
            raise HTTPException(404, "Transfer not pending.")
        if not asset or not asset.is_movable:
            db.rollback()
            raise HTTPException(409, "This asset is now fixed and cannot be transferred.")

        cur_loc_name = asset.location.name if asset.location else ""
        req_from_id = getattr(t, "from_location_id", None)
        req_from_name = getattr(t, "from_location_name", None)
        if req_from_id is not None and asset.location_id != req_from_id:
            db.rollback()
            raise HTTPException(409, "Asset location changed since this transfer was requested; transfer request is stale.")
        if req_from_id is None and req_from_name and cur_loc_name != req_from_name:
            db.rollback()
            raise HTTPException(409, "Asset location changed since this transfer was requested; transfer request is stale.")

        from_loc = req_from_name or cur_loc_name
        asset_conds = [m.Asset.id == asset.id, m.Asset.is_movable == True]  # noqa: E712
        if req_from_id is not None:
            asset_conds.append(m.Asset.location_id == req_from_id)
        else:
            asset_conds.append(m.Asset.location_id == asset.location_id)
        asset_res = db.execute(update(m.Asset).where(*asset_conds).values(location_id=t.to_location_id))
        if (asset_res.rowcount or 0) == 0:
            db.rollback()
            raise HTTPException(409, "Asset eligibility or location changed concurrently; transfer approval refused.")

        tr_res = db.execute(
            update(m.Transfer)
            .where(m.Transfer.id == t.id, m.Transfer.status == "pending")
            .values(status="approved", decided_by=user.id)
        )
        if (tr_res.rowcount or 0) == 0:
            db.rollback()
            raise HTTPException(404, "Transfer not pending.")

        db.refresh(t)
        db.refresh(asset)
        db.add(m.LocationHistory(organization_id=t.organization_id, site_id=t.site_id, asset_id=t.asset_id, from_location=from_loc, to_location=t.to_location.name))
        notify(db, [t.requested_by], f"Transfer approved: {asset.name} is now at {t.to_location.name}", organization_id=t.organization_id)
        audit(db, user, "approve_transfer", "transfer", t.id, f"Approved move of {asset.code} from {from_loc} to {t.to_location.name}", organization_id=t.organization_id)
    else:
        t = db.scalar(select(m.Transfer).where(m.Transfer.id == transfer_id).with_for_update())
        if not t or t.status != "pending":
            db.rollback()
            raise HTTPException(404, "Transfer not pending.")
        new_reason = body.get("reason", t.reason)
        tr_res = db.execute(
            update(m.Transfer)
            .where(m.Transfer.id == t.id, m.Transfer.status == "pending")
            .values(status="rejected", decided_by=user.id, reason=new_reason)
        )
        if (tr_res.rowcount or 0) == 0:
            db.rollback()
            raise HTTPException(404, "Transfer not pending.")
        db.refresh(t)
        notify(db, [t.requested_by], f"Transfer rejected: {t.asset.name}", organization_id=t.organization_id)
        audit(db, user, "reject_transfer", "transfer", t.id, f"Rejected move of {t.asset.code}", organization_id=t.organization_id)

    db.commit()
    return {"id": t.id, "status": t.status}


# ---------------------------------------------------------------- AUDIT LOG & NOTIFICATIONS
@app.get("/api/audit")
def list_audit(
    response: Response,
    q: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("audit.view")),
):
    stmt = tenant_scope(select(m.AuditLog), m.AuditLog, user).order_by(m.AuditLog.at.desc(), m.AuditLog.id.desc())
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(m.AuditLog.user_name).like(like),
                func.lower(m.AuditLog.action).like(like),
                func.lower(m.AuditLog.entity).like(like),
                func.lower(m.AuditLog.detail).like(like),
            )
        )
    rows = paginate(stmt, db, response, limit, offset, default=100, endpoint="/api/audit")
    return [
        {
            "id": a.id,
            "at": a.at.isoformat(),
            "user": a.user_name,
            "action": a.action,
            "entity": a.entity,
            "entity_id": a.entity_id,
            "detail": a.detail,
            "before_state": a.before_state,
            "after_state": a.after_state,
        }
        for a in rows
    ]


@app.get("/api/notifications")
def get_notifications(
    response: Response,
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    base_stmt = tenant_scope(select(m.Notification).where(m.Notification.user_id == user.id), m.Notification, user)
    unread_stmt = tenant_scope(
        select(func.count(m.Notification.id)).where(m.Notification.user_id == user.id, m.Notification.read == False),  # noqa: E712
        m.Notification,
        user,
    )
    if user.role == "contractor":
        all_user_notes = db.scalars(base_stmt).all()
        job_link_re = re.compile(r"^/(?:jobs|breakdowns)/(\d+)(?:[/?#]|$)")
        ref_job_ids: set[int] = set()
        parsed_links: list[tuple[int, int]] = []
        for n in all_user_notes:
            match = job_link_re.match((n.link or "").strip())
            if match:
                jid = int(match.group(1))
                ref_job_ids.add(jid)
                parsed_links.append((n.id, jid))
        if parsed_links:
            allowed_job_ids = set(
                db.scalars(_job_scope(select(m.Job.id).where(m.Job.id.in_(ref_job_ids)), user)).all()
            )
            blocked_ids = [nid for nid, jid in parsed_links if jid not in allowed_job_ids]
            if blocked_ids:
                base_stmt = base_stmt.where(m.Notification.id.notin_(blocked_ids))
                unread_stmt = unread_stmt.where(m.Notification.id.notin_(blocked_ids))

    unread = db.scalar(unread_stmt) or 0
    notes = paginate(
        base_stmt.order_by(m.Notification.created_at.desc()),
        db,
        response,
        limit,
        offset,
        endpoint="/api/notifications",
    )
    return {
        "unread": int(unread),
        "items": [
            {"id": n.id, "message": n.message, "link": n.link, "read": n.read, "at": n.created_at.isoformat()}
            for n in notes
        ],
    }


@app.post("/api/notifications/read-all")
def mark_notifications_read(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    notes = db.scalars(
        tenant_scope(select(m.Notification).where(m.Notification.user_id == user.id, m.Notification.read == False), m.Notification, user)
    ).all()
    for n in notes:
        n.read = True
    db.commit()
    return {"message": "All marked as read."}

# ---------------------------------------------------------------- CALIBRATION MANAGEMENT
class CalibrationIn(BaseModel):
    asset_id: int
    last_calibrated_date: date
    next_due_date: date
    calibrated_by: str
    certificate_number: str
    standard_used: str | None = None
    result: str = "pass"  # pass | fail | conditional
    notes: str = ""


class CalibrationUpdateIn(BaseModel):
    asset_id: int | None = None
    last_calibrated_date: date | None = None
    next_due_date: date | None = None
    calibrated_by: str | None = None
    certificate_number: str | None = None
    standard_used: str | None = None
    result: str | None = None
    notes: str | None = None


def calibration_dict(c: m.Calibration) -> dict:
    today = date.today()
    due_within_30 = 0 <= (c.next_due_date - today).days <= 30
    is_overdue = c.next_due_date < today
    return {
        "id": c.id,
        "asset_id": c.asset_id,
        "asset_name": c.asset.name if c.asset else "Unknown Asset",
        "asset_code": c.asset.code if c.asset else "N/A",
        "asset_location": c.asset.location.name if c.asset and c.asset.location else "",
        "last_calibrated_date": c.last_calibrated_date.isoformat(),
        "next_due_date": c.next_due_date.isoformat(),
        "calibrated_by": c.calibrated_by,
        "certificate_number": c.certificate_number,
        "standard_used": c.standard_used or "",
        "result": c.result,
        "notes": c.notes or "",
        "created_at": c.created_at.isoformat(),
        "due_soon": due_within_30,
        "overdue": is_overdue,
    }


@app.get("/api/calibrations")
def list_calibrations(
    response: Response,
    asset_id: int | None = None,
    due_within_days: int | None = None,
    due_soon: bool = False,
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("calibration.view")),
):
    stmt = tenant_scope(select(m.Calibration), m.Calibration, user).order_by(m.Calibration.next_due_date.asc(), m.Calibration.id.asc())
    if asset_id:
        load_in_tenant(db, m.Asset, asset_id, user)
        stmt = stmt.where(m.Calibration.asset_id == asset_id)
    if due_soon or due_within_days:
        days = due_within_days or 30
        cutoff = date.today() + timedelta(days=days)
        stmt = stmt.where(m.Calibration.next_due_date <= cutoff)
    rows = paginate(stmt, db, response, limit, offset, endpoint="/api/calibrations")
    return [calibration_dict(c) for c in rows]


VALID_CALIBRATION_RESULTS = ("pass", "fail", "conditional")


def _validate_calibration_fields(
    *,
    last_calibrated_date: date,
    next_due_date: date,
    calibrated_by: str,
    certificate_number: str,
    result: str,
) -> tuple[str, str, str]:
    if next_due_date <= last_calibrated_date:
        raise HTTPException(422, "Next due date must be later than the last calibrated date.")
    clean_by = (calibrated_by or "").strip()
    if not clean_by:
        raise HTTPException(422, "Calibrated by is required.")
    clean_cert = (certificate_number or "").strip()
    if not clean_cert:
        raise HTTPException(422, "Certificate number is required.")
    clean_res = (result or "").strip().lower()
    if clean_res not in VALID_CALIBRATION_RESULTS:
        raise HTTPException(422, f"Invalid calibration result '{result}'. Must be pass, fail, or conditional.")
    return clean_by, clean_cert, clean_res


@app.post("/api/calibrations", status_code=201)
def create_calibration(
    body: CalibrationIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    user_perms = set(get_user_permissions(user, db))
    allowed = (
        user.role in ("super_admin", "maintenance_manager", "plant_head")
        or "*" in user_perms
        or "asset.manage" in user_perms
        or "asset.edit" in user_perms
        or "asset.create" in user_perms
        or "calibration.manage" in user_perms
    )
    if not allowed:
        raise HTTPException(403, "Your role is not allowed to perform action: asset.manage.")

    asset = load_in_tenant(db, m.Asset, body.asset_id, user)
    if getattr(asset, "requires_calibration", True) is False:
        raise HTTPException(422, "Calibration is marked as Not Required for this asset.")

    clean_by, clean_cert, clean_res = _validate_calibration_fields(
        last_calibrated_date=body.last_calibrated_date,
        next_due_date=body.next_due_date,
        calibrated_by=body.calibrated_by,
        certificate_number=body.certificate_number,
        result=body.result,
    )

    cal = m.Calibration(
        organization_id=asset.organization_id,
        site_id=asset.site_id,
        asset_id=body.asset_id,
        last_calibrated_date=body.last_calibrated_date,
        next_due_date=body.next_due_date,
        calibrated_by=clean_by,
        certificate_number=clean_cert,
        standard_used=body.standard_used.strip() if body.standard_used else None,
        result=clean_res,
        notes=(body.notes or "").strip(),
    )
    db.add(cal)
    try:
        db.flush()
        audit(db, user, "create", "calibration", cal.id, f"Logged calibration {cal.certificate_number} for {asset.code} ({cal.result})", organization_id=asset.organization_id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(cal)
    return calibration_dict(cal)


@app.put("/api/calibrations/{id}")
def update_calibration(
    id: int,
    body: CalibrationUpdateIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    user_perms = set(get_user_permissions(user, db))
    allowed = (
        user.role in ("super_admin", "maintenance_manager", "plant_head")
        or "*" in user_perms
        or "asset.manage" in user_perms
        or "asset.edit" in user_perms
        or "calibration.manage" in user_perms
    )
    if not allowed:
        raise HTTPException(403, "Your role is not allowed to update calibration.")

    cal = load_in_tenant(db, m.Calibration, id, user)
    fset = body.model_fields_set
    for req_field in ("asset_id", "last_calibrated_date", "next_due_date", "calibrated_by", "certificate_number", "result"):
        if req_field in fset and getattr(body, req_field) is None:
            raise HTTPException(422, f"{req_field} cannot be null.")

    new_asset = None
    if body.asset_id is not None:
        new_asset = load_in_tenant(db, m.Asset, body.asset_id, user)
        if getattr(new_asset, "requires_calibration", True) is False:
            raise HTTPException(422, "Calibration is marked as Not Required for this asset.")

    merged_last = body.last_calibrated_date if "last_calibrated_date" in fset else cal.last_calibrated_date
    merged_next = body.next_due_date if "next_due_date" in fset else cal.next_due_date
    merged_by = body.calibrated_by if "calibrated_by" in fset else cal.calibrated_by
    merged_cert = body.certificate_number if "certificate_number" in fset else cal.certificate_number
    merged_res = body.result if "result" in fset else cal.result

    clean_by, clean_cert, clean_res = _validate_calibration_fields(
        last_calibrated_date=merged_last,
        next_due_date=merged_next,
        calibrated_by=merged_by,
        certificate_number=merged_cert,
        result=merged_res,
    )

    if new_asset is not None:
        cal.asset_id = new_asset.id
        cal.organization_id = new_asset.organization_id
        cal.site_id = new_asset.site_id
    cal.last_calibrated_date = merged_last
    cal.next_due_date = merged_next
    cal.calibrated_by = clean_by
    cal.certificate_number = clean_cert
    cal.result = clean_res
    if "standard_used" in fset:
        cal.standard_used = body.standard_used.strip() if body.standard_used else None
    if "notes" in fset and body.notes is not None:
        cal.notes = body.notes.strip()

    try:
        audit(db, user, "update", "calibration", cal.id, f"Updated calibration {cal.certificate_number}", organization_id=cal.organization_id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(cal)
    return calibration_dict(cal)


@app.get("/api/calibrations/{id}")
def get_calibration(
    id: int,
    db: Session = Depends(get_db),
    user: m.User = Depends(require("calibration.view")),
):
    cal = load_in_tenant(db, m.Calibration, id, user)
    return calibration_dict(cal)


# ---------------------------------------------------------------- LIVE DOWNTIME MONITORING
@app.get("/api/downtime/live")
def get_live_downtime(db: Session = Depends(get_db), user: m.User = Depends(current_user)):
    now = utcnow()
    # Assets currently in breakdown (open repair jobs with status in_progress or approved)
    stmt = _job_scope(
        select(m.Job).where(
            or_(m.Job.din_type == "repair", m.Job.type == "repair"),
            m.Job.status.in_(["in_progress", "approved"]),
        ),
        user,
    ).order_by(m.Job.created_at.asc())
    jobs = db.scalars(stmt).all()
    res = []
    for j in jobs:
        start_ref = getattr(j, "breakdown_start_at", None) or j.created_at
        dt_hours = round(max(0.0, (now - start_ref).total_seconds() / 3600.0), 1)
        res.append({
            "id": j.id,
            "job_id": j.id,
            "job_title": j.title,
            "asset_id": j.asset_id,
            "asset_name": j.asset.name if j.asset else "Unknown Asset",
            "asset_code": j.asset.code if j.asset else "N/A",
            "location": j.asset.location.name if j.asset and j.asset.location else "Plant 1",
            "status": j.status,
            "priority": j.priority,
            "created_at": j.created_at.isoformat(),
            "downtime_hours": dt_hours,
            "hours_down": dt_hours,
        })
    # Sort by hours_down descending
    res.sort(key=lambda x: x["hours_down"], reverse=True)
    return res


# ---------------------------------------------------------------- OPERATOR MAINTENANCE REQUEST PORTAL (SCR-013 to SCR-015)
class MaintenanceRequestCreateIn(BaseModel):
    asset_id: int
    title: str
    description: str = ""
    category: str = "breakdown"  # breakdown | abnormal_noise | leakage | overheating | electrical | safety | other
    severity: str = "high"  # low | medium | high | critical
    machine_stopped: bool = True
    reported_down_at: datetime | None = None


class MaintenanceRequestConvertIn(BaseModel):
    priority: str | None = None
    assigned_to: int | None = None
    loto_required: bool = False
    due_date: date | None = None
    estimated_hours: Any = 2.0
    notes: str = ""


class MaintenanceRequestRejectIn(BaseModel):
    reason: str


def request_dict(db: Session, req: m.MaintenanceRequest) -> dict:
    asset = req.asset or db.get(m.Asset, req.asset_id)
    requester = db.get(m.User, req.requested_by) if req.requested_by else None
    reviewer = db.get(m.User, req.reviewed_by) if req.reviewed_by else None
    converted_job = db.get(m.Job, req.converted_job_id) if req.converted_job_id else None

    return {
        "id": req.id,
        "req_number": req.req_number,
        "organization_id": req.organization_id,
        "site_id": req.site_id,
        "asset_id": req.asset_id,
        "asset_code": asset.code if asset else "",
        "asset_name": asset.name if asset else "Unknown Equipment",
        "asset_criticality": asset.criticality if asset else "B",
        "asset_location": asset.location.name if asset and asset.location else "Plant",
        "title": req.title,
        "description": req.description,
        "category": req.category,
        "severity": req.severity,
        "machine_stopped": bool(req.machine_stopped),
        "reported_down_at": req.reported_down_at.isoformat() if req.reported_down_at else None,
        "photo_filename": req.photo_filename or "",
        "photo_url": signed_file_url(req.photo_filename) if req.photo_filename else None,
        "status": req.status,
        "requested_by": req.requested_by,
        "requester_name": (requester.full_name or requester.name) if requester else "Operator",
        "requester_role": requester.role if requester else "",
        "reviewed_by": req.reviewed_by,
        "reviewer_name": (reviewer.full_name or reviewer.name) if reviewer else None,
        "reviewed_at": req.reviewed_at.isoformat() if req.reviewed_at else None,
        "rejection_reason": req.rejection_reason or "",
        "converted_job_id": req.converted_job_id,
        "converted_wo_number": converted_job.wo_number if converted_job else None,
        "created_at": req.created_at.isoformat() if req.created_at else None,
    }


@app.get("/api/requests")
def list_maintenance_requests(
    response: Response,
    status: str = "",
    asset_id: int | None = None,
    q: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    requester_alias = aliased(m.User)
    stmt = (
        tenant_scope(
            select(m.MaintenanceRequest).options(joinedload(m.MaintenanceRequest.asset).joinedload(m.Asset.location)),
            m.MaintenanceRequest,
            user,
        )
        .outerjoin(m.MaintenanceRequest.asset)
        .outerjoin(requester_alias, m.MaintenanceRequest.requested_by == requester_alias.id)
        .order_by(m.MaintenanceRequest.created_at.desc(), m.MaintenanceRequest.id.desc())
    )
    if user.role == "contractor":
        own_job_ids = _contractor_own_job_ids(db, user)
        if own_job_ids:
            stmt = stmt.where(
                or_(m.MaintenanceRequest.requested_by == user.id, m.MaintenanceRequest.job_id.in_(own_job_ids))
            )
        else:
            stmt = stmt.where(m.MaintenanceRequest.requested_by == user.id)
    if status and status != "all":
        stmt = stmt.where(m.MaintenanceRequest.status == status)
    if asset_id:
        load_in_tenant(db, m.Asset, asset_id, user)
        stmt = stmt.where(m.MaintenanceRequest.asset_id == asset_id)
    ql = q.strip().lower()
    if ql:
        like = f"%{ql}%"
        stmt = stmt.where(
            or_(
                func.lower(m.MaintenanceRequest.req_number).like(like),
                func.lower(m.MaintenanceRequest.title).like(like),
                func.lower(m.Asset.name).like(like),
                func.lower(m.Asset.code).like(like),
                func.lower(requester_alias.name).like(like),
                func.lower(requester_alias.full_name).like(like),
            )
        )
    rows = paginate(stmt, db, response, limit, offset, endpoint="/api/requests", unique_results=True)
    return [request_dict(db, r) for r in rows]


@app.post("/api/requests", status_code=201)
def create_maintenance_request(
    body: MaintenanceRequestCreateIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    asset = load_in_tenant(db, m.Asset, body.asset_id, user)
    if not body.title or not body.title.strip():
        raise HTTPException(422, "Please provide a brief issue summary.")

    n = (db.scalar(select(func.max(m.MaintenanceRequest.id))) or 0) + 1
    req_number = f"REQ-{date.today().year}-{n:04d}"
    org_id = resolve_create_org(user, parent_org_id=asset.organization_id)

    req = m.MaintenanceRequest(
        req_number=req_number,
        organization_id=org_id,
        site_id=asset.site_id or getattr(user, "site_id", None),
        asset_id=asset.id,
        title=body.title.strip(),
        description=body.description.strip(),
        category=body.category.strip() or "breakdown",
        severity=body.severity.strip() or "high",
        machine_stopped=bool(body.machine_stopped),
        reported_down_at=body.reported_down_at or utcnow(),
        status="submitted",
        requested_by=user.id,
    )
    db.add(req)
    db.flush()

    sev_tag = f"[{req.severity.upper()}] " if req.severity in ("high", "critical") else ""
    stop_tag = " (MACHINE STOPPED)" if req.machine_stopped else ""
    notify(
        db,
        users_with_role(db, "maintenance_manager", "maintenance_engineer", "admin", organization_id=org_id),
        f"{sev_tag}New breakdown request {req.req_number} on {asset.name}{stop_tag}: {req.title}",
        "/requests",
        organization_id=org_id,
    )
    audit(db, user, "create_maintenance_request", "maintenance_request", req.id, f"Submitted {req.req_number} for {asset.code} ({req.category}, {req.severity})", organization_id=org_id)
    db.commit()
    db.refresh(req)
    return request_dict(db, req)


@app.get("/api/requests/{req_id}")
def get_maintenance_request(
    req_id: int,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    req = load_in_tenant(db, m.MaintenanceRequest, req_id, user)
    if user.role == "contractor" and req.requested_by != user.id:
        own_job_ids = set(_contractor_own_job_ids(db, user))
        if not req.job_id or req.job_id not in own_job_ids:
            raise HTTPException(404, "Resource not found.")
    return request_dict(db, req)


@app.post("/api/requests/{req_id}/photo")
def upload_request_photo(
    req_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    req = load_in_tenant(db, m.MaintenanceRequest, req_id, user)
    if user.role == "contractor" and req.requested_by != user.id:
        own_job_ids = set(_contractor_own_job_ids(db, user))
        if not req.job_id or req.job_id not in own_job_ids:
            raise HTTPException(404, "Resource not found.")

    filename, _ = save_validated_upload(file, f"req_{req.id}", PHOTO_EXTENSIONS)

    req.photo_filename = filename
    audit(db, user, "upload_request_photo", "maintenance_request", req.id, f"Attached photo {filename} to {req.req_number}", organization_id=req.organization_id)
    db.commit()
    db.refresh(req)
    return request_dict(db, req)


_REQUEST_SELF_REVIEW_MSG = (
    "You cannot review, convert or reject your own breakdown request. Another authorized reviewer must take action."
)


def _assert_request_triage_allowed(
    user: m.User,
    db: Session,
    req_id: int,
    perm_error_msg: str,
) -> m.MaintenanceRequest:
    perms = get_user_permissions(user, db)
    if user.role not in ("super_admin", "maintenance_manager", "maintenance_engineer") and "*" not in perms and "job.approve" not in perms:
        raise HTTPException(403, perm_error_msg)
    req = load_in_tenant(db, m.MaintenanceRequest, req_id, user)
    if req.requested_by == user.id:
        raise HTTPException(403, _REQUEST_SELF_REVIEW_MSG)
    return req


def _claim_submitted_request(
    db: Session,
    user: m.User,
    req: m.MaintenanceRequest,
    values: dict[str, Any],
    pre_claim_fn=None,
):
    """Lock and atomically transition a submitted MaintenanceRequest to prevent concurrent triage races."""
    req_id = req.id
    fallback_num = req.req_number
    fallback_status = req.status
    for attempt in range(5):
        try:
            locked_req = db.scalar(
                select(m.MaintenanceRequest)
                .where(m.MaintenanceRequest.id == req_id)
                .with_for_update()
            )
            if not locked_req or locked_req.status != "submitted":
                st_now = locked_req.status if locked_req else fallback_status
                num_now = locked_req.req_number if locked_req else fallback_num
                db.rollback()
                raise HTTPException(409, f"Request {num_now} is already '{st_now}'.")
            if locked_req.requested_by == user.id:
                db.rollback()
                raise HTTPException(403, _REQUEST_SELF_REVIEW_MSG)
            extra = pre_claim_fn(locked_req) if pre_claim_fn else None
            upd = db.execute(
                update(m.MaintenanceRequest)
                .where(
                    m.MaintenanceRequest.id == locked_req.id,
                    m.MaintenanceRequest.status == "submitted",
                )
                .values(**values)
            )
            if (upd.rowcount or 0) == 0:
                db.rollback()
                latest = db.get(m.MaintenanceRequest, req_id)
                cur_st = latest.status if latest else "processed"
                raise HTTPException(409, f"Request {fallback_num} is already '{cur_st}'.")
            return locked_req, extra
        except OperationalError as exc:
            db.rollback()
            if "locked" in str(exc).lower() and attempt < 4:
                time.sleep(0.05 * (attempt + 1))
                continue
            raise
    raise HTTPException(409, f"Request {fallback_num} could not be processed concurrently; please retry.")


@app.post("/api/requests/{req_id}/convert")
def convert_request_to_job(
    req_id: int,
    body: MaintenanceRequestConvertIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    req = _assert_request_triage_allowed(
        user,
        db,
        req_id,
        "Only Maintenance Managers or Engineers can triage requests into Work Orders.",
    )
    est_hours = _parse_nonneg_float(
        body.estimated_hours if body.estimated_hours is not None else 2.0,
        "Estimated hours",
        min_value=0.0,
    )

    def _validate_before_convert(locked_req: m.MaintenanceRequest):
        asset_row = load_in_tenant(db, m.Asset, locked_req.asset_id, user)
        if body.assigned_to:
            load_in_tenant(db, m.User, body.assigned_to, user)
        existing = open_job_for(db, asset_row.id)
        if existing:
            db.rollback()
            raise HTTPException(409, f"Equipment {asset_row.code} already has an open Work Order (#{existing.id}: {existing.title}).")
        return asset_row

    req, asset = _claim_submitted_request(
        db,
        user,
        req,
        {"status": "converted", "reviewed_by": user.id, "reviewed_at": utcnow()},
        pre_claim_fn=_validate_before_convert,
    )

    loto_req = body.loto_required or asset.criticality == "A" or "press" in asset.name.lower() or req.category in ("electrical", "safety")
    prio = (body.priority or req.severity or "high").strip()

    extra_notes = f"\n\n[Manager Triage Notes]: {body.notes.strip()}" if body.notes.strip() else ""
    desc = f"Converted from Operator Request {req.req_number} (Category: {req.category}, Machine Stopped: {'Yes' if req.machine_stopped else 'No'}).\n{req.description}{extra_notes}".strip()

    job = _insert_job_with_wo_retry(
        db,
        lambda wo_num: m.Job(
            organization_id=req.organization_id,
            site_id=req.site_id,
            wo_number=wo_num,
            type="repair",
            din_type="repair",
            asset_id=asset.id,
            title=req.title,
            description=desc,
            priority=prio,
            status="created",
            estimated_hours=est_hours,
            due_date=body.due_date,
            cost_centre_id=asset.cost_centre_id,
            created_by=req.requested_by or user.id,
            assigned_to=body.assigned_to,
            assigned_by_id=user.id if body.assigned_to else None,
            loto_required=loto_req,
            warranty_at_creation=asset.under_warranty,
            breakdown_start_at=req.reported_down_at or req.created_at or utcnow(),
            downtime_type="unplanned" if req.machine_stopped else "minor_stop",
        ),
        organization_id=req.organization_id,
    )

    for b in asset.boms:
        db.add(
            m.JobPart(
                organization_id=req.organization_id,
                job_id=job.id,
                part_id=b.part_id,
                warehouse_id=None,
                reserved_stock_id=None,
                reserved_qty=0,
                is_stock_reserved=False,
                reservation_source="bom_recommended",
                qty=b.qty_recommended,
                unit_cost=b.part.unit_cost,
                status="recommended",
            )
        )

    tasks = [
        f"Verify operator-reported symptom ({req.category}) on {asset.name}",
        "Inspect faulty assembly & perform DIN 31051 repair",
        "Conduct trial run with operator & clean work area",
    ]
    for idx, t in enumerate(tasks, start=1):
        db.add(m.WorkOrderChecklist(organization_id=req.organization_id, job_id=job.id, step_number=idx, task_description=t, is_mandatory=True))

    if loto_req:
        db.add(m.WorkOrderLOTO(organization_id=req.organization_id, job_id=job.id, step_number=1, hazard_description="Main breaker isolated & padlock locked", loto_type="electrical"))
        db.add(m.WorkOrderLOTO(organization_id=req.organization_id, job_id=job.id, step_number=2, hazard_description="Stored hydraulic/pneumatic energy bled to zero", loto_type="hydraulic"))
        db.add(m.WorkOrderLOTO(organization_id=req.organization_id, job_id=job.id, step_number=3, hazard_description="PPE verified before opening guards", loto_type="ppe"))

    if req.photo_filename:
        db.add(m.JobPhoto(organization_id=req.organization_id, job_id=job.id, filename=req.photo_filename, note=f"Operator photo from {req.req_number}"))

    db.execute(
        update(m.MaintenanceRequest)
        .where(m.MaintenanceRequest.id == req.id)
        .values(converted_job_id=job.id)
    )

    if body.assigned_to:
        notify(db, [body.assigned_to], f"Work Order {job.wo_number} assigned from {req.req_number}: {job.title}", f"/jobs/{job.id}", organization_id=req.organization_id)
    if req.requested_by:
        notify(db, [req.requested_by], f"Your breakdown request {req.req_number} was approved -> {job.wo_number}", f"/jobs/{job.id}", organization_id=req.organization_id)

    audit(db, user, "convert_maintenance_request", "maintenance_request", req.id, f"Converted {req.req_number} -> Work Order {job.wo_number} (#{job.id})", organization_id=req.organization_id)
    db.commit()
    db.refresh(req)
    return {"request": request_dict(db, req), "job": job_dict(db, job, user)}


@app.post("/api/requests/{req_id}/reject")
def reject_maintenance_request(
    req_id: int,
    body: MaintenanceRequestRejectIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    req = _assert_request_triage_allowed(
        user,
        db,
        req_id,
        "Only Maintenance Managers or Engineers can reject maintenance requests.",
    )
    reason = body.reason.strip()
    if not reason:
        raise HTTPException(422, "Please provide a reason for rejecting this request.")

    req, _ = _claim_submitted_request(
        db,
        user,
        req,
        {
            "status": "rejected",
            "rejection_reason": reason,
            "reviewed_by": user.id,
            "reviewed_at": utcnow(),
        },
    )
    db.refresh(req)

    if req.requested_by:
        notify(db, [req.requested_by], f"Request {req.req_number} was closed/rejected: {reason}", "/requests", organization_id=req.organization_id)

    audit(db, user, "reject_maintenance_request", "maintenance_request", req.id, f"Rejected {req.req_number}: {reason}", organization_id=req.organization_id)
    db.commit()
    db.refresh(req)
    return request_dict(db, req)


# ---------------------------------------------------------------- BREAKDOWN REGISTER & RCA (SCR-026 to SCR-028)
class BreakdownRCAUpdateIn(BaseModel):
    breakdown_start_at: datetime | None = None
    breakdown_end_at: datetime | None = None
    downtime_type: str | None = None  # unplanned | planned | minor_stop | none
    breakdown_reason: str | None = None
    failure_mode: str | None = None
    failure_cause: str | None = None
    failure_effect: str | None = None
    root_cause_analysis: str | None = None
    corrective_action: str | None = None
    preventive_action: str | None = None
    production_confirmed_by: str | None = None
    confirm_production_restart: bool = False


def breakdown_summary_dict(db: Session, job: m.Job) -> dict:
    asset = job.asset or db.get(m.Asset, job.asset_id)
    down_start = getattr(job, "breakdown_start_at", None) or job.created_at
    down_end = getattr(job, "breakdown_end_at", None) or job.end_time
    dt_mins = compute_job_downtime_minutes(job)
    dt_hours = round(dt_mins / 60.0, 2)

    mtta_mins = 0.0
    if down_start and job.start_time:
        mtta_mins = round(max(0.0, (job.start_time - down_start).total_seconds() / 60.0), 1)

    mttr_mins = 0.0
    if job.start_time and job.end_time:
        mttr_mins = round(max(0.0, (job.end_time - job.start_time).total_seconds() / 60.0), 1)

    rca_done = bool(
        (getattr(job, "root_cause_analysis", "") or job.breakdown_reason or job.failure_cause)
        and (getattr(job, "corrective_action", "") or job.action_taken)
    )

    return {
        "id": job.id,
        "wo_number": job.wo_number,
        "title": job.title,
        "description": job.description,
        "status": job.status,
        "priority": job.priority,
        "asset_id": job.asset_id,
        "asset_code": asset.code if asset else "",
        "asset_name": asset.name if asset else "Unknown Equipment",
        "asset_category": asset.category if asset else "",
        "asset_criticality": asset.criticality if asset else "B",
        "asset_location": asset.location.name if asset and asset.location else "Plant",
        "assigned_to": job.assigned_to,
        "assigned_to_name": user_name(db, job.assigned_to) or "Unassigned",
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "breakdown_start_at": down_start.isoformat() if down_start else None,
        "start_time": job.start_time.isoformat() if job.start_time else None,
        "end_time": job.end_time.isoformat() if job.end_time else None,
        "breakdown_end_at": down_end.isoformat() if down_end else None,
        "downtime_minutes": dt_mins,
        "downtime_hours": dt_hours,
        "mtta_minutes": mtta_mins,
        "mttr_minutes": mttr_mins,
        "downtime_type": getattr(job, "downtime_type", "unplanned") or "unplanned",
        "breakdown_reason": job.breakdown_reason or "",
        "failure_mode": job.failure_mode or "",
        "failure_cause": job.failure_cause or "",
        "failure_effect": job.failure_effect or "",
        "action_taken": job.action_taken or "",
        "root_cause_analysis": getattr(job, "root_cause_analysis", "") or "",
        "corrective_action": getattr(job, "corrective_action", "") or "",
        "preventive_action": getattr(job, "preventive_action", "") or "",
        "production_confirmed_by": getattr(job, "production_confirmed_by", "") or "",
        "production_confirmed_at": job.production_confirmed_at.isoformat() if getattr(job, "production_confirmed_at", None) else None,
        "rca_completed": rca_done,
        "parts_cost": round(_job_parts_cost(job), 2),
        "labour_cost": round(job.labour_hours * job.labour_rate, 2),
    }


@app.get("/api/breakdowns")
def list_breakdown_register(
    response: Response,
    status: str = "",
    asset_id: int | None = None,
    downtime_type: str = "",
    q: str = "",
    limit: int | None = None,
    offset: int | None = None,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    stmt = (
        _job_scope(
            select(m.Job)
            .options(joinedload(m.Job.asset).joinedload(m.Asset.location), selectinload(m.Job.parts))
            .where(or_(m.Job.din_type == "repair", m.Job.type == "repair")),
            user,
        )
        .outerjoin(m.Job.asset)
        .order_by(m.Job.created_at.desc(), m.Job.id.desc())
    )
    if asset_id:
        load_in_tenant(db, m.Asset, asset_id, user)
        stmt = stmt.where(m.Job.asset_id == asset_id)
    if downtime_type and downtime_type != "all":
        stmt = stmt.where(m.Job.downtime_type == downtime_type)

    jobs = db.scalars(stmt).unique().all()
    items = [breakdown_summary_dict(db, j) for j in jobs]

    total_breakdowns = len(items)
    active_breakdowns = sum(1 for x in items if x["status"] in OPEN_STATES)
    total_downtime_hours = round(sum(x["downtime_hours"] for x in items), 1)
    closed_items = [x for x in items if x["status"] in ("completed", "closed")]
    avg_mttr_hours = round(sum(x["mttr_minutes"] for x in closed_items) / 60.0 / max(1, len(closed_items)), 2) if closed_items else 0.0
    rca_done_count = sum(1 for x in items if x["rca_completed"])
    rca_completed_pct = round((rca_done_count / max(1, total_breakdowns)) * 100.0, 1) if total_breakdowns else 100.0

    filtered_stmt = stmt
    if status == "active":
        filtered_stmt = filtered_stmt.where(m.Job.status.in_(OPEN_STATES))
    elif status == "needs_rca":
        cause_present = or_(
            func.coalesce(m.Job.root_cause_analysis, "") != "",
            func.coalesce(m.Job.breakdown_reason, "") != "",
            func.coalesce(m.Job.failure_cause, "") != "",
        )
        action_present = or_(
            func.coalesce(m.Job.corrective_action, "") != "",
            func.coalesce(m.Job.action_taken, "") != "",
        )
        filtered_stmt = filtered_stmt.where(not_(and_(cause_present, action_present)))
    elif status == "closed":
        filtered_stmt = filtered_stmt.where(m.Job.status.in_(("completed", "closed")))
    ql = q.strip().lower()
    if ql:
        like = f"%{ql}%"
        filtered_stmt = filtered_stmt.where(
            or_(
                func.lower(m.Job.wo_number).like(like),
                func.lower(m.Job.title).like(like),
                func.lower(m.Job.failure_mode).like(like),
                func.lower(m.Job.breakdown_reason).like(like),
                func.lower(m.Asset.name).like(like),
                func.lower(m.Asset.code).like(like),
            )
        )

    paged_jobs = paginate(filtered_stmt, db, response, limit, offset, unique_results=True, endpoint="/api/breakdowns")
    filtered = [breakdown_summary_dict(db, j) for j in paged_jobs]

    return {
        "summary": {
            "total_breakdowns": total_breakdowns,
            "active_breakdowns": active_breakdowns,
            "total_downtime_hours": total_downtime_hours,
            "avg_mttr_hours": avg_mttr_hours,
            "rca_completed_pct": rca_completed_pct,
        },
        "items": filtered,
    }


@app.get("/api/breakdowns/{job_id}")
def get_breakdown_detail(
    job_id: int,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    job = db.scalar(
        select(m.Job)
        .options(joinedload(m.Job.asset).joinedload(m.Asset.location), selectinload(m.Job.parts))
        .where(m.Job.id == job_id)
    )
    _assert_job_access(user, job)
    return breakdown_summary_dict(db, job)


@app.put("/api/breakdowns/{job_id}/rca")
def update_breakdown_rca(
    job_id: int,
    body: BreakdownRCAUpdateIn,
    db: Session = Depends(get_db),
    user: m.User = Depends(current_user),
):
    job = load_in_tenant(db, m.Job, job_id, user)
    _assert_job_access(user, job)

    user_perms = set(get_user_permissions(user, db))
    if (
        user.role not in ("admin", "super_admin")
        and "*" not in user_perms
        and not any(p in user_perms for p in ("job.work", "job.create", "job.decide", "job.approve"))
    ):
        raise HTTPException(403, "Not authorized to update breakdown Root Cause Analysis.")

    if body.breakdown_start_at is not None:
        job.breakdown_start_at = body.breakdown_start_at.replace(tzinfo=None)
    if body.breakdown_end_at is not None:
        job.breakdown_end_at = body.breakdown_end_at.replace(tzinfo=None)
    if body.downtime_type is not None:
        job.downtime_type = body.downtime_type.strip()
    if body.breakdown_reason is not None:
        job.breakdown_reason = body.breakdown_reason.strip()
    if body.failure_mode is not None:
        job.failure_mode = body.failure_mode.strip()
    if body.failure_cause is not None:
        job.failure_cause = body.failure_cause.strip()
    if body.failure_effect is not None:
        job.failure_effect = body.failure_effect.strip()
    if body.root_cause_analysis is not None:
        job.root_cause_analysis = body.root_cause_analysis.strip()
    if body.corrective_action is not None:
        job.corrective_action = body.corrective_action.strip()
        if not job.action_taken and body.corrective_action.strip():
            job.action_taken = body.corrective_action.strip()
    if body.preventive_action is not None:
        job.preventive_action = body.preventive_action.strip()

    if body.confirm_production_restart:
        confirmer = (body.production_confirmed_by or user.full_name or user.name or user.email).strip()
        job.production_confirmed_by = confirmer
        job.production_confirmed_at = utcnow()
        if not job.breakdown_end_at:
            job.breakdown_end_at = job.production_confirmed_at

    if job.breakdown_start_at and job.breakdown_end_at:
        if job.breakdown_end_at < job.breakdown_start_at:
            raise HTTPException(422, "Restoration timestamp cannot be earlier than breakdown start timestamp.")
        job.downtime_minutes = compute_job_downtime_minutes(job)

    audit(db, user, "update_breakdown_rca", "job", job.id, f"Updated downtime & RCA for {job.wo_number} ({job.downtime_minutes} mins)", organization_id=job.organization_id)
    db.commit()
    db.refresh(job)
    return breakdown_summary_dict(db, job)
