"""Focused WFS lifecycle auto-publication contracts (no real database)."""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from app.modules.listing_rule_config.automation import (
    AUTO_STAGES,
    REQUIRED_TABLES,
    _safe_monitor_observation,
)
from app.modules.listing_rule_config.evaluation import BusinessDay
from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

CFG = ListingGradeRuleConfig()
CUTOFF = date(2026, 11, 2)


def days(stock: int, sales: int | None, n: int = 30) -> list[BusinessDay]:
    return [
        BusinessDay(
            CUTOFF - timedelta(days=i), Decimal(stock), None if sales is None else Decimal(sales)
        )
        for i in range(n)
    ]


def test_initializes_first_verified_wfs_listing_without_guessing_trend():
    candidate = _formal_stage(None, 40, None, first=date(2026, 10, 30))
    assert candidate.stage == "启动期" and candidate.ready


def test_no_first_positive_never_initializes():
    candidate = _formal_stage(None, 40, 1)
    assert candidate.stage is None and not candidate.ready


def test_absent_cutoff_sales_and_stock_do_not_invent_mature_stage():
    candidate = _formal_stage(None, 20, 2, first=date(2026, 10, 1), omit_today=True)
    assert candidate.stage is None and not candidate.ready


def test_protected_workflow_stage_cannot_be_auto_overwritten():
    for stage in ["测品期", "打品期", "清货期", "已归档"]:
        assert _formal_stage(stage, 20, 2, first=date(2026, 10, 1)).stage == stage


def test_existing_stage_preserved_when_trend_incomplete():
    candidate = _formal_stage("稳定期", 20, None, first=date(2026, 10, 1))
    assert candidate.stage == "稳定期" and not candidate.ready


def test_previous_positive_and_seven_low_days_enters_stockout():
    candidate = _formal_stage("启动期", 0, 0, first=date(2026, 9, 20), n=7)
    assert candidate.stage == "断货期" and candidate.low_streak == 7


def test_buybox_normal_is_not_proof_own_store_won():
    obs = SimpleNamespace(
        strike_price_amount=Decimal("25"), sale_price_amount=Decimal("20"), buybox_status="NORMAL"
    )
    assert _safe_monitor_observation(obs) == (False, None)
    obs.buybox_status = "NOT_FOUND"
    assert _safe_monitor_observation(obs) == (False, True)
    obs.buybox_status = "LOST"
    assert _safe_monitor_observation(obs) == (False, True)


def test_price_and_missing_price_handling():
    obs = SimpleNamespace(
        strike_price_amount=None, sale_price_amount=Decimal("20"), buybox_status="NORMAL"
    )
    assert _safe_monitor_observation(obs) == (None, None)
    obs.strike_price_amount = Decimal("19")
    assert _safe_monitor_observation(obs) == (True, None)


def test_schema_prerequisites_and_automatic_stages_are_explicit():
    assert "listing_wfs_first_stock_la_locked" in REQUIRED_TABLES
    assert "biz_listing_lifecycle_manual_states" in REQUIRED_TABLES
    assert "biz_listing_lifecycle_auto_history" in REQUIRED_TABLES
    assert "稳定期" in AUTO_STAGES and "清货期" not in AUTO_STAGES


def test_same_stage_manual_action_still_creates_override_and_history():
    """Operator selecting existing stage must block future automatic writes."""
    from unittest.mock import MagicMock
    from uuid import uuid4

    from sqlalchemy.orm import Session

    from app.modules.data_pages.lifecycle_manual import set_manual_lifecycle

    ident = uuid4()
    row = SimpleNamespace(
        id=ident,
        source_account_ref="acct",
        store_id="shop",
        item_id="item",
        msku="sku",
        lifecycle_status="启动期",
    )
    session = MagicMock(spec=Session)
    session.scalars.return_value.all.return_value = [row]
    session.execute.return_value.scalars.return_value.all.return_value = []
    changed, unchanged = set_manual_lifecycle(
        session=session,
        listing_ids=[ident],
        stage="启动期",
        reason="人工确认启动期",
        actor_ref="operator",
        account_refs=frozenset({"acct"}),
    )
    assert (changed, unchanged) == (0, 1)
    assert session.execute.call_count == 3
    session.commit.assert_called_once()


def test_incomplete_history_and_zero_current_stock_does_not_initialize():
    candidate = _formal_stage(None, 0, None, first=date(2026, 10, 1), n=3)
    assert candidate.stage is None and not candidate.ready


def test_explicit_raw_strikethrough_absence_is_abnormal():
    obs = SimpleNamespace(
        strike_price_amount=None, sale_price_amount=Decimal("20"), buybox_status="NORMAL"
    )
    assert _safe_monitor_observation(obs, has_strikethrough=False) == (True, None)
    assert _safe_monitor_observation(obs, has_strikethrough=None) == (None, None)


def test_old_first_sellable_date_does_not_restart_startup():
    candidate = _formal_stage(None, 35, None, first=date(2026, 9, 16))
    assert candidate.stage is None and not candidate.ready


def test_legacy_stock_observation_can_publish_proven_stable_trend():
    candidate = _formal_stage(None, 35, 5, first=date(2026, 9, 16))
    assert candidate.stage == "稳定期" and candidate.ready


def test_legacy_observation_allows_seven_day_stockout_with_proof():
    candidate = _formal_stage(None, 0, None, first=date(2026, 9, 16), n=7)
    assert candidate.stage == "断货期" and candidate.ready


def test_historical_stock_source_is_read_from_locked_table():
    from unittest.mock import MagicMock

    from sqlalchemy.orm import Session

    from app.modules.listing_rule_config.automation import _first_wfs_date

    row = SimpleNamespace(source_account_ref="acct", store_id="store", item_id="item")
    session = MagicMock(spec=Session)
    session.execute.return_value.mappings.return_value.first.return_value = {
        "first_wfs_available_date_la": date(2026, 9, 16),
        "date_source": "historical_wfs_snapshot",
    }
    assert _first_wfs_date(session, row) == (date(2026, 9, 16), "historical_wfs_snapshot")


def test_multi_msku_one_positive_and_one_explicit_zero_is_not_missing():
    from app.modules.listing_rule_config.automation import _daily_item_sales

    assert _daily_item_sales(
        [("YC00163-1B", Decimal("4")), ("YC00163-1C", Decimal("0"))]
    ) == Decimal("4")
    assert _daily_item_sales(
        [("YC00163-1B", Decimal("1")), ("YC00163-1C", Decimal("0"))]
    ) == Decimal("1")


def test_multi_msku_distinct_positive_quantities_are_item_level_sum():
    from app.modules.listing_rule_config.automation import _daily_item_sales

    assert _daily_item_sales([("A", Decimal("2")), ("B", Decimal("3"))]) == Decimal("5")


def test_multi_msku_missing_or_duplicate_identity_does_not_guess():
    from app.modules.listing_rule_config.automation import _daily_item_sales

    assert _daily_item_sales([("A", Decimal("2")), ("A", Decimal("3"))]) is None
    assert _daily_item_sales([("A", Decimal("2")), (None, Decimal("3"))]) is None
    assert _daily_item_sales([("A", Decimal("2")), (" ", Decimal("3"))]) is None
    assert _daily_item_sales([]) is None
    assert _daily_item_sales([(None, Decimal("0"))]) == Decimal("0")


def test_formal_scope_includes_all_listings_without_fulfillment_filter():
    from unittest.mock import MagicMock, patch
    from uuid import UUID

    from app.modules.listing_rule_config import evaluation_cycle

    session = MagicMock()
    ids = (UUID(int=1), UUID(int=2), UUID(int=3))
    session.execute.return_value.all.return_value = [(i, "acct") for i in ids]
    with patch.object(evaluation_cycle, "execute_batched_cycle") as execute:
        evaluation_cycle.execute_task_center_cycle(session, cycle=object())
        scope = execute.call_args.kwargs["load_scope"]()
    assert scope == (ids, frozenset({"acct"}))
    sql = str(session.execute.call_args.args[0]).upper()
    assert "WHERE" not in sql
    assert "FULFILLMENT_TYPE" not in sql
    assert "WFS_AVAILABLE_QUANTITY" not in sql


def test_formal_scope_preserves_multiple_accounts_and_all_identities():
    from unittest.mock import MagicMock, patch
    from uuid import UUID

    from app.modules.listing_rule_config import evaluation_cycle

    session = MagicMock()
    ids = (UUID(int=1), UUID(int=2))
    session.execute.return_value.all.return_value = [(ids[1], "b"), (ids[0], "a")]
    with patch.object(evaluation_cycle, "execute_batched_cycle") as execute:
        evaluation_cycle.execute_task_center_cycle(session, cycle=object())
        assert execute.call_args.kwargs["load_scope"]() == (ids, frozenset({"a", "b"}))


def _formal_stage(stage, stock, sales, *, first=None, n=30, omit_today=False):
    from app.modules.listing_rule_config.evaluation_rules import (
        EffectiveDay,
        LifecycleInput,
        Rules,
        evaluate_stage,
    )

    rows = tuple(
        EffectiveDay(
            CUTOFF - timedelta(days=i),
            Decimal(stock),
            Decimal(stock),
            None if sales is None else Decimal(sales),
            "observed",
        )
        for i in range(int(omit_today), n)
    )
    context = LifecycleInput(
        stage,
        startup_start=first,
        prior_wfs_verified=first is not None,
        mature_verified=stage in {"稳定期", "上升期", "下滑期", "滞销期"},
    )
    return evaluate_stage(context, rows, cutoff=CUTOFF, rules=Rules())
