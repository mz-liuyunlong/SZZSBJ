from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.modules.listing_rule_config.new_product_workflow import DecisionEvidence
from app.modules.listing_rule_config.sku_read_snapshot import SkuReadSnapshot, active_snapshot

A = ("account", "store-a", "item-a")
B = ("account", "store-b", "item-b")
C = ("account", "store-c", "item-c")
REFS = frozenset({"account"})


def mart(key, sku="SKU1", tags=None, status="matched"):
    return SimpleNamespace(
        source_account_ref=key[0],
        store_id=key[1],
        item_id=key[2],
        local_sku=sku,
        product_tags_json=tags or [],
        product_tags_match_status=status,
    )


def reg(key, sku="SKU1"):
    return SimpleNamespace(source_account_ref=key[0], store_id=key[1], item_id=key[2], sku=sku)


def build(**kw):
    args = dict(
        account_refs=REFS,
        mart_rows=[mart(A), mart(B)],
        registry_rows=[reg(A)],
        manual_keys=[],
        first_dates={A: date(2026, 1, 1), B: date(2026, 2, 1)},
    )
    args.update(kw)
    return SkuReadSnapshot(**args)


def service(event=None, **kw):
    s = Mock()
    s.read.side_effect = lambda *, key, account_refs: DecisionEvidence(
        key,
        event,
        "confirmed" if event else None,
        datetime(2026, 1, 1, tzinfo=UTC) if event else None,
        reason="" if event else "NO_CONFIRMED_DECISION",
        **kw,
    )
    return s


def test_same_sku_group_and_authority_read_once():
    c, s = build(), service("promotion_fail")
    for _ in range(3):
        assert c.resolve(s, mart(A), REFS).event == "promotion_fail"
        assert c.resolve(s, mart(B), REFS).event == "promotion_fail"
    assert s.read.call_count == 1
    assert c.metrics()["listing_cache_hits"] == 4
    assert c.metrics()["resolved_groups"] == 1


def test_sibling_dates_exclude_target():
    c, s = build(), service()
    assert c.resolve(s, mart(A), REFS).sku_operating_since == date(2026, 2, 1)
    assert c.resolve(s, mart(B), REFS).sku_operating_since == date(2026, 1, 1)


def test_confirmed_infringement_uses_no_workflow_read():
    c = build(mart_rows=[mart(A, tags=[{"label": "\u4fb5\u6743\u4ea7\u54c1"}]), mart(B)])
    s = service("promotion_pass")
    assert c.resolve(s, mart(B), REFS).event == "infringement"
    s.read.assert_not_called()


def test_unconfirmed_infringement_blocks():
    c = build(
        mart_rows=[mart(A, tags=[{"label": "\u4fb5\u6743\u4ea7\u54c1"}], status="pending"), mart(B)]
    )
    assert c.resolve(service(), mart(B), REFS).reason == "SKU_INFRINGEMENT_TAG_UNVERIFIED"


def test_conflicting_identity_blocks():
    c = build(registry_rows=[reg(A, "OTHER")])
    assert c.resolve(service(), mart(B), REFS).reason == "SKU_IDENTITY_CONFLICT"


def test_outside_scope_blocks_and_no_read():
    c, s = build(outside_skus=["SKU1"]), service()
    assert c.resolve(s, mart(A), REFS).reason == "SKU_SCOPE_INCOMPLETE"
    s.read.assert_not_called()


def test_orphan_manual_decision_is_not_skipped():
    c, s = build(registry_rows=[], manual_keys=[B]), service("testing_fail")
    assert c.resolve(s, mart(A), REFS).event == "testing_fail"
    s.read.assert_called_once_with(key=B, account_refs=REFS)


def test_no_registry_and_no_manual_is_verified_absent():
    c, s = build(registry_rows=[]), service()
    assert c.resolve(s, mart(A), REFS).reason == "NO_CONFIRMED_DECISION"
    s.read.assert_not_called()


def test_exact_scope_and_identity_required():
    c = build()
    with pytest.raises(ValueError, match="SCOPE"):
        c.resolve(service(), mart(A), frozenset({"other"}))
    with pytest.raises(ValueError, match="IDENTITY"):
        c.resolve(service(), mart(A, "OTHER"), REFS)


def test_missing_sku_does_not_inherit():
    c, s = build(mart_rows=[mart(A), mart(B, None)]), service("promotion_fail")
    assert c.resolve(s, mart(B, None), REFS).event is None


def test_snapshot_rejects_changed_transaction():
    s = Mock()
    tx = Mock()
    s.info = {"listing_sku_read_snapshot_v1": (tx, build())}
    s.get_transaction.return_value = Mock()
    with pytest.raises(RuntimeError, match="TRANSACTION_CHANGED"):
        active_snapshot(s)
