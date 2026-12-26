"""Product-scoped cost replay. Caller owns transaction and work lease."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select, text

from app.modules.base_data_linkage import queue as q
from app.modules.base_data_linkage.history import scope_ranges
from app.modules.integration_sync.data_pages_sem_source import lock_sem_mart
from app.modules.warehouse_wfs.fee_detection import EPSILON
from app.modules.warehouse_wfs.operating_rates import period_rates

ERR = "BASE_LINKAGE_SOURCE_INCOMPLETE"
DAILY = "mart_daily_sales_item_day"


def scope(db, p):
    if p["source_kind"] != "wfs_rate":
        raise ValueError(ERR)
    args = {"account": p["source_account_ref"]}
    parts = []
    for n, raw in enumerate((p["old_scope"], p["new_scope"])):
        if raw is None:
            continue
        (window,) = scope_ranges(dict(source_kind="wfs_rate", new_scope=raw))
        if (
            raw["account_wide"]
            or raw["identity_ids"]
            or not window.start
            or any(len(raw[k]) != 1 for k in ("store_ids", "item_ids", "sku_aliases"))
        ):
            raise ValueError(ERR)
        terms = []
        for column, key, val, op in (
            ("k.store_id", "store", raw["store_ids"][0], "="),
            ("k.item_id", "item", raw["item_ids"][0], "="),
            ("trim(k.msku)", "sku", raw["sku_aliases"][0], "="),
            ("k.business_date_la", "start", window.start, ">="),
            ("k.business_date_la", "end", window.end, "<"),
        ):
            if val is None:
                continue
            name = key + str(n)
            args[name] = val
            terms.append(f"{column}{op}:{name}")
        parts.append("(" + " AND ".join(terms) + ")")
    if not parts:
        raise ValueError(ERR)
    return "k.source_account_ref=:account AND (" + " OR ".join(parts) + ")", args, set(), set()


def process(db, claim, p):
    if not q.release_policy.allow_wfs_period_write():
        raise RuntimeError("WFS_PERIOD_PAUSED")
    account = claim.source_account_ref
    if p["source_account_ref"] != account:
        raise ValueError(ERR)
    today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    if claim.queue == "intent":
        _, p, now = q._locked_claim(db, claim)
        where, args, names, ids = scope(db, p)
        kind = p["source_kind"]
        cursor = p["cursor_date"]
        if kind == "wfs_rate":
            args["eps"] = EPSILON
            from app.modules.warehouse_wfs.rate_replay import DAY_FILTER

            where += DAY_FILTER
        days = list(
            db.scalars(
                text(f"""SELECT DISTINCT k.business_date_la FROM {DAILY} k
            WHERE {where} AND k.business_date_la>:cursor AND k.business_date_la<=:today
            ORDER BY 1 LIMIT 65"""),
                dict(args, cursor=cursor or date.min, today=today),
            )
        )
        if days:
            keys = [f"{d}:{claim.row_id}" for d in days[:64]]
            q._upsert_work_scopes(db, account, "operating_day", keys, claim.row_id, now)
            q.advance_intent(db, claim, days[:64][-1])
        return len(days) <= 64
    if claim.queue != "work":
        raise ValueError(ERR)
    t = q.change_intents
    intent = (
        db.execute(
            select(t).where(t.c.id == p["last_intent_id"], t.c.source_account_ref == account)
        )
        .mappings()
        .one()
    )
    key, target = p["scope_key"], p["target_kind"]
    if target == "operating_day":
        d = date.fromisoformat(key[:10])
        if key != f"{d}:{intent['id']}" or d > today:
            raise ValueError(ERR)
        replay(db, intent, d)
    else:
        raise ValueError(ERR)
    return True


def replay(db, p, day):
    if not q.release_policy.allow_wfs_period_write():
        raise RuntimeError("WFS_PERIOD_PAUSED")
    account = p["source_account_ref"]
    lock_sem_mart(db, account, day)
    where, args, _, _ = scope(db, p)
    args["day"] = day
    where += " AND k.business_date_la=:day"
    from app.modules.warehouse_wfs.rate_replay import replay_wfs

    replay_wfs(db, account, day, where, args, period_rates(db, account, day, True))
