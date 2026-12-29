import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker, DeclarativeBase

_logger = logging.getLogger("cmms.db")

try:
    from dotenv import load_dotenv
    # Load backend/.env if present (useful for MilesWeb cPanel / VPS deployments)
    _env_path = Path(__file__).resolve().parent.parent / ".env"
    if _env_path.exists():
        load_dotenv(_env_path)
    else:
        load_dotenv()
except ImportError:
    _logger.debug("python-dotenv not installed; relying on process environment variables.")


def normalize_database_url(url: str) -> str:
    """Normalize shorthand DB URLs for SQLAlchemy 2.0 compatibility across SQLite, PostgreSQL, and MySQL."""
    if not url:
        return "sqlite:///./cmms.db"
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg2://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg2://", 1)
    if url.startswith("mysql://"):
        return url.replace("mysql://", "mysql+pymysql://", 1)
    return url


# SQLite by default so local dev runs with no setup.
# For MilesWeb PostgreSQL set: DATABASE_URL=postgresql://user:pass@localhost:5432/cmms
# For MilesWeb MySQL/MariaDB set: DATABASE_URL=mysql+pymysql://user:pass@localhost:3306/cmms
DATABASE_URL = normalize_database_url(os.getenv("DATABASE_URL", "sqlite:///./cmms.db"))
DATABASE_URL_MIGRATE = normalize_database_url(os.getenv("DATABASE_URL_MIGRATE", "")) if (os.getenv("DATABASE_URL_MIGRATE", "") or "").strip() else DATABASE_URL
IS_SQLITE = DATABASE_URL.startswith("sqlite")


def build_engine_kwargs(db_url: str) -> dict:
    """Return SQLAlchemy create_engine keyword args tuned for SQLite vs pooled PostgreSQL/MySQL."""
    if db_url.startswith("sqlite"):
        return {
            "connect_args": {"check_same_thread": False, "timeout": 15},
            "pool_pre_ping": True,
        }
    return {
        "pool_size": int(os.getenv("DB_POOL_SIZE", "20")),
        "max_overflow": int(os.getenv("DB_MAX_OVERFLOW", "10")),
        "pool_timeout": int(os.getenv("DB_POOL_TIMEOUT", "30")),
        "pool_recycle": int(os.getenv("DB_POOL_RECYCLE", "300")),
        "pool_pre_ping": True,
    }


engine = create_engine(DATABASE_URL, **build_engine_kwargs(DATABASE_URL))


def get_migration_url() -> str:
    """Return normalized migration DB URL (DATABASE_URL_MIGRATE if non-empty, else DATABASE_URL)."""
    raw = (os.getenv("DATABASE_URL_MIGRATE", "") or "").strip()
    if raw:
        return normalize_database_url(raw)
    raw_db = (os.getenv("DATABASE_URL", "") or "").strip()
    return normalize_database_url(raw_db) if raw_db else DATABASE_URL


def get_migration_engine():
    """Return (engine, should_dispose) using DATABASE_URL_MIGRATE when configured, else the main engine."""
    mig_url = get_migration_url()
    if mig_url != DATABASE_URL:
        return create_engine(mig_url, **build_engine_kwargs(mig_url)), True
    return engine, False

if IS_SQLITE:
    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode = WAL")
        cursor.execute("PRAGMA synchronous = NORMAL")
        cursor.execute("PRAGMA cache_size = -64000")  # 64MB memory cache
        cursor.execute("PRAGMA temp_store = MEMORY")
        cursor.execute("PRAGMA mmap_size = 268435456")  # 256MB memory mapped I/O
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.execute("PRAGMA busy_timeout = 10000")  # 10s wait on locks
        cursor.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def apply_pg_rls_context(db_session, org_id: int | None, is_admin: bool) -> None:
    """Bind PostgreSQL transaction-local RLS context (app.current_org / app.is_admin).

    Safe no-op on SQLite/MySQL. In production PostgreSQL deployments, connect with a
    non-superuser role (without BYPASSRLS) so RLS policies execute on every query.
    """
    try:
        bind = db_session.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            db_session.execute(
                text(
                    "SELECT set_config('app.current_org', :org, true), "
                    "set_config('app.is_admin', :adm, true)"
                ),
                {"org": str(int(org_id)) if org_id else "", "adm": "true" if is_admin else "false"},
            )
    except Exception as exc:
        _logger.warning("Failed to apply PostgreSQL RLS context: %s", exc)


@event.listens_for(SessionLocal, "after_begin")
def _rebind_pg_rls_after_begin(session, transaction, connection):
    if connection.dialect.name == "postgresql" and session.info.get("rls_bound"):
        org_id = session.info.get("rls_org_id")
        is_admin = bool(session.info.get("rls_is_admin", False))
        connection.execute(
            text(
                "SELECT set_config('app.current_org', :org, true), "
                "set_config('app.is_admin', :adm, true)"
            ),
            {"org": str(int(org_id)) if org_id else "", "adm": "true" if is_admin else "false"},
        )


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def utcnow() -> datetime:
    """Naive UTC now (stored without tzinfo in the database)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)
