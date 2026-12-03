"""Manual note application service: scoped identity, optimistic lock, append-only audit."""

from __future__ import annotations

from app.core.api import ApiError

from . import remark_repository as repository
from .remark_schemas import PerformanceRemarkRead, PerformanceRemarkWrite
from .service import NewProductService


def attach_page(db, data, accounts):
    keys = []
    for row in data["items"]:
        listing = row["listing"]
        key = (listing["source_account_ref"], listing["store_id"], listing["item_id"])
        if key[0] not in accounts:
            raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
        keys.append(key)
    current = repository.latest_page(db, keys)
    for row, key in zip(data["items"], keys, strict=True):
        row["performance_remark"] = repository.view(current.get(key)).model_dump(mode="json")
    return data


def save(
    db, source, accounts, payload: PerformanceRemarkWrite, actor: str, request_id: str
) -> PerformanceRemarkRead:
    key = payload.source_account_ref, payload.store_id, payload.item_id
    if key[0] not in accounts:
        raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
    # Match the performance page's sample-tag and exact listing boundary.
    NewProductService(db, read_session=source)._listing(accounts, *key)
    try:
        repository.lock_identity(db, key)
        previous = repository.view(repository.latest_page(db, [key]).get(key))
        if previous.version != payload.expected_version:
            raise ApiError(
                code="NP_REMARK_VERSION_CONFLICT",
                status_code=409,
                message="备注已被其他人修改，请刷新列表后重新编辑",
            )
        if previous.remark == payload.remark:
            db.commit()
            return previous
        row = repository.append_revision(db, key, previous, payload.remark, actor, request_id)
        result = repository.view(row)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
