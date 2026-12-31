from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.alert_scripts import ads_04, service
from tests.modules.approvals.test_relationship_postgres import local_engine as local_engine

NOW = datetime(2026, 12, 31, 2, tzinfo=UTC)
SEM = dict(
    source_account_ref="account",
    store_id="s",
    campaign_id="c",
    item_id="123",
    campaign_name="YC001-123-12 31",
    local_sku="YC001",
    msku="YC001-1A",
    report_sku="YC001-1A",
    store_name="示例店",
)
SP = dict(
    source_account_ref="account",
    store_id="s",
    campaign_id="c",
    advertiser_id="a",
    campaign_name="广告",
    local_sku="YC001",
    store_name="示例店",
    config_source="item_daily",
)


@pytest.mark.parametrize(
    "name, valid",
    [
        ("YC001-123-929", True),
        ("YC001-1A-123-1231", True),
        ("YC001-1B-123-0229", True),
        ("OTHER-123-1228", False),
        ("YC001-1234-929", False),
        ("YC001-123-0230", False),
        ("YC001-123-11  16", False),
        ("YC001-123-1-15", False),
        ("YC001-123-JZB-1123", False),
        ("YC001-123-20261231", False),
        (None, False),
    ],
)
def test_sem_format(name, valid):
    assert ads_04._sem_valid(dict(SEM, campaign_name=name)) is valid


def scan(sem, sp, marked=frozenset(), now=NOW):
    session = MagicMock(spec=Session)
    session.scalar.return_value = True
    session.execute.return_value.mappings.side_effect = [sem, sp]
    return ads_04.evaluate_ads_04(session, now, marked=marked)


@pytest.fixture(autouse=True)
def owners(monkeypatch):
    monkeypatch.setattr(service, "_owner_index", lambda _: {("account", "YC001"): ("uid", "小李")})
    monkeypatch.setattr(service, "_owner_open_ids", lambda _: {("account", "uid"): "ou_001"})


def test_sp_missing_name_with_identified_sku():
    result = scan([], [dict(SP, campaign_name=None)])
    assert result.stats["violations"] == 1
    assert "空名称" in result.messages[0].body


def test_grouped_keys_are_stable_and_only_confirmed_fixes_clear():
    first = scan([SEM], [SP])
    (message,) = first.messages
    assert message.target == "ou_001"
    assert "[SP]" in message.body and "[SEM]" in message.body
    sem_key, sp_key = message.mark_keys
    assert sem_key != sp_key
    marked = frozenset(message.mark_keys)
    repeat = scan([dict(SEM, campaign_name="仍有误")], [SP], marked, NOW + timedelta(days=1))
    assert not repeat.messages and repeat.stats["suppressed"] == 2
    assert not repeat.resolved_keys
    fixed = scan([dict(SEM, campaign_name="YC001-123-929")], [dict(SP, local_sku=None)], marked)
    assert fixed.resolved_keys == (sem_key,)
    assert fixed.stats["unresolved"] == 1
    assert scan([], [dict(SP, campaign_name="瓜子碗YC001手动")], marked).resolved_keys == (sp_key,)
    assert not scan([], [], marked).resolved_keys
    assert scan([SEM], [SP], marked - {sem_key}).messages[0].mark_keys == (sem_key,)


def test_fallback_cross_account_missing_identity_and_placeholder():
    other = dict(SEM, source_account_ref="other")
    result = scan([SEM, other], [dict(SP, campaign_name="c"), dict(SP, local_sku=None)])
    assert result.stats["unresolved"] == 2
    assert result.stats["missing_owners"] == 1
    a, b = result.messages
    assert b.target == service.FALLBACK_OWNER_TARGET
    assert a.mark_keys != b.mark_keys


def test_missing_sp_table_does_not_block_sem():
    session = MagicMock(spec=Session)
    session.scalar.side_effect = [True, False]
    session.execute.return_value.mappings.return_value = [SEM]
    result = ads_04.evaluate_ads_04(session, NOW)
    assert result.stats["sp_source_missing"] == 1
    assert len(result.messages) == 1 and not result.resolved_keys


def test_live_queries_on_temporary_postgres(local_engine):
    with Session(local_engine) as db:
        db.execute(
            text("""
            CREATE TEMP TABLE mart_listing_management_current(source_account_ref text,
              store_id text, item_id text, local_sku text, msku text, store_name text);
            INSERT INTO mart_listing_management_current VALUES
              ('account','s','123','YC001','YC001-1A','店1'),
              ('account','t','123','OTHER','OTHER','店2'),
              ('account','s','456','YC001','YC001','店1'),
              ('other','s','456','OTHER','OTHER','店3');
            CREATE TEMP TABLE ods_walmart_sem_performance_daily(source_account_ref text,
              store_id text, campaign_id text, item_id text, campaign_name text,
              report_date date, sku text, store_code text, missing_since timestamptz);
            INSERT INTO ods_walmart_sem_performance_daily VALUES
              ('account','s','old','123','bad','2026-12-20','YC001','S',null),
              ('account','s','latest','123','bad','2026-12-27','YC001','S',null),
              ('account','s','gone','123','bad','2026-12-28','YC001','S',now());
            CREATE TEMP TABLE biz_ads_campaign_config(source_account_ref text,
              advertiser_id text, campaign_id text, campaign_name text, store_id text,
              config_source text, ad_type text, settings jsonb, archived_at timestamptz,
              missing_since timestamptz);
            INSERT INTO biz_ads_campaign_config
            SELECT 'account','adv',campaign,'bad',store,'item_daily',typ,
                jsonb_build_object('item_links',jsonb_build_array(
                  jsonb_build_object('store',link_store,'item',item))),null,null
            FROM (VALUES ('explicit',NULL,'s','123','SP'), ('conflict','t','s','123','SP'),
                 ('ambiguous',NULL,NULL,'123','SP'), ('unique',NULL,NULL,'456','SP'),
                 ('video','s','s','123','SV')) t(campaign,store,link_store,item,typ);
        """)
        )
        result = ads_04.evaluate_ads_04(db, NOW)
        assert result.stats["sem_rows"] == 1
        assert result.stats["sp_rows"] == 4
        assert result.stats["unresolved"] == 2
        (message,) = result.messages
        assert message.target == "ou_001"
        assert len(message.mark_keys) == 3
        for name in ("explicit", "unique", "latest"):
            assert name in message.body
