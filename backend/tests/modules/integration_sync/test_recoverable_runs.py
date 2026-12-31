"""补派名单（RECOVERABLE_RUNS）：execution.py 能执行的同步都必须能从 queued 被补派。

2026-12-04 / 12-05 生产实际发生：凌晨调度器一次性把多条过期任务排队，每轮只派一条，
飞书审批、沃尔玛 SEM、WFS 成本计价流水不在补派名单里，永远留在 queued。
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

from sqlalchemy.dialects import postgresql

from app.modules.integration_sync.execution import (
    DATA_PAGES_EXECUTABLE_INTERFACE_KEYS,
    FIN_SHIPPING_HANDLERS,
)
from app.modules.integration_sync.finance_approval_catalog import FINANCE_APPROVAL_PROVIDER
from app.modules.integration_sync.handlers.lingxing_pmc_domestic_sync import (
    PMC_DOMESTIC_HANDLERS,
)
from app.modules.integration_sync.handlers.lingxing_pmc_purchase_sync import (
    PMC_PURCHASE_HANDLERS,
)
from app.modules.integration_sync.handlers.lingxing_pmc_wfs_sync import PMC_WFS_HANDLERS
from app.modules.integration_sync.repository import (
    RECOVERABLE_INTERFACE_KEYS,
    RECOVERABLE_RUNS,
    IntegrationSyncRepository,
)
from app.modules.integration_sync.walmart_sem_catalog import (
    WALMART_SEM_PROVIDER,
    WALMART_SEM_SYNC_SPEC,
)
from app.modules.integration_sync.walmart_wfs_fee_catalog import (
    WALMART_WFS_FEE_PROVIDER,
    WALMART_WFS_FEE_SYNC_SPEC,
)
from app.modules.integration_sync.wfs_cost_valuation_catalog import WFS_COST_VALUATION_SYNC_SPEC

MUST_RECOVER = (
    (FINANCE_APPROVAL_PROVIDER, "financeApprovalInstances"),
    (WALMART_SEM_PROVIDER, WALMART_SEM_SYNC_SPEC.interface_key),
    ("walmart", "walmartAdsBilling"),
    ("walmart", "productSalesSpec"),
    (WALMART_WFS_FEE_PROVIDER, WALMART_WFS_FEE_SYNC_SPEC.interface_key),
    ("lingxing", WFS_COST_VALUATION_SYNC_SPEC.interface_key),
    ("lingxing", "walmartBillStatementList"),
    ("lingxing", "finWmsOutboundOrders"),
    ("woocommerce", "woocommerceProducts"),
    ("woocommerce", "woocommerceAutoPublish"),
    ("shopify", "shopifyProducts"),
    ("shopify", "shopifyAutoPublish"),
    ("internal", "listingLifecycleGrade"),
    ("internal", "baseDataOperatingLinkage"),
)


def test_recoverable_runs_cover_every_scheduled_finance_and_ads_sync() -> None:
    for pair in MUST_RECOVER:
        assert pair in RECOVERABLE_RUNS, pair
    assert len(set(RECOVERABLE_RUNS)) == len(RECOVERABLE_RUNS)
    # 旧的领星清单仍然整体包含在内（PMC 的测试还在引用它）
    assert {("lingxing", key) for key in RECOVERABLE_INTERFACE_KEYS} <= set(RECOVERABLE_RUNS)


def test_recoverable_runs_match_every_branch_execution_can_dispatch() -> None:
    """不变量（#395 审核 P3）：execution 能分派的每个分支都必须在补派名单里，多一个少一个都红。

    execution.py 新增分支时，这里的集合要同步加；名单多出 execution 不认的项也会红。
    """
    lingxing_keys = (
        set(DATA_PAGES_EXECUTABLE_INTERFACE_KEYS)
        | set(FIN_SHIPPING_HANDLERS)
        | set(PMC_PURCHASE_HANDLERS)
        | set(PMC_DOMESTIC_HANDLERS)
        | set(PMC_WFS_HANDLERS)
        | {
            "productList",
            "walmartCampaignSpList",
            "walmartAdvertiserList",
            "walmartGroupSpList",
            "walmartKeywordSpList",
            "walmartSearchImpressionSpList",
            "walmartPlatformSpList",
            "batchGetProductInfo",
            "wfsProfitOrder",
            "lingxingFxRate",
            "walmartBillStatementList",
            WFS_COST_VALUATION_SYNC_SPEC.interface_key,
        }
    )
    expected = {("lingxing", key) for key in lingxing_keys} | {
        (FINANCE_APPROVAL_PROVIDER, "financeApprovalInstances"),
        (WALMART_SEM_PROVIDER, WALMART_SEM_SYNC_SPEC.interface_key),
        ("walmart", "walmartAdsBilling"),
        ("walmart", "productSalesSpec"),
        ("woocommerce", "woocommerceProducts"),
        ("woocommerce", "woocommerceAutoPublish"),
        ("shopify", "shopifyProducts"),
        ("shopify", "shopifyAutoPublish"),
        ("internal", "listingLifecycleGrade"),
        ("internal", "baseDataOperatingLinkage"),
        # PMC · WFS「WFS 创建结果拉取」（C2b）
        ("walmart", "wfsCreationResultPoll"),
        # 财务 · WFS 费用报表自动拉取（WF-1）
        (WALMART_WFS_FEE_PROVIDER, WALMART_WFS_FEE_SYNC_SPEC.interface_key),
    }
    assert set(RECOVERABLE_RUNS) == expected, {
        "missing_from_list": sorted(expected - set(RECOVERABLE_RUNS)),
        "not_dispatchable": sorted(set(RECOVERABLE_RUNS) - expected),
    }


def test_recovery_query_filters_by_provider_and_interface_pairs() -> None:
    """不连库：看生成的 SQL 按 (provider, interface_key) 对过滤，且带 queued / 时间 / 上限。"""
    session = MagicMock()
    captured: dict[str, object] = {}

    def scalars(statement):  # type: ignore[no-untyped-def]
        captured["sql"] = str(
            statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
        )
        return MagicMock(all=list)

    session.scalars.side_effect = scalars
    IntegrationSyncRepository(session).list_recoverable_queued_run_ids(
        datetime(2026, 12, 5, 0, 0, tzinfo=UTC), limit=7
    )
    sql = str(captured["sql"])
    assert "status = 'queued'" in sql
    pair = "(gov_integration_sync_runs.provider, gov_integration_sync_runs.interface_key)"
    assert f"{pair} IN" in sql
    for provider, key in MUST_RECOVER:
        assert f"('{provider}', '{key}')" in sql, (provider, key)
    assert "queued_at <=" in sql and "LIMIT 7" in sql
