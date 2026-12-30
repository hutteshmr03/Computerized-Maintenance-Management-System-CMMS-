"""Organization-scoped ID-referenced user plant/location access helpers."""
from __future__ import annotations

from typing import Any
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models as m


MAX_USER_SCOPES = 100


def invalidate_scope_cache(db: Session) -> None:
    """Clear per-session cached user access scopes after mutations."""
    db.info.pop("_user_scope_cache", None)


def _empty_scope_info() -> dict[str, Any]:
    return {
        "site_ids": set(),
        "location_ids": set(),
        "ordered_site_ids": [],
        "locations": [],
        "inactive_plants": [],
    }


def load_user_scopes_map(db: Session, user_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Batch-load UserAccessScope rows for multiple users (zero N+1 queries)."""
    clean_ids = sorted({int(uid) for uid in user_ids if uid is not None})
    result: dict[int, dict[str, Any]] = {uid: _empty_scope_info() for uid in clean_ids}
    if not clean_ids:
        return result

    scopes = db.scalars(
        select(m.UserAccessScope)
        .where(m.UserAccessScope.user_id.in_(clean_ids))
        .order_by(m.UserAccessScope.id.asc())
    ).all()
    if not scopes:
        return result

    site_ids_needed = {int(sc.site_id) for sc in scopes if sc.site_id is not None}
    loc_ids_needed = {int(sc.location_id) for sc in scopes if sc.location_id is not None}

    sites_by_id: dict[int, m.Site] = (
        {int(s.id): s for s in db.scalars(select(m.Site).where(m.Site.id.in_(site_ids_needed))).all()}
        if site_ids_needed
        else {}
    )
    locs_by_id: dict[int, m.Location] = (
        {int(l.id): l for l in db.scalars(select(m.Location).where(m.Location.id.in_(loc_ids_needed))).all()}
        if loc_ids_needed
        else {}
    )
    loc_site_ids = {int(l.site_id) for l in locs_by_id.values() if l.site_id is not None} - set(sites_by_id.keys())
    if loc_site_ids:
        for s in db.scalars(select(m.Site).where(m.Site.id.in_(loc_site_ids))).all():
            sites_by_id[int(s.id)] = s

    for sc in scopes:
        entry = result.setdefault(int(sc.user_id), _empty_scope_info())
        if sc.site_id is not None:
            sid = int(sc.site_id)
            site_obj = sites_by_id.get(sid)
            if site_obj is None:
                continue
            entry["site_ids"].add(sid)
            if sid not in entry["ordered_site_ids"]:
                entry["ordered_site_ids"].append(sid)
            if site_obj.name not in entry["locations"]:
                entry["locations"].append(site_obj.name)
            if not bool(site_obj.is_active) and site_obj.name not in entry["inactive_plants"]:
                entry["inactive_plants"].append(site_obj.name)
        elif sc.location_id is not None:
            lid = int(sc.location_id)
            loc_obj = locs_by_id.get(lid)
            if loc_obj is None:
                continue
            entry["location_ids"].add(lid)
            if loc_obj.name not in entry["locations"]:
                entry["locations"].append(loc_obj.name)
            if loc_obj.site_id is not None:
                linked_site = sites_by_id.get(int(loc_obj.site_id))
                if linked_site is not None and not bool(linked_site.is_active):
                    if loc_obj.name not in entry["inactive_plants"]:
                        entry["inactive_plants"].append(loc_obj.name)

    return result


def get_user_scope_info(db: Session, user_id: int) -> dict[str, Any]:
    """Return cached-within-session scope info for a single user (at most one query per request)."""
    cache = db.info.setdefault("_user_scope_cache", {})
    uid = int(user_id)
    if uid not in cache:
        cache[uid] = load_user_scopes_map(db, [uid]).get(uid, _empty_scope_info())
    return cache[uid]


def resolve_user_scope_targets(
    db: Session,
    target_org_id: int,
    *,
    raw_locations: Any = None,
    raw_site_ids: Any = None,
    existing_site_ids: set[int] | None = None,
    existing_location_ids: set[int] | None = None,
) -> list[tuple[str, int, str]]:
    """
    Validate and resolve plant/location assignments within target_org_id using exact casefolded match.
    Returns ordered deduplicated list of ('site'|'location', id, current_name).
    """
    existing_sids = set(existing_site_ids or set())
    existing_lids = set(existing_location_ids or set())

    org_sites = db.scalars(select(m.Site).where(m.Site.organization_id == target_org_id).order_by(m.Site.id)).all()
    org_locs = db.scalars(select(m.Location).where(m.Location.organization_id == target_org_id).order_by(m.Location.id)).all()

    site_by_id: dict[int, m.Site] = {int(s.id): s for s in org_sites}
    site_by_key: dict[str, m.Site] = {}
    for s in org_sites:
        key = (s.name or "").strip().casefold()
        if key:
            site_by_key.setdefault(key, s)

    loc_by_key: dict[str, m.Location] = {}
    for loc in org_locs:
        key = (loc.name or "").strip().casefold()
        if key:
            loc_by_key.setdefault(key, loc)

    resolved: list[tuple[str, int, str]] = []
    seen_targets: set[tuple[str, int]] = set()

    if raw_locations is not None:
        if not isinstance(raw_locations, list):
            raise HTTPException(422, "Assigned locations must be a list of plant/location names.")
        if len(raw_locations) > 1000:
            raise HTTPException(422, f"At most {MAX_USER_SCOPES} plant/location assignments are allowed.")

        deduped_names: list[tuple[str, str]] = []
        seen_keys: set[str] = set()
        for item in raw_locations:
            if type(item) is not str:
                raise HTTPException(422, "Each assigned location must be a string.")
            clean = item.strip()
            if not clean:
                raise HTTPException(422, "Assigned location name cannot be empty.")
            key = clean.casefold()
            if key not in seen_keys:
                seen_keys.add(key)
                deduped_names.append((key, clean))

        if len(deduped_names) > MAX_USER_SCOPES:
            raise HTTPException(422, f"At most {MAX_USER_SCOPES} plant/location assignments are allowed.")

        unknown_names: list[str] = []
        for key, clean in deduped_names:
            site_obj = site_by_key.get(key)
            if site_obj is not None:
                if not bool(site_obj.is_active) and int(site_obj.id) not in existing_sids:
                    raise HTTPException(422, f"Plant '{site_obj.name}' is inactive.")
                target_key = ("site", int(site_obj.id))
                if target_key not in seen_targets:
                    seen_targets.add(target_key)
                    resolved.append(("site", int(site_obj.id), site_obj.name))
                continue

            loc_obj = loc_by_key.get(key)
            if loc_obj is not None:
                linked_site = site_by_id.get(int(loc_obj.site_id)) if loc_obj.site_id is not None else None
                if (
                    linked_site is not None
                    and not bool(linked_site.is_active)
                    and int(loc_obj.id) not in existing_lids
                    and int(linked_site.id) not in existing_sids
                ):
                    raise HTTPException(422, f"Plant '{loc_obj.name}' is inactive.")
                # If Location happens to be an exact name mirror of a Site, store canonical site_id
                if linked_site is not None and (linked_site.name or "").strip().casefold() == key:
                    target_key = ("site", int(linked_site.id))
                    if target_key not in seen_targets:
                        seen_targets.add(target_key)
                        resolved.append(("site", int(linked_site.id), linked_site.name))
                else:
                    target_key = ("location", int(loc_obj.id))
                    if target_key not in seen_targets:
                        seen_targets.add(target_key)
                        resolved.append(("location", int(loc_obj.id), loc_obj.name))
                continue

            unknown_names.append(clean)

        if unknown_names:
            raise HTTPException(
                422,
                f"Unknown plant/location name(s) for this organization: {', '.join(unknown_names)}.",
            )

    if raw_site_ids is not None:
        if not isinstance(raw_site_ids, list):
            raise HTTPException(422, "site_ids must be a list of positive integers.")
        deduped_sids: list[int] = []
        seen_sids: set[int] = set()
        for raw_sid in raw_site_ids:
            if type(raw_sid) is not int or raw_sid <= 0:
                raise HTTPException(422, "Each site_id must be a positive integer.")
            if raw_sid not in seen_sids:
                seen_sids.add(raw_sid)
                deduped_sids.append(raw_sid)
        if len(deduped_sids) > MAX_USER_SCOPES:
            raise HTTPException(422, f"At most {MAX_USER_SCOPES} plant/location assignments are allowed.")

        unknown_sids: list[str] = []
        for sid in deduped_sids:
            site_obj = site_by_id.get(sid)
            if site_obj is None:
                unknown_sids.append(str(sid))
                continue
            if not bool(site_obj.is_active) and sid not in existing_sids:
                raise HTTPException(422, f"Plant '{site_obj.name}' is inactive.")
            target_key = ("site", sid)
            if target_key not in seen_targets:
                seen_targets.add(target_key)
                resolved.append(("site", sid, site_obj.name))
        if unknown_sids:
            raise HTTPException(422, f"Unknown site_id(s) for this organization: {', '.join(unknown_sids)}.")

    if len(resolved) > MAX_USER_SCOPES:
        raise HTTPException(422, f"At most {MAX_USER_SCOPES} plant/location assignments are allowed.")

    return resolved


def set_user_access_scopes(
    db: Session,
    target_user: m.User,
    resolved_targets: list[tuple[str, int, str]],
    *,
    clear_review_required: bool = True,
) -> tuple[list[str], list[str], list[str]]:
    """
    Replace a user's user_access_scopes rows inside the current transaction.
    Returns (old_names, added_names, removed_names).
    """
    old_info = load_user_scopes_map(db, [int(target_user.id)]).get(int(target_user.id), _empty_scope_info())
    old_names = list(old_info["locations"])
    new_names = [nm for _, _, nm in resolved_targets]

    old_set = set(old_names)
    new_set = set(new_names)
    added = [nm for nm in new_names if nm not in old_set]
    removed = [nm for nm in old_names if nm not in new_set]

    db.query(m.UserAccessScope).filter(m.UserAccessScope.user_id == target_user.id).delete(synchronize_session=False)
    db.flush()

    org_id = int(target_user.organization_id or 1)
    for kind, obj_id, _ in resolved_targets:
        db.add(
            m.UserAccessScope(
                organization_id=org_id,
                user_id=target_user.id,
                site_id=obj_id if kind == "site" else None,
                location_id=obj_id if kind == "location" else None,
            )
        )

    if clear_review_required and getattr(target_user, "site_access_review_required", False):
        target_user.site_access_review_required = False

    db.flush()
    invalidate_scope_cache(db)
    return old_names, added, removed
