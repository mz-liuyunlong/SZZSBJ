"""Run the production day-ranking query on isolated synthetic records."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.modules.alert_scripts import service
from app.modules.alert_scripts.sale_11_alert import evaluate_sale_11

NOW = datetime(2026, 12, 31, 1, 30, tzinfo=UTC)  # LA business day is Dec 30
KEY = "a|s|1"
OWNER = "ou_fixture"


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://")
    monkeypatch.setattr(service, "_owner_index", lambda s: {("a", "SKU"): ("owner", "运营甲")})
    monkeypatch.setattr(service, "_owner_open_ids", lambda s: {("a", "owner"): OWNER})
    with Session(engine) as s:
        con = s.connection().connection.driver_connection
        con.create_function("btrim", 2, lambda value, chars: (value or "").strip(chars))
        con.executescript("""
            CREATE TABLE mart_listing_management_current (
                source_account_ref text, store_id text, item_id text, msku text,
                product_grade text, wfs_available_quantity int, lifecycle_status text,
                local_sku text, local_name text, store_name text
            );
            CREATE TABLE listing_archive_states (
                source_account_ref text, store_id text, item_id text, is_archived int
            );
            CREATE TABLE ops_manual_operation_logs (
                source_account_ref text, store_id text, item_id text, log_date text,
                log_content text, source_kind text
            );
            CREATE TABLE ops_system_operation_events (
                source_account_ref text, store_id text, item_id text, event_date text,
                log_content text
            );
            INSERT INTO mart_listing_management_current VALUES
                ('a','s','1','MSKU','D',3,'打品期','SKU','商品','店铺');
            INSERT INTO ops_manual_operation_logs VALUES
                ('a','s','1','2026-11-30','旧记录','manual'),
                ('a','s','1','2026-12-01','　','legacy'),
                ('a','s','1','2026-12-06','', 'manual'),
                ('a','s','1','2026-12-06','', 'legacy'),
                ('a','s','1','2026-12-19',null, 'manual'),
                ('a','s','1','2026-12-31','未来日期','manual'),
                ('b','s','1','2026-12-30','其他账号','manual'),
                ('a','x','1','2026-12-30','其他店铺','manual'),
                ('a','s','3','2026-12-30','其他商品','manual');
            INSERT INTO ops_system_operation_events VALUES
                ('a','s','1','2026-12-19','系统事件'),
                ('a','s','1','2026-12-29','系统事件'),
                ('a','s','1','2026-12-30','系统事件');
        """)
        yield s
    engine.dispose()


def test_sparse_persisted_days_count_once_and_ignore_system_text(db):
    result = evaluate_sale_11(db, NOW)
    assert result.data_date.isoformat() == "2026-12-30"
    (message,) = result.messages
    assert message.target == OWNER and message.rule_code == "SALE-11"
    assert message.mark_keys == (KEY,)
    assert "2026-12-01 至 2026-12-30" in message.body
    assert "运营甲" in message.body and "商品" in message.body
    assert "系统事件" not in message.body
    muted = evaluate_sale_11(db, NOW, marked=frozenset({KEY}))
    assert not muted.messages and not muted.resolved_keys


@pytest.mark.parametrize("kind", ["manual", "legacy"])
def test_one_filled_note_anywhere_in_latest_five_clears_the_mark(db, kind):
    db.execute(
        text("""INSERT INTO ops_manual_operation_logs VALUES
        ('a','s','1','2026-12-06','今日无操作',:kind)"""),
        {"kind": kind},
    )
    result = evaluate_sale_11(db, NOW, marked=frozenset({KEY, "missing"}))
    assert not result.messages and result.resolved_keys == (KEY,)
    db.execute(
        text("UPDATE ops_manual_operation_logs SET log_content=' ' WHERE log_date='2026-12-06'")
    )
    assert evaluate_sale_11(db, NOW).messages


def test_fewer_than_five_distinct_days_cannot_alert_or_clear_marks(db):
    db.execute(text("DELETE FROM ops_manual_operation_logs WHERE log_date <= '2026-12-01'"))
    assert not evaluate_sale_11(db, NOW).messages
    assert not evaluate_sale_11(db, NOW, marked=frozenset({KEY})).resolved_keys
    db.execute(text("DELETE FROM mart_listing_management_current"))
    result = evaluate_sale_11(db, NOW, marked=frozenset({KEY}))
    assert result.skipped == "NO_LISTING_DATA" and not result.resolved_keys


@pytest.mark.parametrize(
    "change",
    [
        "lifecycle_status='测品期'",
        "lifecycle_status='清货期'",
        "lifecycle_status='断货期'",
        "lifecycle_status='已归档'",
        "product_grade='C'",
        "wfs_available_quantity=0",
    ],
)
def test_candidate_exit_resolves_existing_mark(db, change):
    db.execute(text(f"UPDATE mart_listing_management_current SET {change}"))
    result = evaluate_sale_11(db, NOW, marked=frozenset({KEY}))
    assert not result.messages and result.resolved_keys == (KEY,)


def test_active_archive_and_missing_owners(db):
    db.execute(text("UPDATE mart_listing_management_current SET local_sku=NULL"))
    assert evaluate_sale_11(db, NOW).messages[0].target == service.FALLBACK_OWNER_TARGET
    db.execute(text("INSERT INTO listing_archive_states VALUES ('a','s','1',1)"))
    assert not evaluate_sale_11(db, NOW).messages


def test_group_marks_are_per_listing_and_missing_source_is_not_recovery(db):
    db.execute(
        text("""INSERT INTO mart_listing_management_current VALUES
        ('a','s','2','MSKU','D',3,null,'SKU','另一商品','店铺')""")
    )
    db.execute(
        text("""INSERT INTO ops_system_operation_events
        SELECT 'a','s','2',log_date,'事件' FROM ops_manual_operation_logs""")
    )
    (message,) = evaluate_sale_11(db, NOW).messages
    assert message.mark_keys == (KEY, "a|s|2")
    (other,) = evaluate_sale_11(db, NOW, marked=frozenset({KEY})).messages
    assert other.mark_keys == ("a|s|2",)
    db.execute(text("DROP TABLE ops_manual_operation_logs"))
    with pytest.raises(SQLAlchemyError):
        evaluate_sale_11(db, NOW, marked=frozenset({KEY}))
