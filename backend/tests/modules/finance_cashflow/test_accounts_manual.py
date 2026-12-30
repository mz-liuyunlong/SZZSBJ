"""账户管理、手工录入、招商银行 PDF。数据库部分只走隔离测试库，没配就跳过；全部合成数据。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.finance_cashflow import journal as J
from app.modules.finance_cashflow.account_schemas import (
    CashAccountCreate,
    CashAccountUpdate,
    ManualLineCreate,
)
from app.modules.finance_cashflow.accounts import (
    AccountAdminService,
    AccountRejectedError,
    clean_identity,
    ensure_cash_account,
)
from app.modules.finance_cashflow.manual_lines import (
    KIND_MANUAL_CREATE,
    ManualLineRejectedError,
    accumulate,
    apply_running_balances,
    create_manual_line,
)
from app.modules.finance_cashflow.models import (
    FinanceCashAccount,
    FinanceCashImport,
    FinanceCashLine,
    FinanceCashLineEvent,
)
from app.modules.finance_cashflow.parsing import detector, readers
from app.modules.finance_cashflow.parsing.model import RejectFile
from app.modules.finance_cashflow.parsing.parsers import cmb
from app.modules.finance_cashflow.parsing.pipeline import parse_file
from app.modules.finance_cashflow.parsing.seed import Seed, SeedAccount, cmb_key
from app.modules.finance_cashflow.schemas import CashflowLineEventRequest
from app.modules.finance_cashflow.service import CashflowService

CMB_NO = "6200123456780042"  # 合成账号
CMB_PAGES = [
    [
        "1/2",
        "招商银行交易流水",
        "Transaction Statement of China Merchants Bank",
        "2026-10-01 -- 2026-10-31",
        "户  名：某某",
        "账号：6200********0042",
        "记账日期 货币 交易金额 联机余额 交易摘要 对手信息",
        "Date Currency Transaction",
        "Amount Balance Transaction Type Counter Party",
        "2026-10-02 CNY 1,000.00 1,000.00 汇入汇款 甲公司",
        "2026-10-03 CNY -12.50 987.50 账户管理费 个人账户管理费收入",
        "2026-10-05 CNY 0.30 987.80 账户结息 应付利息-应付个人活期存款利",
        "息(自动计提)",
    ],
    [
        "—————————",
        "温馨提示：",
        "1.交易流水验真：说明文字",
        "2/2",
        "记账日期 货币 交易金额 联机余额 交易摘要 对手信息",
        "2026-10-05 CNY -987.80 0.00 转账汇款 乙 某",
        "2026-10-06 USD 5.00 5.00 汇入汇款 丙公司",
    ],
]


def cmb_seed(with_usd: bool = True) -> Seed:
    accounts = [
        SeedAccount(
            "CMB_CNY", "招行人民币", "甲", "CNY", "对私", "cmb", "0042", {"account_no": CMB_NO}
        )
    ]
    if with_usd:
        accounts.append(
            SeedAccount(
                "CMB_USD", "招行美元", "甲", "USD", "对私", "cmb", "0042", {"account_no": CMB_NO}
            )
        )
    return Seed(accounts)


# ------------------------------------------------------------ 纯函数


def test_cmb_key_keeps_first_and_last_four():
    assert cmb_key("6200 1234 5678 0042") == "62000042"
    assert cmb_key("1234") == ""


def test_cmb_rows_join_wrapped_counterparty_and_skip_notice():
    rows = cmb.rows_of(SimpleNamespace(pdf_pages=CMB_PAGES))
    assert [r[0] for r in rows] == [
        "2026-10-02",
        "2026-10-03",
        "2026-10-05",
        "2026-10-05",
        "2026-10-06",
    ]
    assert rows[2][5] == "应付利息-应付个人活期存款利息(自动计提)"
    assert rows[3][5] == "乙 某"


def test_cmb_pdf_parses_routes_currency_and_checks_balance(monkeypatch):
    monkeypatch.setattr(readers, "read_pdf_lines", lambda content: CMB_PAGES)
    parsed = parse_file(b"%PDF-1.7 synthetic", cmb_seed())
    assert parsed.provider == "cmb"
    assert parsed.declared_range == ("2026-10-01", "2026-10-31")
    assert parsed.balance_chain_ok is True
    assert [line.account_key for line in parsed.lines].count("CMB_USD") == 1
    cny = [line for line in parsed.lines if line.account_key == "CMB_CNY"]
    assert [line.amount for line in cny] == [
        Decimal("1000"),
        Decimal("-12.5"),
        Decimal("0.3"),
        Decimal("-987.8"),
    ]
    assert len({line.line_uid for line in parsed.lines}) == 5


def test_cmb_pdf_rejects_unknown_account_or_currency(monkeypatch):
    monkeypatch.setattr(readers, "read_pdf_lines", lambda content: CMB_PAGES)
    with pytest.raises(RejectFile, match="没登记"):
        parse_file(b"%PDF-1.7", Seed([]))
    with pytest.raises(RejectFile, match="USD"):
        parse_file(b"%PDF-1.7", cmb_seed(with_usd=False))


def test_other_pdf_is_rejected(monkeypatch):
    monkeypatch.setattr(readers, "read_pdf_lines", lambda content: [["某某银行回单"]])
    with pytest.raises(RejectFile, match="只接招商银行"):
        detector.detect(b"%PDF-1.7", cmb_seed())


def test_clean_identity_per_provider():
    assert clean_identity("boc", "USD", {"inquiry_account": "1234-5678", "x": "y"}) == {
        "inquiry_account": "12345678",
        "currency": "USD",
    }
    assert clean_identity("cmb", "CNY", {"account_no": CMB_NO}) == {"account_no": CMB_NO}
    assert clean_identity("manual", "CNY", {"account_no": "1"}) == {}
    assert clean_identity("pingpong", "USD", {"user_no": "77", "main": True}) == {
        "user_no": "77",
        "main": True,
    }
    with pytest.raises(AccountRejectedError):
        clean_identity("pingpong", "USD", {"user_no": "77"})
    with pytest.raises(AccountRejectedError):
        clean_identity("payoneer", "USD", {"feature": "other"})
    with pytest.raises(AccountRejectedError):
        clean_identity("shenzhen_rural_bank", "CNY", {"account_no": "123"})


def test_accumulate_running_balance_ignores_excluded_part():
    row = SimpleNamespace
    rows = [
        row(line_uid="b", account_key="CASH", business_date=date(2026, 10, 2), file_row_order=1,
            created_at=None, amount=Decimal("-30"), exclude_amount=Decimal("30")),
        row(line_uid="a", account_key="CASH", business_date=date(2026, 10, 1), file_row_order=1,
            created_at=None, amount=Decimal("100"), exclude_amount=None),
        row(line_uid="c", account_key="CASH", business_date=date(2026, 10, 2), file_row_order=2,
            created_at=None, amount=Decimal("-20"), exclude_amount=Decimal("5")),
    ]  # fmt: skip
    assert accumulate(rows) == {"a": Decimal("100"), "b": Decimal("100"), "c": Decimal("85")}


def test_manual_line_payload_validation():
    base = dict(
        account_key="CASH", business_date=date(2026, 10, 1), direction="out", description="x"
    )
    with pytest.raises(ValidationError):
        ManualLineCreate(**base, amount=Decimal("0"))
    with pytest.raises(ValidationError):
        ManualLineCreate(**base, amount=Decimal("1.234"))
    with pytest.raises(ValidationError):
        ManualLineCreate(**{**base, "direction": "both"}, amount=Decimal("1"))


# ------------------------------------------------------------ 数据库


@pytest.fixture
def session() -> Iterator[Session]:
    try:
        settings = Settings()  # type: ignore[call-arg]
        url = get_test_database_url(settings)
    except (SettingsError, ValidationError):
        pytest.skip("isolated PostgreSQL test database is not configured")
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint") as db:
            yield db
        transaction.rollback()
    engine.dispose()


@pytest.fixture
def service(session: Session, tmp_path: Path) -> CashflowService:
    settings = Settings()  # type: ignore[call-arg]
    settings.media_storage_root = tmp_path
    return CashflowService(session, settings)


def new_cash(session: Session) -> str:
    created = AccountAdminService(session).create(
        CashAccountCreate(
            display_name="现金", entity="甲", currency_code="CNY", kind="现金", provider="manual"
        )
    )
    return created.account_key


def manual(session: Session, key: str, amount: str, direction: str, day: date, **extra):
    return create_manual_line(
        session,
        ManualLineCreate(
            account_key=key,
            business_date=day,
            direction=direction,  # type: ignore[arg-type]
            amount=Decimal(amount),
            description=extra.pop("description", "录入"),
            **extra,
        ),
        actor="admin",
        request_id="r",
    )


def lines_of(service: CashflowService, key: str):
    items = service.list_lines(
        account_key=key, from_date=None, to_date=None, page=1, page_size=500
    ).items
    apply_running_balances(service.session, items)  # 接口层同样这么填
    return items


def test_cash_account_manual_lines_balance_review_and_exclude(service, session):
    key = new_cash(session)
    assert key == "MANUAL_CNY"
    day = date(2026, 10, 1)
    manual(session, key, "1000", "in", day, description="期初余额")
    paid = manual(session, key, "50", "out", day + timedelta(days=1), category_code="G01")
    fee = manual(session, key, "8.50", "out", day + timedelta(days=1), description="手续费",
                 category_code="F01")  # fmt: skip
    rows = {row.line_uid: row for row in lines_of(service, key)}
    assert len(rows) == 3
    assert rows[fee.line_uid].balance_after == Decimal("941.5")
    assert (rows[paid.line_uid].category_code, rows[paid.line_uid].category_source) == (
        "G01",
        "人工",
    )
    assert rows[fee.line_uid].category_code == "F01"
    assert rows[fee.line_uid].source_ref == "手工"

    passed = service.post_event(
        paid.line_uid,
        CashflowLineEventRequest(kind=J.KIND_REVIEW1_PASS, expected_version=0),
        actor="admin",
        request_id="r",
    )
    assert passed.stage == J.STAGE_OK1
    service.post_event(
        fee.line_uid,
        CashflowLineEventRequest(kind=J.KIND_EXCLUDE, reason="录错了", expected_version=0),
        actor="admin",
        request_id="r",
    )
    rows = {row.line_uid: row for row in lines_of(service, key)}
    assert rows[fee.line_uid].balance_after == Decimal("950")
    kinds = session.scalars(
        select(FinanceCashLineEvent.kind).where(FinanceCashLineEvent.line_uid == fee.line_uid)
    ).all()
    assert sorted(kinds) == sorted([KIND_MANUAL_CREATE, J.KIND_EXCLUDE])
    account = next(a for a in service.list_accounts() if a.account_key == key)
    assert (account.line_count, account.last_file_name) == (3, "手工录入")


def test_manual_line_on_bank_account_has_no_running_balance(service, session):
    created = AccountAdminService(session).create(
        CashAccountCreate(
            display_name="招行",
            entity="甲",
            currency_code="CNY",
            kind="对私",
            provider="cmb",
            identity={"account_no": CMB_NO},
        )
    )
    assert (created.account_key, created.account_no_last4) == ("CMB_CNY_0042", "0042")
    assert created.identity_fields == ["account_no"]
    # 修改弹窗要看得出现在填的是哪个号：只给位数和尾号，不给完整账号
    assert list(created.identity_tails) == ["account_no"]
    assert created.identity_tails["account_no"].endswith("尾号 0042")
    assert CMB_NO not in created.model_dump_json()
    made = manual(session, created.account_key, "15", "out", date(2026, 10, 3), description="年费")
    row = lines_of(service, created.account_key)[0]
    assert (row.line_uid, row.balance_after, row.amount) == (made.line_uid, None, Decimal("-15"))

    assert row.manual_entry
    _edit_bank(session, row)
    updated = lines_of(service, created.account_key)[0]
    assert (updated.line_uid, updated.amount, updated.balance_after) == (
        made.line_uid,
        Decimal("-25.15"),
        None,
    )
    assert updated.counterparty_name == "测试收款方"
    assert updated.category_code == "F01"


def _edit_bank(session, row):
    from app.core.auth import Principal
    from app.modules.finance_cashflow.access import PAGE, PREFIX, JournalAccess
    from app.modules.finance_cashflow.account_schemas import ManualLineEdit
    from app.modules.finance_cashflow.manual_edit import edit_manual_line

    keys = frozenset({PAGE, PREFIX + "manual-entry", PREFIX + "edit-category"})
    access = JournalAccess(Principal("101", keys), frozenset({row.account_key}))
    body = ManualLineEdit(
        account_key=row.account_key,
        business_date=row.business_date,
        direction="out",
        amount=Decimal("25.15"),
        description=row.description or "合成",
        counterparty_name="测试收款方",
        category_code="F01",
        expected_version=row.version,
        reason="核对凭证",
        idempotency_key="bank-edit-1",
    )
    return edit_manual_line(session, access, row.line_uid, body, "test-edit")


def test_manual_line_rejections_and_idempotency(service, session):
    key = new_cash(session)
    first = manual(session, key, "10", "out", date(2026, 10, 1), idempotency_key="k1")
    again = manual(session, key, "10", "out", date(2026, 10, 1), idempotency_key="k1")
    assert (again.line_uid, again.replayed) == (first.line_uid, True)
    assert len(lines_of(service, key)) == 1
    with pytest.raises(ManualLineRejectedError, match="晚于今天"):
        manual(session, key, "1", "out", date.today() + timedelta(days=2))
    with pytest.raises(ManualLineRejectedError, match="类别"):
        manual(session, key, "1", "out", date(2026, 10, 1), category_code="ZZZ")
    before = len(lines_of(service, key))
    with pytest.raises(ManualLineRejectedError, match="X01"):
        manual(session, key, "1", "out", date(2026, 10, 1), category_code="X01")
    assert len(lines_of(service, key)) == before
    with pytest.raises(ManualLineRejectedError) as missing:
        manual(session, "NOPE", "1", "out", date(2026, 10, 1))
    assert missing.value.status_code == 404
    AccountAdminService(session).update(key, CashAccountUpdate(is_active=False))
    with pytest.raises(ManualLineRejectedError, match="停用"):
        manual(session, key, "1", "out", date(2026, 10, 1))


def test_void_manual_batch_removes_unreviewed_line(service, session):
    key = new_cash(session)
    made = manual(session, key, "10", "out", date(2026, 10, 1))
    batch = session.scalars(
        select(FinanceCashImport).order_by(FinanceCashImport.created_at.desc())
    ).first()
    service.void_import(batch.import_id, reason="录重了", actor="admin")
    assert all(row.line_uid != made.line_uid for row in lines_of(service, key))


def test_account_admin_conflicts_and_locked_fields(service, session):
    admin = AccountAdminService(session)
    first = admin.create(
        CashAccountCreate(
            display_name="中行",
            entity="甲",
            currency_code="CNY",
            kind="对公",
            provider="boc",
            identity={"inquiry_account": "99887766"},
        )
    )
    with pytest.raises(AccountRejectedError) as dup:
        admin.create(
            CashAccountCreate(
                display_name="中行2",
                entity="甲",
                currency_code="CNY",
                kind="对公",
                provider="boc",
                identity={"inquiry_account": "99887766"},
            )
        )
    assert dup.value.status_code == 409
    usd = admin.create(
        CashAccountCreate(
            display_name="中行美元",
            entity="甲",
            currency_code="USD",
            kind="对公",
            provider="boc",
            identity={"inquiry_account": "99887766"},
        )
    )
    stored = session.get(FinanceCashAccount, usd.account_key)
    assert stored.identity_hint == {"inquiry_account": "99887766", "currency": "USD"}
    renamed = admin.update(first.account_key, CashAccountUpdate(display_name="中行人民币"))
    assert renamed.display_name == "中行人民币"
    cash = new_cash(session)
    manual(session, cash, "1", "in", date(2026, 10, 1))
    with pytest.raises(AccountRejectedError, match="已经有流水"):
        admin.update(cash, CashAccountUpdate(currency_code="USD"))
    listed = {row.account_key: row for row in admin.list_accounts()}
    assert listed[cash].line_count == 1
    assert "99887766" not in repr(listed[first.account_key])


def test_imported_cmb_lines_land_on_the_new_account(service, session, monkeypatch):
    admin = AccountAdminService(session)
    for currency in ("CNY", "USD"):
        admin.create(
            CashAccountCreate(
                display_name=f"招行{currency}",
                entity="甲",
                currency_code=currency,
                kind="对私",
                provider="cmb",
                identity={"account_no": CMB_NO},
            )
        )
    monkeypatch.setattr(readers, "read_pdf_lines", lambda content: CMB_PAGES)
    result = service.upload(
        import_id=None,
        file_name="cmb.pdf",
        content=b"%PDF-1.7 synthetic",
        actor="a",
        request_id="r",
    )
    assert result.file.status == "parsed", result.file.reject_reason
    assert sorted(result.file.account_keys) == ["CMB_CNY_0042", "CMB_USD_0042"]
    rows = lines_of(service, "CMB_CNY_0042")
    assert len(rows) == 4
    assert not any(row.manual_entry for row in rows)
    with pytest.raises(ManualLineRejectedError, match="只能编辑"):
        _edit_bank(session, rows[0])
    assert lines_of(service, "CMB_CNY_0042")[0].amount == rows[0].amount


def test_ensure_cash_account_is_repeatable_and_keeps_a_stopped_one(session: Session) -> None:
    assert ensure_cash_account(session, apply=False) == "would_create"
    assert (
        session.scalars(
            select(FinanceCashAccount).where(FinanceCashAccount.display_name == "现金")
        ).first()
        is None
    )
    assert ensure_cash_account(session, apply=True) == "created"
    assert ensure_cash_account(session, apply=True) == "exists"
    rows = session.scalars(
        select(FinanceCashAccount).where(FinanceCashAccount.display_name == "现金")
    ).all()
    assert len(rows) == 1
    cash = rows[0]
    assert (cash.provider, cash.currency_code, cash.account_no_last4, cash.identity_hint) == (
        "manual",
        "CNY",
        "",
        {},
    )
    cash.is_active = False
    session.flush()
    assert ensure_cash_account(session, apply=True) == "exists"
    assert session.get(FinanceCashAccount, cash.account_key).is_active is False


def _usd_bank(admin: AccountAdminService) -> str:
    return admin.create(
        CashAccountCreate(
            display_name="美元户",
            entity="甲",
            currency_code="USD",
            kind="对公",
            provider="boc",
            identity={"inquiry_account": "11223344"},
        )
    ).account_key


def test_only_cash_accounts_are_limited_to_rmb(session: Session) -> None:
    # 接口已经建不出非人民币的手工账户；这里直接写库，确认录入这一关也拦得住旧数据。
    session.add(
        FinanceCashAccount(
            account_key="OLD_MANUAL_USD",
            display_name="旧美元现金",
            entity="甲",
            currency_code="USD",
            kind="现金",
            provider="manual",
        )
    )
    session.flush()
    with pytest.raises(ManualLineRejectedError, match="现金账户只记人民币"):
        manual(session, "OLD_MANUAL_USD", "10", "in", date(2026, 10, 1))
    created = manual(
        session, _usd_bank(AccountAdminService(session)), "10", "out", date(2026, 10, 1)
    )
    line = session.get(FinanceCashLine, created.line_uid)
    assert line is not None
    assert (line.currency_code, line.amount) == ("USD", Decimal("-10.0000"))


@pytest.mark.parametrize("currency", ["USD", "CNH"])
def test_manual_account_must_be_cny_on_create_and_update(session: Session, currency: str) -> None:
    admin = AccountAdminService(session)
    with pytest.raises(AccountRejectedError, match="手工账户只记人民币"):
        admin.create(
            CashAccountCreate(
                display_name="手工",
                entity="甲",
                currency_code=currency,
                kind="现金",
                provider="manual",
            )
        )
    cash = admin.create(
        CashAccountCreate(
            display_name="手工",
            entity="甲",
            currency_code="CNY",
            kind="现金",
            provider="manual",
        )
    ).account_key
    with pytest.raises(AccountRejectedError, match="手工账户只记人民币"):
        admin.update(cash, CashAccountUpdate(currency_code=currency))


def test_switching_a_usd_account_to_manual_is_rejected(session: Session) -> None:
    admin = AccountAdminService(session)
    with pytest.raises(AccountRejectedError, match="手工账户只记人民币"):
        admin.update(_usd_bank(admin), CashAccountUpdate(provider="manual", identity={}))


def test_manual_self_review_requires_each_action(service, session):
    from app.core.api import ApiError
    from app.core.auth import Principal
    from app.modules.finance_cashflow.access import PAGE, PREFIX, JournalAccess
    from app.modules.finance_cashflow.schemas import CashflowLineEventRequest
    from app.modules.iam.rbac_repository import RbacRepository
    from tests.modules.finance_cashflow.synth import journal_users

    journal_users(session, 101)
    key = new_cash(session)
    assert RbacRepository(session).registered_cash_accounts({key, "absent"}) == {key}

    def login(uid, action):
        service.access = JournalAccess(
            Principal(uid, frozenset({PAGE, PREFIX + action})), frozenset({key})
        )
        service.access.check_accounts(key)

    login("101", "manual-entry")
    created = create_manual_line(
        session,
        ManualLineCreate(
            account_key=key,
            business_date=date(2026, 10, 1),
            direction="out",
            amount=Decimal("8.50"),
            description="合成费用",
            category_code="G01",
            idempotency_key="entry-rbac-test",
        ),
        actor="101",
        request_id="create",
    )

    def apply(uid, action, kind, version, **payload):
        login(uid, action)
        service.access.check_event(kind)
        return service.post_event(
            created.line_uid,
            CashflowLineEventRequest(
                kind=kind,
                payload=payload,
                expected_version=version,
                idempotency_key=f"test-{uid}-{kind}",
            ),
            actor=uid,
            request_id="review",
        )

    assert apply("101", "edit-text", "set_text", 0, memo="合成备注").version == 1
    with pytest.raises(ApiError):
        apply("101", "edit-text", "review1_pass", 1)
    assert apply("101", "review1", "review1_pass", 1).version == 2
    with pytest.raises(ApiError):
        apply("101", "review1", "review2_pass", 2)
    assert apply("101", "review2", "review2_pass", 2).stage == "ok2"


@pytest.mark.parametrize("self_review", [False, True])
def test_live_role_sessions_and_month_close(service, session, monkeypatch, self_review):
    from uuid import uuid4

    from fastapi.testclient import TestClient
    from sqlalchemy import text
    from sqlalchemy.orm import sessionmaker

    from app.main import create_app
    from app.modules.finance_cashflow.access import PAGE, PREFIX
    from app.modules.iam.security import hash_password

    key = new_cash(session)
    factory = sessionmaker(bind=session.connection(), join_transaction_mode="create_savepoint")
    monkeypatch.setattr("app.modules.iam.service.get_session_factory", lambda: factory)
    from functools import cache

    monkeypatch.setattr("app.db.session.get_session_factory", cache(lambda: factory))
    password = uuid4().hex
    digest = hash_password(password)
    roles = {}
    for n, ops in enumerate([[], ["manual-entry", "edit-text"], ["review1"], ["review2"]]):
        role = roles[n] = uuid4()
        args = dict(uid=9182300 + n, role=role, name=f"journal_test_{n}", digest=digest, key=key)
        for statement in [
            "insert into app_users (id,username,password_hash,is_active,is_super_admin,"
            "display_name,created_at,updated_at) values (:uid,:name,:digest,1,0,:name,now(),now())",
            "insert into app_roles (id,role_key,name,is_system,created_at,updated_at,"
            "version) values (:role,:name,:name,0,now(),now(),1)",
            "insert into app_user_roles(user_id,role_id,created_at) values(:uid,:role,now())",
            "insert into app_role_data_scopes(role_id,scope_type,scope_value,created_at) "
            "values(:role,'cash_account',:key,now())",
        ]:
            session.execute(text(statement), args)
        for perm in [PAGE, *[PREFIX + op for op in ops]]:
            session.execute(
                text(
                    "insert into app_role_permissions(role_id,permission_key,created_at) "
                    "values(:role,:perm,now())"
                ),
                dict(role=role, perm=perm),
            )

    with TestClient(create_app()) as client:
        auth = []
        for n in roles:
            login = client.post(
                "/api/auth/login", json={"username": f"journal_test_{n}", "password": password}
            )
            assert login.status_code == 200, login.text
            auth.append({"Authorization": "Bearer " + login.json()["data"]["access_token"]})
        base = "/api/finance/cashflow"
        manual = base + "/manual-lines"
        body = dict(
            account_key=key,
            business_date="2025-02-03",
            direction="in",
            amount="5.10",
            description="合成",
            category_code="G01",
        )
        assert client.post(manual, json=body, headers=auth[0]).status_code == 403
        result = client.post(manual, json=body, headers=auth[1])
        assert result.status_code == 201, result.text
        uid = result.json()["data"]["line_uid"]

        url = f"{manual}/{uid}"
        change = dict(
            body,
            reason="更正",
            expected_version=0,
            idempotency_key=uuid4().hex,
            amount="6.10",
            category_code="F01",
        )
        assert client.patch(url, json=change, headers=auth[0]).status_code == 403
        assert client.patch(url, json=change, headers=auth[1]).status_code == 403

        def send(n, kind, version, **payload):
            return client.post(
                f"{base}/lines/{uid}/events",
                headers=auth[n],
                json=dict(
                    kind=kind,
                    expected_version=version,
                    idempotency_key=uuid4().hex,
                    payload=payload,
                ),
            )

        assert send(1, "set_text", 0, memo="备注").status_code == 200
        for level, reviewer in [(1, 2), (2, 3)]:
            kind = f"review{level}_pass"
            assert send(1, kind, level).status_code == 403
            if self_review:
                session.execute(
                    text(
                        "insert into app_role_permissions(role_id,permission_key,created_at) "
                        "values(:role,:perm,now())"
                    ),
                    dict(role=roles[1], perm=PREFIX + f"review{level}"),
                )
                reviewer = 1
            assert send(reviewer, kind, level).status_code == 200
        assert client.get(base + "/lines", headers=auth[0]).json()["data"]["items"][0][
            "month_closed"
        ]
        assert (
            client.patch(url, json={**change, "expected_version": 3}, headers=auth[1]).status_code
            == 409
        )
        assert send(1, "set_text", 3, memo="禁止").status_code == 409
        assert client.post(manual, json=body, headers=auth[1]).status_code == 409
        body["business_date"] = "2025-03-03"
        assert client.post(manual, json=body, headers=auth[1]).status_code == 201
        other = next(
            row
            for row in client.get(base + "/lines", headers=auth[1]).json()["data"]["items"]
            if row["line_uid"] != uid
        )
        assert other["manual_entry"]
        url = f"{manual}/{other['line_uid']}"
        change.update(category_code="G01", direction="out", description="修正后的摘要")
        assert client.patch(url, json=change, headers=auth[1]).status_code == 409
        change.update(business_date="2025-03-05")
        edited = client.patch(url, json=change, headers=auth[1])
        assert edited.status_code == 200, edited.text
        assert edited.json()["data"]["version"] == 1
        assert client.patch(url, json=change, headers=auth[1]).json()["data"]["replayed"]
        change["idempotency_key"] = uuid4().hex
        assert client.patch(url, json=change, headers=auth[1]).status_code == 409
        rows = client.get(base + "/lines", headers=auth[1]).json()["data"]["items"]
        assert len(rows) == 2
        changed = next(row for row in rows if row["line_uid"] != uid)
        assert Decimal(changed["balance_after"]) == Decimal("-1")
        assert changed["description"] == "修正后的摘要"
        event = session.scalar(select(FinanceCashLineEvent).filter_by(kind="manual_edit"))
        assert event.reason == "更正"
        assert event.payload["before"]["amount"] == "5.10"
        assert event.payload["after"]["amount"] == "-6.10"
        # An explicit user denial overrides the same session's inherited grant.
        session.execute(
            text(
                "insert into app_user_data_scope_denials(user_id,scope_type) "
                "values(9182300,'cash_account')"
            )
        )
        assert client.get(base + "/lines", headers=auth[0]).status_code == 403
        session.execute(
            text(
                "delete from app_user_data_scope_denials "
                "where user_id=9182300 and scope_type='cash_account'"
            )
        )
        assert client.get(base + "/lines", headers=auth[0]).status_code == 200
        for n in roles:
            session.execute(
                text("delete from app_role_permissions where role_id=:role"), dict(role=roles[n])
            )
            assert client.get(base + "/lines", headers=auth[n]).status_code == 403


def test_month_guard_uses_business_month_not_review_timestamp(service, session):
    from app.modules.finance_cashflow.manual_lines import _today
    from app.modules.finance_cashflow.month_guard import closed_months

    key = new_cash(session)
    today = _today()
    past = date(2025, 1, 1)
    assert not closed_months(session, {key})
    previous = manual(session, key, "2", "in", past)
    current = manual(session, key, "3", "in", today)
    other = manual(session, key, "4", "in", past)
    for row in (previous, current):
        service._state_for_update(row.line_uid).stage = "ok2"
    session.flush()
    assert not closed_months(session, {key})
    state = service._state_for_update(other.line_uid)
    state.stage = "rej2"
    session.flush()
    assert not closed_months(session, {key})
    state.stage = "ok2"
    session.flush()
    assert closed_months(session, {key}) == {(key, past)}


def _move_edit(session, uid, target, currency, *, keys, version=0, request="move", amount="9.75"):
    from app.core.auth import Principal
    from app.modules.finance_cashflow.access import PAGE, PREFIX, JournalAccess
    from app.modules.finance_cashflow.account_schemas import ManualLineEdit
    from app.modules.finance_cashflow.manual_edit import edit_manual_line

    access = JournalAccess(
        Principal("101", frozenset({PAGE, PREFIX + "manual-entry"})), frozenset(keys)
    )
    body = ManualLineEdit(
        account_key=target,
        currency_code=currency,
        business_date=date(2025, 3, 2),
        amount=Decimal(amount),
        direction="in",
        description="录入",
        expected_version=version,
        idempotency_key=request,
        reason="核对原凭证",
    )
    return edit_manual_line(session, access, uid, body, "test-request")


def test_manual_move_across_currencies_and_back(service, session):
    from app.modules.finance_cashflow.models import FinanceCashLineOccurrence, FinanceCashRawFile

    cash = new_cash(session)
    bank = _usd_bank(AccountAdminService(session))
    keys = {cash, bank}
    day = date(2025, 3, 2)
    uid = manual(session, cash, "20", "in", day).line_uid
    later = manual(session, cash, "6", "in", day).line_uid
    manual(session, bank, "1", "in", day)
    assert lines_of(service, cash)[0].balance_after == Decimal("26")
    result = _move_edit(session, uid, bank, "USD", keys=keys)
    assert result.line_uid == uid and result.version == 1
    assert _move_edit(session, uid, bank, "USD", keys=keys).replayed
    cash_rows = lines_of(service, cash)
    assert [(r.line_uid, r.balance_after) for r in cash_rows] == [(later, Decimal("6"))]
    moved = lines_of(service, bank)[0]
    assert (moved.line_uid, moved.currency_code, moved.amount, moved.balance_after) == (
        uid,
        "USD",
        Decimal("9.75"),
        None,
    )
    occurrence = session.scalar(select(FinanceCashLineOccurrence).filter_by(line_uid=uid))
    raw = session.get(FinanceCashRawFile, occurrence.raw_file_id)
    assert raw.account_keys == [bank]
    assert occurrence.file_row_order == moved.file_row_order == 2
    audit = session.scalars(
        select(FinanceCashLineEvent).filter_by(line_uid=uid, kind="manual_edit")
    ).one()
    assert audit.payload["before"]["account_key"] == cash
    assert audit.payload["before"]["currency_code"] == "CNY"
    assert audit.payload["after"]["currency_code"] == "USD"
    assert audit.payload["after"]["account_key"] == bank
    with pytest.raises(ManualLineRejectedError, match="状态"):
        _move_edit(session, uid, cash, "CNY", keys=keys, request="stale")
    session.rollback()
    _move_edit(session, uid, cash, "CNY", keys=keys, version=1, request="return", amount="20")
    assert lines_of(service, cash)[0].balance_after == Decimal("26")
    assert len(lines_of(service, bank)) == 1
    assert raw.account_keys == [cash]


def test_manual_move_requires_both_grants_currency_and_open_month(service, session):
    from app.core.api import ApiError

    cash = new_cash(session)
    bank = _usd_bank(AccountAdminService(session))
    uid = manual(session, cash, "20", "in", date(2025, 2, 1)).line_uid
    for keys in [{cash}, {bank}]:
        with pytest.raises(ApiError) as caught:
            _move_edit(session, uid, bank, "USD", keys=keys)
        assert caught.value.status_code == 403
        session.rollback()
    for code in [None, "CNY"]:
        with pytest.raises(ManualLineRejectedError, match="币种"):
            _move_edit(session, uid, bank, code, keys={cash, bank})
        session.rollback()
    closed = manual(session, bank, "10", "in", date(2025, 3, 2))
    service._state_for_update(closed.line_uid).stage = "ok2"
    session.commit()
    with pytest.raises(ApiError) as caught:
        _move_edit(session, uid, bank, "USD", keys={cash, bank})
    assert caught.value.code == "CASHFLOW_MONTH_CLOSED"
    session.rollback()
    assert lines_of(service, cash)[0].line_uid == uid
    assert not session.scalar(select(FinanceCashLineEvent).filter_by(kind="manual_edit"))


def test_manual_move_same_currency_and_inactive_target(service, session):
    cash = new_cash(session)
    bank = (
        AccountAdminService(session)
        .create(
            CashAccountCreate(
                display_name="人民币银行",
                entity="甲",
                currency_code="CNY",
                kind="对公",
                provider="boc",
                identity={"inquiry_account": "21123344"},
            )
        )
        .account_key
    )
    uid = manual(session, cash, "9.75", "in", date(2025, 3, 2)).line_uid
    target = session.get(FinanceCashAccount, bank)
    target.is_active = False
    session.commit()
    with pytest.raises(ManualLineRejectedError, match="账户"):
        _move_edit(session, uid, bank, "CNY", keys={cash, bank})
    session.rollback()
    target.is_active = True
    session.commit()
    _move_edit(session, uid, bank, "CNY", keys={cash, bank})
    assert not lines_of(service, cash)
    assert lines_of(service, bank)[0].amount == Decimal("9.75")
