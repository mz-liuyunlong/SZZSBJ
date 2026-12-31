"""Clearance is single-step. Only the recorded reviewer owns decision history."""

from sqlalchemy import text

from app.core.api import ApiError, ErrorCode
from app.modules.listing_rule_config.clearance_workflow import ACTOR, PREFIX

SOURCE = """biz_clearance_applications a
    LEFT JOIN app_approval_requests cr ON cr.id=a.approval_id
    AND cr.source_account_ref=a.source_account_ref AND cr.approval_type='clearance_request'"""

PENDING = """a.status='pending' AND cr.status='submitted'
    AND (:allow_self OR a.applicant_ref<>:actor)
    AND NOT (a.applicant_ref=:forced_actor AND substr(coalesce(a.note,''),1,:prefix_len)=:prefix)"""
FIELDS = f"""a.*, cr.reviewed_by, cr.reviewed_at,
    CASE WHEN :reviewer AND {PENDING} THEN true ELSE false END AS can_review"""


def condition(params, actor, reviewer, tab, view_all, admin):
    """None preserves independent clearance access. 'related' unions all workbench tabs."""
    params.update(
        actor=actor,
        reviewer=reviewer,
        allow_self=admin,
        forced_actor=ACTOR,
        prefix=PREFIX,
        prefix_len=len(PREFIX),
    )
    if tab is None:
        return "true"
    own = "a.applicant_ref=:actor"
    if tab == "my_submissions":
        return own
    full = view_all or admin
    pending = "a.status='pending'" if full else f"(:reviewer AND {PENDING})"
    approved = "a.status IN ('running','done','expired')"
    rejected = "a.status='rejected'"
    if not full:
        approved += " AND cr.status='approved' AND cr.reviewed_by=:actor"
        rejected += " AND cr.status='rejected' AND cr.reviewed_by=:actor"
    if tab == "related":
        return "true" if full else f"({own} OR {pending} OR ({approved}) OR ({rejected}))"
    return {"approved": approved, "rejected": rejected, "pending": pending}.get(tab, "false")


def detail_row(session, app_id, accounts, actor, reviewer, view_all, approval_admin):
    params = {"id": app_id, "accounts": list(accounts)}
    where = condition(params, actor, reviewer, "related", view_all, approval_admin)
    row = (
        session.execute(
            text(f"""SELECT {FIELDS} FROM {SOURCE}
            WHERE a.id=:id AND a.source_account_ref=ANY(:accounts) AND {where}"""),
            params,
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
    return dict(row)
