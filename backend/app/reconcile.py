"""Safe, dry-run-by-default historical data reconciliation utilities (SOPs and Custom Roles)."""
from __future__ import annotations

import argparse
from datetime import timedelta
import json
import sys
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import models as m
from .db import SessionLocal, utcnow

_SOP_AUTHOR_ACTIONS = frozenset({"create_sop", "sop_revise"})
_SOP_EDITOR_ACTIONS = frozenset({"sop_edit", "sop_update", "edit_sop", "sop_draft_edit"})
_SOP_SIGNER_ONLY_ACTIONS = frozenset({
    "sop_approve",
    "sop_reject",
    "sop_archive",
    "sop_archive_superseded",
})


def _norm_name(value: str | None) -> str:
    return " ".join((value or "").split()).lower()


def _parse_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _resolve_org_user_by_audit(
    entry: m.AuditLog,
    org_id: int,
    users_by_id: dict[int, m.User],
    users_by_org_name: dict[tuple[int, str], list[int]],
) -> tuple[str, int | None]:
    """Resolve user strictly inside org_id using structured audit state or unique org name."""
    for raw_state in (entry.after_state, entry.before_state):
        state = _parse_json_dict(raw_state)
        for key in ("user_id", "author_id", "last_edited_by_id", "actor_id"):
            val = state.get(key)
            if type(val) is int and val in users_by_id:
                u = users_by_id[val]
                if int(getattr(u, "organization_id", 1) or 1) == org_id:
                    return ("resolved", u.id)

    norm_actor = _norm_name(entry.user_name)
    if not norm_actor or norm_actor in ("system", "system_reconcile"):
        return ("missing", None)
    matches = users_by_org_name.get((org_id, norm_actor), [])
    if len(matches) == 1:
        return ("resolved", matches[0])
    if len(matches) > 1:
        return ("ambiguous", None)
    return ("unresolved", None)


def _record_contributor_if_missing(
    db: Session,
    org_id: int,
    user_id: int,
    *,
    sop_id: int | None = None,
    revision_id: int | None = None,
) -> bool:
    if revision_id is not None:
        exists = db.scalar(
            select(m.SOPContributor.id).where(
                m.SOPContributor.revision_id == revision_id,
                m.SOPContributor.user_id == user_id,
            )
        )
        if exists is not None:
            return False
        target_sop_id = sop_id
    else:
        exists = db.scalar(
            select(m.SOPContributor.id).where(
                m.SOPContributor.sop_id == sop_id,
                m.SOPContributor.revision_id.is_(None),
                m.SOPContributor.user_id == user_id,
            )
        )
        if exists is not None:
            return False
        target_sop_id = sop_id

    try:
        with db.begin_nested():
            db.add(
                m.SOPContributor(
                    organization_id=org_id,
                    sop_id=target_sop_id,
                    revision_id=revision_id,
                    user_id=user_id,
                    first_edited_at=utcnow(),
                )
            )
            db.flush()
        return True
    except IntegrityError:
        return False


def reconcile_historical_sops(
    db: Session,
    *,
    apply: bool = False,
    organization_id: int | None = None,
    actor: m.User | None = None,
) -> dict[str, Any]:
    """Inspect SOPs/revisions for missing author or contributor history.

    Dry-run by default (apply=False). Only unambiguous, org-scoped, non-approver
    audit evidence is ever applied. Unresolved drafts are flagged with
    legacy_review_required=True and blocked from approval until reviewed.
    """
    user_stmt = select(m.User)
    if organization_id is not None:
        user_stmt = user_stmt.where(m.User.organization_id == organization_id)
    users = db.scalars(user_stmt).all()
    users_by_id: dict[int, m.User] = {int(u.id): u for u in users}
    users_by_org_name: dict[tuple[int, str], list[int]] = {}
    for u in users:
        org_key = int(getattr(u, "organization_id", 1) or 1)
        for cand in (getattr(u, "name", None), getattr(u, "full_name", None)):
            nk = _norm_name(cand)
            if nk:
                bucket = users_by_org_name.setdefault((org_key, nk), [])
                if int(u.id) not in bucket:
                    bucket.append(int(u.id))

    sop_stmt = select(m.SOPDocument).order_by(m.SOPDocument.id)
    if organization_id is not None:
        sop_stmt = sop_stmt.where(m.SOPDocument.organization_id == organization_id)
    sops = db.scalars(sop_stmt).all()

    report_items: list[dict[str, Any]] = []
    recovered_authors = 0
    recovered_contributors = 0
    flagged_unresolved = 0
    clean_count = 0

    for sop in sops:
        org_id = int(sop.organization_id or 1)
        audits = db.scalars(
            select(m.AuditLog)
            .where(
                m.AuditLog.organization_id == org_id,
                m.AuditLog.entity == "sop_document",
                m.AuditLog.entity_id == sop.id,
            )
            .order_by(m.AuditLog.at.asc(), m.AuditLog.id.asc())
        ).all()
        esigs = db.scalars(
            select(m.ElectronicSignature).where(
                m.ElectronicSignature.organization_id == org_id,
                m.ElectronicSignature.entity_type == "sop_document",
                m.ElectronicSignature.entity_id == sop.id,
            )
        ).all()
        existing_sop_contribs = set(
            db.scalars(
                select(m.SOPContributor.user_id).where(
                    m.SOPContributor.sop_id == sop.id,
                    m.SOPContributor.revision_id.is_(None),
                )
            ).all()
        )
        revs = db.scalars(
            select(m.SOPRevision)
            .where(m.SOPRevision.sop_id == sop.id, m.SOPRevision.organization_id == org_id)
            .order_by(m.SOPRevision.id.asc())
        ).all()
        versions = db.scalars(
            select(m.SOPVersion)
            .where(m.SOPVersion.sop_id == sop.id, m.SOPVersion.organization_id == org_id)
            .order_by(m.SOPVersion.id.asc())
        ).all()

        # Signer-only IDs derived strictly from approvals/rejections/signatures (never treated as editors).
        approver_only_ids = {int(es.signer_user_id) for es in esigs if es.signer_user_id}
        signer_actions_found = {
            a.action for a in audits if a.action in _SOP_SIGNER_ONLY_ACTIONS
        }

        # --- 1) Analyze main SOPDocument record ---
        created_floor = (sop.created_at - timedelta(seconds=5)) if sop.created_at else None
        updated_ceil = (sop.updated_at + timedelta(seconds=5)) if sop.updated_at else None

        author_candidates: list[int] = []
        ambiguous_reasons: list[str] = []

        if sop.author_id is None:
            for a in audits:
                if a.action not in _SOP_AUTHOR_ACTIONS:
                    continue
                if updated_ceil and a.at and a.at > updated_ceil:
                    continue
                if (len(versions) > 1 or any(x.action == "sop_revise" for x in audits)) and sop.version and f"v{sop.version}" not in (a.detail or ""):
                    continue
                status_tag, uid = _resolve_org_user_by_audit(
                    a, org_id, users_by_id, users_by_org_name
                )
                if status_tag == "resolved" and uid is not None:
                    # Must agree with recorded author_name when author_name is present;
                    # name alone without this AuditLog never resolves.
                    u_obj = users_by_id[uid]
                    if _norm_name(sop.author_name) and _norm_name(sop.author_name) != _norm_name(u_obj.name):
                        ambiguous_reasons.append("Audit actor disagrees with recorded author_name")
                        continue
                    if uid not in author_candidates:
                        author_candidates.append(uid)
                elif status_tag in ("ambiguous", "unresolved"):
                    ambiguous_reasons.append(f"Unresolvable {a.action} audit actor '{a.user_name}'")
            if len(author_candidates) > 1:
                ambiguous_reasons.append("Multiple conflicting author audit entries")
                author_candidates = []
        else:
            if int(sop.author_id) in users_by_id and int(getattr(users_by_id[int(sop.author_id)], "organization_id", 1) or 1) != org_id:
                # Preserve existing author_id if super-admin authored, unless invalid user_id
                pass

        # Identify direct SOP draft editor events (excluding window covered by working SOPRevision objects).
        rev_windows = [
            (
                (r.created_at - timedelta(seconds=1)) if r.created_at else None,
                (r.updated_at + timedelta(seconds=5)) if r.updated_at else None,
            )
            for r in revs
        ]
        editor_ids: list[int] = []
        latest_editor_id: int | None = None
        for a in audits:
            if a.action not in _SOP_EDITOR_ACTIONS:
                continue
            if created_floor and a.at and a.at < created_floor:
                continue
            if updated_ceil and a.at and a.at > updated_ceil:
                continue
            in_rev_window = any(
                (start is None or (a.at and a.at >= start)) and (end is None or (a.at and a.at <= end))
                for start, end in rev_windows
            )
            if in_rev_window and revs:
                continue
            status_tag, uid = _resolve_org_user_by_audit(
                a, org_id, users_by_id, users_by_org_name
            )
            if status_tag == "resolved" and uid is not None:
                if uid not in editor_ids:
                    editor_ids.append(uid)
                latest_editor_id = uid
            elif status_tag in ("ambiguous", "unresolved"):
                ambiguous_reasons.append(f"Unresolvable {a.action} audit actor '{a.user_name}'")

        proposed_author_id = (
            int(sop.author_id)
            if sop.author_id is not None
            else (author_candidates[0] if len(author_candidates) == 1 else None)
        )
        proposed_last_editor_id = (
            int(sop.last_edited_by_id)
            if getattr(sop, "last_edited_by_id", None) is not None
            else latest_editor_id
        )

        needed_contribs: list[int] = []
        for uid in [proposed_author_id, proposed_last_editor_id, *editor_ids]:
            if uid is not None and uid not in existing_sop_contribs and uid not in needed_contribs:
                needed_contribs.append(uid)

        # Evaluate whether an active draft remains unresolved after safe recovery.
        draft_unresolved_reasons: list[str] = list(ambiguous_reasons)
        if sop.status == "draft":
            if proposed_author_id is None:
                draft_unresolved_reasons.append(
                    "Missing author_id and no unambiguous org-scoped creation audit evidence."
                )
            elif (
                sop.created_at
                and sop.updated_at
                and (sop.updated_at - sop.created_at).total_seconds() > 5
                and proposed_last_editor_id is None
                and not editor_ids
            ):
                draft_unresolved_reasons.append(
                    "Draft modified after creation without attributable editor history."
                )
        else:
            # Never mark approved/archived/rejected SOPs as blocking drafts.
            draft_unresolved_reasons = []

        needs_flag = bool(sop.status == "draft" and draft_unresolved_reasons)
        review_note = "; ".join(dict.fromkeys(draft_unresolved_reasons))[:300]

        item_status = "clean"
        changes: list[str] = []
        if sop.author_id is None and proposed_author_id is not None:
            changes.append(f"set author_id={proposed_author_id}")
        if getattr(sop, "last_edited_by_id", None) is None and proposed_last_editor_id is not None:
            changes.append(f"set last_edited_by_id={proposed_last_editor_id}")
        if needed_contribs:
            changes.append(f"add contributors={needed_contribs}")
        if needs_flag and not bool(getattr(sop, "legacy_review_required", False)):
            changes.append("flag legacy_review_required=True")

        if needs_flag:
            item_status = "unresolved_manual_review"
            flagged_unresolved += 1
        elif changes:
            item_status = "recoverable"
        else:
            clean_count += 1

        if sop.author_id is None and proposed_author_id is not None:
            recovered_authors += 1
        recovered_contributors += len(needed_contribs)

        if apply and (changes or (needs_flag and review_note != (getattr(sop, "legacy_review_notes", "") or ""))):
            before_state = {
                "author_id": sop.author_id,
                "last_edited_by_id": getattr(sop, "last_edited_by_id", None),
                "contributor_ids": sorted(int(x) for x in existing_sop_contribs),
                "legacy_review_required": bool(getattr(sop, "legacy_review_required", False)),
            }
            if sop.author_id is None and proposed_author_id is not None:
                sop.author_id = proposed_author_id
            if getattr(sop, "last_edited_by_id", None) is None and proposed_last_editor_id is not None:
                sop.last_edited_by_id = proposed_last_editor_id
            for uid in needed_contribs:
                _record_contributor_if_missing(db, org_id, uid, sop_id=sop.id)
            if needs_flag:
                sop.legacy_review_required = True
                sop.legacy_review_notes = review_note
            after_contribs = set(existing_sop_contribs) | set(needed_contribs)
            after_state = {
                "author_id": sop.author_id,
                "last_edited_by_id": getattr(sop, "last_edited_by_id", None),
                "contributor_ids": sorted(int(x) for x in after_contribs),
                "legacy_review_required": bool(getattr(sop, "legacy_review_required", False)),
            }
            db.add(
                m.AuditLog(
                    organization_id=org_id,
                    user_name=actor.name if actor else "system_reconcile",
                    action="sop_reconcile",
                    entity="sop_document",
                    entity_id=sop.id,
                    before_state=json.dumps(before_state),
                    after_state=json.dumps(after_state),
                    detail=f"Reconciled {sop.sop_code} v{sop.version}: {', '.join(changes) or item_status}",
                )
            )

        # --- 2) Analyze any linked SOPRevision rows ---
        rev_reports: list[dict[str, Any]] = []
        for rev in revs:
            existing_rev_contribs = set(
                db.scalars(
                    select(m.SOPContributor.user_id).where(
                        m.SOPContributor.revision_id == rev.id
                    )
                ).all()
            )
            rev_floor = (rev.created_at - timedelta(seconds=1)) if rev.created_at else None
            rev_ceil = (rev.updated_at + timedelta(seconds=5)) if rev.updated_at else None
            rev_ambiguous: list[str] = []
            rev_author_cands: list[int] = []
            if rev.author_id is None:
                for a in audits:
                    if a.action != "sop_revise":
                        continue
                    if rev_floor and a.at and a.at < rev_floor:
                        continue
                    if rev_ceil and a.at and a.at > rev_ceil:
                        continue
                    st_tag, uid = _resolve_org_user_by_audit(
                        a, org_id, users_by_id, users_by_org_name
                    )
                    if st_tag == "resolved" and uid is not None:
                        u_obj = users_by_id[uid]
                        if _norm_name(rev.author_name) and _norm_name(rev.author_name) != _norm_name(u_obj.name):
                            rev_ambiguous.append("Revision audit actor disagrees with author_name")
                            continue
                        if uid not in rev_author_cands:
                            rev_author_cands.append(uid)
                    elif st_tag in ("ambiguous", "unresolved"):
                        rev_ambiguous.append(f"Unresolvable revision author '{a.user_name}'")
                if len(rev_author_cands) > 1:
                    rev_ambiguous.append("Multiple conflicting revision author entries")
                    rev_author_cands = []

            rev_editors: list[int] = []
            rev_last_editor: int | None = None
            for a in audits:
                if a.action not in _SOP_EDITOR_ACTIONS:
                    continue
                if rev_floor and a.at and a.at < rev_floor:
                    continue
                if rev_ceil and a.at and a.at > rev_ceil:
                    continue
                st_tag, uid = _resolve_org_user_by_audit(
                    a, org_id, users_by_id, users_by_org_name
                )
                if st_tag == "resolved" and uid is not None:
                    if uid not in rev_editors:
                        rev_editors.append(uid)
                    rev_last_editor = uid
                elif st_tag in ("ambiguous", "unresolved"):
                    rev_ambiguous.append(f"Unresolvable revision editor '{a.user_name}'")

            rev_prop_author = (
                int(rev.author_id)
                if rev.author_id is not None
                else (rev_author_cands[0] if len(rev_author_cands) == 1 else None)
            )
            rev_prop_last = (
                int(rev.last_edited_by_id)
                if getattr(rev, "last_edited_by_id", None) is not None
                else rev_last_editor
            )
            rev_needed_contribs: list[int] = []
            for uid in [rev_prop_author, rev_prop_last, *rev_editors]:
                if uid is not None and uid not in existing_rev_contribs and uid not in rev_needed_contribs:
                    rev_needed_contribs.append(uid)

            rev_unresolved: list[str] = list(rev_ambiguous)
            if rev.status == "draft":
                if rev_prop_author is None:
                    rev_unresolved.append("Revision draft lacks unambiguous author_id evidence.")
                elif (
                    rev.created_at
                    and rev.updated_at
                    and (rev.updated_at - rev.created_at).total_seconds() > 5
                    and rev_prop_last is None
                    and not rev_editors
                ):
                    rev_unresolved.append("Revision draft edited without attributable editor history.")
            else:
                rev_unresolved = []

            rev_needs_flag = bool(rev.status == "draft" and rev_unresolved)
            rev_note = "; ".join(dict.fromkeys(rev_unresolved))[:300]
            rev_changes: list[str] = []
            if rev.author_id is None and rev_prop_author is not None:
                rev_changes.append(f"set author_id={rev_prop_author}")
                recovered_authors += 1
            if getattr(rev, "last_edited_by_id", None) is None and rev_prop_last is not None:
                rev_changes.append(f"set last_edited_by_id={rev_prop_last}")
            if rev_needed_contribs:
                rev_changes.append(f"add contributors={rev_needed_contribs}")
                recovered_contributors += len(rev_needed_contribs)
            if rev_needs_flag and not bool(getattr(rev, "legacy_review_required", False)):
                rev_changes.append("flag legacy_review_required=True")
            if rev_needs_flag:
                flagged_unresolved += 1

            if apply and (rev_changes or (rev_needs_flag and rev_note != (getattr(rev, "legacy_review_notes", "") or ""))):
                if rev.author_id is None and rev_prop_author is not None:
                    rev.author_id = rev_prop_author
                if getattr(rev, "last_edited_by_id", None) is None and rev_prop_last is not None:
                    rev.last_edited_by_id = rev_prop_last
                for uid in rev_needed_contribs:
                    _record_contributor_if_missing(db, org_id, uid, sop_id=sop.id, revision_id=rev.id)
                if rev_needs_flag:
                    rev.legacy_review_required = True
                    rev.legacy_review_notes = rev_note
                db.add(
                    m.AuditLog(
                        organization_id=org_id,
                        user_name=actor.name if actor else "system_reconcile",
                        action="sop_reconcile",
                        entity="sop_document",
                        entity_id=sop.id,
                        detail=f"Reconciled {sop.sop_code} revision id={rev.id} v{rev.version}: {', '.join(rev_changes) or 'flagged'}",
                    )
                )

            rev_reports.append({
                "revision_id": rev.id,
                "version": rev.version,
                "status": rev.status,
                "proposed_author_id": rev_prop_author,
                "proposed_last_edited_by_id": rev_prop_last,
                "missing_contributor_ids": rev_needed_contribs,
                "unresolved": rev_needs_flag,
                "reasons": rev_unresolved,
                "changes": rev_changes,
            })

        report_items.append({
            "sop_id": sop.id,
            "sop_code": sop.sop_code,
            "organization_id": org_id,
            "status": sop.status,
            "version": sop.version,
            "classification": item_status,
            "existing_author_id": sop.author_id,
            "proposed_author_id": proposed_author_id,
            "proposed_last_edited_by_id": proposed_last_editor_id,
            "existing_contributor_ids": sorted(int(x) for x in existing_sop_contribs),
            "missing_contributor_ids": needed_contribs,
            "approver_user_ids_excluded": sorted(approver_only_ids),
            "signer_actions_observed": sorted(signer_actions_found),
            "legacy_review_required": bool(getattr(sop, "legacy_review_required", False) or needs_flag),
            "reasons": draft_unresolved_reasons,
            "changes": changes,
            "revisions": rev_reports,
        })

    if apply:
        db.flush()

    return {
        "mode": "apply" if apply else "dry_run",
        "organization_id": organization_id,
        "summary": {
            "total_sops": len(sops),
            "clean": clean_count,
            "recovered_authors": recovered_authors,
            "recovered_contributors": recovered_contributors,
            "unresolved_drafts_flagged": flagged_unresolved,
        },
        "items": report_items,
    }


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CMMS historical data reconciliation (dry-run by default)")
    parser.add_argument("--target", choices=("sops", "roles", "all"), default="sops")
    mode_grp = parser.add_mutually_exclusive_group()
    mode_grp.add_argument("--dry-run", action="store_true", help="Inspect and report without modifying DB (default)")
    mode_grp.add_argument("--apply", action="store_true", help="Apply unambiguous recoveries and flag unresolved items")
    parser.add_argument("--org-id", type=int, default=None, help="Limit reconciliation to one organization ID")
    args = parser.parse_args(argv)

    apply_changes = bool(args.apply)
    output: dict[str, Any] = {"mode": "apply" if apply_changes else "dry_run"}
    with SessionLocal() as db:
        if args.target in ("sops", "all"):
            output["sops"] = reconcile_historical_sops(
                db, apply=apply_changes, organization_id=args.org_id
            )
        if apply_changes:
            db.commit()
    print(json.dumps(output, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(_main())
