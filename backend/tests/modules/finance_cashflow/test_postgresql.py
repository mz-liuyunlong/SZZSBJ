"""数据库部分：只走 APP_ENV=test + TEST_DATABASE_URL 的隔离库；没配就跳过。全部合成数据。"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from psycopg import sql
from pydantic import ValidationError
from sqlalchemy import create_engine, func, inspect, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings, SettingsError, get_settings, get_test_database_url
from app.modules.finance_cashflow import journal as J
from app.modules.finance_cashflow.deploy_load import DeployFileError, load_deploy_data
from app.modules.finance_cashflow.models import (
    FinanceCashAccount,
    FinanceCashAlertClosure,
    FinanceCashApproval,
    FinanceCashCategory,
    FinanceCashClassifyRule,
    FinanceCashExclusion,
    FinanceCashImport,
    FinanceCashLine,
    FinanceCashLineEvent,
    FinanceCashRawFile,
)
from app.modules.finance_cashflow.parsing import PARSER_VERSION
from app.modules.finance_cashflow.schemas import (
    CashflowAlertCloseRequest,
    CashflowAlertReopenRequest,
    CashflowLineEventRequest,
    CashflowPairEventRequest,
)
from app.modules.finance_cashflow.service import (
    AlertClosureError,
    CashflowService,
    ImportHasReviewedLinesError,
    ImportVoidedError,
    LineNotFoundError,
    StorageNotConfiguredError,
)
from app.modules.fx_rates.models import LingxingFxRate
from app.modules.product_management.models import ProductPricingRuleVersion
from tests.modules.finance_cashflow import synth as S
from tests.modules.finance_cashflow.test_parsing import boc_rows, eleven_account_files

FINANCE_REVISION = "20261104_0072_finance_cashflow"
CURRENT_HEAD_REVISION = ScriptDirectory.from_config(
    Config(str(Path(__file__).resolve().parents[3] / "alembic.ini"))
).get_current_head()
PREVIOUS_REVISION = "20261102_0071_skill_lib"
BATCH_1 = UUID("00000000-0000-0000-0000-000000000001")
BATCH_2 = UUID("00000000-0000-0000-0000-000000000002")
BATCH_3 = UUID("00000000-0000-0000-0000-000000000003")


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
    for account in S.seed().accounts.values():
        session.add(
            FinanceCashAccount(
                account_key=account.account_key,
                display_name=account.display_name,
                entity=account.entity,
                currency_code=account.currency_code,
                kind=account.kind,
                provider=account.provider,
                account_no_last4=account.account_no_last4,
                identity_hint=account.match,
            )
        )
    session.flush()
    settings = Settings()  # type: ignore[call-arg]
    settings.media_storage_root = tmp_path
    return CashflowService(session, settings)


def upload(service: CashflowService, content: bytes, *, batch: UUID | None = None, name="f.xlsx"):
    return service.upload(
        import_id=batch, file_name=name, content=content, actor="admin", request_id="r"
    )


def active(service: CashflowService, account: str | None = None):
    return service.list_lines(
        account_key=account, from_date=None, to_date=None, page=1, page_size=2000
    ).items


def event(service: CashflowService, uid: str, kind: str, **fields):
    return service.post_event(
        uid, CashflowLineEventRequest(kind=kind, **fields), actor="admin", request_id="r"
    )


def test_migration_seeds_categories_and_unnamed_rules_only(session: Session):
    assert session.scalar(select(func.count()).select_from(FinanceCashCategory)) == 26
    assert session.scalar(select(func.count()).select_from(FinanceCashAccount)) == 0
    patterns = session.scalars(select(FinanceCashClassifyRule.pattern)).all()
    assert patterns
    assert {
        row.is_internal
        for row in session.scalars(
            select(FinanceCashCategory).where(FinanceCashCategory.code == "T02")
        )
    } == {True}
    assert session.get(FinanceCashCategory, "X01").is_exclude is True


def test_without_accounts_upload_is_rejected_with_reason(session: Session, tmp_path: Path):
    settings = Settings()  # type: ignore[call-arg]
    settings.media_storage_root = tmp_path
    result = CashflowService(session, settings).upload(
        import_id=None,
        file_name="b.xlsx",
        content=S.boc(S.BOC_A, boc_rows()),
        actor="admin",
        request_id=None,
    )
    assert result.file.status == "rejected"
    assert "没登记" in (result.file.reject_reason or "")


def test_upload_requires_storage_root(session: Session):
    settings = Settings()  # type: ignore[call-arg]
    settings.media_storage_root = None
    with pytest.raises(StorageNotConfiguredError):
        CashflowService(session, settings).upload(
            import_id=None, file_name="a", content=b"x", actor="admin", request_id=None
        )


def test_upload_all_formats_and_store_original(service, session, tmp_path):
    for name, content in eleven_account_files().items():
        result = upload(service, content, batch=BATCH_1, name=name)
        assert result.file.status == "parsed", result.file.reject_reason
    assert {line.account_key for line in active(service)} == set(S.seed().accounts)
    raws = session.scalars(select(FinanceCashRawFile)).all()
    assert raws
    for raw in raws:
        path = tmp_path / raw.storage_path
        assert path.read_bytes()[:2] in {b"PK", b"\xef\xbb"}
        assert raw.storage_path.startswith("finance/cashflow/")
    assert not list(tmp_path.rglob(".upload-*"))


def test_rejected_file_is_recorded_and_other_files_unaffected(service, session):
    upload(service, b"%PDF-1.4", batch=BATCH_1, name="a.pdf")
    good = upload(service, S.boc(S.BOC_A, boc_rows()), batch=BATCH_1, name="b.xlsx")
    assert good.file.status == "parsed"
    assert session.get(FinanceCashImport, BATCH_1).status == "parsed"
    statuses = {raw.file_name: raw.status for raw in session.scalars(select(FinanceCashRawFile))}
    assert statuses == {"a.pdf": "rejected", "b.xlsx": "parsed"}
    assert len(active(service, "BOC_CNY")) == 3


def test_same_file_twice_adds_nothing(service):
    content = S.boc(S.BOC_A, boc_rows())
    upload(service, content)
    again = upload(service, content, name="copy.xlsx")
    assert again.file.duplicate_of_file is True
    assert (again.file.rows_new, again.file.rows_duplicate) == (0, 3)
    assert len(active(service, "BOC_CNY")) == 3


def test_rolling_overlap_only_adds_new_lines(service, session):
    rows = boc_rows("R", 8)
    upload(service, S.boc(S.BOC_A, rows[:5]), batch=BATCH_1)
    result = upload(service, S.boc(S.BOC_A, rows[2:]), batch=BATCH_2)
    assert (result.file.rows_new, result.file.rows_duplicate) == (3, 3)
    lines = session.scalars(select(FinanceCashLine)).all()
    assert len(lines) == 8
    overlap = [line for line in lines if line.source_ref in {"R000002", "R000003", "R000004"}]
    assert all(
        line.first_import_id == BATCH_1 and line.last_import_id == BATCH_2 for line in overlap
    )


def test_void_rolls_back_and_same_file_can_be_reuploaded(service, session):
    rows = boc_rows("R", 8)
    upload(service, S.boc(S.BOC_A, rows[:5]), batch=BATCH_1)
    second = S.boc(S.BOC_A, rows[2:])
    upload(service, second, batch=BATCH_2)
    service.void_import(BATCH_2, reason="传错了", actor="admin")
    assert len(active(service, "BOC_CNY")) == 5
    remaining = session.scalars(
        select(FinanceCashLine).where(FinanceCashLine.voided_at.is_(None))
    ).all()
    assert all(line.last_import_id == BATCH_1 for line in remaining)
    assert session.get(FinanceCashImport, BATCH_2).void_reason == "传错了"
    result = upload(service, second, batch=BATCH_3)
    assert result.file.duplicate_of_file is False
    assert len(active(service, "BOC_CNY")) == 8


def test_void_three_batches_falls_back_to_middle(service, session):
    rows = boc_rows("R", 4)
    upload(service, S.boc(S.BOC_A, rows[:1]), batch=BATCH_1)
    upload(service, S.boc(S.BOC_A, rows[:2], range_=("20261001", "20261029")), batch=BATCH_2)
    upload(service, S.boc(S.BOC_A, rows[:2], range_=("20261001", "20261030")), batch=BATCH_3)
    service.void_import(BATCH_3, reason="x", actor="admin")
    first = session.scalars(
        select(FinanceCashLine).where(FinanceCashLine.source_ref == "R000000")
    ).one()
    assert (first.first_import_id, first.last_import_id) == (BATCH_1, BATCH_2)
    service.void_import(BATCH_2, reason="y", actor="admin")
    session.refresh(first)
    assert (first.first_import_id, first.last_import_id) == (BATCH_1, BATCH_1)
    second = session.scalars(
        select(FinanceCashLine).where(FinanceCashLine.source_ref == "R000001")
    ).one()
    assert second.voided_at is not None


def test_voided_batch_rejects_more_files_and_second_void(service):
    upload(service, S.boc(S.BOC_A, boc_rows()), batch=BATCH_1)
    service.void_import(BATCH_1, reason="x", actor="admin")
    with pytest.raises(ImportVoidedError):
        upload(service, S.boc(S.BOC_B, boc_rows()), batch=BATCH_1)
    with pytest.raises(ImportVoidedError):
        service.void_import(BATCH_1, reason="x", actor="admin")


def test_review_events_flow_and_append_only_history(service, session):
    upload(service, S.boc(S.BOC_A, boc_rows()))
    uid = active(service, "BOC_CNY")[0].line_uid
    first = event(service, uid, J.KIND_REVIEW1_PASS, expected_version=0)
    assert (first.stage, first.version) == (J.STAGE_OK1, 1)
    changed = event(
        service, uid, J.KIND_SET_CATEGORY, payload={"category_code": "G01"}, expected_version=1
    )
    assert (changed.stage, changed.auto_reset) == (J.STAGE_TODO, True)
    kinds = session.scalars(
        select(FinanceCashLineEvent.kind).where(FinanceCashLineEvent.line_uid == uid)
    ).all()
    assert sorted(kinds) == sorted([J.KIND_REVIEW1_PASS, J.KIND_SET_CATEGORY, J.KIND_AUTO_RESET])
    line = next(item for item in active(service, "BOC_CNY") if item.line_uid == uid)
    assert (line.category_code, line.category_source, line.stage) == ("G01", "人工", J.STAGE_TODO)


def test_undo_reviews_edit_text_and_split(service, session):
    upload(service, S.boc(S.BOC_A, boc_rows()))
    line = active(service, "BOC_CNY")[0]
    uid = line.line_uid
    event(service, uid, J.KIND_REVIEW1_PASS, expected_version=0)
    assert event(service, uid, J.KIND_REVIEW1_UNDO, expected_version=1).stage == J.STAGE_TODO
    event(service, uid, J.KIND_REVIEW1_PASS, expected_version=2)
    event(service, uid, J.KIND_REVIEW2_PASS, expected_version=3)
    undone = service.post_event(
        uid,
        CashflowLineEventRequest(kind=J.KIND_REVIEW2_UNDO, expected_version=4),
        actor="another-admin",
        request_id="r",
    )
    assert undone.stage == J.STAGE_OK1
    edited = event(
        service, uid, J.KIND_SET_TEXT, payload={"memo": "改过的备注"}, expected_version=5
    )
    assert (edited.stage, edited.auto_reset) == (J.STAGE_OK1, False)
    half = abs(line.amount) / 2
    event(service, uid, J.KIND_SPLIT, payload={"amounts": [str(half)] * 2}, expected_version=6)
    event(
        service,
        uid,
        J.KIND_SET_PART_CATEGORY,
        payload={"index": 0, "category_code": "G01"},
        expected_version=7,
    )
    read = next(item for item in active(service, "BOC_CNY") if item.line_uid == uid)
    assert (read.memo, read.manual_memo, read.manual_description) == (line.memo, "改过的备注", None)
    assert [(part.amount, part.category_code) for part in read.parts or []] == [
        (half.quantize(Decimal("0.0001")), "G01"),
        (half.quantize(Decimal("0.0001")), None),
    ]
    assert read.stage == J.STAGE_TODO


def _downgrade_0078(session: Session) -> None:
    path = (
        Path(__file__).resolve().parents[3]
        / "alembic/versions/20261105_0078_finance_journal_edit_split.py"
    )
    spec = importlib.util.spec_from_file_location("finance_edit_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    context = MigrationContext.configure(session.connection())
    with Operations.context(context):
        module.downgrade()


def test_0078_downgrade_refuses_review1_undo_events(service, session):
    upload(service, S.boc(S.BOC_A, boc_rows()))
    uid = active(service, "BOC_CNY")[0].line_uid
    event(service, uid, J.KIND_REVIEW1_PASS, expected_version=0)
    event(service, uid, J.KIND_REVIEW1_UNDO, expected_version=1)
    with pytest.raises(RuntimeError, match="撤销审核记录"):
        _downgrade_0078(session)


def test_0078_downgrade_refuses_review2_undo_events(service, session):
    upload(service, S.boc(S.BOC_A, boc_rows()))
    uid = active(service, "BOC_CNY")[0].line_uid
    event(service, uid, J.KIND_REVIEW1_PASS, expected_version=0)
    event(service, uid, J.KIND_REVIEW2_PASS, expected_version=1)
    event(service, uid, J.KIND_REVIEW2_UNDO, expected_version=2)
    with pytest.raises(RuntimeError, match="撤销审核记录"):
        _downgrade_0078(session)


def test_0078_downgrade_allowed_without_undo_or_edits(service, session):
    upload(service, S.boc(S.BOC_A, boc_rows()))
    uid = active(service, "BOC_CNY")[0].line_uid
    event(service, uid, J.KIND_REVIEW1_PASS, expected_version=0)
    _downgrade_0078(session)
    columns = {
        column["name"]
        for column in inspect(session.connection()).get_columns("manual_finance_cash_line_state")
    }
    assert not columns & {"manual_description", "manual_memo", "parts"}


def test_stale_version_is_rejected(service):
    upload(service, S.boc(S.BOC_A, boc_rows()))
    uid = active(service, "BOC_CNY")[0].line_uid
    event(service, uid, J.KIND_REVIEW1_PASS, expected_version=0)
    with pytest.raises(J.EventRejectedError) as caught:
        event(service, uid, J.KIND_REVIEW2_PASS, expected_version=0)
    assert (caught.value.status_code, caught.value.code) == (409, J.ERR_VERSION_CONFLICT)


def test_idempotency_key_replays_without_a_second_change(service, session):
    upload(service, S.boc(S.BOC_A, boc_rows()))
    uid = active(service, "BOC_CNY")[0].line_uid
    event(service, uid, J.KIND_REVIEW1_PASS, expected_version=0, idempotency_key="k1")
    replay = event(service, uid, J.KIND_REVIEW1_PASS, expected_version=0, idempotency_key="k1")
    assert replay.replayed is True
    assert replay.version == 1


def test_event_on_voided_line_is_not_found(service):
    upload(service, S.boc(S.BOC_A, boc_rows()), batch=BATCH_1)
    uid = active(service, "BOC_CNY")[0].line_uid
    service.void_import(BATCH_1, reason="x", actor="admin")
    with pytest.raises(LineNotFoundError):
        event(service, uid, J.KIND_REVIEW1_PASS, expected_version=0)


def test_review_state_survives_void_and_reimport(service):
    content = S.boc(S.BOC_A, boc_rows())
    upload(service, content, batch=BATCH_1)
    uid = active(service, "BOC_CNY")[0].line_uid
    event(service, uid, J.KIND_REVIEW1_REJECT, reason="再看", expected_version=0)
    service.void_import(BATCH_1, reason="x", actor="admin")
    upload(service, content, batch=BATCH_2)
    line = next(item for item in active(service, "BOC_CNY") if item.line_uid == uid)
    assert line.stage == J.STAGE_REJ1


def test_line_exclusion_and_exclusion_list_anomaly(service, session):
    upload(service, S.boc(S.BOC_A, boc_rows()))
    lines = active(service, "BOC_CNY")
    event(service, lines[0].line_uid, J.KIND_EXCLUDE, reason="其他部门", expected_version=0)
    assert (
        next(
            item for item in active(service, "BOC_CNY") if item.line_uid == lines[0].line_uid
        ).category_code
        == "X01"
    )
    assert not [item for item in service.list_anomalies() if item.type == J.ALERT_EXCLUSION]
    load_deploy_data(
        session,
        {
            "exclusions": [
                {
                    "entry_key": "e1",
                    "ref": "209910100001",
                    "amount_cny": "5",
                    "reason": "其他部门",
                    "registered_on": "2026-10-22",
                }
            ]
        },
    )
    alerts = [item for item in service.list_anomalies() if item.type == J.ALERT_EXCLUSION]
    assert len(alerts) == 1
    assert alerts[0].line_uid is None
    assert alerts[0].date == "2026-10-22"
    assert alerts[0].currency_code == "CNY"
    event(
        service,
        lines[1].line_uid,
        J.KIND_ATTACH_REF,
        payload={"ref": "209910100001"},
        expected_version=0,
    )
    assert not [item for item in service.list_anomalies() if item.type == J.ALERT_EXCLUSION]


def _load_migration(name: str = "20261104_0072_finance_cashflow"):
    path = Path(__file__).resolve().parents[3] / f"alembic/versions/{name}.py"
    spec = importlib.util.spec_from_file_location(f"migration_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _downgrade(session: Session) -> None:
    context = MigrationContext.configure(session.connection())
    with Operations.context(context):
        # 0086 加在 0072 状态表上的列 / 关闭异常表，0085 回款对账的映射 / 配对表、
        # 0081 的派安盈月结明细表都依赖 0072 的表：
        # 先退掉它们（空表才允许退）。
        _load_migration("20261111_0086_finance_journal_cny_alert_close").downgrade()
        _load_migration("20261110_0085_finance_payout_recon").downgrade()
        _load_migration("20261105_0081_finance_payoneer_statement").downgrade()
        _load_migration().downgrade()


def test_downgrade_allowed_with_only_migration_seeds(session: Session):
    """只有迁移自带的类别和 seed 规则：可以回退（夹具最后回滚，测试库不受影响）。"""
    assert session.scalar(select(func.count()).select_from(FinanceCashAccount)) == 0
    _downgrade(session)
    tables = set(inspect(session.connection()).get_table_names())
    assert not tables & {"dim_finance_cash_accounts", "cfg_finance_cash_classify_rules"}


def _add_account(session: Session, _tmp_path: Path) -> None:
    account = next(iter(S.seed().accounts.values()))
    session.add(
        FinanceCashAccount(
            account_key=account.account_key,
            display_name=account.display_name,
            entity=account.entity,
            currency_code=account.currency_code,
            kind=account.kind,
            provider=account.provider,
            account_no_last4=account.account_no_last4,
            identity_hint=account.match,
        )
    )


def _add_deploy_rule(session: Session, _tmp_path: Path) -> None:
    session.add(
        FinanceCashClassifyRule(
            rule_type="text", pattern="合成对方", category_code="G01", sort_order=1, source="deploy"
        )
    )


def _add_exclusion(session: Session, _tmp_path: Path) -> None:
    session.add(
        FinanceCashExclusion(
            entry_key="E1", amount_cny=Decimal("5"), reason="合成", registered_by="admin"
        )
    )


def _add_category(session: Session, _tmp_path: Path) -> None:
    session.add(FinanceCashCategory(code="Z99", big="合成", name="合成类别", sort_order=99))


def _add_rejected_upload(session: Session, tmp_path: Path) -> None:
    """没登记账户时上传：文件被拒，只写导入批次、原件和质量结果，不产生流水。"""
    settings = Settings()  # type: ignore[call-arg]
    settings.media_storage_root = tmp_path
    result = CashflowService(session, settings).upload(
        import_id=None,
        file_name="rejected.xlsx",
        content=S.boc(S.BOC_A, boc_rows()),
        actor="admin",
        request_id=None,
    )
    assert result.file.status == "rejected"


FINANCE_TABLES = {
    "dim_finance_cash_accounts",
    "landing_finance_cashflow_imports",
    "raw_finance_cashflow_files",
    "std_finance_cashflow_lines",
    "std_finance_cashflow_line_occurrences",
    "dq_run_finance_cashflow_import",
    "dim_finance_cash_categories",
    "cfg_finance_cash_classify_rules",
    "evt_finance_cash_line_reviews",
    "manual_finance_cash_line_state",
    "manual_finance_cash_exclusions",
}


@pytest.mark.parametrize(
    ("add", "table"),
    [
        (_add_account, "dim_finance_cash_accounts"),
        (_add_deploy_rule, "cfg_finance_cash_classify_rules"),
        (_add_exclusion, "manual_finance_cash_exclusions"),
        (_add_category, "dim_finance_cash_categories"),
        (_add_rejected_upload, "landing_finance_cashflow_imports"),
    ],
)
def test_downgrade_refuses_business_data_without_lines(
    session: Session, tmp_path: Path, add, table
):
    try:
        add(session, tmp_path)
        session.flush()
        with pytest.raises(RuntimeError, match=f"{table}.*has data"):
            _downgrade(session)
        assert session.scalar(select(func.count()).select_from(FinanceCashLine)) == 0
        assert session.scalar(select(func.count()).select_from(FinanceCashCategory)) >= 26
        connection = session.connection()
        assert set(inspect(connection).get_table_names()) & FINANCE_TABLES == FINANCE_TABLES
        assert len(FINANCE_TABLES) == 11
        version = connection.scalar(text("select version_num from alembic_version"))
        assert version == CURRENT_HEAD_REVISION
    finally:
        # 只清掉本条测试写的合成数据（夹具外层事务最后也会整体回滚）。
        session.rollback()


def test_downgrade_refuses_when_lines_exist(service, session):
    upload(service, S.boc(S.BOC_A, boc_rows()))
    context = MigrationContext.configure(session.connection())
    with (
        Operations.context(context),
        pytest.raises(RuntimeError, match="std_finance_cashflow_lines.*has data"),
    ):
        _load_migration().downgrade()
    assert session.scalar(select(func.count()).select_from(FinanceCashLine)) == 3


def test_rules_from_seed_and_unpaired_anomaly(service):
    transfer = ("往账", "20261010", "10:00:00", "CNY", "100", "900", "某户", "", "T1", "内部调拨")
    upload(service, S.boc(S.BOC_A, [transfer]))
    line = active(service, "BOC_CNY")[0]
    assert (line.category_code, line.category_source) == ("T02", "规则")
    anomalies = service.list_anomalies()
    assert [item.type for item in anomalies] == [J.ALERT_UNPAIRED]
    listed = service.list_lines(
        account_key=None, from_date=None, to_date=None, page=1, page_size=2000
    )
    line = next(item for item in listed.items if item.line_uid == anomalies[0].line_uid)
    assert anomalies[0].currency_code == line.currency_code


def test_deploy_rules_keep_their_place_in_the_order(service, session):
    transfer = (
        "往账",
        "20261010",
        "10:00:00",
        "CNY",
        "100",
        "900",
        "假单位",
        "",
        "T1",
        "内部调拨 假服务商",
    )
    upload(service, S.boc(S.BOC_A, [transfer]))
    assert active(service, "BOC_CNY")[0].category_code == "T02"
    earlier = {"rule_type": "text", "pattern": "假服务商", "category_code": "G02", "sort_order": 5}
    load_deploy_data(session, {"rules": [earlier]})
    assert active(service, "BOC_CNY")[0].category_code == "G02"
    later = {"rule_type": "text", "pattern": "假服务商", "category_code": "G02", "sort_order": 9999}
    load_deploy_data(session, {"rules": [later]})
    assert active(service, "BOC_CNY")[0].category_code == "T02"
    party = {"rule_type": "party", "pattern": "假单位", "category_code": "C01", "sort_order": 9999}
    load_deploy_data(session, {"rules": [party]})
    line = active(service, "BOC_CNY")[0]
    assert (line.category_code, line.category_source) == ("C01", "规则")


def test_cny_amount_uses_month_rate(service, session):
    usd = ("来账", "20261010", "10:00:00", "USD", "10", "10", "X", "", "U1", "")
    upload(service, S.boc(S.BOC_A, [usd]))
    assert active(service, "BOC_USD")[0].amount_cny is None
    session.add(_fx_rate("2026-10", my_rate="7.2"))
    session.flush()
    assert active(service, "BOC_USD")[0].amount_cny == Decimal("72.0000")


def _fx_rate(month: str, *, code: str = "USD", my_rate: str | None, rate_org: str | None = None):
    return LingxingFxRate(
        rate_month=month,
        currency_code=code,
        my_rate=None if my_rate is None else Decimal(my_rate),
        rate_org=None if rate_org is None else Decimal(rate_org),
        source="seed",
    )


def _pricing_rule(rate: Decimal) -> ProductPricingRuleVersion:
    return ProductPricingRuleVersion(
        source_account_ref="synthetic",
        version="v1",
        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
        is_active=True,
        usd_cny_rate=rate,
        fx_date=datetime(2026, 1, 1, tzinfo=UTC).date(),
        fx_source="synthetic",
        storage_month_basis_days=30,
        pricing_storage_days=30,
        suggested_gross_margin_rate=Decimal("0.3"),
        minimum_gross_margin_rate=Decimal("0.2"),
        clearance_gross_margin_rate=Decimal("0.1"),
        roi_base="purchase_cost",
        grade_a_min_margin_rate=Decimal("0.3"),
        grade_b_min_margin_rate=Decimal("0.1"),
        grade_a_min_roi=Decimal("1"),
        grade_b_min_roi=Decimal("0.5"),
        change_reason="synthetic",
        approval_ref="synthetic",
        approved_by="synthetic",
        actor_ref="synthetic",
        request_id="synthetic",
        action="create",
        status="approved",
        approved_at=datetime(2026, 1, 1, tzinfo=UTC),
        wfs_source_url="https://example.invalid",
        wfs_confirmed_at=datetime(2026, 1, 1, tzinfo=UTC),
        wfs_confirmed_by="synthetic",
        rounding_mode="none",
    )


def test_accounts_show_cover_range_and_last_file(service):
    upload(service, S.boc(S.BOC_A, boc_rows()), name="last.xlsx")
    account = next(item for item in service.list_accounts() if item.account_key == "BOC_CNY")
    assert account.line_count == 3
    assert account.last_file_name == "last.xlsx"
    assert account.cover_to.isoformat() == "2026-10-28"
    assert account.cover_source == "表头"


def test_import_list_and_detail(service):
    upload(service, S.boc(S.BOC_A, boc_rows()), batch=BATCH_1)
    data = service.list_imports(status=None, from_date=None, to_date=None, page=1, page_size=10)
    assert data.total == 1
    assert data.items[0].files[0].rows_new == 3
    assert service.get_import(BATCH_1).import_id == BATCH_1


def test_deploy_load_is_repeatable_and_validates(session: Session):
    data = {
        "accounts": [
            {
                "account_key": "K1",
                "display_name": "假账户",
                "entity": "甲",
                "currency_code": "CNY",
                "kind": "对公",
                "provider": "boc",
                "account_no_last4": "000123456789",
                "identity": {"inquiry_account": "000123456789", "currency": "CNY"},
            }
        ],
        "rules": [
            {"rule_type": "text", "pattern": "假供应商", "category_code": "C01", "sort_order": 5}
        ],
    }
    first = load_deploy_data(session, data)
    second = load_deploy_data(session, data)
    assert (first.accounts, first.rules) == (second.accounts, second.rules) == (1, 1)
    deploy_rules = session.scalars(
        select(FinanceCashClassifyRule).where(FinanceCashClassifyRule.source == "deploy")
    ).all()
    assert len(deploy_rules) == 1
    assert session.get(FinanceCashAccount, "K1").account_no_last4 == "6789"
    for bad in (
        {"accounts": [{"account_key": "K2"}]},
        {"rules": [{"rule_type": "x", "pattern": "a", "category_code": "C01", "sort_order": 1}]},
        {"rules": [{"rule_type": "text", "pattern": "(", "category_code": "C01", "sort_order": 1}]},
        {"rules": [{"rule_type": "text", "pattern": "a", "category_code": "ZZ", "sort_order": 1}]},
        {"exclusions": [{"entry_key": "e", "amount_cny": "1", "reason": "x"}]},
        {"exclusions": [{"entry_key": "e", "ref": "1", "amount_cny": "0", "reason": "x"}]},
    ):
        with pytest.raises(DeployFileError):
            load_deploy_data(session, bad)


def _void_blocked(service, batch):
    with pytest.raises(ImportHasReviewedLinesError) as caught:
        service.void_import(batch, reason="x", actor="admin")
    return caught.value.line_uids


@pytest.mark.parametrize("final", [False, True])
def test_void_refused_while_only_here_lines_are_reviewed(service, session, final):
    upload(service, S.boc(S.BOC_A, boc_rows()), batch=BATCH_1)
    uid = active(service, "BOC_CNY")[0].line_uid
    event(service, uid, J.KIND_REVIEW1_PASS, expected_version=0)
    version = 1
    if final:
        event(service, uid, J.KIND_REVIEW2_PASS, expected_version=1)
        version = 2
    assert _void_blocked(service, BATCH_1) == [uid]
    assert session.get(FinanceCashImport, BATCH_1).status == "parsed"
    assert len(active(service, "BOC_CNY")) == 3
    # 先退回审核（改类别会自动退回待初审），才能作废
    event(
        service,
        uid,
        J.KIND_SET_CATEGORY,
        payload={"category_code": "G01"},
        expected_version=version,
    )
    assert service.void_import(BATCH_1, reason="x", actor="admin").lines_affected == 3
    assert active(service, "BOC_CNY") == []


def test_void_allowed_after_final_reject_sends_line_back(service):
    upload(service, S.boc(S.BOC_A, boc_rows()), batch=BATCH_1)
    uid = active(service, "BOC_CNY")[0].line_uid
    event(service, uid, J.KIND_REVIEW1_PASS, expected_version=0)
    event(service, uid, J.KIND_REVIEW2_REJECT, reason="再看", expected_version=1)
    service.void_import(BATCH_1, reason="x", actor="admin")
    assert active(service, "BOC_CNY") == []


def test_void_allowed_when_reviewed_line_is_shared_with_another_batch(service, session):
    rows = boc_rows("R", 3)
    upload(service, S.boc(S.BOC_A, rows), batch=BATCH_1)
    upload(service, S.boc(S.BOC_A, rows[:2], range_=("20261001", "20261029")), batch=BATCH_2)
    shared = session.scalars(
        select(FinanceCashLine).where(FinanceCashLine.source_ref == "R000000")
    ).one()
    event(service, shared.line_uid, J.KIND_REVIEW1_PASS, expected_version=0)
    service.void_import(BATCH_2, reason="x", actor="admin")
    session.refresh(shared)
    assert shared.voided_at is None
    assert shared.last_import_id == BATCH_1
    line = next(item for item in active(service, "BOC_CNY") if item.line_uid == shared.line_uid)
    assert line.stage == J.STAGE_OK1


def test_void_counts_a_batch_voided_earlier_as_gone(service):
    rows = boc_rows("R", 2)
    upload(service, S.boc(S.BOC_A, rows), batch=BATCH_1)
    upload(service, S.boc(S.BOC_A, rows, range_=("20261001", "20261029")), batch=BATCH_2)
    service.void_import(BATCH_1, reason="x", actor="admin")
    uid = active(service, "BOC_CNY")[0].line_uid
    event(service, uid, J.KIND_REVIEW1_PASS, expected_version=0)
    assert _void_blocked(service, BATCH_2) == [uid]


def test_concurrent_idempotency_key_returns_replay_not_500(service, session, monkeypatch):
    upload(service, S.boc(S.BOC_A, boc_rows()))
    uid = active(service, "BOC_CNY")[0].line_uid
    event(
        service,
        uid,
        J.KIND_SET_CATEGORY,
        payload={"category_code": "G01"},
        expected_version=0,
        idempotency_key="race",
    )
    # 模拟另一个请求：第一次查幂等键时还没查到，提交时才撞唯一索引。
    real = service._find_event_by_key
    calls = iter([None])
    monkeypatch.setattr(service, "_find_event_by_key", lambda key: next(calls, real(key)))
    result = event(
        service,
        uid,
        J.KIND_SET_CATEGORY,
        payload={"category_code": "G02"},
        expected_version=1,
        idempotency_key="race",
    )
    assert result.replayed is True
    line = next(item for item in active(service, "BOC_CNY") if item.line_uid == uid)
    assert (line.category_code, line.version) == ("G01", 1)


def test_rate_only_reads_lingxing_usd_my_rate_of_the_same_month(service, session):
    usd = ("来账", "20261010", "10:00:00", "USD", "10", "10", "X", "", "U1", "")
    upload(service, S.boc(S.BOC_A, [usd]))
    session.add_all(
        [
            _pricing_rule(Decimal("9.9")),
            _fx_rate("2026-09", my_rate="8.8"),
            _fx_rate("2026-10", code="EUR", my_rate="7.7"),
            _fx_rate("2026-10", my_rate=None, rate_org="6.6"),
        ]
    )
    session.flush()
    assert active(service, "BOC_USD")[0].amount_cny is None


def test_deploy_seed_fills_missing_rates_and_never_overwrites(session):
    session.add(_fx_rate("2026-10", my_rate="7.1"))
    session.flush()
    data = {
        "fx_rates": [
            {"rate_month": "2026-10", "currency_code": "USD", "my_rate": "6.5", "rate_org": "6.6"},
            {"rate_month": "2026-11", "currency_code": "usd", "my_rate": "6.4", "rate_org": "0"},
        ]
    }
    assert load_deploy_data(session, data).fx_rates == 2
    session.expire_all()
    assert session.get(LingxingFxRate, ("2026-10", "USD")).my_rate == Decimal("7.1")
    seeded = session.get(LingxingFxRate, ("2026-11", "USD"))
    assert (seeded.my_rate, seeded.rate_org, seeded.source) == (Decimal("6.4"), None, "seed")


@pytest.mark.parametrize(
    ("row", "field"),
    [
        ({"rate_month": "2026-1", "currency_code": "USD"}, "rate_month"),
        ({"rate_month": "2026-10", "currency_code": ""}, "currency_code"),
        ({"rate_month": "2026-10", "currency_code": "USD", "my_rate": "abc"}, "my_rate"),
        ({"rate_month": "2026-10", "currency_code": "USD", "rate_org": "-1"}, "rate_org"),
    ],
)
def test_deploy_seed_rejects_bad_rows(session, row, field):
    with pytest.raises(DeployFileError) as error:
        load_deploy_data(session, {"fx_rates": [row]})
    assert str(error.value) == f"fx_rates 第 1 条 {field} 不合格"


FAKE_ACCOUNT_NO = "000011112222333"


def _run_script(tmp_path, monkeypatch, data, *flags):
    spec = importlib.util.spec_from_file_location(
        "finance_cash_deploy_load",
        Path(__file__).resolve().parents[3] / "scripts/finance_cash_deploy_load.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    path = tmp_path / "deploy.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["finance_cash_deploy_load.py", "--file", str(path), *flags])
    return module.main()


def _fake_account(**over):
    return {
        "account_key": "FAKE_K",
        "display_name": "假账户",
        "entity": "甲",
        "currency_code": "CNY",
        "kind": "对公",
        "provider": "boc",
        "account_no_last4": "0333",
        "identity": {"inquiry_account": FAKE_ACCOUNT_NO, "currency": "CNY"},
        **over,
    }


def _require_test_database():
    try:
        get_test_database_url(Settings())  # type: ignore[call-arg]
    except (SettingsError, ValidationError):
        pytest.skip("isolated PostgreSQL test database is not configured")


def test_script_write_failure_prints_only_the_error_type(tmp_path, monkeypatch, capsys):
    _require_test_database()
    get_settings.cache_clear()
    code = _run_script(
        tmp_path, monkeypatch, {"accounts": [_fake_account(account_key="K" * 65)]}, "--apply"
    )
    output = capsys.readouterr()
    assert code == 3
    assert output.out.startswith("WRITE_FAILED: ")
    assert FAKE_ACCOUNT_NO not in output.out + output.err


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (
            {"rules": [{"rule_type": "text", "pattern": "假", "category_code": "C01"}]},
            "FILE_INVALID: rules 第 1 条 sort_order 不合格",
        ),
        (
            {
                "rules": [
                    {
                        "rule_type": "text",
                        "pattern": "假",
                        "category_code": "C01",
                        "sort_order": "x",
                    }
                ]
            },
            "FILE_INVALID: rules 第 1 条 sort_order 不合格",
        ),
        (
            {
                "exclusions": [
                    {"entry_key": "e", "txn_date": "秘密日期", "amount_cny": "1", "reason": "x"}
                ]
            },
            "FILE_INVALID: exclusions 第 1 条 txn_date 不合格",
        ),
        (
            {
                "exclusions": [
                    {
                        "entry_key": "e",
                        "ref": "209910100001",
                        "registered_on": "秘密日期",
                        "amount_cny": "1",
                        "reason": "x",
                    }
                ]
            },
            "FILE_INVALID: exclusions 第 1 条 registered_on 不合格",
        ),
        (
            {
                "exclusions": [
                    {"entry_key": "e", "ref": "209910100001", "amount_cny": "1", "reason": "x"}
                ]
            },
            "FILE_INVALID: exclusions 第 1 条 registered_on 不合格",
        ),
    ],
)
def test_script_bad_file_reports_only_row_and_field(tmp_path, monkeypatch, capsys, data, message):
    _require_test_database()
    get_settings.cache_clear()
    code = _run_script(tmp_path, monkeypatch, data)
    output = capsys.readouterr()
    assert code == 2
    assert output.out.strip() == message
    assert "秘密日期" not in output.out + output.err


def test_script_dry_run_writes_nothing(tmp_path, monkeypatch, capsys, session):
    _require_test_database()
    get_settings.cache_clear()
    code = _run_script(tmp_path, monkeypatch, {"accounts": [_fake_account()]})
    assert code == 0
    assert capsys.readouterr().out.strip() == "DRY_RUN accounts=1 rules=0 exclusions=0 fx_rates=0"
    assert session.get(FinanceCashAccount, "FAKE_K") is None


def test_empty_database_round_trip_upgrade_downgrade_upgrade():
    """Finance 0072 round trip on a separate disposable database, not the shared 0076 DB."""
    try:
        url = get_test_database_url(Settings())  # type: ignore[call-arg]
    except (SettingsError, ValidationError):
        pytest.skip("isolated PostgreSQL test database is not configured")
    parsed = make_url(url)
    assert os.environ.get("APP_ENV") == "test"
    assert parsed.drivername == "postgresql+psycopg"
    assert parsed.host in ("127.0.0.1", "localhost")
    assert parsed.database == "finance_cashflow_ci"
    assert parsed.username == "finance_cashflow_ci"

    database = "finance_roundtrip_" + uuid4().hex[:18]
    admin = dict(
        host=parsed.host,
        port=parsed.port,
        user=parsed.username,
        password=parsed.password,
        dbname=parsed.database,
    )
    with psycopg.connect(**admin, autocommit=True) as cx:
        cx.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))

    target = parsed.set(database=database)
    env = os.environ.copy()
    env["APP_ENV"] = "test"
    env["TEST_DATABASE_URL"] = target.render_as_string(hide_password=False)
    env.pop("PRODUCTION_MIGRATIONS_AUTHORIZED", None)
    root = Path(__file__).resolve().parents[3]
    engine = create_engine(target, poolclass=NullPool, hide_parameters=True)
    finance_tables = {
        "dim_finance_cash_accounts",
        "std_finance_cashflow_lines",
        "manual_finance_cash_line_state",
        "manual_finance_cash_exclusions",
    }

    def migrate(operation: str, revision: str) -> None:
        result = subprocess.run(
            [sys.executable, "-m", "alembic", operation, revision],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr

    def state() -> tuple[str, set[str]]:
        with engine.connect() as connection:
            revision = str(connection.scalar(text("select version_num from alembic_version")))
            tables = set(inspect(connection).get_table_names()) & finance_tables
        return revision, tables

    try:
        migrate("upgrade", FINANCE_REVISION)
        assert state() == (FINANCE_REVISION, finance_tables)
        with engine.connect() as connection:
            assert connection.scalar(text("select count(*) from std_finance_cashflow_lines")) == 0
        migrate("downgrade", PREVIOUS_REVISION)
        assert state() == (PREVIOUS_REVISION, set())
        migrate("upgrade", FINANCE_REVISION)
        assert state() == (FINANCE_REVISION, finance_tables)
        with engine.connect() as connection:
            assert connection.scalar(text("select count(*) from dim_finance_cash_categories")) == 26
    finally:
        engine.dispose()
        with psycopg.connect(**admin, autocommit=True) as cx:
            cx.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database)))


def _first_reviewed_line(service):
    upload(service, S.boc(S.BOC_A, boc_rows()))
    uid = active(service, "BOC_CNY")[0].line_uid
    event(service, uid, J.KIND_REVIEW1_PASS, expected_version=0)
    return uid


def _undo(service, uid, *, actor, version=1, key=None):
    return service.post_event(
        uid,
        CashflowLineEventRequest(
            kind=J.KIND_REVIEW1_UNDO, expected_version=version, idempotency_key=key
        ),
        actor=actor,
        request_id="r",
    )


def _undo_actors(session, uid):
    return session.scalars(
        select(FinanceCashLineEvent.actor).where(
            FinanceCashLineEvent.line_uid == uid,
            FinanceCashLineEvent.kind == J.KIND_REVIEW1_UNDO,
        )
    ).all()


def test_undo_first_review_by_the_original_reviewer(service, session):
    uid = _first_reviewed_line(service)
    assert _undo(service, uid, actor="admin").stage == J.STAGE_TODO
    assert _undo_actors(session, uid) == ["admin"]


def test_undo_first_review_by_someone_else_with_the_same_permission(service, session):
    uid = _first_reviewed_line(service)
    assert _undo(service, uid, actor="another-admin").stage == J.STAGE_TODO
    assert _undo_actors(session, uid) == ["another-admin"]


def test_undo_first_review_without_a_review_event_is_allowed(service, session):
    upload(service, S.boc(S.BOC_A, boc_rows()))
    uid = active(service, "BOC_CNY")[0].line_uid
    state = service._state_for_update(uid)
    state.stage = J.STAGE_OK1
    state.version = 1
    session.flush()
    assert _undo(service, uid, actor="another-admin").stage == J.STAGE_TODO
    assert _undo_actors(session, uid) == ["another-admin"]


def test_undo_first_review_rejects_a_stale_version(service, session):
    uid = _first_reviewed_line(service)
    with pytest.raises(J.EventRejectedError) as caught:
        _undo(service, uid, actor="admin", version=0)
    assert caught.value.status_code == 409
    session.rollback()
    assert _undo_actors(session, uid) == []


def test_undo_first_review_repeat_is_idempotent(service, session):
    uid = _first_reviewed_line(service)
    first = _undo(service, uid, actor="admin", key="undo-1")
    again = _undo(service, uid, actor="admin", key="undo-1")
    assert (first.replayed, again.replayed) == (False, True)
    assert again.version == first.version
    assert _undo_actors(session, uid) == ["admin"]


def test_reupload_with_new_parser_refreshes_unmasked_email(service, session):
    # 派安盈对方邮箱以前被打码；同一个文件在新版解析下再导一次，已有流水刷新成完整邮箱，不新增。
    content = S.payoneer(
        [
            (
                "10-04-2026",
                "10:00:00",
                "UTC",
                "50",
                "0",
                "Completed",
                "50",
                "Transfer from connected account abcdef@example.com",
            )
        ]
    )
    upload(service, content)
    line = session.scalars(select(FinanceCashLine)).one()
    assert line.counterparty_name == "abcdef@example.com"
    line.counterparty_name = "abc…@example.com"
    session.execute(update(FinanceCashRawFile).values(parser_version="finance_cashflow/1"))
    session.flush()
    again = upload(service, content, name="again.csv")
    assert (again.file.duplicate_of_file, again.file.rows_new) == (True, 0)
    session.refresh(line)
    assert line.counterparty_name == "abcdef@example.com"
    assert session.scalars(select(FinanceCashRawFile.parser_version)).all() == [PARSER_VERSION]


OUT_ROW = ("往账", "20261010", "10:00:00", "CNY", "100", "900", "某户", "", "T1", "内部调拨")


def two_accounts(service: CashflowService):
    """两个账户各一笔，一出一进；按流水号排好，后面那笔就是事务里后处理的那笔。"""
    upload(service, S.boc(S.BOC_A, [OUT_ROW]), name="a.xlsx")
    upload(service, S.boc(S.BOC_B, boc_rows(n=1)), name="b.xlsx")
    return sorted(
        [active(service, "BOC_CNY")[0], active(service, "ZSBJ_BOC")[0]],
        key=lambda item: item.line_uid,
    )


def pair_request(kind: str, lines, *, versions=None, reason=None, key=None):
    versions = versions or [0] * len(lines)
    return CashflowPairEventRequest(
        kind=kind,
        lines=[
            {"line_uid": line.line_uid, "expected_version": version}
            for line, version in zip(lines, versions, strict=True)
        ],
        reason=reason,
        idempotency_key=key,
    )


def send_pair(service: CashflowService, request: CashflowPairEventRequest):
    return service.post_pair_event(request, actor="admin", request_id="r")


def pair_events(session: Session) -> list[FinanceCashLineEvent]:
    return list(
        session.scalars(
            select(FinanceCashLineEvent).where(FinanceCashLineEvent.kind.in_(["pair", "unpair"]))
        )
    )


def assert_unpaired(service: CashflowService, session: Session, lines, versions) -> None:
    current = {item.line_uid: item for item in active(service)}
    assert [current[line.line_uid].manual_pair for line in lines] == [None] * len(lines)
    assert [current[line.line_uid].version for line in lines] == versions
    assert pair_events(session) == []


def test_pair_event_changes_both_lines_and_records_an_event_each(service, session):
    first, second = two_accounts(service)
    done = send_pair(service, pair_request("pair", [first, second], key="k1"))
    assert [(item.line_uid, item.version) for item in done.lines] == [
        (first.line_uid, 1),
        (second.line_uid, 1),
    ]
    current = {item.line_uid: item for item in active(service)}
    assert current[first.line_uid].manual_pair == done.pair_id
    assert current[second.line_uid].manual_pair == done.pair_id
    assert current[first.line_uid].pair_id == current[second.line_uid].pair_id
    events = pair_events(session)
    assert sorted(item.line_uid for item in events) == [first.line_uid, second.line_uid]
    assert {item.actor for item in events} == {"admin"}
    assert all(item.payload["pair_id"] == done.pair_id for item in events)

    again = send_pair(service, pair_request("pair", [first, second], key="k1"))
    assert again.replayed is True
    assert again.pair_id == done.pair_id
    assert [item.version for item in again.lines] == [1, 1]
    assert len(pair_events(session)) == 2


def test_pair_event_version_conflict_on_one_line_changes_nothing(service, session):
    first, second = two_accounts(service)
    event(service, second.line_uid, J.KIND_SET_TEXT, payload={"memo": "改过"}, expected_version=0)
    with pytest.raises(J.EventRejectedError) as conflict:
        send_pair(service, pair_request("pair", [first, second]))
    assert conflict.value.status_code == 409
    assert conflict.value.code == J.ERR_VERSION_CONFLICT
    assert_unpaired(service, session, [first, second], [0, 1])


def test_pair_event_rolls_back_the_first_line_when_a_later_one_is_refused(service, session):
    # 留一笔未审，单独验证行级拒绝触发的事务回退，避免先被整月锁拦截。
    first, second = two_accounts(service)
    bank = S.BOC_A if second.account_key == "BOC_CNY" else S.BOC_B
    upload(service, S.boc(bank, boc_rows(prefix="OTHER", n=2)))
    for version, kind in enumerate((J.KIND_REVIEW1_PASS, J.KIND_REVIEW2_PASS)):
        event(service, second.line_uid, kind, expected_version=version)
    with pytest.raises(J.EventRejectedError) as refused:
        send_pair(service, pair_request("pair", [first, second], versions=[0, 2]))
    assert refused.value.code == J.ERR_STAGE_NOT_ALLOWED
    assert_unpaired(service, session, [first, second], [0, 2])


def test_pair_event_missing_line_changes_nothing(service, session):
    first, second = two_accounts(service)
    request = CashflowPairEventRequest(
        kind="pair",
        lines=[
            {"line_uid": first.line_uid, "expected_version": 0},
            {"line_uid": "f" * 16, "expected_version": 0},
        ],
    )
    with pytest.raises(LineNotFoundError):
        send_pair(service, request)
    assert_unpaired(service, session, [first, second], [0, 0])


def test_pair_event_refuses_lines_that_cannot_be_a_pair(service, session):
    first, second = two_accounts(service)
    upload(service, S.boc(S.BOC_A, boc_rows(prefix="S", n=2)), name="c.xlsx")
    same_account = [item for item in active(service, "BOC_CNY") if item.line_uid != first.line_uid][
        :2
    ]
    same_direction = next(item for item in active(service, "BOC_CNY") if item.amount > 0)
    in_line = first if first.amount > 0 else second
    for lines, match in (
        ([first], "至少要两笔"),
        (same_account, "不同账户"),
        ([same_direction, in_line], "一出一进"),
    ):
        with pytest.raises(J.EventRejectedError, match=match) as refused:
            send_pair(service, pair_request("pair", lines))
        assert refused.value.status_code == 422
    with pytest.raises(J.EventRejectedError, match="两次"):
        send_pair(service, pair_request("pair", [first, first]))
    assert pair_events(session) == []


def test_pair_event_refuses_a_line_already_in_another_pair(service, session):
    first, second = two_accounts(service)
    send_pair(service, pair_request("pair", [first, second]))
    with pytest.raises(J.EventRejectedError) as refused:
        send_pair(service, pair_request("pair", [first, second], versions=[1, 1]))
    assert refused.value.code == J.ERR_PAIR_CONFLICT
    assert len(pair_events(session)) == 2


def test_unpair_event_is_all_or_nothing(service, session):
    first, second = two_accounts(service)
    pair_id = send_pair(service, pair_request("pair", [first, second])).pair_id

    # 只取消一半：拒绝，不留下落单的一笔。
    with pytest.raises(J.EventRejectedError) as partial:
        send_pair(service, pair_request("unpair", [first], versions=[1], reason="配错了"))
    assert partial.value.code == J.ERR_PAIR_CONFLICT
    # 不写原因：拒绝。
    with pytest.raises(J.EventRejectedError, match="原因"):
        send_pair(service, pair_request("unpair", [first, second], versions=[1, 1], reason=" "))
    # 第二笔被别人改过：两笔都不变。
    event(service, second.line_uid, J.KIND_SET_TEXT, payload={"memo": "改过"}, expected_version=1)
    with pytest.raises(J.EventRejectedError) as conflict:
        send_pair(
            service, pair_request("unpair", [first, second], versions=[1, 1], reason="配错了")
        )
    assert conflict.value.code == J.ERR_VERSION_CONFLICT
    current = {item.line_uid: item for item in active(service)}
    assert current[first.line_uid].manual_pair == pair_id
    assert current[second.line_uid].manual_pair == pair_id
    assert current[first.line_uid].version == 1
    assert [item.kind for item in pair_events(session)] == ["pair", "pair"]

    done = send_pair(
        service, pair_request("unpair", [first, second], versions=[1, 2], reason="配错了")
    )
    assert done.pair_id == pair_id
    current = {item.line_uid: item for item in active(service)}
    assert current[first.line_uid].manual_pair is None
    assert current[second.line_uid].manual_pair is None
    unpaired = [item for item in pair_events(session) if item.kind == "unpair"]
    assert sorted(item.line_uid for item in unpaired) == [first.line_uid, second.line_uid]
    assert {item.reason for item in unpaired} == {"配错了"}


def test_pair_event_key_cannot_be_reused_for_other_lines(service, session):
    first, second = two_accounts(service)
    send_pair(service, pair_request("pair", [first, second], key="k2"))
    with pytest.raises(J.EventRejectedError) as reused:
        send_pair(
            service, pair_request("unpair", [first, second], versions=[1, 1], reason="x", key="k2")
        )
    assert reused.value.code == J.ERR_IDEMPOTENCY_KEY_REUSED


def test_single_line_event_no_longer_accepts_pair_or_unpair(service, session):
    first, _ = two_accounts(service)
    for kind in (J.KIND_PAIR, J.KIND_UNPAIR):
        with pytest.raises(J.EventRejectedError, match="pair-events") as refused:
            event(service, first.line_uid, kind, payload={"pair_id": "M1"}, expected_version=0)
        assert refused.value.status_code == 422


def test_manual_pair_and_confirm_fee_round_trip(service, session):
    first, second = two_accounts(service)
    send_pair(service, pair_request("pair", [first, second]))
    fee = (abs(first.amount) / 10).quantize(Decimal("0.01"))
    event(
        service,
        first.line_uid,
        J.KIND_CONFIRM_FEE,
        payload={"fee_amount": str(fee), "transfer_category": "T02"},
        expected_version=1,
    )
    read = next(item for item in active(service) if item.line_uid == first.line_uid)
    assert [(part.category_code, part.fee_layer) for part in read.parts or []] == [
        ("T02", None),
        ("F01", "fee"),
    ]
    assert sum(part.amount for part in read.parts or []) == abs(first.amount)
    send_pair(service, pair_request("unpair", [first, second], versions=[2, 1], reason="配错了"))
    current = {item.line_uid: item for item in active(service)}
    assert current[first.line_uid].manual_pair is None
    event(
        service,
        first.line_uid,
        J.KIND_SET_PART_TEXT,
        payload={"index": 1, "description": "到账手续费"},
        expected_version=3,
    )
    read = next(item for item in active(service) if item.line_uid == first.line_uid)
    assert [part.description for part in read.parts or []] == [None, "到账手续费"]


def _payo_statement(rows) -> bytes:
    head = (
        "Transaction Date,Transaction Time,Time Zone,Transaction ID,Description,Credit Amount,"
        "Debit Amount,Currency,Transfer Amount,Transfer Amount Currency,Status,Running Balance,"
        "Additional Description,Store Name,Source,Target,Reference ID\n"
    )
    body = "".join(
        f"{d},{t},UTC,{txn},{desc},{credit},{debit},USD,{tr},{tcur},Completed,1,,,,,\n"
        for d, t, txn, desc, credit, debit, tr, tcur in rows
    )
    return ("﻿" + head + body).encode("utf-8")


def test_payoneer_statement_fills_actual_cny_without_new_lines(service, session):
    """月结补充只补实际到账：流水数不变，人民币按派安盈；作废这一批就回到空着。"""
    weekly = S.payoneer(
        [
            (
                "10-05-2026",
                "17:00:00",
                "UTC",
                "3000",
                "0",
                "Completed",
                "3000",
                "Payment from STRIPE",
            ),
            (
                "10-15-2026",
                "15:56:15",
                "UTC",
                "0",
                "-3000.00",  # 每周交易报告里扣款是负数
                "Completed",
                "0.00",
                "Payment to 某行 (0000)",
            ),
        ]
    )
    upload(service, weekly, name="weekly.csv")
    withdrawal = next(row for row in active(service) if row.amount < 0)
    assert (withdrawal.amount_cny, withdrawal.fx_source) == (None, J.FX_SOURCE_PENDING)
    statement = _payo_statement(
        [
            ("10/05/2026", "17:00:00", "1", "Payment from STRIPE", "3000", "", "", ""),
            ("10/15/2026", "15:56:15", "2", "Payment to 某人", "", "3000.00", "19500.00", "CNY"),
        ]
    )
    result = upload(service, statement, name="month.csv").file
    assert (result.status, result.rows_parsed, result.rows_new) == ("parsed", 2, 0)
    assert "读到 2 行（其中 2 行以前没导过）" in result.warnings[0]
    assert "月结补充" in result.detected_note
    lines = active(service)
    assert len(lines) == 2
    filled = next(row for row in lines if row.line_uid == withdrawal.line_uid)
    assert filled.amount_cny == Decimal("-19500.0000")
    assert (filled.fx_rate, filled.fx_source) == (Decimal("6.5000"), J.FX_SOURCE_PAYONEER)
    again = upload(service, statement, name="month-again.csv").file
    assert again.duplicate_of_file
    service.void_import(result_import(session, "month.csv"), reason="导错", actor="admin")
    back = next(row for row in active(service) if row.line_uid == withdrawal.line_uid)
    assert back.amount_cny is None


def result_import(session: Session, name: str) -> UUID:
    return session.scalars(
        select(FinanceCashRawFile.import_id).where(FinanceCashRawFile.file_name == name)
    ).one()


# ---------------------------------------------------- 关闭异常 / 改折人民币（Rocky 11-10）

ALERT_KEY = "审批单无付款流水|209901010001"


def _synthetic_approval(service: CashflowService, serial: str = "209901010001") -> None:
    """关闭前后端要查得到这张审批单（合成数据）。"""
    session = service.session
    if session.scalar(
        select(func.count())
        .select_from(FinanceCashApproval)
        .where(FinanceCashApproval.serial_number == serial)
    ):
        return
    session.add(
        FinanceCashApproval(
            instance_code=f"SYN-{serial}",
            serial_number=serial,
            approval_code="SYN",
            kind="费用报销",
            status="APPROVED",
        )
    )
    session.flush()


def _close(
    service: CashflowService,
    reason: str = "合成原因",
    key: str = ALERT_KEY,
    alert_type: str = "审批单无付款流水",
) -> None:
    _synthetic_approval(service)
    service.close_alert(
        CashflowAlertCloseRequest(alert_key=key, alert_type=alert_type, reason=reason),
        actor="admin",
    )


def _reopen(service: CashflowService, reason: str = "合成原因", key: str = ALERT_KEY) -> None:
    service.reopen_alert(CashflowAlertReopenRequest(alert_key=key, reason=reason), actor="admin")


def test_alert_close_is_listed_and_closing_twice_is_409(service):
    _close(service)
    assert [item.alert_key for item in service.list_alert_closures()] == [ALERT_KEY]
    with pytest.raises(AlertClosureError) as raised:
        _close(service)
    assert raised.value.status_code == 409


def test_alert_close_race_hits_the_unique_index_and_returns_409(service, monkeypatch):
    _close(service)
    # 模拟并发：第二个请求查的时候还没看到第一条，提交时撞部分唯一索引。
    monkeypatch.setattr(service, "_open_closure", lambda _key: None)
    with pytest.raises(AlertClosureError) as raised:
        _close(service)
    assert raised.value.status_code == 409
    monkeypatch.undo()
    assert [item.alert_key for item in service.list_alert_closures()] == [ALERT_KEY]


def test_reopen_without_closure_is_404(service):
    with pytest.raises(AlertClosureError) as raised:
        _reopen(service)
    assert raised.value.status_code == 404


def test_close_reopen_close_keeps_history(service, session):
    _close(service, "第一次")
    _reopen(service, "要再看")
    _close(service, "第二次")
    rows = session.scalars(
        select(FinanceCashAlertClosure)
        .where(FinanceCashAlertClosure.alert_key == ALERT_KEY)
        .order_by(FinanceCashAlertClosure.id)
    ).all()
    assert [(row.reason, row.reopen_reason) for row in rows] == [
        ("第一次", "要再看"),
        ("第二次", None),
    ]
    assert rows[0].reopened_at is not None and rows[0].reopened_by == "admin"
    assert rows[1].reopened_at is None
    assert [item.reason for item in service.list_alert_closures()] == ["第二次"]


@pytest.mark.parametrize("reason", ["", "   "])
def test_close_and_reopen_need_a_reason(service, reason):
    for call in (_close, _reopen):
        if not reason:
            with pytest.raises(ValidationError):
                call(service, reason)
            continue
        with pytest.raises(AlertClosureError) as raised:
            call(service, reason)
        assert raised.value.status_code == 422


@pytest.mark.parametrize("currency", ["CNY", "CNH"])
def test_set_cny_is_refused_on_rmb_lines(service, session, currency):
    upload(service, S.boc(S.BOC_A, boc_rows()))
    uid = active(service, "BOC_CNY")[0].line_uid
    session.execute(
        update(FinanceCashLine)
        .where(FinanceCashLine.line_uid == uid)
        .values(currency_code=currency)
    )
    session.flush()
    with pytest.raises(J.EventRejectedError) as raised:
        event(
            service,
            uid,
            J.KIND_SET_CNY,
            payload={"amount_cny": "100"},
            reason="约定汇率",
            expected_version=0,
        )
    assert (raised.value.status_code, raised.value.message) == (422, "人民币流水不用改折人民币")


def test_set_cny_on_usd_line_overrides_the_month_rate(service, session):
    usd = ("来账", "20261010", "10:00:00", "USD", "10", "10", "X", "", "U1", "")
    upload(service, S.boc(S.BOC_A, [usd]))
    uid = active(service, "BOC_USD")[0].line_uid
    session.add(_fx_rate("2026-10", my_rate="7.2"))
    session.flush()
    done = event(
        service,
        uid,
        J.KIND_SET_CNY,
        payload={"amount_cny": "69.5"},
        reason="约定汇率",
        expected_version=0,
    )
    assert done.version == 1
    line = active(service, "BOC_USD")[0]
    assert (line.amount_cny, line.fx_source, line.manual_cny_reason) == (
        Decimal("69.5000"),
        J.FX_SOURCE_MANUAL,
        "约定汇率",
    )


def _closure_error(service: CashflowService, **kw) -> AlertClosureError:
    with pytest.raises(AlertClosureError) as raised:
        _close(service, **kw)
    return raised.value


def test_close_refuses_unknown_type_and_mismatched_key(service):
    unknown = _closure_error(service, alert_type="随便写的类型", key="随便写的类型|209901010001")
    assert (unknown.status_code, unknown.message) == (422, "不认识的异常类型")
    mismatch = _closure_error(service, alert_type="余额不连续", key=ALERT_KEY)
    assert mismatch.status_code == 422
    empty = _closure_error(service, key="审批单无付款流水|")
    assert empty.status_code == 422


def test_close_refuses_missing_targets_with_404(service):
    assert _closure_error(service, key="审批单无付款流水|209901019999").status_code == 404
    missing_line = "内部转账未配对|BOC_CNY:2026-10-10:abcdef"
    assert _closure_error(service, alert_type="内部转账未配对", key=missing_line).status_code == 404
    no_account = "余额不连续|NO_SUCH_ACCOUNT:2026-10-10:12.5"
    assert _closure_error(service, alert_type="余额不连续", key=no_account).status_code == 404


def test_close_line_alert_needs_a_live_line(service, session):
    upload(service, S.boc(S.BOC_A, boc_rows()))
    line = active(service, "BOC_CNY")[0]
    key = f"内部转账未配对|BOC_CNY:{line.business_date.isoformat()}:{line.line_uid[-6:]}"
    session.execute(
        update(FinanceCashLine)
        .where(FinanceCashLine.line_uid == line.line_uid)
        .values(voided_at=datetime.now(UTC))
    )
    session.flush()
    voided = _closure_error(service, alert_type="内部转账未配对", key=key)
    assert voided.status_code == 404
    session.execute(
        update(FinanceCashLine)
        .where(FinanceCashLine.line_uid == line.line_uid)
        .values(voided_at=None)
    )
    session.flush()
    _close(service, alert_type="内部转账未配对", key=key)
    assert key in {item.alert_key for item in service.list_alert_closures()}


def test_page_computed_no_flow_alert_closes_when_the_approval_exists(service):
    # 「审批单无付款流水」是页面算的：后端只确认审批单存在，不重算这条异常此刻是否成立
    _close(service)
    assert [item.alert_type for item in service.list_alert_closures()] == ["审批单无付款流水"]
    # 账户 + 日期 + 金额 这种编号：账户存在就能关
    _close(service, alert_type="余额不连续", key="余额不连续|BOC_CNY:2026-10-10:12.5")


@pytest.mark.parametrize("uploader", ["1", "service:synthetic-supplement"])
def test_scoped_import_and_permission_based_reviews(service, session, uploader):
    from app.core.api import ApiError
    from app.core.auth import Principal
    from app.modules.finance_cashflow.access import PAGE, PREFIX, JournalAccess

    def use(actor, action, key="BOC_CNY"):
        service.access = JournalAccess(
            Principal(actor, frozenset({PAGE, PREFIX + action})), frozenset({key})
        )

    S.journal_users(session, 1)

    def upload_one():
        return service.upload(
            import_id=BATCH_1,
            file_name="sample.xlsx",
            content=S.boc(S.BOC_A, boc_rows()),
            actor=uploader,
            request_id="scope-test",
        )

    use("1", "import", "other")
    with pytest.raises(ApiError):
        upload_one()
    assert not active(service)
    use("1", "import")
    upload_one()
    uid = active(service)[0].line_uid
    assert (
        service.list_imports(status=None, from_date=None, to_date=None, page=1, page_size=10).total
        == 1
    )
    use("1", "imports-view", "other")
    assert not active(service)
    assert (
        service.list_imports(status=None, from_date=None, to_date=None, page=1, page_size=10).total
        == 0
    )

    def submit(action, kind, version, *, account="BOC_CNY", payload=None, reason=None):
        use("1", action, account)
        return service.post_event(
            uid,
            CashflowLineEventRequest(
                kind=kind,
                expected_version=version,
                idempotency_key=f"check-{version}-{kind}",
                payload=payload or {},
                reason=reason,
            ),
            actor="1",
            request_id="test",
        )

    submit("edit-text", "set_text", 0, payload={"memo": "经办"})
    with pytest.raises(ApiError):
        submit("review1", "review1_pass", 1, account="other")
    with pytest.raises(ApiError):
        submit("review1", "review1_reject", 1, reason="核对")
    with pytest.raises(J.EventRejectedError):
        submit("review2", "review2_pass", 1)
    assert submit("review1", "review1_pass", 1).stage == J.STAGE_OK1
    with pytest.raises(ApiError):
        submit("review1", "review2_pass", 2)
    with pytest.raises(ApiError):
        submit("review2", "review2_reject", 2, reason="核对")
    assert submit("reject2", "review2_reject", 2, reason="核对").stage == J.STAGE_REJ2
    assert submit("reject1", "review1_reject", 3, reason="核对").stage == J.STAGE_REJ1
    assert submit("review1", "review1_pass", 4).stage == J.STAGE_OK1
    assert submit("review2", "review2_pass", 5).stage == J.STAGE_OK2
    events = session.scalars(
        select(FinanceCashLineEvent).where(FinanceCashLineEvent.line_uid == uid)
    ).all()
    assert len(events) == 6
    assert all(e.actor == "1" and e.request_id == "test" for e in events)
    assert session.get(FinanceCashImport, BATCH_1).uploader == uploader


def test_final_line_locks_past_month_before_upload_or_pair(service, session, tmp_path):
    from app.core.api import ApiError
    from app.modules.finance_cashflow.month_guard import closed_months

    first, second = two_accounts(service)
    for version, kind in enumerate((J.KIND_REVIEW1_PASS, J.KIND_REVIEW2_PASS)):
        event(service, second.line_uid, kind, expected_version=version)
    assert active(service, second.account_key)[0].month_closed
    assert not active(service, first.account_key)[0].month_closed
    with pytest.raises(ApiError, match="CASHFLOW_MONTH_CLOSED"):
        send_pair(service, pair_request("pair", [first, second], versions=[0, 2]))
    assert_unpaired(service, session, [first, second], [0, 2])
    bank = S.BOC_A if second.account_key == "BOC_CNY" else S.BOC_B
    before = list(tmp_path.rglob("*"))
    with pytest.raises(ApiError, match="CASHFLOW_MONTH_CLOSED"):
        upload(service, S.boc(bank, boc_rows(prefix="NEW", n=2)))
    assert before == list(tmp_path.rglob("*"))
    assert len(closed_months(session, {second.account_key})) == 1
    with pytest.raises(ApiError, match="CASHFLOW_MONTH_CLOSED"):
        event(
            service,
            second.line_uid,
            J.KIND_SET_TEXT,
            payload={"memo": "locked"},
            expected_version=2,
        )


def test_scoped_computation_keeps_amounts_and_hides_external_pair(service, session):
    from app.core.auth import Principal
    from app.modules.finance_cashflow.access import PAGE, JournalAccess

    first, second = two_accounts(service)
    send_pair(service, pair_request("pair", [first, second]))
    complete = active(service, first.account_key)[0]
    service.access = JournalAccess(
        Principal("19", frozenset({PAGE})), frozenset({first.account_key})
    )
    scoped = active(service)
    assert len(scoped) == 1
    assert scoped[0].amount_cny == complete.amount_cny
    assert scoped[0].manual_pair is None and scoped[0].pair_id is None
    assert second.account_key not in str(service.list_anomalies())


def test_restore_void_counts_do_not_mutate_shared_lines(service, session):
    from app.core.auth import Principal
    from app.modules.finance_cashflow.access import PAGE, PREFIX, JournalAccess

    rows = boc_rows("UNDO", 3)
    upload(service, S.boc(S.BOC_A, rows), batch=BATCH_1)
    upload(service, S.boc(S.BOC_A, rows[:2], range_=("20261001", "20261029")), batch=BATCH_2)
    service.access = JournalAccess(
        Principal("1", frozenset({PAGE, PREFIX + "imports-view", PREFIX + "void-import"})),
        frozenset({"BOC_CNY"}),
    )
    impact = service.get_import(BATCH_1).void_impact
    assert impact == dict(total=3, shared=2, reviewed=0, locked=0)
    assert len(active(service, "BOC_CNY")) == 3
    service.void_import(BATCH_1, reason="test", actor="1")
    assert len(active(service, "BOC_CNY")) == 2
