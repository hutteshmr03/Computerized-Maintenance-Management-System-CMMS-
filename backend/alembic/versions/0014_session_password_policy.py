"""add session timeout, password expiry, lockout_minutes, and password_history

Revision ID: 0014_session_password_policy
Revises: 0013_idempotency_keys
Create Date: 2026-12-10 12:35:00.000000

"""
from datetime import datetime, timezone
from alembic import op
import sqlalchemy as sa


revision = "0014_session_password_policy"
down_revision = "0013_idempotency_keys"
branch_labels = None
depends_on = None


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())
    now = _utcnow_naive()

    if "users" in existing_tables:
        user_cols = {c["name"] for c in inspector.get_columns("users")}
        if "last_activity_at" not in user_cols:
            op.add_column("users", sa.Column("last_activity_at", sa.DateTime(), nullable=True))
        if "password_changed_at" not in user_cols:
            op.add_column("users", sa.Column("password_changed_at", sa.DateTime(), nullable=True))
        # Backfill = now for all existing users so deploying does not expire active sessions or passwords
        conn.execute(
            sa.text("UPDATE users SET last_activity_at = :now WHERE last_activity_at IS NULL"),
            {"now": now},
        )
        conn.execute(
            sa.text("UPDATE users SET password_changed_at = :now WHERE password_changed_at IS NULL"),
            {"now": now},
        )

    if "security_settings" in existing_tables:
        sec_cols = {c["name"] for c in inspector.get_columns("security_settings")}
        if "lockout_minutes" not in sec_cols:
            op.add_column(
                "security_settings",
                sa.Column("lockout_minutes", sa.Integer(), server_default="30", nullable=True),
            )
        conn.execute(
            sa.text("UPDATE security_settings SET lockout_minutes = 30 WHERE lockout_minutes IS NULL")
        )

    if "password_history" not in existing_tables:
        op.create_table(
            "password_history",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("password_hash", sa.String(length=200), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_password_history_user_id", "password_history", ["user_id"])


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "password_history" in existing_tables:
        op.drop_table("password_history")

    if "security_settings" in existing_tables:
        sec_cols = {c["name"] for c in inspector.get_columns("security_settings")}
        if "lockout_minutes" in sec_cols:
            with op.batch_alter_table("security_settings") as batch_op:
                batch_op.drop_column("lockout_minutes")

    if "users" in existing_tables:
        user_cols = {c["name"] for c in inspector.get_columns("users")}
        with op.batch_alter_table("users") as batch_op:
            if "password_changed_at" in user_cols:
                batch_op.drop_column("password_changed_at")
            if "last_activity_at" in user_cols:
                batch_op.drop_column("last_activity_at")
