"""add multi-warehouse inventory tables, stock balances, transactions & job_parts warehouse link (SCR-029 to SCR-033)

Revision ID: 0006_multi_warehouse
Revises: 0005_pm_engine_triggers
Create Date: 2026-12-01 10:35:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0006_multi_warehouse'
down_revision = '0005_pm_engine_triggers'
branch_labels = None
depends_on = None


def column_exists(conn, table_name, column_name):
    inspector = sa.inspect(conn)
    if table_name not in inspector.get_table_names():
        return False
    return column_name in [c['name'] for c in inspector.get_columns(table_name)]


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    tables = set(inspector.get_table_names())

    if 'warehouses' not in tables:
        op.create_table(
            'warehouses',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('code', sa.String(length=30), nullable=False, unique=True),
            sa.Column('name', sa.String(length=120), nullable=False),
            sa.Column('site_id', sa.Integer(), nullable=True),
            sa.Column('location_area', sa.String(length=120), server_default='Main Plant Store', nullable=True),
            sa.Column('manager_name', sa.String(length=100), server_default='', nullable=True),
            sa.Column('active', sa.Boolean(), server_default=sa.text('1'), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
        )

    if 'spare_parts' in tables:
        with op.batch_alter_table('spare_parts', schema=None) as batch_op:
            if not column_exists(conn, 'spare_parts', 'category'):
                batch_op.add_column(sa.Column('category', sa.String(length=60), server_default='General', nullable=True))

    if 'inventory_stock' not in tables:
        op.create_table(
            'inventory_stock',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('warehouse_id', sa.Integer(), nullable=False),
            sa.Column('part_id', sa.Integer(), nullable=False),
            sa.Column('on_hand', sa.Integer(), server_default='0', nullable=True),
            sa.Column('reserved_qty', sa.Integer(), server_default='0', nullable=True),
            sa.Column('bin_code', sa.String(length=40), server_default='A-1', nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
        )

    if 'inventory_transactions' not in tables:
        op.create_table(
            'inventory_transactions',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('tx_type', sa.String(length=30), nullable=False),
            sa.Column('part_id', sa.Integer(), nullable=False),
            sa.Column('warehouse_id', sa.Integer(), nullable=False),
            sa.Column('to_warehouse_id', sa.Integer(), nullable=True),
            sa.Column('qty', sa.Integer(), nullable=False),
            sa.Column('job_id', sa.Integer(), nullable=True),
            sa.Column('reference', sa.String(length=120), server_default='', nullable=True),
            sa.Column('notes', sa.String(length=240), server_default='', nullable=True),
            sa.Column('performed_by', sa.String(length=100), server_default='System', nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
        )

    if 'job_parts' in tables:
        with op.batch_alter_table('job_parts', schema=None) as batch_op:
            if not column_exists(conn, 'job_parts', 'warehouse_id'):
                batch_op.add_column(sa.Column('warehouse_id', sa.Integer(), nullable=True))
            if not column_exists(conn, 'job_parts', 'status'):
                batch_op.add_column(sa.Column('status', sa.String(length=20), server_default='reserved', nullable=True))


def downgrade() -> None:
    pass
