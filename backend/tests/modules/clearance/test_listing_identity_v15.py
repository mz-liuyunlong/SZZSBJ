"""Clearance V15 owner lookup must mirror Listing Management, never mix accounts."""

from types import SimpleNamespace

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.modules.clearance.read_only_listings import _owner_names_for_listings


def _session(rows, table_exists=True):
    engine = create_engine("sqlite://")
    if table_exists:
        with engine.begin() as conn:
            conn.exec_driver_sql("create table products (id text, sku text, deleted_at text)")
            conn.exec_driver_sql(
                "create table dwd_lingxing_sku_identity_index (id text, source_account_ref text, "
                "lingxing_sku_code text, product_id text, mapping_status text, is_active boolean)"
            )
            conn.exec_driver_sql(
                "create table dwd_lingxing_sku_product_info_current (identity_id text, "
                "source_account_ref text, lingxing_sku_code text, source_snapshot_id text, "
                "owner_name text, owner_uid text, product_developer_uid text, "
                "product_developer_name text)"
            )
            for i, (account, sku, owner) in enumerate(rows):
                conn.exec_driver_sql(
                    "insert into dwd_lingxing_sku_identity_index values (?,?,?,NULL,'unmapped',1)",
                    (str(i), account, sku),
                )
                conn.exec_driver_sql(
                    "insert into dwd_lingxing_sku_product_info_current "
                    "values (?,?,?,'snapshot',?,NULL,NULL,NULL)",
                    (str(i), account, sku, owner),
                )
    session = Session(engine)
    session.sqls = []

    @event.listens_for(engine, "before_cursor_execute")
    def capture(conn, cursor, statement, parameters, context, many):
        if not statement.lstrip().upper().startswith("PRAGMA"):
            session.sqls.append(statement)

    return session


def listing(account, sku):
    return SimpleNamespace(source_account_ref=account, local_sku=sku)


def test_owner_matches_account_and_local_sku_not_item_or_title():
    session = _session(
        [
            ("A", "SKU-1", "负责人甲"),
            ("B", "SKU-1", "负责人乙"),
            ("A", "SKU-2", "负责人丙"),
        ]
    )
    result = _owner_names_for_listings(session, [listing("A", "SKU-1"), listing("B", "SKU-1")])
    assert result == {("A", "SKU-1"): "负责人甲", ("B", "SKU-1"): "负责人乙"}
    assert len(session.sqls) == 1
    assert "a.candidates = 1" in session.sqls[-1]


def test_table_absent_returns_no_owner_and_executes_no_data_sql():
    session = _session([], table_exists=False)
    assert _owner_names_for_listings(session, [listing("A", "SKU-1")]) == {}
    assert session.sqls == []


def test_missing_or_blank_sku_does_not_query():
    session = _session([])
    assert _owner_names_for_listings(session, [listing("A", "")]) == {}
    assert session.sqls == []


def test_empty_owner_is_not_fabricated():
    session = _session([("A", "SKU-1", None)])
    assert _owner_names_for_listings(session, [listing("A", "SKU-1")]) == {("A", "SKU-1"): None}


def test_ambiguous_normalized_alias_never_picks_one_owner():
    with _session([("A", "sku-1", "甲"), ("A", " SKU-1 ", "乙")]) as session:
        assert _owner_names_for_listings(session, [listing("A", "SKU-1")]) == {("A", "SKU-1"): None}


def test_missing_owner_source_postgres_does_not_run_lookup():
    from unittest.mock import Mock

    session = Mock()
    session.get_bind.return_value.dialect.name = "postgresql"
    session.scalar.return_value = False
    assert _owner_names_for_listings(session, [listing("A", "SKU-1")]) == {}
    session.scalar.assert_called_once()
    session.execute.assert_not_called()
