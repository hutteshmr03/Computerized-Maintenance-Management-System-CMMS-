"""add sop_documents table for Document & SOP Vault (SCR-053, SCR-054)

Revision ID: 0010_document_sop
Revises: 0009_vendors_amc
Create Date: 2026-12-09 10:56:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0010_document_sop'
down_revision = '0009_vendors_amc'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    tables = set(inspector.get_table_names())

    if 'sop_documents' not in tables:
        op.create_table(
            'sop_documents',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('sop_code', sa.String(length=40), nullable=False, unique=True),
            sa.Column('title', sa.String(length=180), nullable=False),
            sa.Column('category', sa.String(length=60), server_default='Maintenance', nullable=True),
            sa.Column('asset_id', sa.Integer(), nullable=True),
            sa.Column('version', sa.String(length=20), server_default='1.0', nullable=True),
            sa.Column('purpose', sa.Text(), server_default='', nullable=True),
            sa.Column('safety_precautions', sa.Text(), server_default='', nullable=True),
            sa.Column('procedure_steps', sa.JSON(), nullable=True),
            sa.Column('status', sa.String(length=20), server_default='draft', nullable=True),
            sa.Column('author_name', sa.String(length=100), server_default='Maintenance Engineer', nullable=True),
            sa.Column('approved_by', sa.String(length=100), server_default='', nullable=True),
            sa.Column('approved_at', sa.DateTime(), nullable=True),
            sa.Column('review_due_date', sa.Date(), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
        )


def downgrade() -> None:
    pass
