"""编辑手工录入的单笔流水，保留原流水号、批次及审核事件。"""

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .access import JournalAccess
from .account_schemas import ManualLineEdit, ManualLineEdited
from .journal import STAGE_TODO
from .manual_lines import (
    KIND_MANUAL_CREATE,
    MANUAL_PARSER_VERSION,
    MANUAL_SOURCE_REF,
    PROVIDER_MANUAL,
    STATUS_PARSED,
    ManualLineRejectedError,
    _today,
)
from .models import (
    FinanceCashAccount,
    FinanceCashCategory,
    FinanceCashImport,
    FinanceCashLine,
    FinanceCashLineEvent,
    FinanceCashLineOccurrence,
    FinanceCashLineState,
    FinanceCashRawFile,
)
from .month_guard import guard_months
from .service import CashflowService


def _manual_origin(
    session: Session, line: FinanceCashLine
) -> tuple[FinanceCashLineOccurrence, FinanceCashRawFile]:
    occurrences = session.scalars(
        select(FinanceCashLineOccurrence).filter_by(line_uid=line.line_uid)
    ).all()
    raw = session.get(FinanceCashRawFile, line.first_raw_file_id)
    batch = session.get(FinanceCashImport, line.first_import_id)
    created = session.scalar(
        select(FinanceCashLineEvent.id).filter_by(line_uid=line.line_uid, kind=KIND_MANUAL_CREATE)
    )
    if (
        not raw
        or not batch
        or batch.voided_at
        or batch.status != STATUS_PARSED
        or raw.provider != PROVIDER_MANUAL
        or raw.account_keys != [line.account_key]
        or raw.status != STATUS_PARSED
        or raw.parser_version != MANUAL_PARSER_VERSION
        or line.parser_version != MANUAL_PARSER_VERSION
        or line.source_ref != MANUAL_SOURCE_REF
        or created is None
        or len(occurrences) != 1
        or occurrences[0].raw_file_id != raw.file_id
        or occurrences[0].import_id != raw.import_id
        or raw.import_id != batch.import_id
        or line.last_import_id != batch.import_id
        or line.last_raw_file_id != raw.file_id
    ):
        raise ManualLineRejectedError("只能编辑有效的手工流水", status_code=409)
    return occurrences[0], raw


def _snapshot(line: FinanceCashLine, state: FinanceCashLineState) -> dict:
    return dict(
        account_key=line.account_key,
        currency_code=line.currency_code,
        business_date=line.business_date.isoformat(),
        amount=format(line.amount, ".2f"),
        description=line.description,
        memo=line.memo,
        counterparty_name=line.counterparty_name,
        manual_description=state.manual_description,
        manual_memo=state.manual_memo,
        category_code=state.manual_category,
        version=state.version,
        file_row_order=line.file_row_order,
    )


def edit_manual_line(
    session: Session, access: JournalAccess, uid: str, body: ManualLineEdit, request_id: str | None
) -> ManualLineEdited:
    access.check_accounts(body.account_key)
    source = session.scalar(select(FinanceCashLine.account_key).filter_by(line_uid=uid))
    if not source:
        raise ManualLineRejectedError("流水不存在", status_code=404)
    access.check_accounts(source)
    # 两笔相反方向的更正也按相同顺序拿账户锁，随后才锁流水并复核归属。
    accounts = {
        row.account_key: row
        for row in session.scalars(
            select(FinanceCashAccount)
            .where(FinanceCashAccount.account_key.in_({source, body.account_key}))
            .order_by(FinanceCashAccount.account_key)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    account = accounts.get(body.account_key)
    line = session.get(FinanceCashLine, uid, with_for_update=True, populate_existing=True)
    if not account or source not in accounts or not line or line.voided_at:
        raise ManualLineRejectedError("流水不存在", status_code=404)
    if line.account_key != source:
        raise ManualLineRejectedError("流水账户已变化，请刷新后重试", status_code=409)
    seen = session.scalar(
        select(FinanceCashLineEvent).filter_by(idempotency_key=body.idempotency_key)
    )
    submitted = body.model_dump(mode="json", exclude={"idempotency_key"})
    if body.currency_code is None:
        submitted.pop("currency_code")  # 保持旧版同账户请求重试兼容。
    if seen:
        if (
            seen.kind != "manual_edit"
            or seen.line_uid != uid
            or seen.actor != access.user_id
            or seen.payload.get("submitted") != submitted
        ):
            raise ManualLineRejectedError("重复请求不一致", status_code=409)
        access.check_accounts(seen.payload["before"].get("account_key", source))
        return ManualLineEdited(
            line_uid=uid, version=seen.payload["after"]["version"], replayed=True
        )
    guard_months(session, [(source, line.business_date), (body.account_key, body.business_date)])
    occurrence, raw = _manual_origin(session, line)
    moving = source != body.account_key
    if (
        not accounts[source].is_active
        or not account.is_active
        or accounts[source].currency_code != line.currency_code
        or (account.provider == PROVIDER_MANUAL and account.currency_code != "CNY")
        or (
            (moving or body.currency_code is not None)
            and body.currency_code != account.currency_code
        )
        or body.business_date > _today()
    ):
        raise ManualLineRejectedError("请检查账户、币种和日期")
    if not body.description.strip():
        raise ManualLineRejectedError("请填写摘要")
    service = CashflowService(session)
    state = service._state_for_update(uid)
    if (
        state.version != body.expected_version
        or state.stage != STAGE_TODO
        or state.parts
        or state.refs
        or state.manual_pair
        or state.exclude_amount is not None
        or state.manual_amount_cny is not None
    ):
        raise ManualLineRejectedError("流水状态已变更或不可编辑", status_code=409)
    # 自动配对、清单剔除仅在读取时计算，必须包含范围外的配对方。仅返回通用拒绝信息。
    result, _, _ = service._compute()
    item = next((row for row in result.lines if row.source.line_uid == uid), None)
    if (
        not item
        or item.pair_id
        or item.list_excluded_cny
        or item.auto_exclude_reason
        or item.category_code == "X01"
    ):
        raise ManualLineRejectedError("该流水不可编辑", status_code=409)
    if state.manual_category != body.category_code:
        access.check_event("set_category")
        if body.category_code is not None:
            category = session.get(FinanceCashCategory, body.category_code)
            if not category or category.is_exclude:
                raise ManualLineRejectedError("类别不可用")
    before = _snapshot(line, state)
    for field in ("description", "memo"):
        override = "manual_" + field
        current = getattr(state, override)
        value = getattr(body, field).strip()
        if value != (current if current is not None else getattr(line, field)):
            access.check_event("set_text")
            setattr(line, field, value)
            setattr(state, override, None)
    if moving or line.business_date != body.business_date:
        last = session.scalar(
            select(func.max(FinanceCashLine.file_row_order)).filter_by(
                account_key=body.account_key, business_date=body.business_date
            )
        )
        occurrence.file_row_order = line.file_row_order = (last or 0) + 1
        line.business_date = body.business_date
        line.source_time_raw = body.business_date.isoformat()
    if moving:
        # 手工虚拟原件只对应本笔流水，归属和流水必须在同一事务更新。
        raw.account_keys = [account.account_key]
        line.account_key = account.account_key
        line.currency_code = account.currency_code
    line.amount = body.amount if body.direction == "in" else -body.amount
    line.counterparty_name = body.counterparty_name.strip()
    state.manual_category = body.category_code
    if before == _snapshot(line, state):
        raise ManualLineRejectedError("没有修改内容")
    state.version += 1
    state.updated_at = datetime.now(UTC)
    session.add(
        FinanceCashLineEvent(
            line_uid=uid,
            kind="manual_edit",
            actor=access.user_id,
            reason=body.reason.strip(),
            request_id=request_id,
            idempotency_key=body.idempotency_key,
            payload=dict(before=before, after=_snapshot(line, state), submitted=submitted),
        )
    )
    version = state.version
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        # 不同账户可以并行提交，事件幂等键仍是全局唯一。
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != (
            "uq_evt_finance_cash_line_reviews_idempotency"
        ):
            raise
        raise ManualLineRejectedError("重复请求不一致", status_code=409) from exc
    return ManualLineEdited(line_uid=uid, version=version)
