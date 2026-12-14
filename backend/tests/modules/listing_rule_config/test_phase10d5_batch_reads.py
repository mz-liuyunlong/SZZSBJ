from datetime import date

import pytest

from app.modules.listing_rule_config.batch_read_evidence import BatchReads
from app.modules.listing_rule_config.evaluation_engine import rules_from_version
from app.modules.listing_rule_config.schemas import ListingEvaluationOptions, ListingGradeRuleConfig

A = ("a", "s1", "i1")
B = ("a", "s2", "i1")
C = ("b", "s1", "i1")
D = date(2026, 12, 9)


def test_startup_long_stockout_policy_is_repair():
    for option in (None, "resume_startup", "repair"):
        config = ListingGradeRuleConfig(v3=ListingEvaluationOptions(startup_long_stockout=option))
        assert rules_from_version(config).startup_long_stockout == "repair"
    assert rules_from_version(ListingGradeRuleConfig()).startup_long_stockout == "repair"


def test_batch_exact_key_and_window():
    batch = BatchReads([A, B], allowed={A, B})
    calls = []

    def load(group):
        calls.append(group)
        return [(A, 1), (B, 2)]

    def read(key, start=None):
        return batch.read(key, "stock", start, D, load, lambda row: row[0])

    assert read(A) == [(A, 1)]
    assert read(B) == [(B, 2)]
    assert len(calls) == 1
    assert read(C) is None
    assert read(A, D) == [(A, 1)]
    assert len(calls) == 2


def test_batch_missing_is_empty_and_cannot_mutate_cache():
    batch = BatchReads([A, B], allowed={A, B})

    def read(k):
        return batch.read(k, "stock", None, D, lambda group: [(A, 1)], lambda row: row[0])

    rows = read(A)
    rows.clear()
    assert read(A) == [(A, 1)]
    assert read(B) == []


def test_batch_rejects_cross_scope():
    with pytest.raises(ValueError, match="SCOPE"):
        BatchReads([A, C], allowed={A, B})
    batch = BatchReads([A], allowed={A})
    with pytest.raises(ValueError, match="ROW_SCOPE"):
        batch.read(A, "stock", None, D, lambda group: [(C, 3)], lambda row: row[0])


def test_batch_caps_size_and_cache():
    keys = [("a", "s", str(i)) for i in range(501)]
    batch = BatchReads(keys, allowed=set(keys))
    for key in keys:
        assert batch.read(key, "stock", None, D, lambda group: [], lambda row: row[0]) == []
    assert max(map(len, batch.groups.values())) <= 50
    assert len(batch.cache) <= 8
