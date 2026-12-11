"""Structured logging, Request-ID / tenant contextvars, secret redaction, and rolling 1h metric counters."""
from collections import deque
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
import os
import re
import threading
import time

request_id_ctx: ContextVar[str] = ContextVar("cmms_request_id", default="-")
user_id_ctx: ContextVar[int | None] = ContextVar("cmms_user_id", default=None)
org_id_ctx: ContextVar[int | None] = ContextVar("cmms_org_id", default=None)
_request_state_ctx: ContextVar[dict | None] = ContextVar("cmms_request_state", default=None)


def init_request_context(req_id: str):
    """Initialize mutable per-request state shared across async middleware and sync worker threads."""
    state = {"request_id": req_id, "user_id": None, "org_id": None}
    t_state = _request_state_ctx.set(state)
    t_rid = request_id_ctx.set(req_id)
    t_uid = user_id_ctx.set(None)
    t_oid = org_id_ctx.set(None)
    return (t_state, t_rid, t_uid, t_oid)


def reset_request_context(tokens) -> None:
    t_state, t_rid, t_uid, t_oid = tokens
    org_id_ctx.reset(t_oid)
    user_id_ctx.reset(t_uid)
    request_id_ctx.reset(t_rid)
    _request_state_ctx.reset(t_state)


def set_request_user_context(uid: int | None, oid: int | None) -> None:
    state = _request_state_ctx.get()
    if state is not None:
        state["user_id"] = uid
        state["org_id"] = oid
    user_id_ctx.set(uid)
    org_id_ctx.set(oid)


def get_request_context() -> tuple[str, int | None, int | None]:
    state = _request_state_ctx.get()
    if state is not None:
        return (
            state.get("request_id") or "-",
            state.get("user_id"),
            state.get("org_id"),
        )
    return (request_id_ctx.get(), user_id_ctx.get(), org_id_ctx.get())

_REDACT_PATTERNS = (
    re.compile(r"(?i)\b(sig|token|password|secret)\s*([=:])\s*[^\s,;\"'&}\]]+"),
    re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[A-Za-z0-9._~+/=-]+"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
)


def redact_sensitive(text: str) -> str:
    """Scrub tokens, signatures, passwords, and Bearer credentials from log strings."""
    if not text:
        return text
    out = text
    out = _REDACT_PATTERNS[1].sub(r"\1[REDACTED]", out)
    out = _REDACT_PATTERNS[2].sub("Bearer [REDACTED]", out)
    out = _REDACT_PATTERNS[0].sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", out)
    return out


class RedactingContextFilter(logging.Filter):
    """Attach request/tenant contextvars to every record and redact sensitive values."""

    def filter(self, record: logging.LogRecord) -> bool:
        rid, uid, oid = get_request_context()
        if not hasattr(record, "request_id") or record.request_id == "-":
            record.request_id = rid
        if not hasattr(record, "user_id") or record.user_id is None:
            record.user_id = uid
        if not hasattr(record, "org_id") or record.org_id is None:
            record.org_id = oid
        try:
            rendered = record.getMessage()
            redacted = redact_sensitive(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
        except Exception:
            if isinstance(record.msg, str):
                record.msg = redact_sensitive(record.msg)
        return True


_BASE_RECORD_FACTORY = logging.getLogRecordFactory()
_FACTORY_INSTALLED = False


def _cmms_record_factory(*args, **kwargs) -> logging.LogRecord:
    record = _BASE_RECORD_FACTORY(*args, **kwargs)
    rid, uid, oid = get_request_context()
    record.request_id = rid
    record.user_id = uid
    record.org_id = oid
    try:
        rendered = record.getMessage()
        redacted = redact_sensitive(rendered)
        if redacted != rendered:
            record.msg = redacted
            record.args = ()
    except Exception:
        if isinstance(record.msg, str):
            record.msg = redact_sensitive(record.msg)
    return record


def _install_record_factory() -> None:
    global _FACTORY_INSTALLED
    if not _FACTORY_INSTALLED:
        logging.setLogRecordFactory(_cmms_record_factory)
        _FACTORY_INSTALLED = True


_STANDARD_RECORD_ATTRS = frozenset({
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "message", "asctime", "request_id",
    "user_id", "org_id", "taskName",
})


class JsonFormatter(logging.Formatter):
    """Structured JSON formatter with request_id, user_id, org_id, and safe extra fields."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()
        payload = {
            "timestamp": ts,
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive(record.getMessage()),
            "request_id": getattr(record, "request_id", "-"),
            "user_id": getattr(record, "user_id", None),
            "org_id": getattr(record, "org_id", None),
        }
        for key, val in record.__dict__.items():
            if key in _STANDARD_RECORD_ATTRS or key.startswith("_"):
                continue
            if isinstance(val, str):
                payload[key] = redact_sensitive(val)
            else:
                payload[key] = val
        if record.exc_info:
            payload["exc_info"] = redact_sensitive(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


class TextFormatter(logging.Formatter):
    """Human-readable local dev formatter with request and tenant IDs."""

    def __init__(self):
        super().__init__(
            "%(asctime)s %(levelname)s [%(name)s] [req=%(request_id)s user=%(user_id)s org=%(org_id)s] %(message)s"
        )


def resolve_log_format() -> str:
    fmt = (os.getenv("CMMS_LOG_FORMAT", "") or "").strip().lower()
    if fmt in ("json", "text"):
        return fmt
    env = (os.getenv("CMMS_ENV", "development") or "development").strip().lower()
    return "json" if env == "production" else "text"


def configure_logging() -> logging.Logger:
    """Configure root logging once and silence uvicorn's raw access logger."""
    _install_record_factory()
    level_name = (os.getenv("CMMS_LOG_LEVEL", "INFO") or "INFO").strip().upper()
    level = getattr(logging, level_name, logging.INFO)
    fmt_mode = resolve_log_format()

    root = logging.getLogger()
    root.setLevel(level)

    # Re-enable any CMMS loggers that alembic fileConfig might have touched
    for name, lgr in list(logging.Logger.manager.loggerDict.items()):
        if isinstance(lgr, logging.Logger) and name.startswith("cmms"):
            lgr.disabled = False

    # Preserve non-CMMS handlers (e.g. pytest caplog), replace only previous CMMS handlers
    kept_handlers = [h for h in root.handlers if not getattr(h, "_cmms_handler", False)]
    root.handlers = kept_handlers

    handler = logging.StreamHandler()
    handler._cmms_handler = True  # type: ignore[attr-defined]
    handler.setLevel(level)
    handler.setFormatter(JsonFormatter() if fmt_mode == "json" else TextFormatter())
    handler.addFilter(RedactingContextFilter())
    root.addHandler(handler)

    # Ensure caplog or other handlers also receive contextvars & redaction
    for h in root.handlers:
        if not any(isinstance(f, RedactingContextFilter) for f in h.filters):
            h.addFilter(RedactingContextFilter())

    # Silence uvicorn.access so query strings (?sig=...&exp=...) are never logged natively
    uv_access = logging.getLogger("uvicorn.access")
    uv_access.handlers = []
    uv_access.propagate = False
    uv_access.disabled = True

    return logging.getLogger("cmms")


# In-process rolling 1-hour counters (reset on worker restart)
_METRIC_WINDOW_SEC = 3600.0
_METRIC_LOCK = threading.Lock()
_FAILED_LOGINS_TS: deque[float] = deque()
_RATE_LIMITED_TS: deque[float] = deque()
_ERRORS_5XX_TS: deque[float] = deque()


def _prune_deque(q: deque[float], cutoff: float) -> None:
    while q and q[0] < cutoff:
        q.popleft()


def record_failed_login() -> None:
    now = time.time()
    with _METRIC_LOCK:
        _prune_deque(_FAILED_LOGINS_TS, now - _METRIC_WINDOW_SEC)
        _FAILED_LOGINS_TS.append(now)


def record_rate_limited() -> None:
    now = time.time()
    with _METRIC_LOCK:
        _prune_deque(_RATE_LIMITED_TS, now - _METRIC_WINDOW_SEC)
        _RATE_LIMITED_TS.append(now)


def record_5xx_error() -> None:
    now = time.time()
    with _METRIC_LOCK:
        _prune_deque(_ERRORS_5XX_TS, now - _METRIC_WINDOW_SEC)
        _ERRORS_5XX_TS.append(now)


def get_last_hour_metrics() -> dict:
    now = time.time()
    cutoff = now - _METRIC_WINDOW_SEC
    with _METRIC_LOCK:
        _prune_deque(_FAILED_LOGINS_TS, cutoff)
        _prune_deque(_RATE_LIMITED_TS, cutoff)
        _prune_deque(_ERRORS_5XX_TS, cutoff)
        return {
            "failed_logins": len(_FAILED_LOGINS_TS),
            "rate_limited": len(_RATE_LIMITED_TS),
            "errors_5xx": len(_ERRORS_5XX_TS),
            "note": "In-process 1h counters reset on process restart.",
        }
