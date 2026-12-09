"""add idempotency_keys table for persistent per-user offline replay deduplication

Revision ID: 0013_idempotency_keys
Revises: 0012_postgresql_rls
Create Date: 2026-12-09 11:55:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0013_idempotency_keys"
down_revision = "0012_postgresql_rls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "idempotency_keys" in set(inspector.get_table_names()):
        return

    op.create_table(
        "idempotency_keys",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("response_body", sa.LargeBinary(), nullable=False),
        sa.Column("content_type", sa.String(length=120), server_default="application/json", nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("user_id", "key_hash", name="uq_idempotency_user_key"),
    )
    op.create_index("ix_idempotency_keys_user_id", "idempotency_keys", ["user_id"])
    op.create_index("ix_idempotency_keys_key_hash", "idempotency_keys", ["key_hash"])
    op.create_index("ix_idempotency_keys_created_at", "idempotency_keys", ["created_at"])


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "idempotency_keys" in set(inspector.get_table_names()):
        op.drop_table("idempotency_keys")
