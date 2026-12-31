"""SQL predicates shared by the approval list, counts, and detail read model."""

from __future__ import annotations

STEP = """exists (select 1 from app_approval_step_decisions d
    where d.approval_id=a.id and d.reviewer_id=:actor)"""
ASSIGNED = f"""((:is_admin or (a.applicant_id<>:actor and (
    (a.approval_type='wfs_case_abandon' and :wfs_reviewer)
    or (a.approval_type='new_product_evaluation_review' and :np_reviewer)
    or (a.approval_type='arr05_reason' and :arr05_reviewer)))) and not {STEP})"""
CAN_REVIEW = f"(a.status='submitted' and {ASSIGNED})"
PENDING = f"""(a.status in ('submitted','info_required') and
    (:view_all or (a.status='submitted' and {ASSIGNED})))"""


def history(decision: str) -> str:
    # An intermediate reviewer keeps their own decision even if the final step differs.
    if decision not in ("approved", "rejected"):
        raise ValueError(decision)
    return f"""((a.status='{decision}' and (:view_all or a.reviewed_by=:actor))
        or (not :view_all and exists (select 1 from app_approval_step_decisions d
            where d.approval_id=a.id and d.reviewer_id=:actor and d.decision='{decision}')))"""


FORMAL = {
    "my_submissions": "a.applicant_id=:actor",
    "pending": PENDING,
    "approved": history("approved"),
    "rejected": history("rejected"),
}
DETAIL = f"""(:view_all or a.applicant_id=:actor or {CAN_REVIEW}
    or (a.status in ('approved','rejected') and a.reviewed_by=:actor) or {STEP})"""
LEGACY_SCOPE = """c.source_account_ref=any(:accounts) and c.is_deleted=false
    and c.source_kind='legacy_mirror' and not exists (
        select 1 from app_approval_requests a where a.approval_type='wfs_case_abandon'
        and a.business_ref=c.id::text and a.source_account_ref=c.source_account_ref)"""
CASE_PENDING = "(c.status='archive_pending' and c.archive_review_status='pending')"
CASE_ASSIGNED = "(:is_admin or (:wfs_reviewer and c.archive_requested_by is distinct from :actor))"
CASE_COMPLETED = """(c.archive_review_status in ('approved','rejected')
    and c.archive_review_note like '[当前审批]%')"""
LEGACY = {
    "my_submissions": f"c.archive_requested_by=:actor and ({CASE_PENDING} or {CASE_COMPLETED})",
    "pending": f"{CASE_PENDING} and (:view_all or {CASE_ASSIGNED})",
    **{
        status: f"""{CASE_COMPLETED} and c.archive_review_status='{status}'
            and (:view_all or c.archive_reviewed_by=:actor)"""
        for status in ("approved", "rejected")
    },
}


def params(accounts, actor, is_admin, np_may_review, wfs_may_review, view_all, arr05_reviewer):
    return {
        "accounts": list(accounts),
        "actor": actor,
        "is_admin": is_admin,
        "view_all": is_admin or view_all,
        "np_reviewer": np_may_review,
        "wfs_reviewer": wfs_may_review,
        "arr05_reviewer": arr05_reviewer,
    }
