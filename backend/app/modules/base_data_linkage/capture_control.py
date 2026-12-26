"""Inspect or explicitly synchronize only the seven 0155 capture triggers."""

import argparse

from sqlalchemy import text

from app.modules.base_data_linkage import release_policy

SOURCES = (
    "dwd_lingxing_sku_product_info_current",
    "dwd_lingxing_sku_identity_index",
    "products",
    "dim_walmart_listings",
    "fact_lingxing_fx_rate",
    "ref_product_pricing_rule_versions",
    "ref_store_commission_rule_versions",
)


def states(db):
    rows = db.execute(
        text("""
       SELECT c.relname,t.tgenabled
       FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON t.tgrelid=c.oid
       JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
       WHERE n.nspname='public' AND NOT t.tgisinternal AND t.tgname='trg_base_data_capture'
         AND t.tgfoid='public.base_linkage_capture_row()'::regprocedure
       ORDER BY c.relname
    """)
    ).all()
    if (
        len(rows) != len(SOURCES)
        or {r[0] for r in rows} != set(SOURCES)
        or any(r[1] not in ("D", "O") for r in rows)
    ):
        raise RuntimeError("Unexpected 0155 capture trigger set")
    return dict(rows)


def sync_capture(db, *, apply=False):
    """Caller owns commit. Never touch the WFS history protection trigger."""
    enabled = release_policy.allow_operating()
    desired = "O" if enabled else "D"
    if apply:
        db.execute(text("SET LOCAL lock_timeout = '3s'"))
        for table in sorted(SOURCES):
            db.execute(text(f"LOCK TABLE public.{table} IN SHARE ROW EXCLUSIVE MODE"))
    before = states(db)
    changes = [t for t in sorted(SOURCES) if before[t] != desired]
    if apply:
        action = "ENABLE" if enabled else "DISABLE"
        for table in changes:
            db.execute(text(f"ALTER TABLE public.{table} {action} TRIGGER trg_base_data_capture"))
        if any(v != desired for v in states(db).values()):
            raise RuntimeError("Trigger state verification failed")
    return enabled, changes


def main():
    from app.db.session import get_session_factory

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", choices=["enable", "disable"])
    args = parser.parse_args()
    if args.apply and (args.apply == "enable") != release_policy.allow_operating():
        raise SystemExit("Requested action disagrees with the operating linkage switch")
    with get_session_factory()() as session:
        enabled, changes = sync_capture(session, apply=bool(args.apply))
        if args.apply:
            session.commit()
        print("applied" if args.apply else "preview", "enabled", enabled, "changes", changes)


if __name__ == "__main__":
    main()
