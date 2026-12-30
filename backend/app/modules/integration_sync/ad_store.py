"""Account ownership is independent from listing coverage. No provider calls."""

from collections import defaultdict

from sqlalchemy import text

PLATFORM = "(platform_code_raw='10008' OR lower(platform_code) IN ('walmart','10008'))"


def normalize(value):
    return " ".join(str(value or "").casefold().split())


def directory(db, account):
    names = defaultdict(set)
    stores = set()
    for sid, name in db.execute(
        text(
            "SELECT store_id,store_name FROM dim_lingxing_stores "
            "WHERE source_account_ref=:account AND " + PLATFORM
        ),
        {"account": account},
    ):
        if sid and sid.strip():
            stores.add(sid)
            if normalize(name):
                names[normalize(name)].add(sid)
    return names, stores


def resolve(names, sellers, explicit=()):
    """Require unanimous exact names or an explicit id. Never choose among homonyms."""
    ids = {str(s).strip() for s in explicit if s and str(s).strip()}
    for name in {normalize(s) for s in sellers} - {""}:
        possible = names.get(name, set())
        if len(possible) != 1:
            return None, "ambiguous"
        ids.update(possible)
    if len(ids) > 1:
        return None, "ambiguous"
    return (ids.pop(), "confirmed") if ids else (None, "unmapped")


def item_owners(db, account, rows, names, stores):
    evidence = defaultdict(set)
    explicit = defaultdict(set)
    for r in rows:
        aid = str(r.get("advertiserId") or r.get("advertiser_id") or "").strip()
        evidence[aid].add(r.get("mpSellerName"))
        explicit[aid].add(str(r.get("storeId") or r.get("store_id") or "").strip())
    blocked = set()
    for aid, sid, confirmed, status in db.execute(
        text("""
        SELECT a.advertiser_id,a.store_id,m.store_id,m.mapping_status
        FROM dim_walmart_advertisers a LEFT JOIN biz_walmart_ad_account_store_mapping m
          ON a.source_account_ref=m.source_account_ref AND a.advertiser_id=m.advertiser_id

        WHERE a.source_account_ref=:account
    """),
        dict(account=account),
    ):
        if status == "rejected" or (confirmed and status != "confirmed"):
            blocked.add(aid)
        explicit[aid].update([sid, confirmed])
    result = {}
    for aid, sellers in evidence.items():
        sid, state = resolve(names, sellers, explicit[aid])
        if aid in blocked or (sid and sid not in stores):
            sid, state = None, "ambiguous"
        result[aid] = (sid, state)
    return result
