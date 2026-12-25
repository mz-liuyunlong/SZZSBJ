"""Check the additional authority implied by resetting a reviewed line."""

from app.core.api import ApiError, ErrorCode

from .access import JournalAccess


def authorize_reset(access: JournalAccess, stage: str) -> None:
    required = {"ok1": ("review1-undo",), "ok2": ("review2-undo", "review1-undo")}
    if not all(access.allowed(action) for action in required.get(stage, ())):
        raise ApiError(
            code=ErrorCode.FORBIDDEN, status_code=403, message="修改会退审，需要对应的撤审权限"
        )
