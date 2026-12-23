"""Orchestrate existing scoped, bounded list readers; only download audit is written."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import export_rows as rows
from .export_core import LIMITS, fail, first, identity, iter_pages


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExportPayload(Strict):
    columns: list[str] = Field(min_length=1, max_length=100)
    filters: dict = Field(default_factory=dict, max_length=40)


class TrackingFilters(Strict):
    keyword: str = Field(default="", max_length=255)
    owners: str = Field(default="", max_length=4000)
    grades: str = Field(default="", max_length=128)
    sku_sources: str = Field(default="", max_length=128)
    outcome: Literal["all", "success", "failure", "undecided"] = "all"
    archive_status: Literal["active", "archived"] = "active"
    period: Literal[30, 60, 180] = 30
    drill_kind: Literal[
        "", "all", "owner", "grade", "category", "secondary", "observation", "item"
    ] = ""
    drill_value: str = Field(default="", max_length=512)
    parent_category: str = Field(default="", max_length=512)
    start_date: date | None = None
    end_date: date | None = None
    sort_by: Literal[
        "default", "initial_grade", "wfs_inventory", "listing_days", "tracking_start"
    ] = "default"
    sort_order: Literal["asc", "desc"] = "asc"


class SkuFilters(Strict):
    keyword: str = Field(default="", max_length=255)
    search_field: Literal["all", "sku", "name", "item"] = "all"
    card: Literal["all", "active", "done", "paused", "terminated"] = "all"
    start: date | None = None
    end: date | None = None
    store: list[str] = Field(default_factory=list, max_length=100)
    owner: list[str] = Field(default_factory=list, max_length=100)
    developer: list[str] = Field(default_factory=list, max_length=100)
    listing: list[str] = Field(default_factory=list, max_length=100)
    plan: list[str] = Field(default_factory=list, max_length=100)
    site: list[str] = Field(default_factory=list, max_length=100)
    strike: list[str] = Field(default_factory=list, max_length=100)
    ad: list[str] = Field(default_factory=list, max_length=100)
    proc: list[str] = Field(default_factory=list, max_length=100)
    ship: list[str] = Field(default_factory=list, max_length=100)
    progress: list[str] = Field(default_factory=list, max_length=100)
    sort_by: Literal["date", "product", "name", "dev", "progress", "listing"] = "date"
    sort_order: Literal["asc", "desc"] = "desc"


class ClearanceFilters(Strict):
    keyword: str = Field(default="", max_length=128)
    search_type: Literal["all", "sku", "msku", "item", "name"] = "all"
    store_refs: list[str] = Field(default_factory=list, max_length=200)
    owner_names: list[str] = Field(default_factory=list, max_length=200)
    risk_levels: list[Literal["high", "medium", "low", "none", "unknown"]] = Field(
        default_factory=list, max_length=5
    )
    status: Literal[
        "all",
        "pending",
        "supplement",
        "ready",
        "running",
        "paused",
        "done",
        "rejected",
        "cancelled",
        "stock_closed",
    ] = "all"
    quick: Literal["all", "manual", "value", "untreated", "auto", "age", "coverage", "decline"] = (
        "all"
    )
    sort: Literal["risk", "age", "value", "sales"] = "risk"
    period: Literal[7, 14, 30] = 30
    high_coverage: int = Field(default=180, ge=1, le=3650)


def validated(report, filters):
    from app.modules.new_products.schemas import ListingQuery

    cls = {
        "performance": ListingQuery,
        "tracking": TrackingFilters,
        "sku-progress": SkuFilters,
        "clearance-analysis": ClearanceFilters,
        "clearance-management": ClearanceFilters,
    }[report]
    try:
        if report == "performance" and ("page" in filters or "page_size" in filters):
            fail("REPORT_EXPORT_FILTER_INVALID", "导出不接受当前页码")
        result = cls.model_validate(filters)
        if report.startswith("clearance") and any(
            len(x) > 512 for x in result.store_refs + result.owner_names
        ):
            fail("REPORT_EXPORT_FILTER_INVALID", "筛选条件过长")
        return result
    except ValidationError:
        fail("REPORT_EXPORT_FILTER_INVALID", "导出筛选条件无效")


def attach_np_details(
    db, source, accounts, page, selected, *, tracking=False, woo_store_ids=frozenset()
):
    from sqlalchemy import select, tuple_

    from app.modules.new_products.models import (
        ActionEvent,
        NewProductRegistry,
        NewProductReplenishmentApplication,
        NewProductTrackingCurrent,
        PurchaseApplication,
        TrackingDecision,
    )
    from app.modules.new_products.workflow_read import _approved_purchase_stores

    keys = [identity(x["listing"]) for x in page]
    by_key = dict(zip(keys, page, strict=True))

    def match(model):
        return tuple_(model.source_account_ref, model.store_id, model.item_id).in_(keys)

    if selected & {
        "purchase_store",
        "purchase_review",
        "purchase_reviewer",
        "purchase_reviewed_at",
    }:
        latest = {}
        for app in db.scalars(
            select(PurchaseApplication)
            .where(match(PurchaseApplication))
            .order_by(PurchaseApplication.created_at.desc(), PurchaseApplication.id.desc())
        ):
            latest.setdefault((app.source_account_ref, app.store_id, app.item_id), app)
        targets = (
            _approved_purchase_stores(db, source, latest) if "purchase_store" in selected else {}
        )
        for k, app in latest.items():
            entry = by_key[k]
            # Never use another purchase record when the page identified a specific one.
            if entry.get("purchase_id") != str(app.id):
                continue
            target_id, target_name = targets.get((*k, str(app.id)), (None, None))
            if target_id:
                entry.update(
                    approved_purchase_store_id=target_id, approved_purchase_store_name=target_name
                )
            if app.status in ("approved", "rejected"):
                entry.update(
                    purchase_review_reason=app.review_reason,
                    purchase_reviewed_by=app.reviewed_by,
                    purchase_reviewed_at=app.reviewed_at,
                )
    if not tracking and "remark" in selected:
        # 0107 is a prerequisite for this field. Do not mask an absent table as an empty remark.
        from app.modules.new_products.remark_service import attach_page

        attach_page(db, {"items": page}, accounts)
    if not tracking and "site_url" in selected:
        from app.modules.woocommerce_products.service import (
            ListingIdentity,
            ListingLookup,
            read_listing_links,
        )

        lookup = ListingLookup(
            identities=[
                ListingIdentity(source_account_ref=a, store_id=s, item_id=i) for a, s, i in keys
            ]
        )
        for link in read_listing_links(lookup, visible_store_ids=woo_store_ids):
            key = identity(link)
            if key in by_key and link.get("url"):
                by_key[key].setdefault("_export_site_links", []).append(link["url"])
    if not tracking:
        return
    if selected & {"tracking_actor", "tracking_at", "tracking_reason"}:
        # Legacy/new decision rows retain exact actor and time. Only accept a matching outcome.
        # Source and local may differ; local matching evidence wins.
        # This is consistent with the list decision overlay.
        for session in [source] if db is source else [source, db]:
            for d in session.scalars(select(TrackingDecision).where(match(TrackingDecision))):
                entry = by_key[(d.source_account_ref, d.store_id, d.item_id)]
                result = first(
                    entry.get("tracking_page_decision"),
                    entry.get("tracking_final_result"),
                    entry.get("tracking_decision"),
                )
                if d.decision == result:
                    entry.update(
                        _export_tracking_actor=d.decided_by,
                        _export_tracking_at=d.decided_at,
                        tracking_reason=d.reason,
                    )
            reg = NewProductRegistry
            track = NewProductTrackingCurrent
            for reg_row, t in session.execute(
                select(reg, track).join(track, track.registry_id == reg.id).where(match(reg))
            ):
                entry = by_key[(reg_row.source_account_ref, reg_row.store_id, reg_row.item_id)]
                result = first(
                    entry.get("tracking_page_decision"),
                    entry.get("tracking_final_result"),
                    entry.get("tracking_decision"),
                )
                if t.final_result == result and t.final_result_at is not None:
                    entry["_export_tracking_at"] = t.final_result_at
    if any(k.startswith("replenishment_") for k in selected):
        reg = NewProductRegistry
        r = NewProductReplenishmentApplication
        latest = {}
        for rg, app in db.execute(
            select(reg, r)
            .join(r, r.registry_id == reg.id)
            .where(match(reg))
            .order_by(r.created_at.desc(), r.id.desc())
        ):
            key = (rg.source_account_ref, rg.store_id, rg.item_id)
            latest.setdefault(key, app)
        by_event = {}
        if latest and "replenishment_store" in selected:
            event_keys = [
                (*key, str(app.id)) for key, app in latest.items() if app.status == "approved"
            ]
            if event_keys:
                e = ActionEvent
                for event in db.scalars(
                    select(e)
                    .where(
                        e.event_type == "replenishment_approved",
                        tuple_(
                            e.source_account_ref,
                            e.store_id,
                            e.item_id,
                            e.payload_json["application_id"].as_string(),
                        ).in_(event_keys),
                    )
                    .order_by(e.created_at.desc(), e.id.desc())
                ):
                    key = (event.source_account_ref, event.store_id, event.item_id)
                    by_event.setdefault(key, event.payload_json.get("purchase_store_id"))
        for key, app in latest.items():
            by_key[key]["_export_replenishment"] = dict(
                status=app.status,
                requested_qty=app.requested_qty,
                approved_qty=app.approved_qty,
                reason=app.application_reason,
                review_reason=app.review_reason,
                store=by_event.get(key),
            )


def new_product_rows(report, db, source, accounts, query, selected, *, woo_store_ids=frozenset()):
    from app.modules.new_products.service import NewProductService

    limit = LIMITS[report]
    if report == "sku-progress":
        from app.modules.new_products.sku_progress_query import list_page
        from app.modules.new_products.sku_progress_router import query_filters

        filters = query.model_dump(exclude={"sort_by", "sort_order"})
        clean = query_filters(**filters)

        def fetch(page, size):
            return list_page(
                source,
                accounts,
                clean,
                page=page,
                page_size=size,
                sort_by=query.sort_by,
                sort_order=query.sort_order,
            )

        count = 0
        for batch in iter_pages(
            fetch,
            size=100,
            limit=limit,
            key=lambda r: (str(r["source_account_ref"]), str(r["sku_identity_id"])),
            accounts=accounts,
        ):
            for sku in batch:
                for row in rows.sku_rows(sku):
                    count += 1
                    if count > limit:
                        fail("REPORT_EXPORT_LIMIT", f"展开Listing后超过{limit}行，请缩小筛选范围")
                    yield row
        return
    if report == "performance":
        from app.modules.new_products.evaluation_workflow import decorate_page

        svc = NewProductService(db, read_session=source)
        cfg, _ = svc._config()

        def fetch(page, size):
            q = query.model_copy(update={"page": page, "page_size": size})
            return decorate_page(db, svc.list(accounts, q))

        for batch in iter_pages(
            fetch, size=200, limit=limit, key=lambda r: identity(r["listing"]), accounts=accounts
        ):
            attach_np_details(db, source, accounts, batch, selected, woo_store_ids=woo_store_ids)
            for entry in batch:
                yield rows.performance(entry, cfg.get("weights", {}))
        return
    from app.modules.new_products.tracking_read import detail_list

    filters = query.model_dump(exclude={"period"})

    def fetch(page, size):
        return detail_list(source, db, accounts, page=page, page_size=size, **filters)

    for batch in iter_pages(
        fetch, size=50, limit=limit, key=lambda r: identity(r["listing"]), accounts=accounts
    ):
        attach_np_details(db, source, accounts, batch, selected, tracking=True)
        for entry in batch:
            yield rows.tracking(entry, query.period)


def clearance_apps(session, accounts, principal, include_live):
    from app.core.permissions import has_permission
    from app.modules.approvals.applicant_names import attach_clearance_names
    from app.modules.clearance import hybrid_v28, service
    from app.modules.clearance.local_store_v28 import storage_session
    from app.modules.clearance.rules import ClearanceRules

    reviewer = has_permission(principal, "action:products:clearance-center:review")
    with storage_session(session) as write:
        saved = service.persisted_rule_version(write) if include_live else None

        def fetch(page, size):
            data = hybrid_v28.list_applications(
                session,
                write,
                accounts,
                principal.user_id,
                reviewer=reviewer,
                page=page,
                page_size=size,
                status=None,
            )
            if include_live and data["items"]:
                from app.modules.clearance.batch_read import enrich_application_rows

                version, rules = saved or (0, ClearanceRules())
                data["items"] = enrich_application_rows(
                    session, data["items"], accounts, rules, version
                )
            return attach_clearance_names(session, data)

        def key(r):
            return (str(r["source_account_ref"]), str(r["id"]))

        for batch in iter_pages(
            fetch, size=100, limit=LIMITS["clearance-management"], key=key, accounts=accounts
        ):
            yield from batch


def clearance_rows(report, session, accounts, principal, query, selected):
    from app.modules.clearance import field_access, service

    access = field_access.field_access_for(principal)
    if report == "clearance-management":
        all_rows = list(clearance_apps(session, accounts, principal, True))
        for row in all_rows:
            if rows.matches_management(row, query):
                yield rows.management(row)
        return
    # The value sort reads purchase_unit_cost_usd (a profit formula input) and
    # the default risk sort used it as tie-break.  Hidden field permission must
    # not leak through row order.
    if query.sort == "value" and not access.can_view_gross_profit:
        fail("FORBIDDEN", "当前账号没有利润字段权限，不能按库存成本排序", 403)
    needs_tasks = query.quick == "untreated" or bool(
        selected & {"task_status", "task_id", "task_progress"}
    )
    active, latest = (
        rows.task_map(
            list(clearance_apps(session, accounts, principal, "task_progress" in selected))
        )
        if needs_tasks
        else ({}, {})
    )

    def fetch(page, size):
        return service.search_listings(
            session,
            accounts,
            query.keyword,
            page,
            size,
            risk_only=True,
            exact_total=True,
            store_refs=tuple(query.store_refs),
            owner_names=tuple(query.owner_names),
            risk_levels=tuple(query.risk_levels),
        )

    all_rows = []
    for batch in iter_pages(
        fetch, size=100, limit=LIMITS[report], key=identity, accounts=accounts, has_more=True
    ):
        all_rows.extend(
            r for r in batch if rows.matches_analysis(r, query, active.get(identity(r)))
        )
    for row in sorted(
        all_rows,
        key=lambda r: rows.analysis_sort(
            r, query.sort, query.period, can_view_cost=access.can_view_gross_profit
        ),
    ):
        key = identity(row)
        task = active.get(key)
        if task is None and latest.get(key, {}).get("status") == "done":
            task = latest[key]
        yield rows.analysis(row, query.period, task)
