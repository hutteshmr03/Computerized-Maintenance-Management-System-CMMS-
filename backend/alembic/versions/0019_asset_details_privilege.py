"""Grant asset.details privilege to existing operational/oversight built-in roles.

Revision ID: 0019_asset_details_privilege
Revises: 0018_asset_requires_calibration
Create Date: 2026-12-19 08:50:00.000000

"""
import json
from alembic import op
import sqlalchemy as sa


revision = "0019_asset_details_privilege"
down_revision = "0018_asset_requires_calibration"
branch_labels = None
depends_on = None

TARGET_ROLES = (
    "plant_head",
    "maintenance_manager",
    "maintenance_engineer",
    "technician",
    "quality_manager",
    "auditor",
)


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "custom_roles" not in set(inspector.get_table_names()):
        return

    rows = conn.execute(
        sa.text("SELECT id, name, privileges FROM custom_roles WHERE name IN :names").bindparams(
            sa.bindparam("names", expanding=True)
        ),
        {"names": list(TARGET_ROLES)},
    ).fetchall()

    for row in rows:
        raw_privs = row[2]
        if isinstance(raw_privs, str):
            try:
                privs = json.loads(raw_privs)
            except ValueError:
                privs = []
        elif isinstance(raw_privs, list):
            privs = list(raw_privs)
        else:
            privs = []

        if "*" in privs or "asset.details" in privs:
            continue
        if "asset.view" in privs:
            idx = privs.index("asset.view") + 1
            privs.insert(idx, "asset.details")
        else:
            privs.append("asset.details")

        conn.execute(
            sa.text("UPDATE custom_roles SET privileges = :privs WHERE id = :id"),
            {"privs": json.dumps(privs), "id": row[0]},
        )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "custom_roles" not in set(inspector.get_table_names()):
        return

    rows = conn.execute(
        sa.text("SELECT id, privileges FROM custom_roles WHERE name IN :names").bindparams(
            sa.bindparam("names", expanding=True)
        ),
        {"names": list(TARGET_ROLES)},
    ).fetchall()

    for row in rows:
        raw_privs = row[1]
        if isinstance(raw_privs, str):
            try:
                privs = json.loads(raw_privs)
            except ValueError:
                privs = []
        elif isinstance(raw_privs, list):
            privs = list(raw_privs)
        else:
            privs = []

        if "asset.details" in privs:
            privs = [p for p in privs if p != "asset.details"]
            conn.execute(
                sa.text("UPDATE custom_roles SET privileges = :privs WHERE id = :id"),
                {"privs": json.dumps(privs), "id": row[0]},
            )
