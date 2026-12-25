"""Synthetic recipients only. No network or delivery credentials."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.modules.notification_rules import studio_privacy as privacy
from app.modules.notification_rules import studio_runtime as rt
from app.modules.notification_rules.studio_sources import DATA, Spec
from tests.modules.notification_rules.test_studio import TARGET, rule

PERSON = "ou_" + "a" * 32
SECOND = "ou_" + "b" * 32


def test_every_source_and_metric_is_classified():
    assert len(DATA) == 12 and sum(map(len, DATA.values())) == 159
    assert {k: set(v) for k, v in DATA.items()} == privacy.INVENTORY
    assert privacy.PUBLIC <= set.union(*(set(v) for v in DATA.values()))
    for page, fields in DATA.items():
        assert not privacy.visible(page, "unknown", {"*"})
        for key in fields:
            assert privacy.visible(page, key, {"*"})
            assert privacy.visible(page, key, set()) == (key in privacy.PUBLIC)
    assert not privacy.visible("sales_order_profit", "gross_margin", {privacy.GROSS})
    assert privacy.visible("sales_order_profit", "gross_margin", {privacy.GROSS, privacy.MARGIN})


@pytest.mark.parametrize("users", [[], [(1, False, False)], [(1, True, False), (2, True, False)]])
def test_no_unique_identity(users):
    db = SimpleNamespace(execute=lambda *_: SimpleNamespace(all=lambda: users))
    assert not privacy.identity(db, PERSON)


def test_personal_delivery_rechecks_identity_fields_owner_and_source(monkeypatch):
    now = datetime.now(UTC)
    spec = Spec.model_validate(
        dict(
            rule(),
            k="sales_order_profit",
            name="SECRET",
            conditions=[dict(key="order_count", op="大于", value=0)],
            to=[PERSON, SECOND],
            messageFields=["order_count", "gross_profit_amount"],
            body="SECRET https://invalid/{业务对象}",
        )
    )
    assert not privacy.safe_config(spec)
    row = dict(
        label="PRIVATE",
        obj="private",
        origin="primary",
        order_count=3,
        gross_profit_amount=98765,
        observed=now,
    )
    grants = {PERSON: (1, {privacy.GROSS}), SECOND: (2, set())}
    monkeypatch.setattr(privacy, "permissions", lambda db, target, *_: grants.get(target))
    monkeypatch.setattr(rt, "scan", lambda *_: [row])

    def delivery(target, spec):
        ref = privacy.reference(spec, row, target, grants[target][0])
        item = dict(
            title=privacy.TITLE, target=target, body=json.dumps([ref]), actor="1", rule_id="id"
        )
        head = dict(actor="1", spec=spec.model_dump())
        return lambda: rt.rebuild(None, item, head, now)

    first = delivery(PERSON, spec)
    second = delivery(SECOND, spec)
    assert "98765" in first() and "98765" not in second() and "3" in second()
    assert all(x not in first() for x in ("SECRET", "PRIVATE", "https"))
    spec.conditions[0].key = "gross_profit_amount"
    assert not delivery(SECOND, spec)()
    assert not privacy.authorize(None, spec, row, TARGET)
    assert not privacy.authorize(None, spec, row, "webhook:test")
    grants[PERSON] = (1, set())
    assert "98765" not in first()
    grants[PERSON] = (3, {"*"})
    assert not first()
    grants[PERSON] = (1, {"*"})
    row["origin"] = "other"
    assert not first()
    row["origin"] = "primary"
    spec = Spec.model_validate(
        dict(
            rule(),
            to=["owner"],
            k="pmc_purchase_board",
            conditions=[dict(key="overdue_days", op="大于", value=0)],
        )
    )
    row.update(owner_uid="abc", overdue_days=1)
    owner = delivery(PERSON, spec)
    monkeypatch.setattr(rt, "resolve_owner", lambda *_: SECOND)
    assert not owner()
    grants.clear()
    assert not first()


def test_trial_and_legacy_plaintext():
    now = datetime.now(UTC)
    item = dict(title="old", body="SECRET", target=TARGET, rule_id=None)
    assert not rt.rebuild(None, item, None, now)
    item.update(title=privacy.TITLE)
    assert not rt.rebuild(None, item, None, now)
    item.update(body="trial-v2")
    assert rt.rebuild(None, item, None, now) == privacy.TRIAL


@pytest.mark.parametrize("recipient", [TARGET, "webhook:test"])
def test_explicit_group_config_keeps_public_template_but_not_private_values(recipient):
    spec = Spec.model_validate(
        dict(
            rule(),
            k="sales_order_profit",
            name="订单检查",
            conditions=[dict(key="order_count", op="大于", value=0)],
            groupFields=["order_count"],
            messageFields=["order_count", "gross_profit_amount"],
            body="请核实{业务对象}",
        )
    )
    row = dict(label="PRIVATE", origin="primary", order_count=4, gross_profit_amount=98765)
    access = privacy.authorize(None, spec, row, recipient)
    assert access
    rendered = rt.delivery_text(spec, row, access)
    assert "请核实" in rendered and "4" in rendered
    assert "98765" not in rendered and "PRIVATE" not in rendered
    spec.groupFields = None
    assert not privacy.authorize(None, spec, row, recipient)
