"""Resolve journal actors from immutable history while the caller holds the line lock."""

from itertools import groupby

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode
from app.modules.finance_cashflow import journal as j
from app.modules.finance_cashflow.models import (
    FinanceCashImport,
    FinanceCashLine,
    FinanceCashLineEvent,
    FinanceCashLineOccurrence,
)
from app.modules.iam.phase1_plan import digest

CORRECT = "review1_correction"
REVERT = "review1_correction_revert"
CORRECTIONS = {CORRECT, REVERT}
AUDIT_TYPE = "journal511_correction"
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


def event_digest(e: FinanceCashLineEvent) -> str:
    return digest(
        [
            e.line_uid,
            str(e.id),
            e.actor,
            e.kind,
            e.payload,
            e.request_id,
            e.idempotency_key,
            e.reason,
            e.created_at.timestamp(),
        ]
    )


def replay(uploaders, events, receipts=None):
    if not uploaders or any(not x or not x.isdecimal() for x in uploaders):
        _unverified()
    corrected = None
    original = None
    handlers = set(uploaders)
    first = None
    for _, group in groupby(events, key=lambda event: event.created_at):
        block = list(group)
        # UUIDs are random. Never use them to order conflicting review transitions.
        transitions = [
            e for e in block if e.kind in CORRECTIONS | REVIEWS | _CLEAR | {j.KIND_REVIEW2_UNDO}
        ]
        # A transaction may share now() across creation, edits and one review.
        # All contributors are checked regardless of their order in this block.
        if len(transitions) > 1:
            _unverified()
        for event in block:
            if event.kind not in _INTERNAL and (not event.actor or not event.actor.isdecimal()):
                _unverified()
            if event.kind in CORRECTIONS:
                if not receipts or event_digest(event) not in receipts:
                    _unverified()
                if event.kind == CORRECT:
                    if (
                        corrected
                        or not first
                        or first.actor not in uploaders
                        or event.payload.get("prior") != str(first.id)
                    ):
                        _unverified()
                    original = first
                    first = None
                    corrected = event
                else:
                    if (
                        not corrected
                        or not original
                        or first
                        or event.payload.get("undo") != str(corrected.id)
                        or event.request_id != corrected.request_id
                    ):
                        _unverified()
                    first = original
                    original = None
            elif event.kind in _EDITS:
                handlers.add(event.actor)
            elif event.kind == j.KIND_REVIEW1_PASS:
                first = event
            elif event.kind in _CLEAR:
                first = None
            elif event.kind not in REVIEWS | _INTERNAL | {j.KIND_REVIEW2_UNDO}:
                _unverified()
    return handlers, first


def validate_review(
    actor: str, kind: str, uploaders: set[str], events: list[FinanceCashLineEvent], receipts=None
) -> None:
    if kind not in REVIEWS:
        return
    if not actor.isdecimal():
        _unverified()
    handlers, prior = replay(uploaders, events, receipts)
    first = prior.actor if prior else None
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


def verified_uploaders(session: Session, batches):
    # The upload endpoint stores principal.user_id verbatim. Service labels,
    # aliases and padded decimal IDs are not evidence of a human principal.
    ids = {row.uploader for row in batches}
    if not ids or any(
        not v or not v.isascii() or not v.isdecimal() or v.startswith("0") or len(v) > 19
        for v in ids
    ):
        _unverified()
    known = set(
        session.scalars(
            text("select id::text from app_users where id::text=any(:ids)"), {"ids": sorted(ids)}
        )
    )
    if known != ids:
        _unverified()
    return ids


def evidence(session: Session, line: FinanceCashLine, *, supplement=None):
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
    if any(not row.uploader or not row.uploader.isdecimal() for row in batches):
        from types import SimpleNamespace

        from .supplement import resolve

        handler = resolve(session, line, batches, supplement)
        if not handler:
            _unverified()
        batches = [SimpleNamespace(uploader=handler)]
    return verified_uploaders(session, batches), events


def receipts_for(session, events):
    receipts = set()
    for event in events:
        if event.kind not in CORRECTIONS:
            continue
        # A kind string or a fabricated payload alone never authorizes a transition.
        proof = session.scalar(
            text(
                "select after_json -> 'members' ->> :member from iam_audit_events "
                "where target_type=:scope and target_key=:batch and event_type=:action "
                "and actor_user_id=:actor"
            ),
            dict(
                member=str(event.id),
                scope=AUDIT_TYPE,
                batch=event.request_id,
                action="journal511." + event.kind,
                actor=int(event.actor) if event.actor and event.actor.isdecimal() else -1,
            ),
        )
        if proof:
            receipts.add(proof)
    return receipts


def check_review(session: Session, line: FinanceCashLine, actor: str, kind: str) -> None:
    if kind not in REVIEWS:
        return
    uploaders, events = evidence(session, line)
    validate_review(actor, kind, uploaders, events, receipts_for(session, events))
