"""Offline capture migration contract. Real PostgreSQL acceptance is separate."""

import importlib.util
import io
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.modules.base_data_linkage.queue import SOURCE_KINDS, ImpactScope


@pytest.fixture(scope="module")
def migration():
    backend = Path(__file__).resolve().parents[3]
    path = backend / "alembic/versions/20261225_0152_base_data_capture.py"
    spec = importlib.util.spec_from_file_location("base_linkage_capture_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _render(operation):
    output = io.StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output}
    )
    with Operations.context(context):
        operation()
    return output.getvalue()


def test_capture_migration_chain(migration):
    assert migration.down_revision == "20261225_0151_wfs_order_unit"
    assert migration.revision == "20261225_0152_base_data_capture"


def test_capture_is_disabled_on_install(migration):
    sql = _render(migration.upgrade)
    assert len(migration.SOURCES) == 7
    for table in migration.SOURCES:
        assert f"AFTER INSERT OR UPDATE OR DELETE ON public.{table} " in sql
        assert f"ALTER TABLE public.{table} DISABLE TRIGGER {migration.TRIGGER}" in sql
    assert "ENABLE TRIGGER" not in sql


def test_capture_only_persists_intents(migration):
    sql = _render(migration.upgrade)
    assert sql.count("INSERT INTO public.gov_base_data_change_intents") == 1
    assert "fact_walmart_wfs_fee_actual" not in sql
    assert "gov_wfs_settlement_collections" not in sql
    assert "UPDATE public.mart_" not in sql
    assert "DELETE FROM public." not in sql
    assert "SECURITY DEFINER" not in sql


def test_scope_contract_matches_python(migration):
    scope = ImpactScope(account_wide=True).payload()
    for field in scope:
        assert f"'{field}'" in migration.SCOPE_SQL
    assert "date_to_exclusive" in migration.SCOPE_SQL


def test_supported_capture_source_kinds(migration):
    for kind in ("sku_detail", "sku_identity", "fx", "storage", "wfs_standard", "commission"):
        assert kind in SOURCE_KINDS
        assert f"'{kind}'" in migration.CAPTURE_SQL


def test_fx_scope_not_limited_to_sync_account(migration):
    sql = migration.CAPTURE_SQL
    assert "FOR account IN SELECT DISTINCT source_account_ref" in sql
    assert "fact_walmart_sales_item_daily" in sql
    assert "mart_order_profit_sku_day" in sql
    assert "'my_rate'" in sql
    assert "interval '1 month'" in migration.ROW_SCOPE_SQL


def test_identity_and_cost_changes_watched(migration):
    for field in (
        "source_snapshot_id",
        "purchase_cost_cny",
        "us_first_leg_cost",
        "owner_uid",
        "product_developer_uid",
        "mapping_status",
        "is_active",
        "sku",
        "deleted_at",
        "wfs_storage_rates_json",
        "identity_wfs_overrides_json",
        "commission_rate",
    ):
        assert f"'{field}'" in migration.CAPTURE_SQL
    assert "IS DISTINCT FROM" in migration.CAPTURE_SQL


def test_downgrade_keeps_queue_and_source_data(migration):
    sql = _render(migration.downgrade)
    assert sql.count("DROP TRIGGER") == len(migration.SOURCES)
    assert sql.count("DROP FUNCTION") == 4
    assert "DROP TABLE" not in sql
    assert "DELETE FROM" not in sql
