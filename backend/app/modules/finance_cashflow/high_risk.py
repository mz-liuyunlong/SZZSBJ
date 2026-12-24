"""No journal approval receipt exists yet. Do not infer approval from a role."""

from app.core.api import ApiError, ErrorCode

RESTRICTED = frozenset({"review1_undo", "review2_undo", "exclude", "unexclude", "void-import"})


def require_approval(kind: str) -> None:
    if kind in RESTRICTED:
        raise ApiError(
            code=ErrorCode.FORBIDDEN,
            status_code=403,
            message="此操作需独立审批和回退保障，暂未开放",
        )
