"""Focused tests for colored alert cards, test-group redirect and ARR-05 cycles."""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, Mock
from uuid import uuid4

from app.modules.alert_scripts import cards, service, tasks
from app.modules.iam.feishu_service import FeishuService


def test_operation_priority_colors_and_titles() -> None:
    for rule in (
        "SALE-01/02/03",
        "SALE-04",
        "SALE-11",
        "PROD-09",
        "WFSFEE-01",
        "ARR-05",
        "ADS-04",
    ):
        assert cards.alert_card(rule, "body")["header"]["template"] == "red"
        assert cards.alert_card(rule, "body")["header"]["title"]["content"] != ""
    for rule in ("ARR-03", "ARR-04"):
        assert cards.alert_card(rule, "body")["header"]["template"] == "orange"
    for rule in ("REPORT-01", "REPORT-02", "REPORT-03", "REPORT-04", "REPORT-05"):
        assert cards.alert_card(rule, "body")["header"]["template"] == "green"


def test_mentions_and_action_button(monkeypatch) -> None:
    monkeypatch.setenv("SZZSBJ_ALERT_SCRIPTS_WEB_BASE_URL", "https://szzsbj.test")
    card = cards.alert_card(
        "WFSFEE-01",
        '负责人：<at user_id="ou_12345678">测试人</at>',
        action_path="/warehouse/wfs-fee-alert?case_id=abc",
    )
    assert card["elements"][0]["text"]["content"] == "负责人：<at id=ou_12345678></at>"
    assert card["elements"][-1]["tag"] == "action"
    assert card["elements"][-1]["actions"][0]["text"]["content"] == "查看总表"


def test_web_base_url_enables_button(monkeypatch) -> None:
    monkeypatch.setenv("SZZSBJ_ALERT_SCRIPTS_WEB_BASE_URL", "http://192.168.50.247/")
    card = cards.alert_card(
        "ARR-05", "body", action_path="/data-center/approval-workspace?arr05_target=ou_x"
    )
    action = card["elements"][-1]["actions"][0]
    assert (
        action["url"] == "http://192.168.50.247/#/data-center/approval-workspace?arr05_target=ou_x"
    )
    assert action["text"]["content"] == "填写原因"


def test_private_redirect_only_in_non_production(monkeypatch) -> None:
    group = "oc_" + "5" * 32
    owner = "ou_owner00000001"
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("SZZSBJ_ALERT_SCRIPTS_PRIVATE_REDIRECT_CHAT_ID", group)
    monkeypatch.setenv("SZZSBJ_ALERT_SCRIPTS_WEB_BASE_URL", "https://szzsbj.test")
    assert cards.delivery_target(owner) == group
    assert cards.delivery_target("oc_" + "a" * 32) == "oc_" + "a" * 32
    monkeypatch.setenv("APP_ENV", "production")
    assert cards.delivery_target(owner) == owner


def test_deliver_redirects_private_but_keeps_logical_target(monkeypatch) -> None:
    group = "oc_" + "5" * 32
    owner = "ou_owner00000001"
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("SZZSBJ_ALERT_SCRIPTS_PRIVATE_REDIRECT_CHAT_ID", group)
    monkeypatch.setenv("SZZSBJ_ALERT_SCRIPTS_WEB_BASE_URL", "https://szzsbj.test")
    sender = Mock(enabled=True)
    monkeypatch.setattr(tasks.FeishuService, "from_settings", lambda: sender)
    monkeypatch.setattr(tasks, "_outbound_enabled", lambda: True)
    evaluation = service.Evaluation(
        "ARR-05",
        data_date=__import__("datetime").date(2026, 12, 30),
        messages=[
            service.AlertMessage(
                "ARR-05",
                owner,
                "ARR-05:" + owner,
                "owner body",
                action_path="/data-center/approval-workspace?arr05_target=" + owner,
                mark_keys=("a|s|i|cycle=3",),
            )
        ],
        escalation_keys=("a|s|i|cycle=3",),
    )
    summary = dict(confirmed=[], delivered=0, failed=0, deduplicated=0, broadcast_unconfigured=[])
    session = MagicMock()
    session.scalars.return_value = []
    tasks._deliver(session, evaluation, "2026-12-30", summary)
    kwargs = sender.send_notice_text.call_args.kwargs
    assert kwargs["chat_id"] == group
    assert kwargs["card"]["header"]["template"] == "red"
    assert kwargs["card"]["elements"][-1]["actions"][0]["url"].endswith(
        "/#/data-center/approval-workspace?arr05_target=" + owner
    )
    assert summary["redirected_private"] == 1


def test_feishu_send_notice_text_can_send_interactive_card_to_both_ids(monkeypatch) -> None:
    svc = FeishuService(
        enabled=True,
        base_url="https://feishu.invalid",
        app_id="synthetic-app",
        app_secret="synthetic-secret",
        timeout_seconds=1,
    )
    captured: list[dict] = []

    def fake_post(url, payload, *, headers):
        captured.append({"url": url, "payload": payload})
        return {"code": 0, "data": {"message_id": "om_123"}}

    monkeypatch.setattr(svc, "_fetch_tenant_access_token", lambda: "tok")
    monkeypatch.setattr(svc, "_post_json", fake_post)
    delivery = uuid4()
    svc.send_notice_text(
        chat_id="ou_owner00000001",
        message="plain",
        delivery_id=delivery,
        card={"header": {"template": "red"}, "elements": []},
    )
    payload = captured[0]["payload"]
    assert "receive_id_type=open_id" in captured[0]["url"]
    assert payload["msg_type"] == "interactive"
    assert payload["uuid"] == str(delivery)
    assert '"template": "red"' in payload["content"] or '"template":"red"' in payload["content"]


def test_delayed_arr05_fill_stays_on_notified_cycle_until_approved(monkeypatch) -> None:
    from app.modules.alert_scripts.action_router import _fill_items

    session = MagicMock()
    session.scalar.side_effect = [date(2026, 12, 6), True, True] * 4
    session.scalars.return_value = ["a|s|i|cycle=3"]
    result = session.execute.return_value
    result.mappings.return_value.all.return_value = [
        dict(
            source_account_ref="a",
            store_id="s",
            item_id="i",
            store_name="shop",
            local_sku="sku",
            msku="m",
            local_name="item",
            launch_date_cn=date(2026, 12, 1),
            ad_spend_sum=0,
            impressions_sum=0,
            ad_row_count=0,
        )
    ]
    result.all.return_value = []
    monkeypatch.setattr(service, "_owner_index", lambda session: {})
    monkeypatch.setattr(service, "_owner_open_ids", lambda session: {})
    monkeypatch.setattr(service, "_owner_target", lambda *args: ("owner", "name"))

    def pending(status):
        existing = {("a|s|i", 3): {"status": status}} if status else {}
        return [item.cycle for item in _fill_items(session, target="owner", existing=existing)]

    assert pending(None) == [3]
    assert pending("rejected") == [3]
    assert pending("submitted") == []
    result.all.return_value = [("a|s|i", 3)]
    assert pending("approved") == [6]
