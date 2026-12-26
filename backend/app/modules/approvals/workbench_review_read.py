"""Page-visible evaluation review identity; never read costs or change decisions."""

from __future__ import annotations

import json
from collections import defaultdict
from uuid import UUID

from sqlalchemy import text

from app.core.api import ApiError
from app.modules.approvals.schemas import ApprovalDetail, ApprovalEventRead
from app.modules.approvals.workbench_purchase_read import _batch_score_rows, _daily_for_scores
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.new_products.evaluation_workflow import decorate_page
from app.modules.new_products.read_source import get_new_product_read_session
from app.modules.new_products.schemas import ListingQuery
from app.modules.new_products.service import NewProductService, serialized

REVIEW_TYPE = "new_product_evaluation_review"
_APPROVALS = text("""
    SELECT id::text AS id, version, business_ref, source_account_ref, status, snapshot,
           applicant_id, evidence
    FROM app_approval_requests
    WHERE id = ANY(CAST(:ids AS uuid[])) AND approval_type = :kind
      AND source_account_ref = ANY(:accounts)
""")
_LISTINGS = text("""
    WITH wanted AS (
        SELECT account, store, item FROM jsonb_to_recordset(CAST(:wanted AS jsonb))
        AS w(account text, store text, item text)
    ), matched AS (
        SELECT l.source_account_ref, l.store_id, l.item_id, l.local_sku,
               l.local_name, l.title, l.store_name
        FROM wanted w JOIN mart_listing_management_current l
          ON l.source_account_ref = w.account AND l.store_id = w.store AND l.item_id = w.item
    ), sku_keys AS (
        SELECT DISTINCT source_account_ref, local_sku FROM matched WHERE local_sku IS NOT NULL
    ), owners AS (
        SELECT p.source_account_ref, p.lingxing_sku_code,
               CASE WHEN COUNT(DISTINCT NULLIF(BTRIM(p.owner_name), '')) = 1
                    THEN MAX(NULLIF(BTRIM(p.owner_name), '')) END AS owner_name
        FROM sku_keys k JOIN dwd_lingxing_sku_product_info_current p
          ON p.source_account_ref = k.source_account_ref AND p.lingxing_sku_code = k.local_sku
        GROUP BY p.source_account_ref, p.lingxing_sku_code
    )
    SELECT m.*, o.owner_name FROM matched m LEFT JOIN owners o
      ON o.source_account_ref = m.source_account_ref AND o.lingxing_sku_code = m.local_sku
""")


def _nonempty(value):
    return value.strip() if isinstance(value, str) and value.strip() not in ("", "-", "—") else None


def review_identity(row, saved):
    """Verify immutable approval identity and current visible version before joining."""
    if not saved or row.approval_type != REVIEW_TYPE:
        return None
    if any(
        saved.get(k) != getattr(row, k)
        for k in ("id", "version", "business_ref", "source_account_ref", "status")
    ):
        return None
    snap = saved.get("snapshot")
    if not isinstance(snap, dict):
        return None
    if snap.get("source_account_ref") != row.source_account_ref:
        return None
    if snap.get("registry_id") != row.business_ref:
        return None
    store, item = _nonempty(snap.get("store_id")), _nonempty(snap.get("item_id"))
    return (row.source_account_ref, store, item) if store and item else None


def review_display(key, listing):
    # Application source is the explicit user-submitted review flow, not a
    # guessed owner or a procurement application. Listing fields are current.
    return {
        "item_id": key[2],
        "store_id": key[1],
        "sku": _nonempty(listing.get("local_sku")),
        "product_name": _nonempty(listing.get("local_name")) or _nonempty(listing.get("title")),
        "store_name": _nonempty(listing.get("store_name")),
        "owner_name": _nonempty(listing.get("owner_name")),
        "application_source": "operator",
    }


# NP_REVIEW_WORKBENCH_PRELOAD_V1: same saved-score/daily read path as purchase.
_REVIEW_EVENTS = text("""
    SELECT approval_id::text AS approval_id, event_type, actor_id, note, created_at
    FROM app_approval_events WHERE approval_id = ANY(CAST(:ids AS uuid[]))
    ORDER BY approval_id, created_at, id
""")


def _review_detail(row, saved, events, actor, *, allow_other_applicant=False):
    # Same fields and authorization ceiling as ApprovalService.detail for a
    # new_product_evaluation_review. The input row was already authorized by
    # the workbench, and review_identity verified its current version/status.
    if not review_identity(row, saved) or saved.get("applicant_id") != row.applicant_id:
        return None
    item = row.model_dump()
    item["can_review"] = bool(row.can_review and row.status == "submitted")
    return ApprovalDetail(
        **item,
        snapshot=saved["snapshot"],
        evidence=saved.get("evidence"),
        current_case=None,
        data_changed=False,
        can_supplement=row.status == "info_required"
        and (allow_other_applicant or row.applicant_id == actor),
        events=[ApprovalEventRead(**event) for event in events],
    ).model_dump(mode="json")


def _review_measurements(session, source, allowed, keys):
    if not keys:
        return {}, {}
    svc = NewProductService(session, read_session=source)
    # Same exact page-bounded Listing DTO and daily profit evidence as the
    # existing purchase preloader. Do not calculate/publish a new score.
    data = decorate_page(
        session,
        svc.list(allowed, ListingQuery(page=1, page_size=len(keys)), scope_keys=keys),
    )
    wanted = set(keys)
    rows = defaultdict(list)
    for entry in data["items"]:
        listing = entry["listing"]
        key = tuple(listing[name] for name in ("source_account_ref", "store_id", "item_id"))
        if key in wanted:
            rows[key].append(entry)
    if data["total"] != len(data["items"]):
        raise ApiError(
            code="WORKBENCH_REVIEW_LISTING_AMBIGUOUS",
            status_code=409,
            message="复核商品资料已变化，请刷新后重试",
        )
    listings = {key: entries[0] for key, entries in rows.items() if len(entries) == 1}
    scores = _batch_score_rows(svc, allowed, sorted(listings))
    daily = _daily_for_scores(session, source, scores)
    return listings, daily


def _review_preload(row, key, detail, listing, daily):
    if detail is None:
        return None
    # Current Listing and operational evidence are not the frozen review
    # application snapshot. Do not read purchase costs or infer quantities.
    return {
        "detail": detail,
        "read": {
            "application_id": row.id,
            "version": row.version,
            "source_account_ref": key[0],
            "store_id": key[1],
            "item_id": key[2],
            "listing": serialized(listing) if listing is not None else None,
            "daily": serialized(daily) if daily is not None else None,
            "unit_purchase_cost_cny": None,
        },
    }


def enrich_review_page(session, principal, accounts, provider, items):
    """Read identity, snapshot, audit and operating data for the authorized current page."""
    wanted = [
        r for r in items if r.approval_type == REVIEW_TYPE and r.source_account_ref in accounts
    ]
    if not wanted:
        return {}
    if len(wanted) > 200:
        raise ValueError("NP_REVIEW_PAGE_SCOPE_EXCEEDED")
    saved = {
        r["id"]: r
        for r in session.execute(
            _APPROVALS,
            {
                "ids": [str(UUID(r.id)) for r in wanted],
                "kind": REVIEW_TYPE,
                "accounts": list(accounts),
            },
        ).mappings()
    }
    identities = {r.id: key for r in wanted if (key := review_identity(r, saved.get(r.id)))}
    if not identities:
        return {}
    reader = get_new_product_read_session()
    try:
        source = next(reader)
        try:
            allowed = accounts.intersection(
                require_source_account_scope(principal, provider, source)
            )
        except ApiError as exc:
            if exc.status_code != 403:
                raise
            allowed = frozenset()
        keys = sorted({key for key in identities.values() if key[0] in allowed})
        if not keys:
            return {}
        key_set = set(keys)
        listing_rows = {}
        ambiguous = set()
        payload = json.dumps([{"account": a, "store": s, "item": i} for a, s, i in keys])
        for row in source.execute(_LISTINGS, {"wanted": payload}).mappings():
            key = (row["source_account_ref"], row["store_id"], row["item_id"])
            if key not in key_set:
                continue
            if key in listing_rows:
                ambiguous.add(key)
            listing_rows[key] = row
        visible = {
            aid: key for aid, key in identities.items() if key in key_set and key not in ambiguous
        }
        if not visible:
            return {}
        rows_by_id = {r.id: r for r in wanted}
        # Snapshot version/status was verified above. Exclude applicant drift
        # before reading any event or operational data.
        visible = {
            aid: key
            for aid, key in visible.items()
            if saved[aid].get("applicant_id") == rows_by_id[aid].applicant_id
        }
        if not visible:
            return {}
        events = defaultdict(list)
        for event in session.execute(_REVIEW_EVENTS, {"ids": list(visible)}).mappings():
            if event["approval_id"] in visible:
                events[event["approval_id"]].append(
                    {k: v for k, v in event.items() if k != "approval_id"}
                )
        listings, daily = _review_measurements(
            session, source, allowed, sorted(set(visible.values()))
        )
        result = {}
        for aid, key in visible.items():
            row = rows_by_id[aid]
            display = review_display(key, listing_rows.get(key, {}))
            detail = _review_detail(
                row,
                saved[aid],
                events[aid],
                principal.user_id,
                allow_other_applicant=principal.is_business_super_admin,
            )
            display["preloaded"] = _review_preload(
                row, key, detail, listings.get(key), daily.get(key)
            )
            result[aid] = display
        return result
    finally:
        reader.close()
