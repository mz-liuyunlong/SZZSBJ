from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.modules.listing_rule_config import batch_read_evidence as evidence

REFS = frozenset({"a"})
KEY = ("a", "s", "i")


def snapshot(monkeypatch):
    state = SimpleNamespace(account_refs=REFS, mart={KEY: object()})
    monkeypatch.setattr(evidence, "_active", lambda _: state)
    return state


def listing(account="a"):
    return SimpleNamespace(id=1, source_account_ref=account, store_id="s", item_id="i")


def test_repeated_listing_and_rule_reads(monkeypatch):
    snapshot(monkeypatch)
    row = listing()
    load = Mock(return_value=row)
    rule = Mock(return_value=object())
    for _ in range(20):
        assert (
            evidence.read_listing_scalar(None, listing_id=1, account_refs=REFS, loader=load) is row
        )
        assert evidence.read_rule_scalar(None, version=2, loader=rule) is rule.return_value
    assert load.call_count == rule.call_count == 1


def test_missing_archive_does_not_become_false_fact(monkeypatch):
    snapshot(monkeypatch)
    load = Mock(return_value=None)
    for _ in range(2):
        assert evidence.read_archive_scalar(None, listing(), load) is None
    load.assert_called_once_with()


def test_no_cache_in_writer(monkeypatch):
    monkeypatch.setattr(evidence, "_active", lambda _: None)
    load = Mock(side_effect=["before", "after"])
    assert evidence.read_rule_scalar(None, version=2, loader=load) == "before"
    assert evidence.read_rule_scalar(None, version=2, loader=load) == "after"


def test_scope_mismatch_bypasses_cache(monkeypatch):
    snapshot(monkeypatch)
    load = Mock(return_value=None)
    for _ in range(2):
        evidence.read_listing_scalar(None, listing_id=1, account_refs={"b"}, loader=load)
        evidence.read_archive_scalar(None, listing("b"), load)
    assert load.call_count == 4


def test_version_and_identity_not_mixed(monkeypatch):
    snapshot(monkeypatch)
    load = Mock(side_effect=["v2", "v3", "id1", "id2"])
    assert evidence.read_rule_scalar(None, version=2, loader=load) == "v2"
    assert evidence.read_rule_scalar(None, version=3, loader=load) == "v3"
    assert evidence.read_listing_scalar(None, listing_id=1, account_refs=REFS, loader=load) == "id1"
    assert evidence.read_listing_scalar(None, listing_id=2, account_refs=REFS, loader=load) == "id2"
    assert evidence.read_rule_scalar(None, version=2, loader=load) == "v2"


def test_bounded_cache_and_new_snapshot(monkeypatch):
    state = snapshot(monkeypatch)
    for key in range(600):
        assert evidence.read_rule_scalar(None, version=key, loader=lambda key=key: key) == key
    assert len(state.scalar_reads) == 512
    snapshot(monkeypatch)
    assert evidence.read_rule_scalar(None, version=599, loader=lambda: "new") == "new"


def test_failed_read_is_never_cached(monkeypatch):
    snapshot(monkeypatch)
    load = Mock(side_effect=[RuntimeError("failed"), "valid"])
    with pytest.raises(RuntimeError, match="failed"):
        evidence.read_rule_scalar(None, version=2, loader=load)
    assert evidence.read_rule_scalar(None, version=2, loader=load) == "valid"
