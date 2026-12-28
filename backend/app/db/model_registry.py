def register_productlist_sync_models() -> None:
    """Register ProductList ORM metadata; these imports are not business dependencies."""
    import app.modules.ads_search_terms.models
    import app.modules.finance_cashflow.models
    import app.modules.fx_rates.models
    import app.modules.integration_sync.models
    import app.modules.media_assets.models
    import app.modules.new_products.sku_ad_foundation_models  # noqa: F401
    import app.modules.operation_plans.models
    import app.modules.pmc_domestic.inbound_models
    import app.modules.pmc_domestic.models
    import app.modules.pmc_domestic.packing_models
    import app.modules.pmc_domestic.packing_stock_models
    import app.modules.pmc_domestic.warehouse_models
    import app.modules.pmc_purchase.gate3_models
    import app.modules.pmc_purchase.models
    import app.modules.pmc_wfs.board_models
    import app.modules.pmc_wfs.creation_models
    import app.modules.pmc_wfs.lingxing_models
    import app.modules.pmc_wfs.store_defaults_models
    import app.modules.product_management.models
    import app.modules.products.models
    import app.modules.sem_ads.models
    import app.modules.settlement_profit.models
    import app.modules.sku_detail.models
    import app.modules.walmart_bills.models
    import app.modules.walmart_bills.payout_models
    import app.modules.walmart_remote.models
    import app.modules.walmart_scf.persistence
    import app.modules.warehouse_wfs.inventory_flow_models
    import app.modules.warehouse_wfs.models
    import app.modules.wfs_fees.models  # noqa: F401
    import app.modules.wfs_fees.report_models  # noqa: F401
