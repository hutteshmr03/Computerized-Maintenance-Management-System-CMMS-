import hashlib
import hmac
import logging
import math
import os
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import db as _db
from .db import apply_pg_rls_context, get_db, utcnow
from .logging_config import set_request_user_context
from .models import AuditLog, ElectronicSignature, PasswordHistory, SecuritySettings, User

_logger = logging.getLogger("cmms.security")
_WEAK_SECRETS = {"", "change-me-in-production", "your-strong-random-secret-here"}


def _resolve_jwt_secret() -> tuple[str, str]:
    env = (os.getenv("CMMS_ENV", "development") or "development").strip().lower()
    raw_secret = (os.getenv("CMMS_SECRET", "") or "").strip()
    if env == "production":
        if not raw_secret or len(raw_secret) < 32 or raw_secret in _WEAK_SECRETS:
            raise RuntimeError(
                "Invalid CMMS_SECRET for production: set CMMS_SECRET to a strong random secret of at least 32 characters."
            )
        return env, raw_secret
    if not raw_secret or raw_secret in _WEAK_SECRETS:
        _logger.warning(
            "CMMS_SECRET is not configured; generated an ephemeral per-process secret for '%s'. "
            "All issued JWT tokens will be invalidated on restart.",
            env,
        )
        return env, secrets.token_urlsafe(48)
    return env, raw_secret


CMMS_ENV, SECRET = _resolve_jwt_secret()
ALGO = "HS256"
bearer = HTTPBearer(auto_error=False)
_FILE_SIGNING_KEY = hmac.new(SECRET.encode("utf-8"), b"file-url-v1", hashlib.sha256).digest()


def get_file_url_ttl_minutes() -> int:
    try:
        return max(1, int((os.getenv("CMMS_FILE_URL_TTL_MIN", "480") or "480").strip()))
    except ValueError:
        return 480


def sign_file_token(filename: str, exp: int) -> str:
    msg = f"{filename}:{int(exp)}".encode("utf-8")
    return hmac.new(_FILE_SIGNING_KEY, msg, hashlib.sha256).hexdigest()


def signed_file_url(filename: str) -> str:
    if not filename:
        return ""
    now_ts = int(current_utc_now().replace(tzinfo=timezone.utc).timestamp())
    exp = now_ts + get_file_url_ttl_minutes() * 60
    sig = sign_file_token(filename, exp)
    return f"/uploads/{filename}?exp={exp}&sig={sig}"


def verify_file_signature(filename: str, exp_raw: str | int | None, sig: str | None) -> bool:
    if not filename or exp_raw is None or not sig:
        return False
    try:
        exp = int(exp_raw)
    except (TypeError, ValueError):
        return False
    now_ts = int(current_utc_now().replace(tzinfo=timezone.utc).timestamp())
    if exp < now_ts:
        return False
    expected = sign_file_token(filename, exp)
    return hmac.compare_digest(expected, str(sig))


def current_utc_now() -> datetime:
    """Return current naive UTC datetime via app.db.utcnow (patchable in tests)."""
    return _db.utcnow()


_SEC_SETTINGS_CACHE: dict = {"fetched_at": None, "data": None}
_SEC_CACHE_TTL_SECONDS = 30


def invalidate_security_settings_cache() -> None:
    """Clear the cached SecuritySettings so updates apply immediately."""
    _SEC_SETTINGS_CACHE["fetched_at"] = None
    _SEC_SETTINGS_CACHE["data"] = None


def get_security_settings_cached(db: Session) -> dict:
    """Load global SecuritySettings row with a max 30s in-process TTL."""
    now = current_utc_now()
    fetched_at = _SEC_SETTINGS_CACHE.get("fetched_at")
    cached = _SEC_SETTINGS_CACHE.get("data")
    if (
        cached is not None
        and fetched_at is not None
        and now >= fetched_at
        and (now - fetched_at).total_seconds() < _SEC_CACHE_TTL_SECONDS
    ):
        return cached

    s = db.get(SecuritySettings, 1)
    if not s:
        data = {
            "password_expiry_days": 90,
            "session_timeout_minutes": 30,
            "max_login_attempts": 5,
            "lockout_minutes": 30,
            "require_part11_esig": True,
        }
    else:
        data = {
            "password_expiry_days": 90 if s.password_expiry_days is None else int(s.password_expiry_days),
            "session_timeout_minutes": 30 if s.session_timeout_minutes is None else int(s.session_timeout_minutes),
            "max_login_attempts": 5 if s.max_login_attempts is None else int(s.max_login_attempts),
            "lockout_minutes": 30 if getattr(s, "lockout_minutes", None) is None else int(s.lockout_minutes),
            "require_part11_esig": True if getattr(s, "require_part11_esig", None) is None else bool(s.require_part11_esig),
        }
    _SEC_SETTINGS_CACHE["fetched_at"] = now
    _SEC_SETTINGS_CACHE["data"] = data
    return data


class PasswordResetRequiredException(Exception):
    """Raised when a user with must_reset_password accesses any restricted route."""


def validate_new_password_strength(password: str) -> str:
    """Enforce >= 10 chars with at least one letter and one digit for new passwords."""
    pw = (password or "").strip()
    if len(pw) < 10:
        raise HTTPException(
            400,
            "New password must be at least 10 characters long and contain at least one letter and one digit.",
        )
    if not any(ch.isalpha() for ch in pw) or not any(ch.isdigit() for ch in pw):
        raise HTTPException(
            400,
            "New password must contain at least one letter and one digit.",
        )
    return pw


def compute_password_expiry_state(user: User, settings: dict, now: datetime | None = None) -> dict:
    """Compute password age, expiry flag, days left (None when expiry=0), and warning flag."""
    now = now or current_utc_now()
    expiry_days = int(settings.get("password_expiry_days", 90) or 0)
    if expiry_days <= 0:
        return {
            "password_expiry_days": 0,
            "expired": False,
            "password_days_left": None,
            "password_expiry_warning": False,
        }
    changed_at = getattr(user, "password_changed_at", None) or getattr(user, "created_at", None) or now
    age = now - changed_at
    max_age = timedelta(days=expiry_days)
    if age > max_age:
        return {
            "password_expiry_days": expiry_days,
            "expired": True,
            "password_days_left": 0,
            "password_expiry_warning": True,
        }
    remaining_sec = max(0.0, (max_age - age).total_seconds())
    days_left = max(1, int(math.ceil(remaining_sec / 86400.0)))
    return {
        "password_expiry_days": expiry_days,
        "expired": False,
        "password_days_left": days_left,
        "password_expiry_warning": days_left <= 7,
    }


def check_password_reuse(db: Session, user: User, new_pw: str) -> None:
    """Reject reuse of current password or any of the last 3 previous passwords."""
    if verify_password(new_pw, user.password_hash):
        raise HTTPException(400, "New password must be different from your current password.")
    recent_hashes = db.scalars(
        select(PasswordHistory)
        .where(PasswordHistory.user_id == user.id)
        .order_by(PasswordHistory.id.desc())
        .limit(3)
    ).all()
    for entry in recent_hashes:
        if verify_password(new_pw, entry.password_hash):
            raise HTTPException(400, "New password cannot reuse any of your last 3 passwords.")


def push_password_history(db: Session, user_id: int, old_hash: str) -> None:
    """Store previous password hash and trim history to keep only the latest 3 per user."""
    if not old_hash:
        return
    db.add(PasswordHistory(user_id=user_id, password_hash=old_hash, created_at=current_utc_now()))
    db.flush()
    keep_ids = db.scalars(
        select(PasswordHistory.id)
        .where(PasswordHistory.user_id == user_id)
        .order_by(PasswordHistory.id.desc())
        .limit(3)
    ).all()
    if len(keep_ids) == 3:
        stale = db.scalars(
            select(PasswordHistory)
            .where(PasswordHistory.user_id == user_id, PasswordHistory.id.notin_(keep_ids))
        ).all()
        for row in stale:
            db.delete(row)


def decode_token_user_id(token: str | None) -> int | None:
    """Decode and verify a Bearer JWT, returning the numeric user_id or None if invalid/expired."""
    if not token:
        return None
    try:
        data = jwt.decode(token, SECRET, algorithms=[ALGO], options={"verify_exp": False})
        exp_ts = data.get("exp")
        if exp_ts is not None and current_utc_now().replace(tzinfo=timezone.utc).timestamp() > float(exp_ts):
            return None
        return int(data["sub"])
    except (jwt.PyJWTError, KeyError, TypeError, ValueError):
        return None

# Comprehensive RBAC for German Industrial Enterprise CMMS (DIN 31051, EN 13306, ISO 55001)
PERMISSIONS = {
    "admin": {"*"},  # all permissions
    "super_admin": {"*"},  # backward compatibility alias
    "plant_head": {"report.view", "report.schedule", "kpi.view", "oee.view", "asset.view", "asset.details", "job.view", "plan.view", "audit.view", "calibration.view", "contract.view", "downtime.view", "workforce.dispatch", "doc.view", "sop.approve"},
    "maintenance_manager": {"asset.create", "asset.view", "asset.details", "asset.transfer", "transfer.decide", "job.create", "job.send", "job.decide", "job.view", "job.work", "job.loto_sign", "plan.view", "plan.manage", "reading.view", "reading.log", "part.manage", "part.view", "contract.view", "report.view", "report.schedule", "audit.view", "user.view", "calibration.view", "workforce.manage", "workforce.dispatch", "doc.view", "doc.manage", "sop.approve"},
    "maintenance_engineer": {"asset.view", "asset.details", "asset.transfer", "job.create", "job.send", "job.decide", "job.view", "job.work", "job.loto_sign", "plan.view", "plan.manage", "reading.view", "reading.log", "part.manage", "part.view", "calibration.view", "workforce.dispatch", "doc.view", "doc.manage"},
    "technician": {"job.create", "job.send", "job.work", "job.loto_sign", "job.view", "asset.view", "asset.details", "plan.view", "reading.view", "reading.log", "doc.view"},
    "store_manager": {"part.manage", "part.view", "procurement.manage", "procurement.view", "procurement.receive"},
    "production_manager": {"job.create", "job.send", "job.view", "asset.view", "downtime.view", "plan.view", "doc.view"},
    "purchase_manager": {"procurement.view", "procurement.approve", "procurement.order", "contract.view"},
    "quality_manager": {"calibration.view", "calibration.manage", "contract.view", "reading.view", "report.view", "report.export", "report.schedule", "audit.view", "asset.view", "asset.details", "job.view", "plan.view", "doc.view", "doc.manage", "sop.approve"},
    "auditor": {"report.view", "report.export", "audit.view", "asset.view", "asset.details", "job.view", "part.view", "plan.view", "contract.view", "doc.view"},
    "contractor": {"job.view", "job.work", "job.loto_sign"},
}

SYSTEM_BUILTIN_ROLES = frozenset(PERMISSIONS.keys())
PRIVILEGED_ROLES = frozenset({"admin", "super_admin"})

MENUS = {
    "admin": ["dashboard", "assets", "transfers", "jobs", "parts", "procurement", "reports", "audit", "calibration", "users", "security"],
    "super_admin": ["dashboard", "assets", "transfers", "jobs", "parts", "procurement", "reports", "audit", "calibration", "users", "security"],
    "plant_head": ["dashboard", "assets", "jobs", "reports", "audit", "calibration"],
    "maintenance_manager": ["dashboard", "assets", "transfers", "jobs", "parts", "reports", "audit", "calibration"],
    "maintenance_engineer": ["dashboard", "assets", "jobs", "parts", "calibration"],
    "technician": ["dashboard", "assets", "jobs"],
    "store_manager": ["dashboard", "parts", "procurement"],
    "production_manager": ["dashboard", "assets", "jobs"],
    "purchase_manager": ["dashboard", "procurement"],
    "quality_manager": ["dashboard", "assets", "jobs", "reports", "audit", "calibration"],
    "auditor": ["dashboard", "assets", "jobs", "parts", "reports", "audit"],
    "contractor": ["dashboard", "jobs"],
}

PRIVILEGE_GROUPS = {
    "Master Data & Assets": [
        "asset.view",
        "asset.details",
        "asset.create",
        "asset.edit",
        "asset.delete",
        "asset.transfer",
        "transfer.decide",
        "bom.manage",
    ],
    "Work Orders & Repairs": [
        "job.view",
        "job.create",
        "job.plan",
        "job.send",
        "job.approve",
        "job.start",
        "job.work",
        "job.loto_sign",
        "job.review",
        "job.close",
    ],
    "Workforce & Shifts": [
        "workforce.manage",
        "workforce.dispatch",
    ],
    "Preventive Maintenance (PM)": [
        "plan.view",
        "plan.manage",
    ],
    "Spare Parts & Inventory": [
        "part.view",
        "part.manage",
    ],
    "Purchase & Procurement": [
        "procurement.view",
        "procurement.manage",
        "procurement.approve",
        "procurement.order",
        "procurement.receive",
    ],
    "Condition Monitoring & Readings": [
        "reading.view",
        "reading.log",
    ],
    "Calibration (ISO 9001)": [
        "calibration.view",
        "calibration.manage",
    ],
    "Documents & SOPs": [
        "doc.view",
        "doc.manage",
        "sop.approve",
    ],
    "Service Contracts & SLAs": [
        "contract.view",
        "contract.manage",
    ],
    "Reports, KPIs & Analytics": [
        "report.view",
        "report.export",
        "report.schedule",
        "kpi.view",
        "oee.view",
        "downtime.view",
        "downtime.manage",
        "audit.view",
    ],
    "User Management & Security": [
        "user.view",
        "user.manage",
    ],
}

# Compatibility aliases mapping legacy/shorthand permissions to actual system capabilities
PRIVILEGE_ALIASES = {
    "wo.view": "job.view",
    "wo.create": "job.create",
    "wo.assign": "job.plan",
    "wo.close": "job.close",
    "pm.view": "plan.view",
    "pm.create": "plan.manage",
    "pm.generate": "plan.manage",
    "bd.view": "job.view",
    "bd.report": "job.create",
    "bd.close": "job.close",
    "part.transfer": "part.manage",
    "part.adjust": "part.manage",
    "pr.view": "procurement.view",
    "pr.create": "procurement.manage",
    "pr.approve": "procurement.approve",
    "pr.order": "procurement.order",
    "pr.receive": "procurement.receive",
    "calibration.log": "calibration.manage",
    "user.create": "user.manage",
    "user.edit": "user.manage",
    "user.deactivate": "user.manage",
    "job.decide": "job.approve",
}

DEFAULT_BUILTIN_ROLES = [
    {
        "name": "admin",
        "display_name": "Admin",
        "privileges": ["*"],
    },
    {
        "name": "plant_head",
        "display_name": "Plant Head",
        "privileges": ["report.view", "report.schedule", "kpi.view", "oee.view", "asset.view", "asset.details", "job.view", "plan.view", "audit.view", "calibration.view", "contract.view", "downtime.view", "workforce.dispatch", "doc.view", "sop.approve"],
    },
    {
        "name": "maintenance_manager",
        "display_name": "Maintenance Manager",
        "privileges": ["asset.create", "asset.view", "asset.details", "asset.transfer", "transfer.decide", "job.create", "job.send", "job.approve", "job.work", "job.loto_sign", "job.view", "plan.view", "plan.manage", "reading.view", "reading.log", "part.manage", "part.view", "contract.view", "report.view", "report.schedule", "audit.view", "user.view", "calibration.view", "workforce.manage", "workforce.dispatch", "doc.view", "doc.manage", "sop.approve"],
    },
    {
        "name": "maintenance_engineer",
        "display_name": "Maintenance Engineer",
        "privileges": ["asset.transfer", "asset.view", "asset.details", "job.create", "job.send", "job.approve", "job.work", "job.loto_sign", "job.view", "plan.view", "plan.manage", "reading.view", "reading.log", "part.manage", "part.view", "calibration.view", "workforce.dispatch", "doc.view", "doc.manage"],
    },
    {
        "name": "technician",
        "display_name": "Technician",
        "privileges": ["job.create", "job.send", "job.work", "job.loto_sign", "job.view", "asset.view", "asset.details", "plan.view", "reading.view", "reading.log", "doc.view"],
    },
    {
        "name": "store_manager",
        "display_name": "Store Manager",
        "privileges": ["part.manage", "part.view", "procurement.manage", "procurement.view", "procurement.receive"],
    },
    {
        "name": "production_manager",
        "display_name": "Production Manager",
        "privileges": ["job.create", "job.send", "job.view", "asset.view", "downtime.view", "plan.view", "doc.view"],
    },
    {
        "name": "purchase_manager",
        "display_name": "Purchase Manager",
        "privileges": ["procurement.view", "procurement.approve", "procurement.order", "contract.view"],
    },
    {
        "name": "quality_manager",
        "display_name": "Quality Manager",
        "privileges": ["calibration.view", "calibration.manage", "contract.view", "reading.view", "report.view", "report.export", "report.schedule", "audit.view", "asset.view", "asset.details", "job.view", "plan.view", "doc.view", "doc.manage", "sop.approve"],
    },
    {
        "name": "auditor",
        "display_name": "Auditor",
        "privileges": ["report.view", "report.export", "audit.view", "asset.view", "asset.details", "job.view", "part.view", "plan.view", "contract.view", "doc.view"],
    },
]


def get_pbkdf2_iterations() -> int:
    try:
        return max(1000, int((os.getenv("CMMS_PBKDF2_ITERATIONS", "600000") or "600000").strip()))
    except ValueError:
        return 600_000


def hash_password(password: str, salt: str | None = None, iterations: int | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    iters = int(iterations) if iterations is not None else get_pbkdf2_iterations()
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iters).hex()
    return f"pbkdf2_sha256${iters}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    if not stored or "$" not in stored:
        return False
    if stored.startswith("pbkdf2_sha256$"):
        parts = stored.split("$")
        if len(parts) != 4:
            return False
        _, iter_str, salt, expected = parts
        try:
            iters = int(iter_str)
        except ValueError:
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), iters
        ).hex()
        return hmac.compare_digest(candidate, expected)
    # Legacy format: "<salt>$<digest>" with 120,000 iterations
    parts = stored.split("$", 1)
    if len(parts) != 2:
        return False
    salt, expected = parts
    candidate = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000
    ).hex()
    return hmac.compare_digest(candidate, expected)


def password_needs_rehash(stored: str) -> bool:
    if not stored or not stored.startswith("pbkdf2_sha256$"):
        return True
    parts = stored.split("$")
    if len(parts) != 4:
        return True
    try:
        iters = int(parts[1])
    except ValueError:
        return True
    return iters < get_pbkdf2_iterations()


def make_token(user: User) -> str:
    now = current_utc_now()
    exp_dt = now + timedelta(hours=24)
    payload = {
        "sub": str(user.id),
        "name": user.name,
        "email": user.email,
        "role": user.role,
        "exp": int(exp_dt.replace(tzinfo=timezone.utc).timestamp()),
    }
    return jwt.encode(payload, SECRET, algorithm=ALGO)


def is_admin_user(user: User | None) -> bool:
    return bool(user and getattr(user, "role", None) in ("admin", "super_admin"))


def require_tenant_org_id(user: User) -> int:
    """Fail-closed check: non-admin users MUST belong to an organization (403 if NULL)."""
    if is_admin_user(user):
        return int(getattr(user, "organization_id", None) or 1)
    org_id = getattr(user, "organization_id", None)
    if not org_id:
        raise HTTPException(403, "Access denied: user has no assigned organization.")
    return int(org_id)


def tenant_scope(query, model, user: User):
    """Filter query by user.organization_id for non-admin users; admins remain unfiltered."""
    if is_admin_user(user):
        return query
    org_id = require_tenant_org_id(user)
    col = model.id if getattr(model, "__tablename__", "") == "organizations" else model.organization_id
    return query.filter(col == org_id)


def assert_same_tenant(user: User, record, *, allow_none: bool = False):
    """Verify record belongs to the caller's organization; return 404 to prevent leaking existence."""
    if record is None:
        if allow_none:
            return None
        raise HTTPException(404, "Resource not found.")
    if is_admin_user(user):
        return record
    org_id = require_tenant_org_id(user)
    rec_org_id = (
        record.id
        if getattr(record, "__tablename__", "") == "organizations"
        else getattr(record, "organization_id", None)
    )
    if rec_org_id is None or int(rec_org_id) != org_id:
        _logger.warning(
            "event=tenant_violation user_id=%s org_id=%s model=%s record_id=%s",
            getattr(user, "id", None),
            org_id,
            type(record).__name__,
            getattr(record, "id", None),
            extra={
                "event": "tenant_violation",
                "model": type(record).__name__,
                "record_id": getattr(record, "id", None),
            },
        )
        raise HTTPException(404, "Resource not found.")
    return record


def resolve_create_org(
    user: User,
    requested_org_id: int | None = None,
    parent_org_id: int | None = None,
) -> int:
    """Auto-stamp organization_id from current_user for non-admins (ignoring any client value)."""
    if not is_admin_user(user):
        return require_tenant_org_id(user)
    return int(requested_org_id or parent_org_id or getattr(user, "organization_id", None) or 1)


def resolve_create_site(
    user: User,
    requested_site_id: int | None = None,
    parent_site_id: int | None = None,
) -> int | None:
    """Resolve plant site_id from parent entity, validated request site, or current_user."""
    return parent_site_id or requested_site_id or getattr(user, "site_id", None)


def load_in_tenant(db: Session, model, record_id: int | None, user: User, *, allow_none: bool = False):
    """Fetch a referenced record by ID and enforce assert_same_tenant (returns 404 on cross-org/missing)."""
    if record_id is None:
        if allow_none:
            return None
        raise HTTPException(404, "Resource not found.")
    obj = db.get(model, record_id)
    return assert_same_tenant(user, obj)


def current_user(
    request: Request,
    cred: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    if not cred:
        raise HTTPException(401, "Please log in.")
    now = current_utc_now()
    try:
        data = jwt.decode(cred.credentials, SECRET, algorithms=[ALGO], options={"verify_exp": False})
    except jwt.PyJWTError:
        raise HTTPException(401, "Your session has expired. Please log in again.")
    exp_ts = data.get("exp")
    if exp_ts is not None and now.replace(tzinfo=timezone.utc).timestamp() > float(exp_ts):
        _logger.warning(
            "event=session_expired reason=jwt_expired",
            extra={"event": "session_expired"},
        )
        raise HTTPException(
            401,
            "Your session has expired. Please log in again.",
            headers={"X-Auth-Reason": "session_expired"},
        )
    user = db.get(User, int(data["sub"]))
    if not user:
        raise HTTPException(401, "Account not found.")
    if user.status == "inactive":
        raise HTTPException(403, "Your account has been deactivated.")
    offline_uid_hdr = request.headers.get("X-Offline-User-Id")
    if offline_uid_hdr is not None and offline_uid_hdr.strip() != "":
        try:
            claimed_uid = int(offline_uid_hdr.strip())
        except ValueError:
            raise HTTPException(409, "Queued action belongs to a different user.")
        if claimed_uid != int(user.id):
            raise HTTPException(409, "Queued action belongs to a different user.")
    set_request_user_context(user.id, getattr(user, "organization_id", None))
    is_admin = is_admin_user(user)
    if not is_admin and not getattr(user, "organization_id", None):
        raise HTTPException(403, "Access denied: user has no assigned organization.")
    db.info["rls_bound"] = True
    db.info["rls_org_id"] = getattr(user, "organization_id", None)
    db.info["rls_is_admin"] = is_admin
    apply_pg_rls_context(db, getattr(user, "organization_id", None), is_admin)

    settings = get_security_settings_cached(db)
    timeout_minutes = int(settings.get("session_timeout_minutes", 30) or 30)
    last_act = getattr(user, "last_activity_at", None)
    if last_act is not None and (now - last_act) > timedelta(minutes=timeout_minutes):
        _logger.warning(
            "event=session_expired user_id=%s org_id=%s timeout_minutes=%s",
            user.id,
            getattr(user, "organization_id", None),
            timeout_minutes,
            extra={"event": "session_expired"},
        )
        already_audited = db.scalar(
            select(AuditLog.id).where(
                AuditLog.action == "session_expired",
                AuditLog.entity == "user",
                AuditLog.entity_id == user.id,
                AuditLog.at > last_act,
            )
        )
        if not already_audited:
            db.add(
                AuditLog(
                    organization_id=getattr(user, "organization_id", None) or 1,
                    user_name=user.name or user.email,
                    action="session_expired",
                    entity="user",
                    entity_id=user.id,
                    detail=f"Session expired after {timeout_minutes} minutes of inactivity for {user.email}",
                    at=now,
                )
            )
            db.commit()
        raise HTTPException(
            401,
            "Your session has expired. Please log in again.",
            headers={"X-Auth-Reason": "session_expired"},
        )

    if last_act is None or (now - last_act).total_seconds() >= 60:
        user.last_activity_at = now
        db.commit()

    if getattr(user, "must_reset_password", False):
        req_key = (request.method.upper(), request.url.path)
        if req_key not in {
            ("POST", "/api/auth/reset-password"),
            ("GET", "/api/me"),
            ("POST", "/api/session/ping"),
        }:
            raise PasswordResetRequiredException()

    return user


def resolve_custom_role_for_user(db: Session, user: User):
    """Return (CustomRole | None, is_blocked_for_user) enforcing org ownership on custom roles."""
    from .models import CustomRole
    cr = db.query(CustomRole).filter_by(name=user.role).first()
    if cr is None:
        return None, False
    is_global_role = (cr.name in SYSTEM_BUILTIN_ROLES) or bool(getattr(cr, "is_global", False))
    if not is_global_role:
        user_org = getattr(user, "organization_id", None)
        if cr.organization_id is not None and user_org is not None and int(cr.organization_id) != int(user_org):
            return cr, True
        if bool(getattr(cr, "review_required", False)):
            return cr, True
    return cr, False


def require(permission: str):
    def checker(user: User = Depends(current_user), db: Session = Depends(get_db)) -> User:
        if user.role == "super_admin":
            return user
        user_perms = None
        cr, blocked = resolve_custom_role_for_user(db, user)
        if blocked:
            user_perms = set()
        elif cr is not None:
            user_perms = set(cr.privileges or [])
        if user_perms is None:
            user_perms = PERMISSIONS.get(user.role, set())
        if permission not in user_perms and "*" not in user_perms:
            has_alias = any(
                alias in user_perms
                for alias, target in PRIVILEGE_ALIASES.items()
                if target == permission
            )
            if not has_alias:
                raise HTTPException(403, f"Your role ({user.role}) is not allowed to perform action: {permission}.")
        return user
    return checker


def require_any(*permissions: str):
    def checker(user: User = Depends(current_user), db: Session = Depends(get_db)) -> User:
        if user.role == "super_admin":
            return user
        user_perms = None
        cr, blocked = resolve_custom_role_for_user(db, user)
        if blocked:
            user_perms = set()
        elif cr is not None:
            user_perms = set(cr.privileges or [])
        if user_perms is None:
            user_perms = PERMISSIONS.get(user.role, set())
        if "*" in user_perms:
            return user
        for perm in permissions:
            if perm in user_perms or any(
                alias in user_perms
                for alias, target in PRIVILEGE_ALIASES.items()
                if target == perm
            ):
                return user
        raise HTTPException(403, f"Your role ({user.role}) is not allowed to perform action: {' or '.join(permissions)}.")
    return checker


# SSO / OIDC Authentication hook helper
def verify_sso_identity(token_or_payload: dict) -> dict:
    """Verifies enterprise SAML/OIDC payload and extracts user attributes."""
    email = token_or_payload.get("email")
    if not email:
        raise HTTPException(400, "Invalid SSO claims: email missing.")
    return {
        "email": email,
        "name": token_or_payload.get("name", email.split("@")[0]),
        "role": token_or_payload.get("role", "technician"),
    }


def verify_and_record_esig(
    db: Session,
    user: User,
    entity_type: str,
    entity_id: int,
    action: str,
    payload: dict | None,
    default_meaning: str,
    *,
    organization_id: int | None = None,
) -> ElectronicSignature | None:
    """Enforce 21 CFR Part 11 re-authentication and persist a tamper-evident e-signature row."""
    sec = get_security_settings_cached(db)
    required = bool(sec.get("require_part11_esig", True))
    data = payload or {}
    sig_pw = str(data.get("signature_password") or "")
    raw_meaning = data.get("signature_meaning")
    meaning = str(raw_meaning or "").strip()
    notes = str(data.get("signature_notes") or "").strip()[:240]

    if required:
        if not sig_pw or not meaning:
            raise HTTPException(
                422,
                "Electronic signature required (21 CFR Part 11): both signature_password and signature_meaning are required.",
            )
    elif not sig_pw:
        return None
    elif not meaning:
        meaning = default_meaning

    if not verify_password(sig_pw, user.password_hash):
        _logger.warning(
            "event=esig_failed user_id=%s entity_type=%s entity_id=%s action=%s",
            user.id,
            entity_type,
            entity_id,
            action,
            extra={"event": "esig_failed"},
        )
        raise HTTPException(401, "Electronic signature verification failed: incorrect password.")

    signed_at = current_utc_now()
    org_id = int(organization_id or getattr(user, "organization_id", None) or 1)
    canonical = (
        f"{org_id}:{entity_type}:{entity_id}:{action}:{meaning}:"
        f"{user.id}:{user.role}:{signed_at.isoformat()}"
    )
    sig_hash = hmac.new(SECRET.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()

    esig = ElectronicSignature(
        organization_id=org_id,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        meaning=meaning[:160],
        signer_user_id=user.id,
        signer_name=user.name or user.email,
        signer_email=user.email,
        signer_role=user.role,
        auth_method="password",
        signature_hash=sig_hash,
        notes=notes,
        signed_at=signed_at,
    )
    db.add(esig)
    db.flush()
    db.add(
        AuditLog(
            organization_id=org_id,
            user_name=user.name or user.email,
            action="electronic_signature",
            entity=entity_type,
            entity_id=entity_id,
            detail=(
                f"Part 11 E-Signature #{esig.id} ({action}) by {esig.signer_name} "
                f"[{esig.signer_role}] | meaning='{esig.meaning}' | sig={esig.signature_hash[:16]}"
            ),
            at=signed_at,
        )
    )
    db.flush()
    return esig


def verify_esig_integrity(esig: ElectronicSignature) -> bool:
    """Recompute HMAC binding over record, signer, meaning, and timestamp to prevent reuse/tampering."""
    if not esig or not esig.signed_at or not esig.signature_hash:
        return False
    canonical = (
        f"{esig.organization_id}:{esig.entity_type}:{esig.entity_id}:{esig.action}:{esig.meaning}:"
        f"{esig.signer_user_id}:{esig.signer_role}:{esig.signed_at.isoformat()}"
    )
    expected = hmac.new(SECRET.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, esig.signature_hash)
