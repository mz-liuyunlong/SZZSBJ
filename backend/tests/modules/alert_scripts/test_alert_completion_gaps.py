"""Tests for W-02..W-06 completion gaps (SALE-04, ARR-04/05, ARR-03, SALE-01, PROD-09)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from app.modules.alert_scripts import recipients, service, tasks
from app.modules.alert_scripts.pure import (
    is_listing_abnormal,
    is_variant_product,
    product_tag_labels,
)
from app.modules.iam.feishu_service import FeishuDeliveryError, FeishuService

SHANGHAI = ZoneInfo("Asia/Shanghai")


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)

    def mappings(self):
        return self


class _FakeSession:
    def __init__(self, *, scalar=None, rows=()):
        self.scalar_value = scalar
        self.rows = list(rows)
        self.execute_called = 0

    def scalar(self, statement, params=None):
        return self.scalar_value

    def execute(self, statement, params=None):
        self.execute_called += 1
        return _Rows(self.rows)


def test_product_tag_helpers_recognize_variant_and_abnormal() -> None:
    assert is_variant_product([{"label": "变体产品"}, {"label": "其他"}]) is True
    assert is_variant_product('[{"label": "变体产品"}]') is True
    assert is_variant_product([{"label": "在售产品"}]) is False
    assert is_variant_product(None) is False
    assert product_tag_labels([{"label": "A"}, {"label": "A"}]) == {"A"}
    assert is_listing_abnormal("SYSTEM PROBLEM") is True
    assert is_listing_abnormal(" system problem ") is True
    assert is_listing_abnormal("PUBLISHED") is False
    assert is_listing_abnormal(None) is False


def test_clearance_excluded_keys_reads_running_and_done() -> None:
    assert service._clearance_excluded_keys(_FakeSession(scalar=False)) == set()
    session = _FakeSession(scalar=True, rows=[("a", "s", "i"), ("b", "s", "j")])
    assert service._clearance_excluded_keys(session) == {("a", "s", "i"), ("b", "s", "j")}
    assert session.execute_called == 1


class _RoutingSession(_FakeSession):
    def __init__(self, *, latest, clearance_rows, rows):
        super().__init__(scalar=latest, rows=rows)
        self.latest = latest
        self.clearance_rows = clearance_rows

    def scalar(self, statement, params=None):
        sql = str(statement)
        if "max(business_date_la)" in sql:
            return self.latest
        if "to_regclass('biz_clearance_applications')" in sql:
            return True
        return None

    def execute(self, statement, params=None):
        sql = str(statement)
        if "biz_clearance_applications" in sql:
            return _Rows(self.clearance_rows)
        return _Rows(self.rows)


def test_evaluate_sale_low_margin_skips_clearance_candidate(monkeypatch) -> None:
    candidate = {
        "source_account_ref": "a",
        "store_id": "s",
        "item_id": "i",
        "store_name": "店",
        "msku": "m",
        "local_sku": "sku",
        "local_name": "name",
        "lifecycle_status": "在售期",
        "sales_amount": Decimal("100"),
        "gross_profit_amount": Decimal("2"),
        "margin_pct": Decimal("2"),
        "is_archived": False,
    }
    session = _RoutingSession(
        latest=date(2026, 12, 16),
        clearance_rows=[("a", "s", "i")],
        rows=[candidate],
    )
    monkeypatch.setattr(service, "_owner_index", lambda db: {})
    monkeypatch.setattr(service, "_owner_open_ids", lambda db: {})
    result = service.evaluate_sale_low_margin(
        session, datetime(2026, 12, 18, 9, 0, tzinfo=SHANGHAI)
    )
    assert result.stats["clearance_skipped"] == 1
    assert result.stats["owner_unmatched_skipped"] == 0
    assert result.messages == []


def test_extra_targets_for_rule_reads_sale_combined_key(monkeypatch) -> None:
    monkeypatch.setenv(
        recipients.ENV_KEY,
        '{"SALE-01/02/03": ["oc_aaaaaaaaaaaaaaaa", "ou_bbbbbbbbbbbbbbbb", "bad"]}',
    )
    assert recipients.extra_targets_for_rule("SALE-01/02/03") == [
        "oc_aaaaaaaaaaaaaaaa",
        "ou_bbbbbbbbbbbbbbbb",
    ]
    assert recipients.extra_targets_for_rule("SALE-04") == []
    monkeypatch.delenv(recipients.ENV_KEY, raising=False)
    assert recipients.extra_targets_for_rule("SALE-01/02/03") == []


def test_sale_extra_target_gets_one_group_digest_without_touching_owner_dm(monkeypatch) -> None:
    owner = "ou_owner0000000001"
    extra = "oc_" + "a" * 32
    evaluation = service.Evaluation(
        "SALE-01/02/03",
        messages=[service.AlertMessage("SALE-01/02/03", owner, "k1", "owner body")],
        stats={"owner_unmatched_skipped": 0},
        extra_body="群版汇总",
    )
    sender = Mock(enabled=True)
    monkeypatch.setattr(tasks.FeishuService, "from_settings", lambda: sender)
    monkeypatch.setattr(tasks, "_outbound_enabled", lambda: True)
    monkeypatch.setattr(tasks.recipients, "extra_targets_for_rule", lambda code: [extra])
    summary = dict(
        confirmed=[],
        delivered=0,
        failed=0,
        deduplicated=0,
        broadcast_unconfigured=[],
    )
    tasks._deliver(MagicMock(), evaluation, "2026-12-28", summary)
    assert summary["extra_targets"] == 1
    assert summary["messages"] == 2
    assert summary["delivered"] == 2
    calls = sender.send_notice_text.call_args_list
    assert [c.kwargs["chat_id"] for c in calls] == [owner, extra]
    assert calls[0].kwargs["message"] == "owner body"
    assert calls[1].kwargs["message"] == "群版汇总"


def test_wfs_arrival_claim_date_is_snapshot_date(monkeypatch) -> None:
    seen = {}

    class _Ctx:
        def __enter__(self):
            return object()

        def __exit__(self, *args):
            return False

    def fake_claim(session, rule_code, run_date):
        seen["claim"] = (rule_code, run_date)
        return None

    monkeypatch.setattr(tasks, "get_session_factory", lambda: lambda: _Ctx())
    monkeypatch.setattr(tasks, "_claim", fake_claim)
    result = tasks.wfs_arrival.run(snapshot_date="2026-12-16")
    assert result["status"] == "already_ran"
    assert seen["claim"] == ("ARR-03", "2026-12-16")


def test_notify_listing_snapshot_committed_queues_snapshot_date(monkeypatch) -> None:
    called = []
    monkeypatch.setattr(tasks.wfs_arrival, "delay", lambda **kwargs: called.append(kwargs))
    assert tasks.notify_listing_snapshot_committed(_FakeSession(scalar=date(2026, 12, 17))) is True
    assert called == [{"snapshot_date": "2026-12-17"}]
    assert tasks.notify_listing_snapshot_committed(_FakeSession(scalar=None)) is False
    assert len(called) == 1


def test_notify_listing_snapshot_committed_swallows_delay_errors(monkeypatch) -> None:
    def boom(**kwargs):
        raise RuntimeError("broker down")

    monkeypatch.setattr(tasks.wfs_arrival, "delay", boom)
    assert tasks.notify_listing_snapshot_committed(_FakeSession(scalar=date(2026, 12, 17))) is False


def test_listing_sync_notify_happens_after_commit_in_all_real_sync_paths() -> None:
    backend = Path(__file__).resolve().parents[3]
    expected = (
        (
            backend / "app/modules/integration_sync/data_pages_real_sync.py",
            "            self.session.commit()\n"
            "            notify_listing_inventory_synced(self.session, self.summary.listing_rows)\n"
            "            return self.summary",
        ),
        (
            backend / "app/modules/integration_sync/data_pages_business_rules.py",
            "            self.session.commit()\n"
            "            notify_listing_inventory_synced(self.session, self.summary.listing_rows)\n"
            "            return self.summary",
        ),
        (
            backend / "app/modules/integration_sync/execution.py",
            "            runner.session.commit()\n"
            "            notify_listing_inventory_synced(runner.session, "
            "runner.summary.listing_rows)",
        ),
    )
    for path, nearby in expected:
        text = path.read_text(encoding="utf-8")
        assert nearby in text
    # not called from _write_listings (which runs before the transaction commit)
    raw = expected[0][0].read_text(encoding="utf-8")
    assert "_write_listings" in raw


def _service() -> FeishuService:
    return FeishuService(
        enabled=True,
        base_url="https://feishu.invalid",
        app_id="synthetic-app",
        app_secret="synthetic-secret",
        timeout_seconds=1,
    )


def test_send_group_interactive_card_posts_chat_interactive(monkeypatch) -> None:
    svc = _service()
    captured = {}

    def fake_post(url, payload, *, headers):
        captured["url"] = url
        captured["payload"] = payload
        captured["headers"] = headers
        return {"code": 0, "data": {"message_id": "om_123"}}

    monkeypatch.setattr(svc, "_fetch_tenant_access_token", lambda: "tok")
    monkeypatch.setattr(svc, "_post_json", fake_post)
    chat = "oc_" + "a" * 32
    delivery = uuid4()
    receipt = svc.send_group_interactive_card(chat_id=chat, card={"k": 1}, delivery_id=delivery)
    assert receipt == "om_123"
    assert "receive_id_type=chat_id" in captured["url"]
    assert captured["payload"]["msg_type"] == "interactive"
    assert captured["payload"]["receive_id"] == chat
    assert captured["payload"]["uuid"] == str(delivery)


def test_send_group_interactive_card_rejects_invalid_chat_id(monkeypatch) -> None:
    svc = _service()
    monkeypatch.setattr(svc, "_fetch_tenant_access_token", lambda: "tok")
    with pytest.raises(FeishuDeliveryError) as raised:
        svc.send_group_interactive_card(chat_id="ou_x", card={}, delivery_id=uuid4())
    assert raised.value.reason_code == "invalid_chat_id"


def test_prod09_deliver_uses_group_interactive_card(monkeypatch) -> None:
    chat = "oc_" + "b" * 32
    sender = Mock(enabled=True)
    monkeypatch.setattr(tasks.FeishuService, "from_settings", lambda: sender)
    monkeypatch.setattr(tasks, "_outbound_enabled", lambda: True)
    monkeypatch.setattr(tasks.recipients, "targets_for_rule", lambda *a: [chat])
    evaluation = service.Evaluation("PROD-09", broadcasts={"PROD-09": "card text"})
    summary = dict(confirmed=[], delivered=0, failed=0, deduplicated=0, broadcast_unconfigured=[])
    tasks._deliver(MagicMock(), evaluation, "2026-12-28", summary)
    sender.send_group_interactive_card.assert_called_once()
    kwargs = sender.send_group_interactive_card.call_args.kwargs
    assert kwargs["chat_id"] == chat
    assert kwargs["card"]["header"]["title"]["content"] == "【下架待归档清理提醒】"
    assert "card text" in kwargs["card"]["elements"][0]["text"]["content"]
    sender.send_notice_text.assert_not_called()
    assert summary["delivered"] == 1
