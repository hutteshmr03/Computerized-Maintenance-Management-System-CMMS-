"""add 4-trigger PM engine columns to maintenance_plans (SCR-022 to SCR-025)

Revision ID: 0005_pm_engine_triggers
Revises: 0004_breakdown_rca
Create Date: 2026-11-30 11:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0005_pm_engine_triggers'
down_revision = '0004_breakdown_rca'
branch_labels = None
depends_on = None


def column_exists(conn, table_name, column_name):
    inspector = sa.inspect(conn)
    if table_name not in inspector.get_table_names():
        return False
    columns = [col['name'] for col in inspector.get_columns(table_name)]
    return column_name in columns


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if 'maintenance_plans' in inspector.get_table_names():
        with op.batch_alter_table('maintenance_plans', schema=None) as batch_op:
            if not column_exists(conn, 'maintenance_plans', 'frequency_preset'):
                batch_op.add_column(sa.Column('frequency_preset', sa.String(length=20), server_default='monthly', nullable=True))
            if not column_exists(conn, 'maintenance_plans', 'condition_operator'):
                batch_op.add_column(sa.Column('condition_operator', sa.String(length=10), server_default='>=', nullable=True))
            if not column_exists(conn, 'maintenance_plans', 'event_trigger'):
                batch_op.add_column(sa.Column('event_trigger', sa.String(length=60), server_default='', nullable=True))
            if not column_exists(conn, 'maintenance_plans', 'last_escalated_at'):
                batch_op.add_column(sa.Column('last_escalated_at', sa.DateTime(), nullable=True))
            if not column_exists(conn, 'maintenance_plans', 'escalation_count'):
                batch_op.add_column(sa.Column('escalation_count', sa.Integer(), server_default='0', nullable=True))


def downgrade() -> None:
    pass
