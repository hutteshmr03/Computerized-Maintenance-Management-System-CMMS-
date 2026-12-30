"""Create user_access_scopes table with RLS and backfill legacy users.locations.

Revision ID: 0037_user_access_scopes
Revises: 0036_job_sent_for_approval_at
Create Date: 2026-12-30 11:05:00.000000
"""
from datetime import datetime, timezone
import json

from alembic import op
import sqlalchemy as sa


revision = "0037_user_access_scopes"
down_revision = "0036_job_sent_for_approval_at"
branch_labels = None
depends_on = None


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_locations_json(raw_val) -> list:
    if raw_val is None:
        return []
    if isinstance(raw_val, list):
        return raw_val
    if isinstance(raw_val, str):
        s = raw_val.strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []
    return []


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "users" in existing_tables:
        user_cols = {c["name"] for c in inspector.get_columns("users")}
        if "site_access_review_required" not in user_cols:
            with op.batch_alter_table("users") as batch_op:
                batch_op.add_column(
                    sa.Column("site_access_review_required", sa.Boolean(), nullable=False, server_default=sa.false())
                )

    if "user_access_scopes" not in existing_tables:
        op.create_table(
            "user_access_scopes",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False, server_default="1"),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("site_id", sa.Integer(), sa.ForeignKey("sites.id", ondelete="CASCADE"), nullable=True),
            sa.Column("location_id", sa.Integer(), sa.ForeignKey("locations.id", ondelete="CASCADE"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.CheckConstraint(
                "(site_id IS NOT NULL AND location_id IS NULL) OR (site_id IS NULL AND location_id IS NOT NULL)",
                name="ck_user_access_scopes_single_target",
            ),
        )
        op.create_index("ix_user_access_scopes_organization_id", "user_access_scopes", ["organization_id"])
        op.create_index("ix_user_access_scopes_user_id", "user_access_scopes", ["user_id"])

    conn.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_user_access_scopes_user_site "
            "ON user_access_scopes (user_id, site_id) WHERE site_id IS NOT NULL"
        )
    )
    conn.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_user_access_scopes_user_loc "
            "ON user_access_scopes (user_id, location_id) WHERE location_id IS NOT NULL"
        )
    )

    if conn.dialect.name == "postgresql":
        conn.execute(sa.text('ALTER TABLE "user_access_scopes" ENABLE ROW LEVEL SECURITY'))
        conn.execute(sa.text('DROP POLICY IF EXISTS tenant_isolation_policy ON "user_access_scopes"'))
        conn.execute(
            sa.text(
                """
                CREATE POLICY tenant_isolation_policy ON "user_access_scopes"
                USING (
                    organization_id = NULLIF(current_setting('app.current_org', true), '')::int
                    OR current_setting('app.is_admin', true) = 'true'
                )
                WITH CHECK (
                    organization_id = NULLIF(current_setting('app.current_org', true), '')::int
                    OR current_setting('app.is_admin', true) = 'true'
                )
                """
            )
        )

    # Backfill ID-referenced scopes from legacy users.locations only when first introducing user_access_scopes
    should_backfill = "user_access_scopes" not in existing_tables
    if should_backfill and {"users", "sites", "locations"}.issubset(existing_tables):
        site_rows = conn.execute(sa.text("SELECT id, organization_id, name FROM sites ORDER BY id")).fetchall()
        loc_rows = conn.execute(sa.text("SELECT id, organization_id, name, site_id FROM locations ORDER BY id")).fetchall()

        site_name_by_id: dict[int, str] = {}
        org_sites: dict[int, dict[str, int]] = {}
        for sid, org_id, sname in site_rows:
            oid = int(org_id or 1)
            key = (sname or "").strip().casefold()
            if key:
                site_name_by_id[int(sid)] = key
                org_sites.setdefault(oid, {}).setdefault(key, int(sid))

        org_locs: dict[int, dict[str, tuple[int, int | None]]] = {}
        for lid, org_id, lname, lsite_id in loc_rows:
            oid = int(org_id or 1)
            key = (lname or "").strip().casefold()
            if key:
                # Skip locations that are exact name mirrors of a site in that org
                if lsite_id is not None and site_name_by_id.get(int(lsite_id)) == key:
                    continue
                org_locs.setdefault(oid, {}).setdefault(key, (int(lid), int(lsite_id) if lsite_id is not None else None))

        existing_scope_rows = conn.execute(
            sa.text("SELECT user_id, site_id, location_id FROM user_access_scopes")
        ).fetchall()
        existing_scope_users: set[int] = {int(uid) for uid, _, _ in existing_scope_rows}
        existing_user_sites: dict[int, set[int]] = {}
        existing_user_locs: dict[int, set[int]] = {}
        for uid, sid, lid in existing_scope_rows:
            if sid is not None:
                existing_user_sites.setdefault(int(uid), set()).add(int(sid))
            if lid is not None:
                existing_user_locs.setdefault(int(uid), set()).add(int(lid))

        has_audit = "audit_log" in existing_tables
        now = _utcnow_naive()
        user_rows = conn.execute(
            sa.text("SELECT id, organization_id, locations, site_access_review_required FROM users ORDER BY id")
        ).fetchall()

        for uid, org_id, raw_locs, cur_review in user_rows:
            uid_int = int(uid)
            if uid_int in existing_scope_users:
                continue
            oid = int(org_id or 1)
            loc_list = _parse_locations_json(raw_locs)
            if not loc_list:
                continue

            sites_map = org_sites.get(oid, {})
            locs_map = org_locs.get(oid, {})
            u_sids = existing_user_sites.setdefault(uid_int, set())
            u_lids = existing_user_locs.setdefault(uid_int, set())
            unresolved: list[str] = []

            for raw_item in loc_list:
                if not isinstance(raw_item, str):
                    unresolved.append(repr(raw_item))
                    continue
                clean = raw_item.strip()
                if not clean:
                    unresolved.append("<empty>")
                    continue
                key = clean.casefold()
                if key in sites_map:
                    sid = sites_map[key]
                    if sid not in u_sids:
                        conn.execute(
                            sa.text(
                                "INSERT INTO user_access_scopes (organization_id, user_id, site_id, location_id, created_at) "
                                "VALUES (:oid, :uid, :sid, NULL, :cat)"
                            ),
                            {"oid": oid, "uid": uid_int, "sid": sid, "cat": now},
                        )
                        u_sids.add(sid)
                elif key in locs_map:
                    lid, _ = locs_map[key]
                    if lid not in u_lids:
                        conn.execute(
                            sa.text(
                                "INSERT INTO user_access_scopes (organization_id, user_id, site_id, location_id, created_at) "
                                "VALUES (:oid, :uid, NULL, :lid, :cat)"
                            ),
                            {"oid": oid, "uid": uid_int, "lid": lid, "cat": now},
                        )
                        u_lids.add(lid)
                else:
                    unresolved.append(clean)

            if unresolved:
                if not bool(cur_review):
                    conn.execute(
                        sa.text("UPDATE users SET site_access_review_required = :flag WHERE id = :uid"),
                        {"flag": True, "uid": uid_int},
                    )
                if has_audit and not bool(cur_review):
                    conn.execute(
                        sa.text(
                            "INSERT INTO audit_log (organization_id, at, user_name, action, entity, entity_id, before_state, after_state, detail) "
                            "VALUES (:oid, :at, :uname, :act, :ent, :eid, :bstate, :astate, :det)"
                        ),
                        {
                            "oid": oid,
                            "at": now,
                            "uname": "System Migration",
                            "act": "site_access_review_required",
                            "ent": "user",
                            "eid": uid_int,
                            "bstate": "",
                            "astate": "site_access_review_required=true",
                            "det": f"Unresolved legacy location(s) retained for admin review: {', '.join(unresolved)}",
                        },
                    )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "user_access_scopes" in existing_tables:
        if conn.dialect.name == "postgresql":
            conn.execute(sa.text('DROP POLICY IF EXISTS tenant_isolation_policy ON "user_access_scopes"'))
            conn.execute(sa.text('ALTER TABLE "user_access_scopes" DISABLE ROW LEVEL SECURITY'))
        conn.execute(sa.text("DROP INDEX IF EXISTS uq_user_access_scopes_user_loc"))
        conn.execute(sa.text("DROP INDEX IF EXISTS uq_user_access_scopes_user_site"))
        op.drop_table("user_access_scopes")

    if "users" in existing_tables:
        user_cols = {c["name"] for c in inspector.get_columns("users")}
        if "site_access_review_required" in user_cols:
            with op.batch_alter_table("users") as batch_op:
                batch_op.drop_column("site_access_review_required")
