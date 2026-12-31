import ast
import runpy
from collections.abc import Iterator
from contextlib import nullcontext
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

import alembic
from app.core.config import SettingsError, get_settings

BACKEND_ROOT = Path(__file__).resolve().parents[2]
SYNTHETIC_DATABASE_URL = (
    "postgresql+psycopg://synthetic_user:synthetic_password@localhost/synthetic_db"
)
WALMART_HEAD_REVISION = "20261020_0047_walmart_order_identity_guard"
DOMESTIC_HEAD_REVISION = "20261022_0053_domestic_packing_production_compat"
MERGED_HEAD_REVISION = "20261022_0054_merge_walmart_identity_and_domestic_packing"
KEYWORD_MERGE_REVISION = "20261023_0056_merge_decodo_keyword_heads"
KEYWORD_HEAD_REVISION = "20261025_0058_keyword_internal_default"
BUSINESS_CONNECTOR_HEAD_REVISION = "20261025_0059_business_connector_control"
LISTING_INTEGRATION_HEAD_REVISION = "20261026_0060_merge_listing_business_heads"
FINAL_HEAD_REVISION = "20261028_0067_merge_pmc_main"
WALMART_REMOTE_HEAD_REVISION = "20261029_0068_walmart_remote_jobs"
WALMART_GATEWAY_LEDGER_REVISION = "20261031_0069_walmart_gateway_ledger"
SKILL_0070_REVISION = "20261102_0070_ai_skill_soft_delete"
SKILL_0071_REVISION = "20261102_0071_skill_lib"
FINANCE_CASHFLOW_REVISION = "20261104_0072_finance_cashflow"
LISTING_0073_REVISION = "20261105_0073_wfs_la_lock"
LISTING_0074_REVISION = "20261105_0074_listing_lifecycle_manual"
LISTING_0075_REVISION = "20261105_0075_listing_lifecycle_auto"
LISTING_0076_REVISION = "20261105_0076_listing_product_tags"
FINANCE_APPROVALS_REVISION = "20261105_0077_finance_approvals"
FINANCE_JOURNAL_EDIT_REVISION = "20261105_0078_finance_journal_edit_split"
LINGXING_FX_REVISION = "20261105_0079_lingxing_fx_rate"
FINANCE_JOURNAL_ROUND3_REVISION = "20261105_0080_finance_journal_round3"
FINANCE_PAYONEER_REVISION = "20261105_0081_finance_payoneer_statement"
CLEARANCE_0082_REVISION = "20261108_0082_clearance_center"
FINANCE_WALMART_BILLS_REVISION = "20261108_0084_finance_walmart_bills"
FINANCE_PAYOUT_RECON_REVISION = "20261110_0085_finance_payout_recon"
FINANCE_JOURNAL_0086_REVISION = "20261111_0086_finance_journal_cny_alert_close"
NEW_PRODUCT_TRACKING_0088_REVISION = "20261112_0088_new_product_tracking_foundation"
FINANCE_APPROVAL_ORG_0089_REVISION = "20261113_0089_finance_approval_second_company"
FINANCE_WFS_FEES_0090_REVISION = "20261113_0090_finance_wfs_fees"
FINANCE_WFS_REPORTS_0091_REVISION = "20261113_0091_finance_wfs_fee_reports"
ROLE_PAGE_0092_REVISION = "20261115_0092_role_page_catalog_alignment"
NP_MARKET_COMPETITORS_0093_REVISION = "20261119_0093_np_market_competitors"
AD_CATALOG_0094_REVISION = "20261120_0094_walmart_ad_catalog"
SYNC_PROVIDER_ERROR_0095_REVISION = "20261124_0095_sync_work_item_provider_error"
SETTLEMENT_PROFIT_V3_0096_REVISION = "20261125_0096_settlement_profit_v3_tables"
RECON_PAYOUT_0097_REVISION = "20261126_0097_walmart_bill_periods_recon_payout"
WFS_COST_VALUATION_FLOW_0098_REVISION = "20261126_0098_wfs_cost_valuation_flow"
FIN_SHIPPING_DETAIL_SYNCED_0099_REVISION = "20261126_0099_fin_shipping_list_detail_synced_at"
SKU_AD_PROGRESS_0100_REVISION = "20261127_0100_sku_ad_progress_foundation"
ORDER_REVIEW_PERMISSIONS_0101_REVISION = "20261127_0101_finance_order_review_permissions"
WOOCOMMERCE_CONFIG_0102_REVISION = "20261128_0102_woocommerce_store_config"
WOOCOMMERCE_PRODUCTS_0104_REVISION = "20261128_0104_woocommerce_products"
SETTLEMENT_RECALC_QUEUE_0105_REVISION = "20261128_0105_settlement_recalc_queue"
WALMART_SEM_ADS_0106_REVISION = "20261201_0106_walmart_sem_ads"
NP_PERFORMANCE_REMARKS_0107_REVISION = "20261203_0107_np_performance_remarks"
DOMESTIC_PACKING_MATERIALS_0108_REVISION = "20261204_0108_domestic_packing_materials"
DOMESTIC_BAGS_PER_BOX_0109_REVISION = "20261204_0109_domestic_bags_per_box_limit"
DOMESTIC_PACKING_PRINT_REVIEW_0110_REVISION = "20261204_0110_domestic_packing_print_review"
REVIEW_ACTION_COMMENT_0111_REVISION = "20261207_0111_review_action_comment_only_for_reject"
SETTLEMENT_ORDER_NOS_0112_REVISION = "20261207_0112_settlement_order_lines_purchase_order_no"
WFS_STORE_SETTINGS_0113_REVISION = "20261208_0113_wfs_store_settings"
WFS_PENDING_CREATION_0114_REVISION = "20261208_0114_wfs_pending_creation"
SETTLEMENT_RECALC_GOVERNANCE_0115_REVISION = "20261209_0115_settlement_recalc_governance"
LISTING_HISTORY_0116_REVISION = "20261210_0116_listing_history_nullable_first_date"
WOO_AUTO_PUBLISH_0117_REVISION = "20261211_0117_woo_auto_publish"
ORDER_REVIEW_COST_CELL_0118_REVISION = "20261211_0118_order_review_cost_cell_entry"
WFS_FEE_REPORT_SYNC_0119_REVISION = "20261212_0119_wfs_fee_report_sync"
LISTING_DAILY_0120_REVISION = "20261214_0120_listing_rerun"
SETTLEMENT_PROFIT_STORE_MONTH_0121_REVISION = "20261214_0121_settlement_profit_store_month"
WOO_SITE_COVERAGE_0122_REVISION = "20261215_0122_woo_site_coverage"
NOTIFICATION_QUARANTINE_0124_REVISION = "20261218_0124_notification_quarantine"
SETTLEMENT_PROFIT_REVIEW_0123_REVISION = "20261215_0123_settlement_profit_review_permissions"
PMC_WFS_LINGXING_SHIPMENTS_0124_REVISION = "20261216_0124_pmc_wfs_lingxing_shipments"
BOARD_REVISION = "20261223_0133_pmc_wfs_shipment_board"
ADS_BILLING_REVISION = "20261223_0133_ads_billing"
ADS_PMC_MERGE_REVISION = "20261223_0134_ads_pmc_merge"
ADS_EVIDENCE_REVISION = "20261224_0139_ads_evidence"
ADS_PERMISSION_REVISION = "20261223_0135_ads_permission"
WFS_PERIOD_AMOUNT = "20261224_0136_wfs_period_amount"
WFS_AMOUNT_EDITS = "20261224_0137_wfs_amount_edits"
WFS_PERIOD_REVIEW = "20261224_0138_wfs_period_review"
STUDIO_MERGE_REVISION = "20261219_0126_notice_main_merge"
BASE_LINKAGE_0154_REVISION = "20261226_0154_base_data_linkage"
WFS_RATES_0155_REVISION = "20261226_0155_wfs_operating_rates"
WFS_ORDER_UNIT_REVISION = "20261226_0156_wfs_order_unit"
BASE_CAPTURE_0157_REVISION = "20261226_0157_base_data_capture"
ADS_FOUNDATION = "20261228_0158_ads_foundation"
ADS_WITHDRAW = "20261229_0159_ads_withdraw"
SKU_CAPTURE = "20261229_0160_sku_capture"
SHOPIFY_REVISION = "20261229_0161_shopify"
ADS_DAILY_REVISION = "20261221_0127_ads_daily"
RBAC_CATALOG_REVISION = "20261221_0129_new_product_action_catalog"
PACKING_PRINT_KIND_REVISION = "20261223_0132_domestic_packing_print_kind"
ADS_RBAC_MERGE_REVISION = "20261221_0130_ads_rbac_merge"
FINANCE_0083_REVISION = "20261109_0083_finance_sem_unallocated_lines"
WFS_DETECTION_HEAD_REVISION = "20261026_0061_wfs_fee_detection_evidence"
SYNC_ANOMALY_HEAD_REVISION = "20261027_0062_sync_anomaly_center"
AI_RUNTIME_PREVIOUS_REVISION = "20261027_0063_ai_runtime"
AI_RUNTIME_HEAD_REVISION = "20261027_0064_ai_runtime_skill_context"
LISTING_EVALUATION_REVISION = "20261028_0065_listing_evaluation_runs"
WALMART_MONITOR_PROJECTION_HEAD_REVISION = "20261028_0066_walmart_monitor_listing_projection"


@pytest.fixture(autouse=True)
def clear_settings_cache() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def run_offline_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    configured: dict[str, Any] = {}
    fake_context = SimpleNamespace(
        config=SimpleNamespace(config_file_name=None),
        configure=lambda **values: configured.update(values),
        begin_transaction=nullcontext,
        run_migrations=lambda: None,
        is_offline_mode=lambda: True,
    )
    monkeypatch.setattr(alembic, "context", fake_context)
    runpy.run_path(str(BACKEND_ROOT / "alembic" / "env.py"))
    return configured


def test_ads_evidence_index_is_concurrent_in_both_directions() -> None:
    script = ScriptDirectory.from_config(Config(str(BACKEND_ROOT / "alembic.ini")))
    migration = script.get_revision(ADS_EVIDENCE_REVISION).module
    output = StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output}
    )
    with Operations.context(context):
        migration.upgrade()
        migration.downgrade()
    sql = " ".join(output.getvalue().split())
    assert (
        "COMMIT; CREATE INDEX CONCURRENTLY ix_ad_source_obs_blob_scope "
        "ON dwd_walmart_ad_source_observations "
        "(source_blob_id, source_account_ref, business_date_la); BEGIN;" in sql
    )
    assert "COMMIT; DROP INDEX CONCURRENTLY ix_ad_source_obs_blob_scope; BEGIN;" in sql


@pytest.mark.parametrize(
    ("destination", "concurrent"),
    [(WFS_PERIOD_REVIEW, True), ("20261102_0070_ai_skill_soft_delete", False), ("-8", False)],
)
def test_ads_evidence_rollback_does_not_commit_before_later_guards(destination, concurrent):
    script = ScriptDirectory.from_config(Config(str(BACKEND_ROOT / "alembic.ini")))
    output = StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql",
        opts={"as_sql": True, "output_buffer": output, "destination_rev": destination},
    )
    with Operations.context(context):
        script.get_revision(ADS_EVIDENCE_REVISION).module.downgrade()
    sql = " ".join(output.getvalue().split())
    if concurrent:
        assert "COMMIT; DROP INDEX CONCURRENTLY ix_ad_source_obs_blob_scope; BEGIN;" in sql
    else:
        assert sql == "DROP INDEX ix_ad_source_obs_blob_scope;"


def test_alembic_scaffold_loads_offline_with_current_revision_chain() -> None:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    script = ScriptDirectory.from_config(config)

    assert config.get_main_option("sqlalchemy.url") is None
    assert set(script.get_revision(FINAL_HEAD_REVISION).down_revision) == {
        "20261028_0062_packing_pending_edit",
        WALMART_MONITOR_PROJECTION_HEAD_REVISION,
    }
    assert (
        script.get_revision("20261028_0062_packing_pending_edit").down_revision
        == "20261027_0061_merge_purchase_main"
    )
    assert set(script.get_revision("20261027_0061_merge_purchase_main").down_revision) == {
        "20261026_0055_purchase_board_draft_no",
        LISTING_INTEGRATION_HEAD_REVISION,
    }
    chain = [
        ADS_PERMISSION_REVISION,
        WFS_PERIOD_AMOUNT,
        WFS_AMOUNT_EDITS,
        WFS_PERIOD_REVIEW,
        ADS_EVIDENCE_REVISION,
        "20261224_0140_a02",
        "20261224_0141_a03",
        "20261224_0142_a04",
        "20261224_0143_a05",
        "20261224_0144_cash_scope",
        "20261224_0145_j01g",
        "20261224_0146_wfs_actions",
        "20261225_0147_restore_actions",
        "20261225_0148_permissions_only",
        "20261226_0149_sem_stores",
        "20261226_0150_types_large",
        "20261226_0151_types_small",
        "20261226_0152_wfs_address",
        "20261227_0152_wfs_po_lookup",
        "20261227_0153_period_batches",
        "20261225_0132_alert_script_state",
        BASE_LINKAGE_0154_REVISION,
        WFS_RATES_0155_REVISION,
        WFS_ORDER_UNIT_REVISION,
        BASE_CAPTURE_0157_REVISION,
        ADS_FOUNDATION,
        ADS_WITHDRAW,
        SKU_CAPTURE,
        SHOPIFY_REVISION,
        "20261230_0162_wfs_cancel",
        "20261230_0163_ads_progress",
        "20261230_0164_wfs_review",
        "20261230_0165_clearance_expiry",
        "20261230_0166_listing_match",
        "20261231_0167_sales_spec",
        "20261231_0168_sample_fees",
    ]
    assert script.get_heads() == ["20261231_0171_pack_release"]
    assert (
        script.get_revision("20261231_0171_pack_release").down_revision
        == "20261231_0170_finance_merge"
    )
    assert set(script.get_revision("20261231_0170_finance_merge").down_revision) == {
        chain[-1],
        "20261231_0169_approval_merge",
    }
    assert set(script.get_revision("20261231_0169_approval_merge").down_revision) == {
        "20261231_0167_sales_spec",
        "20261231_0168_approval_view",
    }
    assert script.get_revision(WFS_ORDER_UNIT_REVISION).down_revision == WFS_RATES_0155_REVISION
    assert script.get_revision(WFS_RATES_0155_REVISION).down_revision == BASE_LINKAGE_0154_REVISION
    assert script.get_revision(BASE_CAPTURE_0157_REVISION).down_revision == WFS_ORDER_UNIT_REVISION
    linkage = script.get_revision(BASE_LINKAGE_0154_REVISION)
    assert linkage.down_revision == "20261225_0132_alert_script_state"
    for previous, current in zip(chain, chain[1:], strict=False):
        assert script.get_revision(current).down_revision == previous
    assert script.get_revision(ADS_PERMISSION_REVISION).down_revision == ADS_PMC_MERGE_REVISION
    assert set(script.get_revision(ADS_PMC_MERGE_REVISION).down_revision) == {
        ADS_BILLING_REVISION,
        BOARD_REVISION,
    }
    assert script.get_revision(ADS_BILLING_REVISION).down_revision == PACKING_PRINT_KIND_REVISION
    assert script.get_revision(BOARD_REVISION).down_revision == PACKING_PRINT_KIND_REVISION
    assert script.get_revision(PACKING_PRINT_KIND_REVISION).down_revision == "20261222_0131_wfs_ref"
    assert script.get_revision("20261222_0131_wfs_ref").down_revision == ADS_RBAC_MERGE_REVISION
    assert set(script.get_revision(ADS_RBAC_MERGE_REVISION).down_revision) == {
        ADS_DAILY_REVISION,
        RBAC_CATALOG_REVISION,
    }
    assert script.get_revision(ADS_DAILY_REVISION).down_revision == STUDIO_MERGE_REVISION
    assert (
        script.get_revision(RBAC_CATALOG_REVISION).down_revision
        == "20261219_0128_user_scope_denials"
    )
    assert (
        script.get_revision("20261219_0128_user_scope_denials").down_revision
        == "20261219_0127_woocommerce_catalog_permission"
    )
    assert (
        script.get_revision("20261219_0127_woocommerce_catalog_permission").down_revision
        == STUDIO_MERGE_REVISION
    )
    assert set(script.get_revision(STUDIO_MERGE_REVISION).down_revision) == {
        "20261218_0125_notice_studio",
        PMC_WFS_LINGXING_SHIPMENTS_0124_REVISION,
    }
    assert set(script.get_revision("20261218_0125_notice_studio").down_revision) == {
        "20261217_0123_notification_pilot",
        NOTIFICATION_QUARANTINE_0124_REVISION,
    }
    assert (
        script.get_revision("20261217_0123_notification_pilot").down_revision
        == WOO_SITE_COVERAGE_0122_REVISION
    )
    assert (
        script.get_revision(NOTIFICATION_QUARANTINE_0124_REVISION).down_revision
        == WOO_SITE_COVERAGE_0122_REVISION
    )
    assert (
        script.get_revision(PMC_WFS_LINGXING_SHIPMENTS_0124_REVISION).down_revision
        == SETTLEMENT_PROFIT_REVIEW_0123_REVISION
    )
    assert (
        script.get_revision(SETTLEMENT_PROFIT_REVIEW_0123_REVISION).down_revision
        == WOO_SITE_COVERAGE_0122_REVISION
    )
    assert (
        script.get_revision(WOO_SITE_COVERAGE_0122_REVISION).down_revision
        == SETTLEMENT_PROFIT_STORE_MONTH_0121_REVISION
    )
    assert (
        script.get_revision(SETTLEMENT_PROFIT_STORE_MONTH_0121_REVISION).down_revision
        == LISTING_DAILY_0120_REVISION
    )
    assert (
        script.get_revision(LISTING_DAILY_0120_REVISION).down_revision
        == WFS_FEE_REPORT_SYNC_0119_REVISION
    )
    assert (
        script.get_revision(WFS_FEE_REPORT_SYNC_0119_REVISION).down_revision
        == ORDER_REVIEW_COST_CELL_0118_REVISION
    )
    assert (
        script.get_revision(ORDER_REVIEW_COST_CELL_0118_REVISION).down_revision
        == WOO_AUTO_PUBLISH_0117_REVISION
    )
    assert (
        script.get_revision(WOO_AUTO_PUBLISH_0117_REVISION).down_revision
        == LISTING_HISTORY_0116_REVISION
    )
    assert (
        script.get_revision(LISTING_HISTORY_0116_REVISION).down_revision
        == SETTLEMENT_RECALC_GOVERNANCE_0115_REVISION
    )
    assert (
        script.get_revision(SETTLEMENT_RECALC_GOVERNANCE_0115_REVISION).down_revision
        == WFS_PENDING_CREATION_0114_REVISION
    )
    assert (
        script.get_revision(WFS_PENDING_CREATION_0114_REVISION).down_revision
        == WFS_STORE_SETTINGS_0113_REVISION
    )
    assert (
        script.get_revision(WFS_STORE_SETTINGS_0113_REVISION).down_revision
        == SETTLEMENT_ORDER_NOS_0112_REVISION
    )
    assert (
        script.get_revision(SETTLEMENT_ORDER_NOS_0112_REVISION).down_revision
        == REVIEW_ACTION_COMMENT_0111_REVISION
    )
    assert (
        script.get_revision(REVIEW_ACTION_COMMENT_0111_REVISION).down_revision
        == DOMESTIC_PACKING_PRINT_REVIEW_0110_REVISION
    )
    assert (
        script.get_revision(DOMESTIC_PACKING_PRINT_REVIEW_0110_REVISION).down_revision
        == DOMESTIC_BAGS_PER_BOX_0109_REVISION
    )
    assert (
        script.get_revision(DOMESTIC_BAGS_PER_BOX_0109_REVISION).down_revision
        == DOMESTIC_PACKING_MATERIALS_0108_REVISION
    )
    assert (
        script.get_revision(DOMESTIC_PACKING_MATERIALS_0108_REVISION).down_revision
        == NP_PERFORMANCE_REMARKS_0107_REVISION
    )
    assert (
        script.get_revision(NP_PERFORMANCE_REMARKS_0107_REVISION).down_revision
        == WALMART_SEM_ADS_0106_REVISION
    )
    assert (
        script.get_revision(WALMART_SEM_ADS_0106_REVISION).down_revision
        == SETTLEMENT_RECALC_QUEUE_0105_REVISION
    )
    assert (
        script.get_revision(SETTLEMENT_RECALC_QUEUE_0105_REVISION).down_revision
        == WOOCOMMERCE_PRODUCTS_0104_REVISION
    )
    assert (
        script.get_revision(WOOCOMMERCE_PRODUCTS_0104_REVISION).down_revision
        == "20261128_0103_sku_purchase_listing_identity"
    )
    assert (
        script.get_revision("20261128_0103_sku_purchase_listing_identity").down_revision
        == "20261128_0102_woocommerce_store_config"
    )
    assert (
        script.get_revision(WOOCOMMERCE_CONFIG_0102_REVISION).down_revision
        == "20261127_0101_finance_order_review_permissions"
    )

    assert (
        script.get_revision(ORDER_REVIEW_PERMISSIONS_0101_REVISION).down_revision
        == SKU_AD_PROGRESS_0100_REVISION
    )
    assert (
        script.get_revision(SKU_AD_PROGRESS_0100_REVISION).down_revision
        == FIN_SHIPPING_DETAIL_SYNCED_0099_REVISION
    )
    assert (
        script.get_revision(FIN_SHIPPING_DETAIL_SYNCED_0099_REVISION).down_revision
        == WFS_COST_VALUATION_FLOW_0098_REVISION
    )
    assert (
        script.get_revision(WFS_COST_VALUATION_FLOW_0098_REVISION).down_revision
        == RECON_PAYOUT_0097_REVISION
    )
    assert (
        script.get_revision(RECON_PAYOUT_0097_REVISION).down_revision
        == SETTLEMENT_PROFIT_V3_0096_REVISION
    )
    assert (
        script.get_revision(SETTLEMENT_PROFIT_V3_0096_REVISION).down_revision
        == SYNC_PROVIDER_ERROR_0095_REVISION
    )
    assert (
        script.get_revision(SYNC_PROVIDER_ERROR_0095_REVISION).down_revision
        == AD_CATALOG_0094_REVISION
    )
    assert (
        script.get_revision(AD_CATALOG_0094_REVISION).down_revision
        == NP_MARKET_COMPETITORS_0093_REVISION
    )
    assert (
        script.get_revision(NP_MARKET_COMPETITORS_0093_REVISION).down_revision
        == ROLE_PAGE_0092_REVISION
    )
    assert (
        script.get_revision(ROLE_PAGE_0092_REVISION).down_revision
        == FINANCE_WFS_REPORTS_0091_REVISION
    )
    assert (
        script.get_revision(FINANCE_WFS_REPORTS_0091_REVISION).down_revision
        == FINANCE_WFS_FEES_0090_REVISION
    )
    assert (
        script.get_revision(FINANCE_WFS_FEES_0090_REVISION).down_revision
        == FINANCE_APPROVAL_ORG_0089_REVISION
    )
    assert (
        script.get_revision(FINANCE_APPROVAL_ORG_0089_REVISION).down_revision
        == NEW_PRODUCT_TRACKING_0088_REVISION
    )
    assert (
        script.get_revision(FINANCE_JOURNAL_0086_REVISION).down_revision
        == FINANCE_PAYOUT_RECON_REVISION
    )
    assert (
        script.get_revision(FINANCE_PAYOUT_RECON_REVISION).down_revision
        == FINANCE_WALMART_BILLS_REVISION
    )
    assert (
        script.get_revision(FINANCE_WALMART_BILLS_REVISION).down_revision == FINANCE_0083_REVISION
    )
    assert script.get_revision(FINANCE_0083_REVISION).down_revision == CLEARANCE_0082_REVISION
    assert script.get_revision(CLEARANCE_0082_REVISION).down_revision == FINANCE_PAYONEER_REVISION
    assert (
        script.get_revision(FINANCE_PAYONEER_REVISION).down_revision
        == FINANCE_JOURNAL_ROUND3_REVISION
    )
    assert (
        script.get_revision(FINANCE_JOURNAL_ROUND3_REVISION).down_revision == LINGXING_FX_REVISION
    )
    assert script.get_revision(LINGXING_FX_REVISION).down_revision == FINANCE_JOURNAL_EDIT_REVISION
    assert (
        script.get_revision(FINANCE_JOURNAL_EDIT_REVISION).down_revision
        == FINANCE_APPROVALS_REVISION
    )
    assert script.get_revision(FINANCE_APPROVALS_REVISION).down_revision == LISTING_0076_REVISION
    assert script.get_revision(LISTING_0073_REVISION).down_revision == FINANCE_CASHFLOW_REVISION
    assert script.get_revision(LISTING_0074_REVISION).down_revision == LISTING_0073_REVISION
    assert script.get_revision(LISTING_0075_REVISION).down_revision == LISTING_0074_REVISION
    assert script.get_revision(LISTING_0076_REVISION).down_revision == LISTING_0075_REVISION
    assert script.get_revision(FINANCE_APPROVALS_REVISION).down_revision == LISTING_0076_REVISION
    assert (
        script.get_revision(FINANCE_JOURNAL_EDIT_REVISION).down_revision
        == FINANCE_APPROVALS_REVISION
    )
    assert script.get_revision(WALMART_REMOTE_HEAD_REVISION).down_revision == FINAL_HEAD_REVISION
    assert (
        script.get_revision(WALMART_GATEWAY_LEDGER_REVISION).down_revision
        == WALMART_REMOTE_HEAD_REVISION
    )
    assert script.get_revision(SKILL_0070_REVISION).down_revision == WALMART_GATEWAY_LEDGER_REVISION
    assert script.get_revision(SKILL_0071_REVISION).down_revision == SKILL_0070_REVISION
    assert (
        script.get_revision(WALMART_MONITOR_PROJECTION_HEAD_REVISION).down_revision
        == LISTING_EVALUATION_REVISION
    )
    assert (
        script.get_revision(LISTING_EVALUATION_REVISION).down_revision == AI_RUNTIME_HEAD_REVISION
    )
    assert (
        script.get_revision(AI_RUNTIME_HEAD_REVISION).down_revision == AI_RUNTIME_PREVIOUS_REVISION
    )
    assert (
        script.get_revision(AI_RUNTIME_PREVIOUS_REVISION).down_revision
        == SYNC_ANOMALY_HEAD_REVISION
    )
    assert (
        script.get_revision(SYNC_ANOMALY_HEAD_REVISION).down_revision == WFS_DETECTION_HEAD_REVISION
    )
    assert (
        script.get_revision(WFS_DETECTION_HEAD_REVISION).down_revision
        == LISTING_INTEGRATION_HEAD_REVISION
    )
    assert set(script.get_revision(LISTING_INTEGRATION_HEAD_REVISION).down_revision) == {
        "20261025_0055_listing_grade_rule_versions",
        BUSINESS_CONNECTOR_HEAD_REVISION,
    }
    assert (
        script.get_revision(BUSINESS_CONNECTOR_HEAD_REVISION).down_revision == KEYWORD_HEAD_REVISION
    )
    assert (
        script.get_revision(KEYWORD_HEAD_REVISION).down_revision
        == "20261024_0057_keyword_rule_decisions"
    )
    assert (
        script.get_revision("20261024_0057_keyword_rule_decisions").down_revision
        == KEYWORD_MERGE_REVISION
    )
    assert set(script.get_revision(KEYWORD_MERGE_REVISION).down_revision) == {
        "20261022_0048_decodo_config_usage",
        "20261022_0048_walmart_monitor_raw_events",
        "20261023_0055_keyword_planning_core",
    }
    assert set(script.get_revision(MERGED_HEAD_REVISION).down_revision) == {
        WALMART_HEAD_REVISION,
        DOMESTIC_HEAD_REVISION,
    }
    assert (
        script.get_revision("20261015_0036_wfs_cases").down_revision
        == "20261014_0035_add_auth_rbac"
    )
    assert (
        script.get_revision("20261016_0037_approval_workbench").down_revision
        == "20261015_0036_wfs_cases"
    )
    assert (
        script.get_revision("20261016_0038_rbac_v2").down_revision
        == "20261016_0037_approval_workbench"
    )
    assert (
        script.get_revision("20261016_0039_retire_legacy_rbac_permissions").down_revision
        == "20261016_0038_rbac_v2"
    )
    assert (
        script.get_revision("20261016_0040_restrict_default_data_scopes").down_revision
        == "20261016_0039_retire_legacy_rbac_permissions"
    )
    assert (
        script.get_revision("20261016_0041_wfs_rbac_actions").down_revision
        == "20261016_0040_restrict_default_data_scopes"
    )
    assert (
        script.get_revision("20261017_0042_rbac_backfill").down_revision
        == "20261016_0041_wfs_rbac_actions"
    )
    assert (
        script.get_revision("20261017_0043_purchase_board_listing_item_source").down_revision
        == "20261017_0042_rbac_backfill"
    )
    assert (
        script.get_revision("20261019_0044_approval_flow").down_revision
        == "20261017_0043_purchase_board_listing_item_source"
    )
    assert (
        script.get_revision("20261019_0045_approval_scope").down_revision
        == "20261019_0044_approval_flow"
    )
    assert (
        script.get_revision("20261019_0046_operation_logs").down_revision
        == "20261019_0045_approval_scope"
    )
    assert (
        script.get_revision(WALMART_HEAD_REVISION).down_revision == "20261019_0046_operation_logs"
    )
    assert (
        script.get_revision("20261019_0047_domestic_warehouse_ods").down_revision
        == "20261019_0046_operation_logs"
    )
    expected_chain = (
        (
            "20261019_0048_domestic_warehouse_dwd_and_permission",
            "20261019_0047_domestic_warehouse_ods",
        ),
        (
            "20261020_0049_domestic_inbound_board",
            "20261019_0048_domestic_warehouse_dwd_and_permission",
        ),
        ("20261020_0050_domestic_packing_approval", "20261020_0049_domestic_inbound_board"),
        ("20261021_0051_domestic_packing_lifecycle", "20261020_0050_domestic_packing_approval"),
        ("20261021_0052_domestic_packing_manual", "20261021_0051_domestic_packing_lifecycle"),
        (DOMESTIC_HEAD_REVISION, "20261021_0052_domestic_packing_manual"),
    )
    for revision, parent in expected_chain:
        assert script.get_revision(revision).down_revision == parent
    assert len(WALMART_HEAD_REVISION) <= 128
    assert len(DOMESTIC_HEAD_REVISION) <= 128
    assert len(MERGED_HEAD_REVISION) <= 128
    revisions = {path.name for path in (BACKEND_ROOT / "alembic" / "versions").glob("*.py")}
    assert {
        "20260912_0003_add_integration_governance.py",
        "20260912_0004_add_integration_ods.py",
        "20260912_0005_add_lingxing_sku_dwd.py",
        "20260912_0006_add_sku_dws.py",
        "20260913_0007_add_product_management_bff.py",
        "20260914_0008_fix_data_lineage_uniqueness.py",
        "20260915_0009_add_media_image_assets.py",
        "20260916_0010_add_productinfo_business_hash.py",
        "20260917_0012_add_sample_and_refund_business_amounts.py",
        "20260917_0013_add_order_provider_identifiers.py",
        "20260918_0014_add_daily_sales_truth_fields.py",
        "20260918_0015_add_wfs_fee_actual_and_cases.py",
        "20260919_0016_add_pmc_purchase_ods.py",
        "20260922_0017_add_pmc_purchase_gate3_tables.py",
        "20260922_0014_create_after_sales_refund_items.py",
        "20260922_0015_add_after_sales_refund_loss_date.py",
        "20260922_0016_after_sales_refund_items_schema_repair.py",
        "20260922_0017_add_after_sales_refund_amount.py",
        "20260923_0018_merge_after_sales_pmc_heads.py",
        "20261006_0029_legacy_selected_mirror_tables.py",
        "20261007_0030_daily_sales_sem_ad_spend.py",
        "20261008_0031_order_profit_sem_ad_spend.py",
        "20261008_0032_order_profit_return_qty_refund_loss.py",
        "20261010_0033_add_wfs_low_price_surcharge.py",
        "20261013_0034_listing_wfs_first_stock.py",
        "20261014_0035_add_auth_rbac.py",
        "20261015_0036_wfs_cases.py",
        "20261016_0037_approval_workbench.py",
        "20261016_0038_rbac_v2.py",
        "20261016_0039_retire_legacy_rbac_permissions.py",
        "20261016_0040_restrict_default_data_scopes.py",
        "20261016_0041_wfs_rbac_actions.py",
        "20261017_0042_approval_rbac_backfill.py",
        "20261017_0043_purchase_board_listing_item_source.py",
        "20261019_0044_approval_flow.py",
        "20261019_0045_approval_scope.py",
        "20261019_0046_operation_logs.py",
        "20261020_0047_walmart_order_identity_guard.py",
        "20261019_0047_domestic_warehouse_ods.py",
        "20261019_0048_domestic_warehouse_dwd_and_permission.py",
        "20261020_0049_domestic_inbound_board.py",
        "20261020_0050_domestic_packing_approval.py",
        "20261021_0051_domestic_packing_lifecycle.py",
        "20261021_0052_domestic_packing_manual.py",
        "20261022_0053_domestic_packing_production_compat.py",
        "20261022_0054_merge_walmart_identity_and_domestic_packing.py",
    } <= revisions
    merge_revision = (
        BACKEND_ROOT
        / "alembic"
        / "versions"
        / "20261022_0054_merge_walmart_identity_and_domestic_packing.py"
    ).read_text(encoding="utf-8")
    assert "ops_domestic_packing_extra_allocations" in merge_revision
    assert "20261022_0055" not in merge_revision

    rbac_revision = (
        BACKEND_ROOT / "alembic" / "versions" / "20261017_0042_approval_rbac_backfill.py"
    ).read_text(encoding="utf-8")
    assert 'revision: str = "20261017_0042_rbac_backfill"' in rbac_revision
    assert '"source_account_refs_json"' in rbac_revision
    assert '"field:sales:order-profit:gross-profit"' in rbac_revision
    assert '"field:sales:order-profit:profit-margin"' in rbac_revision

    revision = (
        BACKEND_ROOT / "alembic" / "versions" / "20260910_0002_add_raw_lingxing_api.py"
    ).read_text(encoding="utf-8")
    assert revision.count('name=op.f("ck_raw_lingxing_api_api_path")') == 1
    assert '"ix_raw_lingxing_api_raw_hash"' in revision
    assert '"ix_raw_lingxing_api_object_type"' not in revision

    legacy_revision = (
        BACKEND_ROOT / "alembic" / "versions" / "20261006_0029_legacy_selected_mirror_tables.py"
    ).read_text(encoding="utf-8")
    assert "create schema if not exists legacy_mirror" in legacy_revision
    assert "legacy_mirror.biz_product_operation_log" in legacy_revision
    assert "legacy_mirror.event_wfs_fee_case" in legacy_revision
    assert "legacy_mirror.event_ops_action_log" in legacy_revision
    assert "legacy_mirror.raw_walmart_sem_csv" in legacy_revision
    assert "create table if not exists app_users" in legacy_revision


@pytest.mark.parametrize("migration_auth_value", [None, "false", "yes", "1", "on"])
def test_production_migration_requires_exact_migration_gate(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    migration_auth_value: str | None,
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", SYNTHETIC_DATABASE_URL)
    if migration_auth_value is None:
        monkeypatch.delenv("PRODUCTION_MIGRATIONS_AUTHORIZED", raising=False)
    else:
        monkeypatch.setenv("PRODUCTION_MIGRATIONS_AUTHORIZED", migration_auth_value)

    with pytest.raises(
        SettingsError,
        match="^Production migrations require separate authorization$",
    ) as error:
        run_offline_env(monkeypatch)

    assert SYNTHETIC_DATABASE_URL not in str(error.value)
    captured = capsys.readouterr()
    assert SYNTHETIC_DATABASE_URL not in captured.out
    assert SYNTHETIC_DATABASE_URL not in captured.err


@pytest.mark.parametrize("migration_auth_value", ["true", "TRUE", "True"])
def test_production_migration_accepts_explicit_migration_gate(
    monkeypatch: pytest.MonkeyPatch,
    migration_auth_value: str,
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", SYNTHETIC_DATABASE_URL)
    monkeypatch.setenv("PRODUCTION_MIGRATIONS_AUTHORIZED", migration_auth_value)

    configured = run_offline_env(monkeypatch)

    assert configured["url"].render_as_string(hide_password=False) == SYNTHETIC_DATABASE_URL


@pytest.mark.parametrize(
    ("app_env", "url_variable"),
    [("dev", "DATABASE_URL"), ("staging", "DATABASE_URL"), ("test", "TEST_DATABASE_URL")],
)
def test_nonproduction_migration_behavior_is_unchanged(
    monkeypatch: pytest.MonkeyPatch,
    app_env: str,
    url_variable: str,
) -> None:
    monkeypatch.setenv("APP_ENV", app_env)
    monkeypatch.setenv(url_variable, SYNTHETIC_DATABASE_URL)
    monkeypatch.delenv("PRODUCTION_MIGRATIONS_AUTHORIZED", raising=False)

    configured = run_offline_env(monkeypatch)

    assert configured["url"].render_as_string(hide_password=False) == SYNTHETIC_DATABASE_URL


def test_revision_files_have_unique_ids_and_form_one_connected_graph() -> None:
    revisions = []
    for path in (BACKEND_ROOT / "alembic" / "versions").glob("*.py"):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(
                    isinstance(target, ast.Name) and target.id == "revision" for target in targets
                ):
                    revisions.append(ast.literal_eval(node.value))
    assert len(revisions) == len(set(revisions)), "duplicate full Alembic revision ID"
    script = ScriptDirectory.from_config(Config(str(BACKEND_ROOT / "alembic.ini")))
    chain = [
        ADS_PERMISSION_REVISION,
        WFS_PERIOD_AMOUNT,
        WFS_AMOUNT_EDITS,
        WFS_PERIOD_REVIEW,
        ADS_EVIDENCE_REVISION,
        "20261224_0140_a02",
        "20261224_0141_a03",
        "20261224_0142_a04",
        "20261224_0143_a05",
        "20261224_0144_cash_scope",
        "20261224_0145_j01g",
        "20261224_0146_wfs_actions",
        "20261225_0147_restore_actions",
        "20261225_0148_permissions_only",
        "20261226_0149_sem_stores",
        "20261226_0150_types_large",
        "20261226_0151_types_small",
        "20261226_0152_wfs_address",
        "20261227_0152_wfs_po_lookup",
        "20261227_0153_period_batches",
        "20261225_0132_alert_script_state",
        BASE_LINKAGE_0154_REVISION,
        WFS_RATES_0155_REVISION,
        WFS_ORDER_UNIT_REVISION,
        BASE_CAPTURE_0157_REVISION,
        ADS_FOUNDATION,
        ADS_WITHDRAW,
        SKU_CAPTURE,
        SHOPIFY_REVISION,
        "20261230_0162_wfs_cancel",
        "20261230_0163_ads_progress",
        "20261230_0164_wfs_review",
        "20261230_0165_clearance_expiry",
        "20261230_0166_listing_match",
        "20261231_0167_sales_spec",
        "20261231_0168_sample_fees",
    ]
    assert script.get_heads() == ["20261231_0171_pack_release"]
    assert (
        script.get_revision("20261231_0171_pack_release").down_revision
        == "20261231_0170_finance_merge"
    )
    assert set(script.get_revision("20261231_0170_finance_merge").down_revision) == {
        chain[-1],
        "20261231_0169_approval_merge",
    }
    assert set(script.get_revision("20261231_0169_approval_merge").down_revision) == {
        "20261231_0167_sales_spec",
        "20261231_0168_approval_view",
    }
    for previous, current in zip(chain, chain[1:], strict=False):
        assert script.get_revision(current).down_revision == previous
    assert script.get_revision(ADS_PERMISSION_REVISION).down_revision == ADS_PMC_MERGE_REVISION
    assert set(script.get_revision(ADS_PMC_MERGE_REVISION).down_revision) == {
        ADS_BILLING_REVISION,
        BOARD_REVISION,
    }
    assert script.get_revision(ADS_BILLING_REVISION).down_revision == PACKING_PRINT_KIND_REVISION
    assert script.get_revision(BOARD_REVISION).down_revision == PACKING_PRINT_KIND_REVISION
    assert script.get_revision(PACKING_PRINT_KIND_REVISION).down_revision == "20261222_0131_wfs_ref"
    assert script.get_revision("20261222_0131_wfs_ref").down_revision == ADS_RBAC_MERGE_REVISION
    assert (
        script.get_revision("20261128_0103_sku_purchase_listing_identity").down_revision
        == "20261128_0102_woocommerce_store_config"
    )
    assert len(script.get_bases()) == 1
    assert {item.revision for item in script.walk_revisions()} == set(revisions)
