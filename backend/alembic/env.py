import os
from logging.config import fileConfig

from alembic.ddl.postgresql import PostgresqlImpl
from sqlalchemy import Column, MetaData, PrimaryKeyConstraint, String, Table, create_engine, pool
from sqlalchemy.engine import URL, Connection

import app.models.raw_lingxing_api  # noqa: F401  # Register approved RAW metadata.
import app.modules.ads_foundation.models  # noqa: F401
import app.modules.base_data_linkage.models  # noqa: F401
import app.modules.data_pages.business_models  # noqa: F401  # Register sample/refund business models.
import app.modules.data_pages.models  # noqa: F401  # Register DATA-PAGES DIM/FACT/MART.
import app.modules.finance_cashflow.models  # noqa: F401  # Register finance cashflow.
import app.modules.fx_rates.models  # noqa: F401  # Register Lingxing FX rates.
import app.modules.integration_sync.models  # noqa: F401  # Register sync governance/ODS.
import app.modules.keyword_planning.models  # noqa: F401
import app.modules.listing_match.models  # noqa: F401
import app.modules.listing_rule_config.models  # noqa: F401  # Register Listing rule metadata.
import app.modules.new_products.ad_catalog_models  # noqa: F401  # Walmart ad 0094 catalog
import app.modules.new_products.models  # noqa: F401  # PR337_PHASE2_REAL_API_V1
import app.modules.new_products.sku_ad_foundation_models  # noqa: F401  # SKU/ad 0100
import app.modules.pmc_domestic.inbound_models  # noqa: F401
import app.modules.pmc_domestic.models  # noqa: F401  # Register domestic warehouse tables.
import app.modules.pmc_domestic.packing_models  # noqa: F401
import app.modules.pmc_domestic.packing_stock_models  # noqa: F401
import app.modules.pmc_domestic.warehouse_models  # noqa: F401
import app.modules.pmc_purchase.gate3_models  # noqa: F401  # Register PMC purchase Gate 3.
import app.modules.pmc_purchase.models  # noqa: F401  # Register PMC purchase ODS.
import app.modules.pmc_wfs.lingxing_models  # noqa: F401  # PMC WFS Lingxing shipment ODS.
import app.modules.product_management.models  # noqa: F401  # Register product management BFF.
import app.modules.products.models  # noqa: F401  # Register approved model metadata.
import app.modules.sem_ads.models  # noqa: F401  # Walmart SEM billing / performance 0106.
import app.modules.settlement_profit.models  # noqa: F401  # Settlement profit V3 tables.
import app.modules.sku_detail.models  # noqa: F401  # Register SKU DWD/DWS projections.
import app.modules.walmart_bills.models  # noqa: F401  # Register Walmart bill lines/periods.
import app.modules.walmart_bills.payout_models  # noqa: F401  # Register payout reconciliation.
import app.modules.walmart_monitor.models  # noqa: F401  # Register monitor RAW events.
import app.modules.warehouse_wfs.inventory_flow_models  # noqa: F401  # WFS cost valuation ODS.
import app.modules.wfs_fees.models  # noqa: F401  # Register WFS fee files/lines/checks.
import app.modules.wfs_fees.report_models  # noqa: F401  # WFS report jobs, inbound items.
import app.modules.woocommerce_config.models  # noqa: F401  # WooCommerce credential config.
import app.modules.woocommerce_products.models  # noqa: F401  # WooCommerce storage foundation.
from alembic import context
from app.core.config import AppEnvironment, SettingsError, get_database_url, get_settings
from app.db.base import Base

config = context.config

if config.config_file_name is not None:
    # 不停用已有的日志器：测试在同一进程里跑迁移时，默认会把应用已建好的日志器
    # （如沃尔玛网关）全部停用，后面的测试就收不到日志（测试顺序互相影响）
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


class ProjectPostgresqlImpl(PostgresqlImpl):
    """Create a version table that can hold the repository's historical revision ids."""

    __dialect__ = "postgresql"

    def version_table_impl(
        self,
        *,
        version_table: str,
        version_table_schema: str | None,
        version_table_pk: bool,
        **_kwargs: object,
    ) -> Table:
        table = Table(
            version_table,
            MetaData(),
            Column("version_num", String(128), nullable=False),
            schema=version_table_schema,
        )
        if version_table_pk:
            table.append_constraint(
                PrimaryKeyConstraint("version_num", name=f"{version_table}_pkc")
            )
        return table


def migration_url() -> URL:
    settings = get_settings()
    production_authorized = os.getenv("PRODUCTION_MIGRATIONS_AUTHORIZED", "").casefold() == "true"
    if settings.app_env is AppEnvironment.PRODUCTION and not production_authorized:
        raise SettingsError("Production migrations require separate authorization")
    return get_database_url(settings)


def run_migrations_offline() -> None:
    context.configure(
        url=migration_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(
        migration_url(),
        poolclass=pool.NullPool,
        hide_parameters=True,
    )
    try:
        with connectable.connect() as connection:
            run_migrations(connection)
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
