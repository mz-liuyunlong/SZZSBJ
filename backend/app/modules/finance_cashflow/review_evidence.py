"""Resolve journal actors from immutable history while the caller holds the line lock."""

from itertools import groupby

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode
from app.modules.finance_cashflow import journal as j
from app.modules.finance_cashflow.models import (
    FinanceCashImport,
    FinanceCashLine,
    FinanceCashLineEvent,
    FinanceCashLineOccurrence,
)

REVIEWS = {j.KIND_REVIEW1_PASS, j.KIND_REVIEW1_REJECT, j.KIND_REVIEW2_PASS, j.KIND_REVIEW2_REJECT}
_EDITS = {
    "manual_create",
    j.KIND_SET_CATEGORY,
    j.KIND_SET_PART_CATEGORY,
    j.KIND_SET_CNY,
    j.KIND_SPLIT,
    j.KIND_UNSPLIT,
    j.KIND_ATTACH_REF,
    j.KIND_DETACH_REF,
    j.KIND_ATTACH_PART_REF,
    j.KIND_DETACH_PART_REF,
    j.KIND_CONFIRM_FEE,
    j.KIND_PAIR,
    j.KIND_UNPAIR,
    j.KIND_EXCLUDE,
    j.KIND_UNEXCLUDE,
    j.KIND_SET_TEXT,
    j.KIND_SET_PART_TEXT,
}
_CLEAR = {j.KIND_REVIEW1_UNDO, j.KIND_REVIEW1_REJECT, j.KIND_AUTO_RESET}
_INTERNAL = {j.KIND_AUTO_ATTACH_REF, j.KIND_AUTO_RESET}


def _unverified() -> None:
    raise ApiError(
        code=ErrorCode.FORBIDDEN, status_code=403, message="流水经办或审核记录不完整，请人工核验"
    )


def validate_review(
    actor: str, kind: str, uploaders: set[str], events: list[FinanceCashLineEvent]
) -> None:
    if kind not in REVIEWS:
        return
    if not actor.isdecimal() or not uploaders or any(not x or not x.isdecimal() for x in uploaders):
        _unverified()
    handlers = set(uploaders)
    first = None
    for _, group in groupby(events, key=lambda event: event.created_at):
        block = list(group)
        # UUIDs are random. Never use them to order conflicting review transitions.
        transitions = [e for e in block if e.kind in REVIEWS | _CLEAR | {j.KIND_REVIEW2_UNDO}]
        # A transaction may share now() across creation, edits and one review.
        # All contributors are checked regardless of their order in this block.
        if len(transitions) > 1:
            _unverified()
        for event in block:
            if event.kind not in _INTERNAL and (not event.actor or not event.actor.isdecimal()):
                _unverified()
            if event.kind in _EDITS:
                handlers.add(event.actor)
            elif event.kind == j.KIND_REVIEW1_PASS:
                first = event.actor
            elif event.kind in _CLEAR:
                first = None
            elif event.kind not in REVIEWS | _INTERNAL | {j.KIND_REVIEW2_UNDO}:
                _unverified()
    if actor in handlers:
        raise ApiError(
            code=ErrorCode.FORBIDDEN, status_code=403, message="经办人不能审核本人经办的流水"
        )
    if kind in {j.KIND_REVIEW2_PASS, j.KIND_REVIEW2_REJECT}:
        if not first or first in handlers:
            _unverified()
        if actor == first:
            raise ApiError(
                code=ErrorCode.FORBIDDEN, status_code=403, message="初审人不能终审同一笔流水"
            )


def check_review(session: Session, line: FinanceCashLine, actor: str, kind: str) -> None:
    if kind not in REVIEWS:
        return
    imports = set(
        session.scalars(
            select(FinanceCashLineOccurrence.import_id)
            .join(
                FinanceCashImport,
                FinanceCashImport.import_id == FinanceCashLineOccurrence.import_id,
            )
            .where(
                FinanceCashLineOccurrence.line_uid == line.line_uid,
                FinanceCashImport.voided_at.is_(None),
            )
        )
    )
    imports.update((line.first_import_id, line.last_import_id))
    batches = session.execute(
        select(FinanceCashImport.import_id, FinanceCashImport.uploader).where(
            FinanceCashImport.import_id.in_(imports)
        )
    ).all()
    if len(batches) != len(imports):
        _unverified()
    events = list(
        session.scalars(
            select(FinanceCashLineEvent)
            .where(FinanceCashLineEvent.line_uid == line.line_uid)
            .order_by(FinanceCashLineEvent.created_at)
        )
    )
    validate_review(actor, kind, {row.uploader for row in batches}, events)
