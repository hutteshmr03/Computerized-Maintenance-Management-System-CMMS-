"""add shifts, technician_profiles, and work_order_assignments tables (SCR-034 to SCR-036)

Revision ID: 0007_workforce_shifts
Revises: 0006_multi_warehouse
Create Date: 2026-12-02 10:05:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0007_workforce_shifts'
down_revision = '0006_multi_warehouse'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    tables = set(inspector.get_table_names())

    if 'shifts' not in tables:
        op.create_table(
            'shifts',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('code', sa.String(length=20), nullable=False, unique=True),
            sa.Column('name', sa.String(length=100), nullable=False),
            sa.Column('start_time', sa.String(length=10), nullable=False),
            sa.Column('end_time', sa.String(length=10), nullable=False),
            sa.Column('site_id', sa.Integer(), nullable=True),
            sa.Column('supervisor_name', sa.String(length=100), server_default='', nullable=True),
            sa.Column('active', sa.Boolean(), server_default=sa.text('1'), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
        )

    if 'technician_profiles' not in tables:
        op.create_table(
            'technician_profiles',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), nullable=False, unique=True),
            sa.Column('employee_code', sa.String(length=30), server_default='', nullable=True),
            sa.Column('primary_trade', sa.String(length=60), server_default='Multi-Skill', nullable=True),
            sa.Column('skills', sa.JSON(), nullable=True),
            sa.Column('certifications', sa.JSON(), nullable=True),
            sa.Column('shift_id', sa.Integer(), nullable=True),
            sa.Column('availability', sa.String(length=20), server_default='available', nullable=True),
            sa.Column('hourly_rate', sa.Float(), server_default='450', nullable=True),
            sa.Column('phone', sa.String(length=40), server_default='', nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
        )

    if 'work_order_assignments' not in tables:
        op.create_table(
            'work_order_assignments',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('job_id', sa.Integer(), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('shift_id', sa.Integer(), nullable=True),
            sa.Column('role_in_job', sa.String(length=30), server_default='lead', nullable=True),
            sa.Column('assigned_by', sa.String(length=100), server_default='Manager', nullable=True),
            sa.Column('assigned_at', sa.DateTime(), nullable=True),
            sa.Column('notes', sa.String(length=240), server_default='', nullable=True),
        )


def downgrade() -> None:
    pass
