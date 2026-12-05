"""add iot_sensors, sensor_alerts, and utility_meter_readings tables (SCR-043 to SCR-047)

Revision ID: 0008_utilities_iot
Revises: 0007_workforce_shifts
Create Date: 2026-12-05 10:10:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0008_utilities_iot'
down_revision = '0007_workforce_shifts'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    tables = set(inspector.get_table_names())

    if 'iot_sensors' not in tables:
        op.create_table(
            'iot_sensors',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('sensor_code', sa.String(length=40), nullable=False, unique=True),
            sa.Column('name', sa.String(length=120), nullable=False),
            sa.Column('asset_id', sa.Integer(), nullable=False),
            sa.Column('metric', sa.String(length=50), nullable=False),
            sa.Column('unit', sa.String(length=20), server_default='', nullable=True),
            sa.Column('operator', sa.String(length=10), server_default='>=', nullable=True),
            sa.Column('warning_threshold', sa.Float(), nullable=True),
            sa.Column('critical_threshold', sa.Float(), nullable=True),
            sa.Column('gateway_id', sa.String(length=60), server_default='GW-PLANT-A-01', nullable=True),
            sa.Column('polling_interval_sec', sa.Integer(), server_default='60', nullable=True),
            sa.Column('last_value', sa.Float(), nullable=True),
            sa.Column('last_status', sa.String(length=20), server_default='normal', nullable=True),
            sa.Column('last_seen_at', sa.DateTime(), nullable=True),
            sa.Column('active', sa.Boolean(), server_default=sa.text('1'), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
        )

    if 'sensor_alerts' not in tables:
        op.create_table(
            'sensor_alerts',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('sensor_id', sa.Integer(), nullable=True),
            sa.Column('asset_id', sa.Integer(), nullable=False),
            sa.Column('severity', sa.String(length=20), server_default='warning', nullable=True),
            sa.Column('metric', sa.String(length=50), nullable=False),
            sa.Column('value', sa.Float(), nullable=False),
            sa.Column('threshold', sa.Float(), nullable=True),
            sa.Column('unit', sa.String(length=20), server_default='', nullable=True),
            sa.Column('message', sa.String(length=250), server_default='', nullable=True),
            sa.Column('status', sa.String(length=20), server_default='active', nullable=True),
            sa.Column('acknowledged_by', sa.String(length=100), server_default='', nullable=True),
            sa.Column('acknowledged_at', sa.DateTime(), nullable=True),
            sa.Column('resolved_by', sa.String(length=100), server_default='', nullable=True),
            sa.Column('resolved_at', sa.DateTime(), nullable=True),
            sa.Column('job_id', sa.Integer(), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
        )

    if 'utility_meter_readings' not in tables:
        op.create_table(
            'utility_meter_readings',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('asset_id', sa.Integer(), nullable=False),
            sa.Column('utility_type', sa.String(length=30), server_default='compressor', nullable=True),
            sa.Column('meter_name', sa.String(length=100), server_default='Main Power Meter', nullable=True),
            sa.Column('reading_value', sa.Float(), nullable=False),
            sa.Column('delta_consumption', sa.Float(), server_default='0', nullable=True),
            sa.Column('unit', sa.String(length=20), server_default='kWh', nullable=True),
            sa.Column('recorded_by', sa.String(length=100), server_default='Operator', nullable=True),
            sa.Column('recorded_at', sa.DateTime(), nullable=True),
            sa.Column('notes', sa.String(length=200), server_default='', nullable=True),
        )


def downgrade() -> None:
    pass
