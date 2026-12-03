"""Read and append manual versions, independently of score snapshots."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy import and_, func, select, text, tuple_
from sqlalchemy.orm import Session

from .models import NewProductPerformanceRemark as Remark
from .remark_schemas import PerformanceRemarkRead

Key = tuple[str, str, str]


def _key(row: Remark) -> Key:
    return row.source_account_ref, row.store_id, row.item_id


def view(row: Remark | None) -> PerformanceRemarkRead:
    if row is None:
        return PerformanceRemarkRead()
    return PerformanceRemarkRead(remark=row.remark, version=row.version, updated_at=row.created_at)


def latest_page(db: Session, keys: list[Key]) -> dict[Key, Remark]:
    wanted = sorted(set(keys))
    if not wanted:
        return {}
    if len(wanted) > 200:
        raise ValueError("performance remark page exceeds 200 identities")
    # Max revision per exact identity; one query per visible page, not per item.
    latest = (
        select(
            Remark.source_account_ref,
            Remark.store_id,
            Remark.item_id,
            func.max(Remark.version).label("version"),
        )
        .where(tuple_(Remark.source_account_ref, Remark.store_id, Remark.item_id).in_(wanted))
        .group_by(Remark.source_account_ref, Remark.store_id, Remark.item_id)
        .subquery()
    )
    rows = db.scalars(
        select(Remark).join(
            latest,
            and_(
                Remark.source_account_ref == latest.c.source_account_ref,
                Remark.store_id == latest.c.store_id,
                Remark.item_id == latest.c.item_id,
                Remark.version == latest.c.version,
            ),
        )
    ).all()
    return {_key(row): row for row in rows}


def lock_identity(db: Session, key: Key) -> None:
    # Serialize even the first version, for which no row exists to lock.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": "NP_PERFORMANCE_REMARK_V1:" + json.dumps(key, ensure_ascii=False)},
    )


def append_revision(
    db: Session, key: Key, previous: PerformanceRemarkRead, value: str, actor: str, request_id: str
) -> Remark:
    row = Remark(
        source_account_ref=key[0],
        store_id=key[1],
        item_id=key[2],
        version=previous.version + 1,
        remark=value,
        before_remark=previous.remark,
        actor_id=actor,
        request_id=request_id,
        created_at=datetime.now(UTC),
    )
    db.add(row)
    return row
