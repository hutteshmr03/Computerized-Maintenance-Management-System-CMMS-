"""add vendors table and AMC/warranty fields on contracts (SCR-048 to SCR-052)

Revision ID: 0009_vendors_amc
Revises: 0008_utilities_iot
Create Date: 2026-12-08 11:12:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0009_vendors_amc'
down_revision = '0008_utilities_iot'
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

    if 'vendors' not in tables:
        op.create_table(
            'vendors',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('code', sa.String(length=30), nullable=False, unique=True),
            sa.Column('name', sa.String(length=140), nullable=False),
            sa.Column('service_category', sa.String(length=60), server_default='AMC Service', nullable=True),
            sa.Column('contact_person', sa.String(length=100), server_default='', nullable=True),
            sa.Column('phone', sa.String(length=40), server_default='', nullable=True),
            sa.Column('email', sa.String(length=120), server_default='', nullable=True),
            sa.Column('tax_id', sa.String(length=60), server_default='', nullable=True),
            sa.Column('address', sa.String(length=200), server_default='', nullable=True),
            sa.Column('sla_rating', sa.Float(), server_default='4.5', nullable=True),
            sa.Column('active', sa.Boolean(), server_default=sa.text('1'), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
        )

    if 'contracts' in tables:
        with op.batch_alter_table('contracts', schema=None) as batch_op:
            if not column_exists(conn, 'contracts', 'contract_number'):
                batch_op.add_column(sa.Column('contract_number', sa.String(length=40), server_default='', nullable=True))
            if not column_exists(conn, 'contracts', 'vendor_id'):
                batch_op.add_column(sa.Column('vendor_id', sa.Integer(), nullable=True))
            if not column_exists(conn, 'contracts', 'visit_frequency'):
                batch_op.add_column(sa.Column('visit_frequency', sa.String(length=30), server_default='quarterly', nullable=True))
            if not column_exists(conn, 'contracts', 'auto_renew'):
                batch_op.add_column(sa.Column('auto_renew', sa.Boolean(), server_default=sa.text('0'), nullable=True))
            if not column_exists(conn, 'contracts', 'last_alert_sent_at'):
                batch_op.add_column(sa.Column('last_alert_sent_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    pass
