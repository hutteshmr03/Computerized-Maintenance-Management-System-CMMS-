"""Optional Sentry error monitoring with lazy import and strict PII/credential scrubbing."""
import logging
import os

from .logging_config import get_request_context

_logger = logging.getLogger("cmms.sentry")
_SENSITIVE_HEADERS = {"authorization", "cookie", "set-cookie", "x-api-key", "x-auth-token"}


def scrub_sentry_event(event: dict, _hint: dict | None = None) -> dict:
    """Strip Authorization/Cookie headers, request bodies, and query strings from Sentry events."""
    if not isinstance(event, dict):
        return event

    req = event.get("request")
    if isinstance(req, dict):
        headers = req.get("headers")
        if isinstance(headers, dict):
            req["headers"] = {
                k: v for k, v in headers.items() if str(k).lower() not in _SENSITIVE_HEADERS
            }
        elif isinstance(headers, list):
            req["headers"] = [
                pair for pair in headers
                if not (isinstance(pair, (list, tuple)) and pair and str(pair[0]).lower() in _SENSITIVE_HEADERS)
            ]
        req.pop("data", None)
        req.pop("cookies", None)
        req.pop("query_string", None)
        url = req.get("url")
        if isinstance(url, str) and "?" in url:
            req["url"] = url.split("?", 1)[0]

    # Strip PII user fields (no email/name)
    user_info = event.get("user")
    if isinstance(user_info, dict):
        uid = user_info.get("id")
        event["user"] = {"id": uid} if uid is not None else {}

    tags = event.get("tags")
    if not isinstance(tags, dict):
        tags = {}
    rid, _uid, oid = get_request_context()
    if rid and rid != "-":
        tags["request_id"] = rid
    if oid is not None:
        tags["organization_id"] = str(oid)
    event["tags"] = tags
    return event


def init_sentry(release: str) -> bool:
    """Lazy-import and initialize sentry_sdk ONLY when SENTRY_DSN is set."""
    dsn = (os.getenv("SENTRY_DSN", "") or "").strip()
    if not dsn:
        return False

    try:
        traces_rate = float((os.getenv("SENTRY_TRACES_RATE", "0") or "0").strip())
    except ValueError:
        traces_rate = 0.0

    import sentry_sdk  # noqa: PLC0415

    env = (os.getenv("CMMS_ENV", "development") or "development").strip().lower()
    sentry_sdk.init(
        dsn=dsn,
        send_default_pii=False,
        traces_sample_rate=traces_rate,
        environment=env,
        release=release,
        before_send=scrub_sentry_event,
    )
    _logger.info("Sentry initialized (environment=%s, traces_sample_rate=%s)", env, traces_rate)
    return True
