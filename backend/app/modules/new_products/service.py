"""Scoped new-product use cases. Existing sales, advertising and cost facts are read-only."""

from __future__ import annotations

import json
import logging
import os
import time
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text, tuple_
from sqlalchemy.orm import Session

from app.core.api import ApiError

from . import rules
from .ad_speed import load_speed
from .bulk_read import (
    EMPTY_ADS,
    EMPTY_ORDERS,
    ReadSnapshot,
    load_read_snapshot,
)
from .field_access import field_access_of, redact_payload
from .historical_tracking import overlay as overlay_historical
from .historical_tracking import snapshots as historical_snapshots
from .models import (
    ActionEvent,
    MarketScore,
    NewProductPerformanceCurrent,
    NewProductRegistry,
    NewProductTrackingCurrent,
    PurchaseApplication,
    RuleVersion,
    TrackingDecision,
)
from .persisted_projection import load_persisted_page, merge_persisted_page_row
from .persisted_read import load_persisted, snapshot_row  # PR337_PERSISTED_DISPLAY_V1
from .repository import NewProductRepository
from .sale_stat_order_evidence import reconcile_sale_stat_order_evidence
from .score_corrections import (
    calculate_effective,
    overlay,
    public_correction,
    rebase_provisional_correction,
    resolved_system,
)
from .scoring import evaluate
from .testing_profit import FINAL_RESULTS, load_final_decisions, load_testing_profit_page
from .testing_profit_projection import (
    attach_testing_profit_facts,
    closed_list_row,
    closed_score,
    update_list_profit,
)

LA = ZoneInfo("America/Los_Angeles")
_LOGGER = logging.getLogger(__name__)
_MARKET_UNSET = object()


def problem(code: str, status: int, message: str):
    raise ApiError(code=code, status_code=status, message=message)


def serialized(obj):
    return json.loads(json.dumps(obj, default=str, ensure_ascii=False))


def ident(obj):
    return (obj.source_account_ref, obj.store_id, obj.item_id)


def local_preview_item_ids() -> frozenset[str] | None:
    """Opt-in temporary evaluation of exactly four requested Item IDs.

    Production remains strictly unaffected. Never persist this preview.
    """
    value = os.getenv("PR337_LOCAL_PREVIEW_ITEM_IDS", "").strip()
    if not value:
        return None
    if os.getenv("APP_ENV", "").strip().lower() not in ("local", "dev", "development"):
        problem("NEW_PRODUCT_PREVIEW_LOCAL_ONLY", 403, "四商品试算只允许本地开发环境")
    ids = [piece.strip() for piece in value.split(",")]
    if len(ids) != 4 or len(set(ids)) != 4 or any(not x.isascii() or not x.isdigit() for x in ids):
        problem("NEW_PRODUCT_PREVIEW_INVALID", 422, "测试商品必须是四个不重复的 Item ID")
    return frozenset(ids)


def _same_tracking_database(write_session, read_session):
    """Prove shared PostgreSQL database and business tables, not Engine identity.

    Two engines/tunnels can address the same database. Transaction advisory
    locks are scoped to a PostgreSQL database, not a client connection pool.
    A fresh random lock, held by the writer and unavailable to the reader,
    proves a shared lock domain. Matching table OIDs additionally rejects
    different search paths. No business data is written by this probe.
    """
    if write_session.get_bind() is read_session.get_bind():
        return True
    if (
        write_session.get_bind().dialect.name != "postgresql"
        or read_session.get_bind().dialect.name != "postgresql"
    ):
        return False
    # Positive signed bigint; independent from the existing int32 item locks.
    probe = uuid4().int & ((1 << 63) - 1)
    stmt = text("""
        SELECT pg_try_advisory_xact_lock(CAST(:probe AS bigint)),
               current_database(),
               to_regclass('biz_new_product_registry')::oid,
               to_regclass('biz_new_product_tracking_current')::oid,
               to_regclass('biz_new_product_tracking_decisions')::oid,
               to_regclass('biz_new_product_action_events')::oid
    """)
    from sqlalchemy.exc import SQLAlchemyError

    try:
        writer = write_session.execute(stmt, {"probe": probe}).one()
        if writer[0] is not True or any(value is None for value in writer[1:]):
            return False
        reader = read_session.execute(stmt, {"probe": probe}).one()
        return reader[0] is False and tuple(reader[1:]) == tuple(writer[1:])
    except SQLAlchemyError:
        # Fail closed if the read endpoint cannot participate in the proof.
        # The caller rolls back the write transaction; source dependency closes
        # its read-only transaction independently.
        return False


class NewProductService:
    def __init__(self, session: Session, *, read_session: Session | None = None):
        self.db = session
        self.repo = NewProductRepository(read_session or session)
        self.write_repo = NewProductRepository(session)

    def _listing(self, accounts, account, store, item, *, historical=None):
        options = {"historical_keys": historical} if historical else {}
        listing = self.repo.exact_listing(accounts, account, store, item, **options)
        if listing is None:
            problem("NEW_PRODUCT_NOT_FOUND", 404, "未找到具有小批量测品标签的商品或无权限访问")
        return listing

    def rule(self, kind):
        row = self.write_repo.rule_version(kind)
        return {
            "kind": kind,
            "version": row.version if row else 0,
            "config": row.config_json if row else None,
            "source": "database" if row else "default",
            "applied_at": row.applied_at if row else None,
            "applied_by": row.applied_by if row else None,
        }

    def apply_rule(self, kind, expected_version, config, actor, change_reason):
        try:
            rules.validate(kind, config)
        except (ValueError, KeyError, TypeError) as e:
            problem("NEW_PRODUCT_RULE_INVALID", 422, str(e))
        try:
            # Serialize one kind's publication within the active PostgreSQL transaction.
            self.db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": "PR337_NEW_PRODUCT_RULE_" + kind},
            )
            current = self.write_repo.rule_version(kind)
            version = current.version if current else 0
            if expected_version != version:
                problem("NEW_PRODUCT_RULE_CONFLICT", 409, "规则版本发生变化，请刷新后保存")
            if current and current.config_json == config:
                return {
                    "kind": kind,
                    "version": version,
                    "config": current.config_json,
                    "unchanged": True,
                    "applied_at": current.applied_at,
                }
            row = RuleVersion(
                id=uuid4(),
                kind=kind,
                version=version + 1,
                config_json=serialized(config),
                applied_at=datetime.now(UTC),
                applied_by=actor,
                change_reason=change_reason.strip(),
            )
            self.db.add(row)
            self.db.commit()
            return {
                "kind": kind,
                "version": row.version,
                "config": row.config_json,
                "unchanged": False,
                "applied_at": row.applied_at,
            }
        except Exception:
            self.db.rollback()
            raise

    def rule_history(self, kind, limit, offset):
        rows, total = self.write_repo.rule_history(kind, limit, offset)
        return {
            "items": [
                {
                    "kind": row.kind,
                    "version": row.version,
                    "config": row.config_json,
                    "applied_at": row.applied_at,
                    "applied_by": row.applied_by,
                    "change_reason": row.change_reason,
                }
                for row in rows
            ],
            "total": total,
        }

    def _facts(
        self,
        account,
        store,
        item,
        market_score=_MARKET_UNSET,
        *,
        snapshot: ReadSnapshot | None = None,
    ):
        today = datetime.now(LA).date()
        key = (account, store, item)
        lock = (
            snapshot.first.get(key)
            if snapshot is not None
            else self.repo.first_wfs_date(account, store, item)
        )
        start = lock["day"] if lock is not None else None
        first_source = lock["date_source"] if lock is not None else None
        # 14 inclusive calendar dates: day 1 = first WFS positive LA date.
        end = start + timedelta(days=13) if start else None
        elapsed = max(0, (today - start).days + 1) if start else None
        if snapshot is None:
            orders = self.repo.order_summary(account, store, item, start, end) if start else None
            rows = (
                self.repo.daily_series(account, store, item, start, min(end, today))
                if start
                else []
            )
            ads = (
                self.repo.ads(account, store, item, start, min(end, today))
                if start
                else dict(EMPTY_ADS)
            )
        else:
            orders = snapshot.orders.get(key, EMPTY_ORDERS) if start else None
            rows = snapshot.daily.get(key, []) if start else []
            ads = snapshot.ads.get(key, EMPTY_ADS) if start else dict(EMPTY_ADS)
        # PR337_SALESTAT_SPEED_FACT_TRUST_20261114
        # Paid SaleStat is the speed source. Canonical FACT contributes trust
        # only when its order and unit totals reconcile; legacy versions are
        # not promoted to current identity or counted as independent lines.
        order_evidence = reconcile_sale_stat_order_evidence(
            first_wfs_day=start, daily_rows=rows, canonical_orders=orders
        )
        # PR337_MART_AUTHORITY_DETAIL_SCORE_V3_20261115
        # DETAIL/SCORE ONLY: local read-only true purchase day / historical
        # line proof. Batch list remains in reconcile_pending_rows after
        # snapshot projection; preview MUST keep its one bounded snapshot.
        if (
            snapshot is None
            and start is not None
            and end is not None
            and end < today
            and rows
            and not order_evidence.fact_reconciled
            and os.getenv("APP_ENV", "").strip().lower() in {"local", "dev", "development"}
        ):
            from dataclasses import replace

            from .order_lineage_view import read_paid_order_summary

            paid = read_paid_order_summary(
                self.repo.session, str(account), str(store), str(item), start, end, rows
            )
            if paid is not None:
                order_evidence = replace(
                    order_evidence,
                    effective_orders=paid["orders"],
                    first_order_day=(paid["first_date"] - start).days + 1,
                    valid_orders=paid["orders"],
                    valid_units=Decimal(paid["units"]),
                    single_orders=paid["singles"],
                    fact_reconciled=True,
                    reason="MART_PAID_ORDER_DISTRIBUTION_RECONCILED_V3",
                )
        fact_unknown = not order_evidence.fact_reconciled
        # PR337_MART_ONLY_DETAIL_V4_20261115
        if (
            snapshot is None
            and start is not None
            and end is not None
            and end < today
            and rows
            and os.getenv("APP_ENV", "").strip().lower() in {"local", "dev", "development"}
        ):
            from dataclasses import replace as _pr337_replace

            from .mart_only_v4 import mart_deterministic_evidence

            _mart_only = mart_deterministic_evidence(start, end, rows)
            if _mart_only is not None:
                order_evidence = _pr337_replace(
                    order_evidence,
                    effective_orders=_mart_only["orders"],
                    first_order_day=(_mart_only["first_date"] - start).days + 1,
                    valid_orders=_mart_only["orders"],
                    valid_units=Decimal(_mart_only["units"]),
                    single_orders=_mart_only["singles"],
                    fact_reconciled=True,
                    reason="MART_DAILY_SINGLE_COUNTS_PROVEN_V4",
                )
                fact_unknown = False
        ad_status = "unknown"
        # Display separately verified lifetime USD spend/clicks even when
        # attribution is incomplete; never promote those to a valid ad score.
        spend_ok = bool(ads["n"]) and not ads.get("spend_missing", ads["incomplete"])
        clicks_ok = bool(ads["n"]) and not ads.get("clicks_missing", ads["incomplete"])
        if (
            ads["n"]
            and not ads["incomplete"]
            and ads["spend"] is not None
            and (
                Decimal(str(ads["spend"])) > 0
                or (ads.get("impressions") is not None and Decimal(str(ads["impressions"])) > 0)
            )
        ):
            # Verified impressions prove actual delivery even when spend and clicks are zero.
            ad_status = "active"
        # Note: no ad rows are NOT proof of no advertising. No 'not_run' inference.
        roi = None
        margin = None
        if rows and all(
            row["cost_status"] == "complete"
            and row["gross_profit_amount"] is not None
            and row.get("sales_currency_code") == "USD"
            and row.get("gross_profit_currency_code") == "USD"
            and row["sales_amount"] is not None
            and row["purchase_cost_total_usd"] is not None
            and row["first_leg_cost_total_usd"] is not None
            for row in rows
        ):
            profits = sum((Decimal(str(x["gross_profit_amount"])) for x in rows), Decimal(0))
            revenue = sum((Decimal(str(x["sales_amount"])) for x in rows), Decimal(0))
            cost = sum(
                (
                    Decimal(str(x["purchase_cost_total_usd"]))
                    + Decimal(str(x["first_leg_cost_total_usd"]))
                    for x in rows
                ),
                Decimal(0),
            )
            if revenue > 0:
                margin = profits / revenue * 100
            if cost > 0:
                roi = profits / cost
        market = (
            self.write_repo.market(account, store, item)
            if market_score is _MARKET_UNSET
            else market_score
        )
        first_day = order_evidence.first_order_day
        valid_orders = order_evidence.valid_orders
        units = order_evidence.valid_units
        single = order_evidence.single_orders
        return {
            "source_account_ref": account,
            "store_id": store,
            "item_id": item,
            "first_wfs_available_date_la": start,
            "first_wfs_date_source": first_source,
            "observation_end_la": end,
            "elapsed_days": elapsed,
            "first_order_day": first_day,
            "effective_orders_14d": order_evidence.effective_orders,
            "valid_orders_14d": valid_orders,
            "valid_units_14d": units,
            "single_unit_orders_14d": single,
            "market_score": market.score if isinstance(market, MarketScore) else market,
            "ad_status": ad_status,
            "ad_spend_usd": ads["spend"] if spend_ok else None,
            "ad_clicks": ads["clicks"] if clicks_ok else None,
            "ad_impressions": ads.get("impressions")
            if ads["n"] and not ads["incomplete"]
            else None,
            "ad_orders": ads["orders"] if ad_status == "active" else None,
            "ad_revenue_usd": ads["revenue"] if ad_status == "active" else None,
            "ad_latest_sync": ads["latest_sync"],
            "roi": roi,
            "gross_margin_pct": margin,
            "profit_source": "mart_daily_sales_item_day"
            if roi is not None
            else "missing_or_incomplete",
            "b1_contribution_profit_usd": None,
            "b1_source_status": "not_verified",
            "data_cutoff_la": min(end, today) if end else None,
            "data_status": "partial" if fact_unknown or not start or roi is None else "available",
        }

    def _config(self):
        row = self.write_repo.rule_version("performance")
        if row:
            return row.config_json, row.version
        # The confirmed business defaults are truthful; the editable complete rule
        # still needs a first 'save and apply' action to publish version 1.
        return {
            "weights": rules.DEFAULT_WEIGHTS,
            "confirmedScoring": rules.DEFAULT_PARAMETERS,
            "gradeBands": {
                "S": [9, 10],
                "A": [8, 8.99],
                "B": [7, 7.99],
                "C": [6, 6.99],
                "D": [0, 5.99],
            },
            "quantityStrategy": "mid",
            "scoreCriteria": {},
            "penalties": [],
            "vetoes": [
                {"name": "ROI 低（Pass）", "enabled": True},
                {"name": "ROI 低（评级上限）", "enabled": True},
                {"name": "毛利率过低", "enabled": True},
            ],
            "quantities": {
                "S": [400, 600],
                "A": [300, 500],
                "B": [200, 400],
                "C": [150, 250],
                "D": [0, 0],
                "Pass": [0, 0],
            },
        }, 0

    def _final_decisions(self, keys):
        # When both sessions share the business DB, the write transaction is
        # authoritative (also sees uncommitted corrections in a combined request).
        if (
            isinstance(self.db, Session)
            and isinstance(self.repo.session, Session)
            and (
                self.db.get_bind() is self.repo.session.get_bind()
                or getattr(self, "_tracking_shared_database_verified", False)
            )
        ):
            return load_final_decisions(self.db, keys)
        final = load_final_decisions(self.repo.session, keys)
        if self.db is not self.repo.session:
            local = load_final_decisions(self.db, keys)
            for key, state in local.items():
                if key in final and final[key].result != state.result:
                    raise ValueError("Conflicting final testing results across sources")
                if key not in final or state.snapshot is not None:
                    final[key] = state
        return final

    def score(self, accounts, account, store, item, *, custom_config=None):
        self._listing(accounts, account, store, item)
        key = (account, store, item)
        final = self._final_decisions([key]).get(key)
        if final is not None:
            saved = load_persisted_page(self.repo.session, [key])
            return closed_score(key, saved.get(key), final, datetime.now(LA).date())
        f = self._facts(account, store, item)
        cutoff = datetime.now(LA).date() - timedelta(days=1)
        profit = load_testing_profit_page(self.repo.session, [key], cutoff).get(key)
        attach_testing_profit_facts(f, profit)
        f.update(load_speed(self.repo.session, self.db, [key], cutoff)[key])
        config, version = self._config() if custom_config is None else (custom_config, -1)
        result = evaluate(f, config, version)
        return {
            "identity": {"source_account_ref": account, "store_id": store, "item_id": item},
            "facts": serialized(f),
            "evaluation": result,
            "rule_source": "database" if version > 0 else "confirmed_defaults",
            "rule_version": version,
        }

    # SZZSBJ_NEW_PRODUCTS_AUTHORITY_V2_20261116: persisted truth only.
    def _verified_final_from_saved(self, row, saved, config, version, profit_result=None):
        """Only publish a final grade after independent source-backed DB repair.

        No scoring is permitted on a list/detail GET.  Legacy daily evidence
        remains inspectable but cannot authorize purchase or a new grade.
        """
        ev = row.get("evaluation")
        facts = row.get("facts")
        if not isinstance(ev, dict) or not isinstance(facts, dict):
            return False
        if ev.get("observation_state") == "frozen":
            return False
        perf = saved[1] if saved and len(saved) > 1 else None
        coverage = perf.data_coverage_json if perf is not None else None
        coverage = coverage if isinstance(coverage, dict) else {}
        authority = coverage.get("new_products_authority_v2")
        old_score = coverage.get("auto_dimension_scores")
        market_version = int(row.get("market_version") or 0)
        # A final grade is optional before market scoring, but V2 automatic
        # evidence and its fact snapshot must not disappear in that state.
        automatic_v2 = (
            isinstance(authority, dict)
            and authority.get("rule_version") == version
            and isinstance(old_score, dict)
            and old_score.get("source") == "new_products_authority_v2"
            and old_score.get("rule_version") == version
        )
        if automatic_v2:
            saved_facts = coverage.get("new_products_score_facts_v2")
            if isinstance(saved_facts, dict):
                facts.update(saved_facts)
                ev["ad_excluded"] = saved_facts.get("ad_status") == "not_run"
            dims = old_score.get("dimensions")
            if isinstance(dims, dict):
                ev["dimensions"].update(
                    {
                        name: str(dims[name]) if dims.get(name) is not None else None
                        for name in ("speed", "ad", "profit", "trust")
                    }
                )
            ev["rule_version"] = version
            facts["automatic_weighted_points"] = old_score.get("automatic_points")
            facts["automatic_covered_weight_pct"] = old_score.get("covered_weight_pct")
        validated = (
            isinstance(authority, dict)
            and authority.get("status") == "ready"
            and authority.get("rule_version") == version
            and authority.get("market_version") == market_version
            and isinstance(old_score, dict)
            and old_score.get("source") == "new_products_authority_v2"
            and old_score.get("rule_version") == version
            and perf.score is not None
            and perf.grade is not None
        )
        if validated:
            ev["total"] = str(perf.score)
            ev["grade"] = perf.grade
            ev["rule_version"] = version
            # v4/v5/v6 legacy display overlays must not change V2 proof scores.
            dim = ev.setdefault("dimensions", {})
            for name in ("speed", "ad", "profit", "trust"):
                value = old_score.get("dimensions", {}).get(name)
                dim[name] = str(value) if value is not None else None
            saved_facts = coverage.get("new_products_score_facts_v2")
            if isinstance(saved_facts, dict):
                facts.update(saved_facts)
            facts["automatic_weighted_points"] = old_score.get("automatic_points")
            facts["automatic_covered_weight_pct"] = old_score.get("covered_weight_pct")
            ev["observation_state"] = "authoritative_published"
            ev["missing"] = []
            block = coverage.get("new_products_testing_profit_v2")
            if isinstance(block, dict) and block.get("status") == "scored":
                attach_testing_profit_facts(facts, block)
                facts["profit_policy"] = block.get("policy")
            facts["final_score_source"] = "new_products_authority_v2"
            row["suggested_qty"] = self._suggested_quantity(ev, config)
            return True

        # A legacy grade must never survive a missing/partial/stale v2 proof.
        ev["total"] = None
        ev["grade"] = None
        row["suggested_qty"] = None
        facts["final_score_source"] = None
        if profit_result is not None:
            update_list_profit(row, profit_result, config)
        missing = authority.get("missing") if isinstance(authority, dict) else None
        ev["missing"] = list(missing or ["等待新品独立利润与评分权威数据重新发布"])
        return False

    def _hydrate_workflow_rows(
        self, rows, saved_rows=None, profit_results=None, *, historical=None, preloaded_markets=None
    ):
        """One bounded local decision query per model, never N+1 and never source writes."""
        if not rows:
            return
        # MagicMock-based historical tests do not run DB-query integrations.
        if not isinstance(self.db, Session):
            return
        saved_rows = saved_rows or {}
        historical = historical or {}
        keys = [
            (
                str(row["listing"]["source_account_ref"]),
                str(row["listing"]["store_id"]),
                str(row["listing"]["item_id"]),
            )
            for row in rows
        ]
        if len(keys) > 200:
            raise ValueError("New-product decision projection page exceeds 200")
        if self.db is not self.repo.session:
            local_saved = load_persisted(self.db, keys)
            for identity, matched in local_saved.items():
                if matched[1] is None:
                    continue
                block = matched[1].data_coverage_json
                if isinstance(block, dict) and isinstance(
                    block.get("new_products_authority_v2"), dict
                ):
                    saved_rows[identity] = matched

        def members(model):
            return tuple_(model.source_account_ref, model.store_id, model.item_id).in_(keys)

        markets = (
            preloaded_markets
            if preloaded_markets is not None
            else {
                ident(m): m
                for m in self.db.scalars(select(MarketScore).where(members(MarketScore))).all()
            }
        )
        # NP_MARKET_COMPETITOR_PERSIST_20261118: one already-loaded persisted page,
        # no per-product detail/API call or source/MART query.
        companion_rows = local_saved if self.db is not self.repo.session else saved_rows
        competitor_blocks = {}
        for identity, matched in companion_rows.items():
            perf = matched[1] if matched else None
            coverage = (
                perf.data_coverage_json
                if perf is not None and isinstance(perf.data_coverage_json, dict)
                else {}
            )
            block = coverage.get("market_competitors_v1")
            if isinstance(block, dict):
                competitor_blocks[identity] = block
        applications = {}
        for app in self.db.scalars(
            select(PurchaseApplication)
            .where(members(PurchaseApplication))
            .order_by(PurchaseApplication.created_at.desc(), PurchaseApplication.id.desc())
        ).all():
            applications.setdefault(ident(app), app)
        decisions = {
            ident(d): d
            for d in self.db.scalars(
                select(TrackingDecision).where(members(TrackingDecision))
            ).all()
        }
        config, version = self._config()
        # Reuse an already loaded legacy batch where possible. Saved-only
        # local acceptance uses one independent historical read per page.
        if profit_results is None:
            cutoff = datetime.now(LA).date() - timedelta(days=1)
            open_keys = []
            for row, key in zip(rows, keys, strict=True):
                if row.get("evaluation", {}).get("observation_state") == "frozen":
                    continue
                match = saved_rows.get(key)
                coverage = match[1].data_coverage_json if match and match[1] else None
                if isinstance(coverage, dict) and isinstance(
                    coverage.get("new_products_authority_v2"), dict
                ):
                    continue
                open_keys.append(key)
            profit_results = (
                load_testing_profit_page(self.repo.session, open_keys, cutoff) if open_keys else {}
            )
        for row, key in zip(rows, keys, strict=True):
            if row.get("evaluation", {}).get("observation_state") == "frozen":
                # A terminal decision's frozen score/grade must never be recomputed.
                pass
            market = markets.get(key)
            if market is not None:
                row["market_reason"] = market.reason
                row["market_version"] = market.version
                row["facts"]["market_score"] = str(market.score)
                block = competitor_blocks.get(key)
                if isinstance(block, dict) and block.get("market_version") == market.version:
                    ids = block.get("ids")
                    if isinstance(ids, list) and all(isinstance(i, str) for i in ids):
                        row["market_competitor_ids"] = ids
                        row["market_no_competitors"] = block.get("none") is True
                if row["evaluation"].get("observation_state") != "frozen":
                    row["evaluation"]["dimensions"]["market"] = str(market.score)
            app = applications.get(key)
            if key in historical:
                if row["evaluation"].get("observation_state") != "frozen":
                    attach_testing_profit_facts(row["facts"], profit_results.get(key))
                    overlay_historical(row, historical[key])
            elif row["evaluation"].get("observation_state") != "frozen" and not (
                app is not None and app.status in ("submitted", "approved")
            ):
                self._verified_final_from_saved(
                    row, saved_rows.get(key), config, version, profit_results.get(key)
                )
                if row["evaluation"].get("grade") is not None and row.get("suggested_qty") is None:
                    row["suggested_qty"] = self._suggested_quantity(row["evaluation"], config)
            app = applications.get(key)
            if app is not None:
                row.update(
                    {
                        "purchase_status": app.status,
                        "purchase_id": str(app.id),
                        "purchase_version": app.version,
                        "requested_qty": app.requested_qty,
                        "approved_qty": app.approved_qty,
                        "purchase_reason": app.request_reason,
                    }
                )
            decision = decisions.get(key)
            row["tracking_version"] = decision.version if decision else 0
            if decision is not None:
                row["tracking_decision"] = decision.decision
                row["tracking_reason"] = decision.reason
        if historical:
            normal = [
                (row, key) for row, key in zip(rows, keys, strict=True) if key not in historical
            ]
            if normal:
                self._overlay_score_correction_rows(
                    [r for r, _ in normal], [k for _, k in normal], config
                )
        else:
            self._overlay_score_correction_rows(rows, keys, config)
        return applications, decisions

    # NP_OPERATOR_SCORE_CORRECTION_V1_20261119
    def _score_correction_blocks(self, keys):
        if not keys:
            return {}
        if len(keys) > 200:
            raise ValueError("Correction read scope exceeds 200")
        stmt = (
            select(
                NewProductRegistry.source_account_ref,
                NewProductRegistry.store_id,
                NewProductRegistry.item_id,
                NewProductPerformanceCurrent.data_coverage_json,
            )
            .join(
                NewProductPerformanceCurrent,
                NewProductPerformanceCurrent.registry_id == NewProductRegistry.id,
            )
            .where(
                tuple_(
                    NewProductRegistry.source_account_ref,
                    NewProductRegistry.store_id,
                    NewProductRegistry.item_id,
                ).in_(keys)
            )
        )
        found = {}
        for a, store, item, coverage in self.db.execute(stmt).all():
            block = (
                (coverage or {}).get("operator_score_correction_v1")
                if isinstance(coverage, dict)
                else None
            )
            if isinstance(block, dict):
                frozen = (coverage or {}).get("evaluation_final_snapshot")
                risk = frozen.get("risk_evaluation") if isinstance(frozen, dict) else None
                confirmation = (coverage or {}).get("evaluation_grade_confirmation_v1")
                pending = isinstance(confirmation, dict) and confirmation.get("status") == "pending"
                found[(a, store, item)] = (block, risk, pending)
        return found

    def _overlay_score_correction_rows(self, rows, keys, config):
        blocks = self._score_correction_blocks(keys)
        for row, key in zip(rows, keys, strict=True):
            saved = blocks.get(key)
            if saved is not None and overlay(
                row,
                saved[0],
                config,
                risk_evaluation=saved[1],
                require_risk=saved[2],
            ):
                row["suggested_qty"] = self._suggested_quantity(row["evaluation"], config)

    def save_score_correction(self, accounts, body, actor):
        from .evaluation_workflow import (
            _protected,
            _ready,
            _stored_grade_matches_snapshot,
            _verified_proof,
        )

        a, store, item = ident(body)
        self._listing(accounts, a, store, item)
        try:
            self.db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": "NP_SCORE_CORRECTION:" + a + ":" + store + ":" + item},
            )
            reg = self.db.scalar(
                select(NewProductRegistry).where(
                    NewProductRegistry.source_account_ref == a,
                    NewProductRegistry.store_id == store,
                    NewProductRegistry.item_id == item,
                )
            )
            if reg is None or _protected(self.db, reg):
                problem("NP_CORRECTION_LOCKED", 409, "已采购申请或业务闭环，不能修改评分")
            perf = self.db.scalar(
                select(NewProductPerformanceCurrent)
                .where(NewProductPerformanceCurrent.registry_id == reg.id)
                .with_for_update()
            )
            if perf is None:
                problem("NP_CORRECTION_NO_EVIDENCE", 409, "尚未保存自动评分证据")
            coverage = deepcopy(perf.data_coverage_json or {})
            marker = coverage.get("evaluation_grade_confirmation_v1")
            pending_grade = isinstance(marker, dict) and marker.get("status") == "pending"
            if (perf.grade is not None or perf.score is not None) and not pending_grade:
                problem("NP_CORRECTION_FROZEN", 409, "等级已确认或属于旧评分，须通过复核流程处理")
            if pending_grade and coverage.get("operator_assessment_v1") is not None:
                problem("NP_CORRECTION_ASSESSMENT_LOCKED", 409, "人工测评已确认，禁止修改评分")
            config, current_rule_version = self._config()
            block = coverage.get("operator_score_correction_v1")
            revision = block.get("revision", 0) if isinstance(block, dict) else 0
            if revision != body.expected_revision:
                problem("NP_CORRECTION_VERSION_CONFLICT", 409, "评分已被其他运营修改，请刷新后重试")
            if not isinstance(block, dict):
                # Persist the original immutable official score BEFORE first edit.
                if pending_grade and perf.grade is not None:
                    frozen = coverage.get("evaluation_final_snapshot")
                    if not isinstance(frozen, dict):
                        problem("NP_CORRECTION_SNAPSHOT_MISSING", 409, "正式计算快照缺失")
                    current = {
                        "rule_version": frozen.get("rule_version"),
                        "total": frozen.get("total"),
                        "grade": frozen.get("grade"),
                        "dimensions": deepcopy(frozen.get("dimensions")),
                        "ad_excluded": (
                            (coverage.get("new_products_score_facts_v2") or {}).get("ad_status")
                            == "not_run"
                        ),
                        "risk": [],
                        "observation_state": "scored",
                    }
                else:
                    current = self.persisted_score(accounts, a, store, item)["evaluation"]
                if (
                    current.get("rule_version") != current_rule_version
                    or current.get("observation_state") == "frozen"
                ):
                    problem("NP_CORRECTION_UNVERIFIED", 409, "评分规则尚未核实或商品已冻结")
                if perf.score is not None and not _stored_grade_matches_snapshot(
                    perf.grade, perf.score, current
                ):
                    problem("NP_CORRECTION_UNVERIFIED", 409, "正式原始评分不一致")
                source_block = coverage.get("auto_dimension_scores")
                if (
                    not isinstance(source_block, dict)
                    or source_block.get("rule_version") != current_rule_version
                    or not isinstance(source_block.get("dimensions"), dict)
                ):
                    problem("NP_CORRECTION_UNVERIFIED", 409, "自动评分原始证据不完整")
                system = {
                    "total": current["total"],
                    "grade": current["grade"],
                    "dimensions": deepcopy(current["dimensions"]),
                    "rule_version": current_rule_version,
                    "ad_excluded": bool(current.get("ad_excluded", False)),
                    "risk": deepcopy(current.get("risk", [])),
                }
                block = {
                    "revision": 0,
                    "system": system,
                    "overrides": {},
                    "effective": {
                        "dimensions": deepcopy(system["dimensions"]),
                        "total": system["total"],
                        "grade": system["grade"],
                    },
                    "history": [],
                }
            # Rebase only an open correction from independently verified current
            # automatic evidence; never copy a previously corrected GET score.
            if not pending_grade and isinstance(coverage.get("new_products_authority_v2"), dict):
                proof = _verified_proof(perf)
                auto = coverage.get("auto_dimension_scores") or {}
                facts = coverage.get("new_products_score_facts_v2") or {}
                system = block["system"]
                changed = any(
                    system["dimensions"].get(name) != (auto.get("dimensions") or {}).get(name)
                    for name in ("speed", "ad", "profit", "trust")
                ) or bool(system.get("ad_excluded")) != (facts.get("ad_status") == "not_run")
                if changed:
                    if (
                        not isinstance(proof, dict)
                        or proof.get("__source") != "new_products_authority_v2"
                        or not _ready(proof, config, current_rule_version)[0]
                    ):
                        problem(
                            "NP_CORRECTION_REBASE_UNVERIFIED",
                            409,
                            "自动评分已更新，但最新证据尚未核实，请刷新后重试",
                        )
                    try:
                        refreshed = rebase_provisional_correction(
                            block,
                            proof["dimensions"],
                            facts.get("ad_status") == "not_run",
                            config,
                            current_rule_version,
                        )
                    except (KeyError, TypeError, ValueError, ArithmeticError):
                        problem(
                            "NP_CORRECTION_REBASE_UNVERIFIED",
                            409,
                            "最新自动评分与历史人工修正无法安全合并，请复核",
                        )
                    previous = deepcopy(block)
                    archive = {
                        "at": datetime.now(UTC).isoformat(),
                        "actor_id": actor,
                        "reason": "Refresh stale provisional scoring baseline",
                        "previous": previous,
                        "verified_cutoff_la": proof.get("authority_cutoff_la"),
                    }
                    coverage["operator_score_correction_rebase_history_v1"] = [
                        *coverage.get("operator_score_correction_rebase_history_v1", []),
                        archive,
                    ]
                    self._event(
                        a,
                        store,
                        item,
                        "score_correction_baseline_refreshed",
                        actor,
                        {
                            "before": previous["system"],
                            "after": refreshed["system"],
                            "cutoff_la": proof.get("authority_cutoff_la"),
                        },
                    )
                    block = refreshed
            frozen_risk = None
            if pending_grade:
                snapshot = coverage.get("evaluation_final_snapshot")
                frozen_risk = (
                    snapshot.get("risk_evaluation") if isinstance(snapshot, dict) else None
                )
                if not isinstance(frozen_risk, dict):
                    problem("NP_CORRECTION_RISK_SNAPSHOT_MISSING", 409, "风险结果快照缺失")
            system = block["system"]
            if system.get("rule_version") != current_rule_version:
                problem("NP_CORRECTION_RULE_CONFLICT", 409, "评分规则已更新，原始快照需要核实")
            dimension = body.dimension
            original_dimension = system["dimensions"].get(dimension)
            if original_dimension is None and not (
                dimension == "ad" and system.get("ad_excluded") is True
            ):
                problem("NP_CORRECTION_MISSING_DIMENSION", 409, "未核实的维度不能人工修正")
            before_raw = block["effective"]["dimensions"].get(dimension)
            before = Decimal(str(before_raw)) if before_raw is not None else None
            after = body.new_score
            if after == before:
                problem("NP_CORRECTION_UNCHANGED", 422, "修正分数与当前有效分数相同")
            overrides = dict(block["overrides"])
            if original_dimension is not None and after == Decimal(str(original_dimension)):
                overrides.pop(dimension, None)
            else:
                overrides[dimension] = str(after)
            try:
                effective = calculate_effective(
                    system, overrides, config, risk_evaluation=frozen_risk
                )
            except (ValueError, KeyError, ArithmeticError):
                problem("NP_CORRECTION_CALC_INVALID", 409, "无法对已保存的正式测评进行安全重算")
            updated_at = datetime.now(UTC).isoformat()
            event = {
                "revision": revision + 1,
                "dimension": dimension,
                "actor_id": actor,
                "at": updated_at,
                "system_score": str(original_dimension) if original_dimension is not None else None,
                "before": str(before) if before is not None else None,
                "after": str(after),
                "delta": str(after - before) if before is not None else None,
                "reason": body.reason.strip(),
                "system_total": system["total"],
                "before_total": block["effective"].get("total"),
                "before_grade": block["effective"].get("grade"),
                "system_grade": system.get("grade"),
                "effective_total": effective["total"],
                "effective_grade": effective["grade"],
            }
            block["revision"] = revision + 1
            block["overrides"] = overrides
            block["effective"] = effective
            block["history"] = [*block["history"], event]
            coverage["operator_score_correction_v1"] = block
            perf.data_coverage_json = coverage
            perf.updated_at = datetime.now(UTC)
            self._event(a, store, item, "score_correction_saved", actor, event)
            self.db.commit()
            return public_correction(block)
        except Exception:
            self.db.rollback()
            raise

    def purchase_application_snapshot(self, accounts, application_id, *, applicant=None):
        stmt = select(PurchaseApplication).where(
            PurchaseApplication.id == application_id,
            PurchaseApplication.source_account_ref.in_(accounts),
        )
        if applicant is not None:
            stmt = stmt.where(PurchaseApplication.applicant_id == applicant)
        row = self.db.scalar(stmt)
        if row is None:
            problem("NP_PURCHASE_NOT_FOUND", 404, "采购申请不存在或无权读取")
        payload = {
            "id": str(row.id),
            "status": row.status,
            "version": row.version,
            "score_snapshot": row.score_snapshot,
            "requested_qty": row.requested_qty,
            "suggested_qty": row.suggested_qty,
            "applicant": row.applicant_id,
            "reason": row.request_reason,
            "created_at": row.created_at.isoformat(),
        }
        return redact_payload(payload, field_access_of(accounts))

    def list(self, accounts, query, *, scope_keys=None):
        """Fail-safe cutover: preserve current preview/score behavior by default.

        Saved-only mode is an explicit *local* opt-in after daily snapshots
        have been inspected. Never change production semantics implicitly.
        """
        # Workbench supplies only the already-authorized current-page identities.
        started = time.monotonic()
        item_keys = scope_keys
        np_filters = {
            name: getattr(query, name, "")
            for name in ("np_statuses", "np_owners", "np_ratings", "np_owner_keyword")
        }
        first_wfs_start = getattr(query, "first_wfs_start_date", None)
        first_wfs_end = getattr(query, "first_wfs_end_date", None)
        if any(np_filters.values()) or first_wfs_start is not None or first_wfs_end is not None:
            from .performance_list_scope import matching_identities

            filtered_keys = matching_identities(
                self.repo.session,
                self.db,
                accounts,
                statuses=np_filters["np_statuses"],
                owners=np_filters["np_owners"],
                ratings=np_filters["np_ratings"],
                owner_keyword=np_filters["np_owner_keyword"],
                start_date=first_wfs_start,
                end_date=first_wfs_end,
            )
            item_keys = (
                filtered_keys
                if scope_keys is None
                else sorted(set(scope_keys).intersection(filtered_keys))
            )
            _LOGGER.info(
                "new_product_list_filter_scope rows=%d elapsed_ms=%d",
                len(item_keys),
                int((time.monotonic() - started) * 1000),
            )
        # PR337_LOCAL_PREVIEW_DISPATCH_EXACT_V5_20261115
        # Explicit four-item preview must use the old bounded snapshot path.
        # Production still fails closed in local_preview_item_ids().
        if os.getenv("PR337_LOCAL_PREVIEW_ITEM_IDS", "").strip():
            result = self._list_legacy_live(accounts, query, item_keys=item_keys)
        elif os.getenv("APP_ENV", "").strip().lower() in {
            "local",
            "dev",
            "development",
        } and os.getenv("SZZSBJ_NEW_PRODUCT_SAVED_LIST_ONLY", "1").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }:
            result = self._list_saved(accounts, query, item_keys=item_keys)
        else:
            result = self._list_legacy_live(accounts, query, item_keys=item_keys)
        _LOGGER.info(
            "new_product_list_request page=%d elapsed_ms=%d",
            query.page,
            int((time.monotonic() - started) * 1000),
        )
        return redact_payload(result, field_access_of(accounts))

    def _attach_order_days_for_list(self, rows, finals, cutoff):
        """Expose paid order days on list DTO; never depend on the detail GET.

        Real terminal snapshots are read-only and are not recalculated here.
        Their captured count remains unchanged if one already exists.
        """
        # NP_LIST_ORDER_DAYS_FAST_20261118
        active = []
        for row in rows:
            listing = row.get("listing") or {}
            key = tuple(
                str(listing.get(k) or "") for k in ("source_account_ref", "store_id", "item_id")
            )
            if key in finals or (row.get("evaluation") or {}).get("observation_state") == "frozen":
                continue
            active.append(row)
        if not active:
            return
        counts = self.repo.paid_order_days_for_list(active, cutoff)
        for row in active:
            listing = row["listing"]
            key = tuple(str(listing[k]) for k in ("source_account_ref", "store_id", "item_id"))
            row["facts"]["order_days_count"] = counts.get(key)
            row["facts"]["order_days_cutoff_la"] = cutoff.isoformat()

    def _list_saved(self, accounts, query, *, item_keys=None, tracking_scope=False):
        """List saved results only. No advertising, order, profit or scoring queries.

        All expensive evidence/score calculations belong to background publishers.
        Missing saved evidence is represented as unavailable, never invented.
        """
        from .ad_display_snapshot import load_saved_ad_display, overlay_saved_ad_display

        started = time.monotonic()
        try:
            preview = local_preview_item_ids()
            filters = {"item_ids": preview} if preview is not None else {}
            if getattr(query, "elapsed_days_order", None) in ("asc", "desc"):
                from .performance_progress_sort import order_progress

                filters["progress_order"] = lambda keys: order_progress(
                    self, keys, query.elapsed_days_order
                )
            historical = (
                historical_snapshots(self.db, accounts, item_keys)
                if tracking_scope and item_keys
                else {}
            )
            if historical:
                filters["historical_keys"] = historical
            data, total, last = self.repo.page(
                accounts,
                page=query.page,
                page_size=query.page_size,
                store_id=query.store_id,
                owner=query.owner,
                keyword=query.keyword,
                search_field=query.search_field,
                status=query.status,
                item_keys=item_keys,
                **filters,
            )
            page_ms = int((time.monotonic() - started) * 1000)
            if preview is not None and total > 4:
                raise ValueError("本地四商品试算范围超过四条，已停止")
            keys = [ident(listing) for listing in data.items]
            persisted = load_persisted(self.repo.session, keys) if keys else {}
            finals = self._final_decisions(keys) if keys else {}
            market_scores = {}
            if keys and persisted:
                market_scores = {
                    ident(m): m
                    for m in self.db.scalars(
                        select(MarketScore).where(
                            tuple_(
                                MarketScore.source_account_ref,
                                MarketScore.store_id,
                                MarketScore.item_id,
                            ).in_(keys)
                        )
                    ).all()
                }
            saved_ads = load_saved_ad_display(self.db, keys)
            snapshots_ms = int((time.monotonic() - started) * 1000) - page_ms
            today_la = datetime.now(LA).date()
            rows = []
            for listing in data.items:
                key = ident(listing)
                if key in finals:
                    row = closed_list_row(
                        listing.model_dump(mode="json"),
                        persisted.get(key),
                        finals[key],
                        today_la,
                    )
                else:
                    row = snapshot_row(
                        listing,
                        None,
                        persisted.get(key),
                        market_scores.get(key),
                        today_la,
                    )
                    merge_persisted_page_row(row, persisted.get(key), today_la)
                    # Display-only fields from the writable new-product snapshot.
                    # No raw/source-table query or score calculation occurs here.
                    if key in saved_ads:
                        overlay_saved_ad_display(row, saved_ads[key])
                    elif key in persisted and persisted[key][1] is not None:
                        coverage = persisted[key][1].data_coverage_json
                        if isinstance(coverage, dict):
                            overlay_saved_ad_display(row, coverage.get("ad_display_v1"))
                rows.append(row)
            hydrate_started = time.monotonic()
            workflow_kwargs = {"historical": historical} if historical else {}
            if keys and persisted:
                workflow_kwargs["preloaded_markets"] = market_scores
            workflow = self._hydrate_workflow_rows(rows, persisted, **workflow_kwargs)
            hydrate_ms = int((time.monotonic() - hydrate_started) * 1000)
            order_started = time.monotonic()
            self._attach_order_days_for_list(rows, finals, today_la - timedelta(days=1))
            order_ms = int((time.monotonic() - order_started) * 1000)
            # Reuse page-scoped purchase/decision reads; approval store evidence is
            # only needed in the passed purchase view (not general list/board).
            from .workflow_read import attach_workflow_fields, needs_purchase_store_projection

            flow_started = time.monotonic()
            attach_workflow_fields(
                self.db,
                rows,
                source_session=self.repo.session,
                include_approved_stores=needs_purchase_store_projection(
                    getattr(query, "np_statuses", "")
                ),
                preloaded=workflow,
            )
            _LOGGER.info(
                (
                    "new_product_list_saved_only page=%d count=%d total=%d page_ms=%d "
                    "snapshots_ms=%d hydrate_ms=%d order_ms=%d workflow_ms=%d "
                    "elapsed_ms=%d"
                ),
                query.page,
                len(rows),
                total,
                page_ms,
                snapshots_ms,
                hydrate_ms,
                order_ms,
                int((time.monotonic() - flow_started) * 1000),
                int((time.monotonic() - started) * 1000),
            )
            return {
                "items": rows,
                "total": total,
                "page": query.page,
                "page_size": query.page_size,
                "tag_filter": "小批量测品",
                "last_listing_calculated_at": last,
                "rule_version": 0,
                "local_preview": preview is not None,
            }
        except Exception as exc:
            _LOGGER.warning(
                "new_product_list_failed stage=saved_listing_page error_type=%s elapsed_ms=%d",
                type(exc).__name__,
                int((time.monotonic() - started) * 1000),
            )
            raise

    def _list_legacy_live(self, accounts, query, *, item_keys=None):
        """Normal list requests do not score. Four-item local preview is opt-in.

        Production must use precomputed background snapshots instead of the
        local-only request-time evaluation exception.
        """
        started = time.monotonic()
        try:
            preview = local_preview_item_ids()
            kwargs = {"item_ids": preview} if preview is not None else {}
            if getattr(query, "elapsed_days_order", None) in ("asc", "desc"):
                from .performance_progress_sort import order_progress

                kwargs["progress_order"] = lambda keys: order_progress(
                    self, keys, query.elapsed_days_order
                )
            data, total, last = self.repo.page(
                accounts,
                page=query.page,
                page_size=query.page_size,
                store_id=query.store_id,
                owner=query.owner,
                keyword=query.keyword,
                search_field=query.search_field,
                status=query.status,
                item_keys=item_keys,
                **kwargs,
            )
            if preview is not None and total > 4:
                raise ValueError("本地四商品试算范围超过四条，已停止")
            # Daily sales is already aggregated upstream. Read first positive
            # order day in one bounded query for this page.
            first_orders = self.repo.first_order_dates(data.items)
            page_keys = [ident(item) for item in data.items]
            finals = self._final_decisions(page_keys)
            open_keys = [key for key in page_keys if key not in finals]
            cutoff_la = datetime.now(LA).date() - timedelta(days=1)
            profit_page = (
                load_testing_profit_page(self.repo.session, open_keys, cutoff_la)
                if open_keys
                else {}
            )
            profit_config, _ = self._config()
            rows = []
            today_la = datetime.now(LA).date()
            snapshot = None
            config = None
            version = 0
            market_scores = {}
            persisted = {}
            if preview is None and data.items:
                keys = [ident(item) for item in data.items]
                persisted = load_persisted(self.repo.session, keys)
                if persisted:
                    market_scores = {
                        ident(row): row
                        for row in self.db.scalars(
                            select(MarketScore).where(
                                tuple_(
                                    MarketScore.source_account_ref,
                                    MarketScore.store_id,
                                    MarketScore.item_id,
                                ).in_(keys)
                            )
                        ).all()
                    }
            if preview is not None and data.items:
                keys = [ident(item) for item in data.items]
                speeds = load_speed(self.repo.session, self.db, open_keys, cutoff_la)
                snapshot = load_read_snapshot(
                    self.repo.session, keys, today_la, preview_since_first=True
                )
                config, version = self._config()
                # Read only already stored market scores from the local test DB.
                market_scores = {
                    ident(row): row
                    for row in self.db.scalars(
                        select(MarketScore).where(
                            tuple_(
                                MarketScore.source_account_ref,
                                MarketScore.store_id,
                                MarketScore.item_id,
                            ).in_(keys)
                        )
                    ).all()
                }
            for listing in data.items:
                record = listing.model_dump(mode="json")
                key = ident(listing)
                if key in finals:
                    rows.append(closed_list_row(record, persisted.get(key), finals[key], today_la))
                    continue
                first_date = first_orders.get(
                    (record["source_account_ref"], record["store_id"], record["item_id"])
                )
                first_day = listing.first_wfs_available_date_la
                # Calendar day 1 is the real first positive WFS stock date.
                # This is a display field, not a scoring or daily-compute run.
                if snapshot is not None:
                    key = ident(listing)
                    facts = self._facts(
                        *key, market_score=market_scores.get(key), snapshot=snapshot
                    )
                    # PR337_LOCAL_PREVIEW_EMPTY_ORDERS_COMPAT_V2_20261115
                    # Preserve the original explicit empty-snapshot test contract
                    # ONLY for local preview, never for saved/live scoring.
                    if (
                        preview is not None
                        and key not in snapshot.orders
                        and not snapshot.daily.get(key)
                        and facts.get("effective_orders_14d") is None
                        and facts.get("valid_orders_14d") is None
                        and facts.get("valid_units_14d") is None
                        and facts.get("single_unit_orders_14d") is None
                    ):
                        facts["effective_orders_14d"] = 0
                        facts["valid_orders_14d"] = 0
                        facts["single_unit_orders_14d"] = 0
                    facts["first_order_date"] = first_date.isoformat() if first_date else None
                    facts["orders_7d"] = snapshot.recent_orders.get(key, 0) if first_day else None
                    attach_testing_profit_facts(facts, profit_page.get(key))
                    facts.update(speeds[key])
                    evaluation = evaluate(facts, config, version)
                    rows.append(
                        {
                            "listing": record,
                            "facts": serialized(facts),
                            "evaluation": evaluation,
                            "market_reason": market_scores[key].reason
                            if key in market_scores
                            else None,
                            "market_version": market_scores[key].version
                            if key in market_scores
                            else 0,
                            "purchase_status": None,
                            "purchase_id": None,
                            "tracking_decision": None,
                            "tracking_reason": None,
                            "system_recommendation": self.system_recommendation(facts, evaluation),
                            "suggested_qty": self._suggested_quantity(evaluation, config),
                        }
                    )
                    continue
                rows.append(
                    snapshot_row(
                        listing,
                        first_date,
                        persisted.get(ident(listing)),
                        market_scores.get(ident(listing)),
                        today_la,
                    )
                )
                if preview is None:
                    merge_persisted_page_row(rows[-1], persisted.get(ident(listing)), today_la)
                    update_list_profit(rows[-1], profit_page.get(key), profit_config)
            _LOGGER.info(
                "new_product_list_read_only page=%d count=%d total=%d elapsed_ms=%d",
                query.page,
                len(rows),
                total,
                int((time.monotonic() - started) * 1000),
            )
            # PR337_NEW_PRODUCTS_UNIFIED_RECONCILE_V2_20261115 - new-products-only local read view
            if preview is None:
                # V2 records own their persisted MART-only trust evidence.
                # Legacy reconciliation is permitted for legacy rows only.
                legacy_rows = []
                for candidate in rows:
                    listing_data = candidate.get("listing") or {}
                    identity = tuple(
                        str(listing_data.get(field) or "")
                        for field in (
                            "source_account_ref",
                            "store_id",
                            "item_id",
                        )
                    )
                    matched_record = persisted.get(identity)
                    performance = matched_record[1] if matched_record is not None else None
                    coverage = getattr(performance, "data_coverage_json", None)
                    if isinstance(coverage, dict) and isinstance(
                        coverage.get("new_products_authority_v2"), dict
                    ):
                        continue
                    legacy_rows.append(candidate)

                # PR337_MART_ONLY_DETERMINISTIC_V4_20261115
                # Independent SaleStat proof comes FIRST; no Order V2 read for
                # rows whose daily singles are mathematically determined.
                from .mart_only_v4 import reconcile_mart_only_pending_rows

                reconcile_mart_only_pending_rows(self.repo.session, legacy_rows)
                from .order_lineage_view import reconcile_pending_rows

                reconcile_pending_rows(self.repo.session, legacy_rows)
                # PR337_MART_TRUST_FINALIZE_V6_20261115
                # Fill ONLY missing trust after existing V3/V4/V5 read-only logic.
                from .mart_trust_finalize_v6 import finalize_missing_mart_trust

                finalize_missing_mart_trust(self.repo.session, legacy_rows)
            # PR337_DAILY_PERSIST_V1: only the normal list reads saved facts.
            if preview is None:
                from .pr337_daily_view import saved_daily_view

                for saved_row in rows:
                    listing_row = saved_row.get("listing", {})
                    key = tuple(
                        str(listing_row.get(k) or "")
                        for k in ("source_account_ref", "store_id", "item_id")
                    )
                    saved_daily_view(saved_row, persisted.get(key))
            workflow = self._hydrate_workflow_rows(rows, persisted, profit_page)
            self._attach_order_days_for_list(rows, finals, cutoff_la)
            # PR337_FLOW_WFS_REAL_STATUS_20261116: read workflow states, never infer them.
            from .workflow_read import attach_workflow_fields, needs_purchase_store_projection

            flow_started = time.monotonic()
            attach_workflow_fields(
                self.db,
                rows,
                source_session=self.repo.session,
                include_approved_stores=needs_purchase_store_projection(
                    getattr(query, "np_statuses", "")
                ),
                preloaded=workflow,
            )
            _LOGGER.info(
                "new_product_list_legacy page=%d count=%d total=%d workflow_ms=%d elapsed_ms=%d",
                query.page,
                len(rows),
                total,
                int((time.monotonic() - flow_started) * 1000),
                int((time.monotonic() - started) * 1000),
            )
            return {
                "items": rows,
                "total": total,
                "page": query.page,
                "page_size": query.page_size,
                "tag_filter": "小批量测品",
                "last_listing_calculated_at": last,
                "rule_version": version,
                "local_preview": preview is not None,
            }
        except Exception as exc:
            _LOGGER.warning(
                "new_product_list_failed stage=listing_page error_type=%s elapsed_ms=%d",
                type(exc).__name__,
                int((time.monotonic() - started) * 1000),
            )
            raise

    @staticmethod
    def _suggested_quantity(evaluation: dict, config: dict):
        grade = evaluation.get("grade")
        if not grade or grade in ("D", "Pass"):
            return None
        bounds = config.get("quantities", {}).get(grade)
        if not isinstance(bounds, list) or len(bounds) != 2:
            return None
        strategy = config.get("quantityStrategy", "mid")
        return (
            bounds[0] if strategy == "min" else bounds[1] if strategy == "max" else sum(bounds) // 2
        )

    @staticmethod
    def system_recommendation(f: dict, evaluation: dict):
        if f["first_wfs_available_date_la"] is None:
            return {"value": "暂无法判定", "reasons": ["首次可售日缺失"]}
        if f.get("effective_orders_14d") == 0 and f.get("elapsed_days") is not None:
            return {"value": "建议继续观察", "reasons": ["观察期未产生有效订单；不自动判定失败"]}
        if f.get("b1_contribution_profit_usd") is None:
            return {
                "value": "暂无法判定",
                "reasons": ["B1贡献利润权威数据尚未核实，不使用毛利润代替"],
            }
        return {"value": "暂无法判定", "reasons": ["缺少完整的系统建议业务依据"]}

    def persisted_score(self, accounts, account, store, item):
        """Saved GET snapshot; write workflows still use live score() unchanged."""
        key = (account, store, item)
        # Ordinary score/assessment/purchase writes still require the sample label.
        historical = (
            historical_snapshots(self.db, accounts, [key]) if isinstance(self.db, Session) else {}
        )
        listing = self._listing(
            accounts, account, store, item, **({"historical": historical} if historical else {})
        )
        saved = load_persisted(self.repo.session, [key]).get(key)
        first_order = self.repo.first_order_dates([listing]).get(key)
        market = self.write_repo.market(account, store, item)
        row = snapshot_row(listing, first_order, saved, market, datetime.now(LA).date())
        # PR337_DAILY_PERSIST_V1: detail GET reads saved evidence.
        from .pr337_daily_view import saved_daily_view

        saved_daily_view(row, saved)
        if historical:
            final = self._final_decisions([key]).get(key)
            if final is not None:
                row = closed_list_row(
                    listing.model_dump(mode="json"), saved, final, datetime.now(LA).date()
                )
            self._hydrate_workflow_rows([row], {key: saved} if saved else {}, historical=historical)
        else:
            self._hydrate_workflow_rows([row], {key: saved} if saved else {})
        payload = {
            "identity": {
                "source_account_ref": account,
                "store_id": store,
                "item_id": item,
            },
            "listing": row["listing"],
            "facts": row["facts"],
            "evaluation": row["evaluation"],
            "rule_source": (
                "frozen_snapshot"
                if row["evaluation"].get("observation_state") == "frozen"
                else "historical_manual_import"
            )
            if historical
            else "persisted_snapshot",
            "rule_version": row["evaluation"]["rule_version"],
        }
        return redact_payload(payload, field_access_of(accounts))

    def detail(self, accounts, account, store, item):
        # persisted_score performs the same exact authorization, including history.
        score = self.persisted_score(accounts, account, store, item)
        tr = self.write_repo.tracking(account, store, item)
        if score.get("rule_source") == "frozen_snapshot":
            series = []
        else:
            end = datetime.now(LA).date()
            start = end - timedelta(days=179)
            series = self.repo.daily_series(account, store, item, start, end)
        # NP_OPERATING_DAILY_SAME_SOURCE_V1: SAME testing-profit engine,
        # one authorized item detail GET; never write or rescore.
        from datetime import date as _date

        from .testing_profit import load_testing_profit_daily_detail

        evidence = score.get("facts") if isinstance(score.get("facts"), dict) else {}
        first_raw = evidence.get("first_wfs_available_date_la") or score["listing"].get(
            "first_wfs_available_date_la"
        )
        try:
            first_wfs = _date.fromisoformat(str(first_raw)[:10])
        except (TypeError, ValueError):
            first_wfs = None
        cutoff = datetime.now(LA).date() - timedelta(days=1)
        evaluation = score.get("evaluation") or {}
        frozen = evaluation.get("grade") is not None and evaluation.get("total") is not None
        reason = None
        if frozen:
            # Never reconstruct a historical final grade with NEWER daily facts.
            try:
                original_cutoff = _date.fromisoformat(str(evidence.get("data_cutoff_la"))[:10])
                if original_cutoff > cutoff:
                    reason = "frozen_profit_cutoff_in_future"
                else:
                    cutoff = original_cutoff
            except (TypeError, ValueError):
                reason = "frozen_profit_cutoff_missing"
        if first_wfs is None:
            reason = "first_wfs_date_unverified"
        # The local write DB owns final archived proof even in hybrid mode.
        local_perf = self.db.scalar(
            select(NewProductPerformanceCurrent)
            .join(
                NewProductRegistry,
                NewProductRegistry.id == NewProductPerformanceCurrent.registry_id,
            )
            .where(
                NewProductRegistry.source_account_ref == account,
                NewProductRegistry.store_id == store,
                NewProductRegistry.item_id == item,
            )
        )
        coverage = (local_perf.data_coverage_json or {}) if local_perf else {}
        archive = coverage.get("evaluation_operating_archive_v1")
        archive = archive if isinstance(archive, dict) else None
        archived_daily = archive.get("daily") if archive else None
        if frozen and isinstance(archived_daily, dict):
            operating_daily = archived_daily
        else:
            # Detail read fallback only; never republish the frozen score.
            if reason == "frozen_profit_cutoff_missing":
                reason = None
            operating_daily = (
                {
                    "status": "unverified",
                    "reason": reason,
                    "rows": [],
                    "totals": None,
                    "cutoff_la": cutoff.isoformat(),
                    "source": "new_products_testing_profit_full_history_v2",
                }
                if reason
                else load_testing_profit_daily_detail(
                    self.repo.session,
                    (account, store, item),
                    cutoff=cutoff,
                    first_wfs=first_wfs,
                    saved_facts=evidence,
                )
            )
        if isinstance(operating_daily, dict):
            operating_daily = dict(operating_daily)
            operating_daily["frozen_overview"] = archive.get("overview") if archive else None
        payload = {
            "listing": score["listing"],
            "score": score,
            "sales_series": serialized(series),
            "evaluation_operating_daily": operating_daily,
            "evaluation_archived_risks": (
                coverage["market_risks_frozen_v1"].get("conditions")
                if isinstance(coverage.get("market_risks_frozen_v1"), dict)
                else None
            ),
            "tracking_decision": tr.decision if tr else None,
            "tracking_reason": tr.reason if tr else None,
            "events": [
                {
                    "type": e.event_type,
                    "actor": e.actor_id,
                    "at": e.created_at,
                    "payload": e.payload_json,
                }
                for e in self.write_repo.events(account, store, item)
            ],
            "system_recommendation": {"value": "暂无法判定", "reasons": ["系统建议尚未计算"]},
        }
        return redact_payload(payload, field_access_of(accounts))

    def preview(self, accounts, account, store, item, config):
        try:
            rules.validate("performance", config)
        except (ValueError, KeyError, TypeError) as e:
            problem("NEW_PRODUCT_RULE_INVALID", 422, str(e))
        return redact_payload(
            self.score(accounts, account, store, item, custom_config=config),
            field_access_of(accounts),
        )

    def _event(self, account, store, item, type_, actor, payload):
        self.db.add(
            ActionEvent(
                id=uuid4(),
                source_account_ref=account,
                store_id=store,
                item_id=item,
                event_type=type_,
                actor_id=actor,
                payload_json=serialized(payload),
                created_at=datetime.now(UTC),
            )
        )

    def save_market(self, accounts, body, actor):
        a, s, i = ident(body)
        listing = self._listing(accounts, a, s, i)
        if listing.first_wfs_available_date_la is None:
            problem("NEW_PRODUCT_WFS_START_REQUIRED", 409, "WFS首次可售时间未核实，暂不能评分")
        try:
            self.db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": "PR337_MARKET_" + a + ":" + s + ":" + i},
            )
            row = self.write_repo.market(a, s, i)
            v = row.version if row else 0
            if body.expected_version != v:
                problem("NEW_PRODUCT_MARKET_CONFLICT", 409, "市场评分已被其他人员更新")
            # No scored product may rewrite its market score, even via HTTP.
            current_reg = self.db.scalar(
                select(NewProductRegistry).where(
                    NewProductRegistry.source_account_ref == a,
                    NewProductRegistry.store_id == s,
                    NewProductRegistry.item_id == i,
                )
            )
            if current_reg is None:
                problem("NP_EVAL_NO_REGISTRY", 409, "尚未建立真实新品记录")
            current_perf = self.db.scalar(
                select(NewProductPerformanceCurrent)
                .where(NewProductPerformanceCurrent.registry_id == current_reg.id)
                .with_for_update()
            )
            if current_perf is None:
                problem("NP_EVAL_NO_EVIDENCE", 409, "尚未保存正式测评证据")
            saved = current_perf.data_coverage_json or {}
            marker = (
                saved.get("evaluation_grade_confirmation_v1") if isinstance(saved, dict) else None
            )
            editing_pending = isinstance(marker, dict) and marker.get("status") == "pending"
            if (
                current_perf.grade is not None or current_perf.score is not None
            ) and not editing_pending:
                problem("NP_EVAL_RESULT_FROZEN", 409, "等级已确认或属于历史评分，请走复核流程")
            if row:
                row.score = body.score
                row.reason = body.reason.strip()
                row.version += 1
                row.updated_by = actor
                row.updated_at = datetime.now(UTC)
            else:
                row = MarketScore(
                    id=uuid4(),
                    source_account_ref=a,
                    store_id=s,
                    item_id=i,
                    score=body.score,
                    reason=body.reason.strip(),
                    version=1,
                    updated_by=actor,
                    updated_at=datetime.now(UTC),
                )
                self.db.add(row)
            # PR337_MANUAL_RISK_V1: audit the explicit human risk selection.
            self._event(
                a,
                s,
                i,
                "market_score",
                actor,
                {
                    **{"score": body.score, "reason": body.reason.strip(), "version": v + 1},
                    "risk_conditions": list(body.risk_conditions),
                    "competitor_ids": list(body.competitor_ids),
                    "no_competitors": body.no_competitors,
                },
            )
            # PR337_EVALUATION_FULL_WORKFLOW_20261116:
            # Freeze final score only after verified automatic evidence.
            from .evaluation_workflow import publish_after_market

            try:
                publish_after_market(
                    self.db,
                    a,
                    s,
                    i,
                    body.score,
                    market_version=v + 1,
                    risk_conditions=list(body.risk_conditions),
                )
            except ValueError as exc:
                if str(exc).startswith(("NP_RISK_", "RISK_")):
                    problem("NP_RISK_EVIDENCE_CONFLICT", 409, "风险证据未核实：" + str(exc))
                raise
            # Persist manual competitor selection in existing versioned JSONB.

            perf = self.db.scalar(
                select(NewProductPerformanceCurrent)
                .join(
                    NewProductRegistry,
                    NewProductRegistry.id == NewProductPerformanceCurrent.registry_id,
                )
                .where(
                    NewProductRegistry.source_account_ref == a,
                    NewProductRegistry.store_id == s,
                    NewProductRegistry.item_id == i,
                )
                .with_for_update()
            )
            if perf is None:
                problem("NP_MARKET_COMPETITOR_PERFORMANCE_MISSING", 409, "新品测评记录不存在")
            old_coverage = perf.data_coverage_json
            if old_coverage is not None and not isinstance(old_coverage, dict):
                problem("NP_MARKET_COMPETITOR_INVALID_COVERAGE", 409, "新品测评数据格式无效")
            coverage = dict(old_coverage or {})
            coverage["market_competitors_v1"] = {
                "market_version": v + 1,
                "ids": list(body.competitor_ids),
                "none": body.no_competitors,
            }
            coverage["market_risks_frozen_v1"] = {
                "market_version": v + 1,
                "conditions": list(body.risk_conditions),
                "captured_at": datetime.now(UTC).isoformat(),
            }
            # Historical operating archive is not a prerequisite
            # for the operator's market-score save transaction.
            perf.data_coverage_json = coverage
            self.db.commit()
            return {"version": v + 1, "score": body.score, "reason": row.reason}
        except Exception:
            self.db.rollback()
            raise

    def confirm_grade(self, accounts, body, actor):
        from .evaluation_workflow import _protected, _stored_grade_matches_snapshot

        a, store, item = ident(body)
        self._listing(accounts, a, store, item)
        try:
            self.db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": "NP_SCORE_CORRECTION:" + a + ":" + store + ":" + item},
            )
            reg = self.db.scalar(
                select(NewProductRegistry).where(
                    NewProductRegistry.source_account_ref == a,
                    NewProductRegistry.store_id == store,
                    NewProductRegistry.item_id == item,
                )
            )
            if reg is None or _protected(self.db, reg):
                problem("NP_GRADE_CONFIRM_DOWNSTREAM_LOCKED", 409, "商品已进入采购或打品闭环")
            perf = self.db.scalar(
                select(NewProductPerformanceCurrent)
                .where(NewProductPerformanceCurrent.registry_id == reg.id)
                .with_for_update()
            )
            if perf is None or perf.grade is None or perf.score is None:
                problem("NP_GRADE_CONFIRM_SCORE_MISSING", 409, "尚未生成完整计算等级")
            coverage = deepcopy(perf.data_coverage_json or {})
            marker = coverage.get("evaluation_grade_confirmation_v1")
            if not isinstance(marker, dict) or marker.get("status") != "pending":
                problem("NP_GRADE_CONFIRM_NOT_PENDING", 409, "等级已锁定或属于旧评分")
            if coverage.get("operator_assessment_v1") is not None:
                problem("NP_GRADE_CONFIRM_ASSESSMENT_LOCKED", 409, "已有人工测评结论")
            final = coverage.get("evaluation_final_snapshot")
            if not isinstance(final, dict):
                problem("NP_GRADE_CONFIRM_SNAPSHOT_MISSING", 409, "计算结果快照缺失")
            if not isinstance(final.get("risk_evaluation"), dict):
                problem("NP_GRADE_CONFIRM_RISK_MISSING", 409, "风险条件尚未正式执行")
            display = final.get("system_risk_display")
            if (
                not isinstance(display, dict)
                or not isinstance(display.get("rules"), list)
                or any(
                    not isinstance(x, dict)
                    or (x.get("status") == "unverified" and x.get("enabled"))
                    for x in display["rules"]
                )
            ):
                problem("NP_GRADE_CONFIRM_RISK_UNVERIFIED", 409, "系统风险证据尚未核实")
            config, rule_version = self._config()
            if (
                final.get("rule_version") != rule_version
                or marker.get("rule_version") != rule_version
            ):
                problem("NP_GRADE_CONFIRM_RULE_STALE", 409, "评分规则版本已变更，禁止确认旧计算")
            market = self.write_repo.market(a, store, item)
            if market is None or marker.get("market_version") != market.version:
                problem("NP_GRADE_CONFIRM_MARKET_STALE", 409, "市场评分版本已变更")
            if not isinstance(final.get("dimensions"), dict) or final.get("total") is None:
                problem("NP_GRADE_CONFIRM_BASE_MISSING", 409, "计算结果缺少分数或维度")
            if not _stored_grade_matches_snapshot(perf.grade, perf.score, final):
                problem("NP_GRADE_CONFIRM_BASE_CHANGED", 409, "原始计算结果已变化")
            original = {
                "total": str(final["total"]),
                "grade": final["grade"],
                "dimensions": deepcopy(final["dimensions"]),
            }
            block = coverage.get("operator_score_correction_v1")
            revision = block.get("revision", 0) if isinstance(block, dict) else 0
            if revision != body.expected_revision:
                problem("NP_GRADE_CONFIRM_REVISION_CONFLICT", 409, "分数已被修改，请刷新最新版本")
            if isinstance(block, dict):
                system = block.get("system")
                if not isinstance(system, dict) or system.get("rule_version") != rule_version:
                    problem("NP_GRADE_CONFIRM_CORRECTION_STALE", 409, "修正基准与正式快照不一致")
                try:
                    resolved = resolved_system(
                        {
                            "rule_version": rule_version,
                            "grade": original["grade"],
                            "total": original["total"],
                            "dimensions": original["dimensions"],
                            "ad_excluded": system.get("ad_excluded", False),
                        },
                        system,
                        exact_total=True,
                    )
                    if resolved is None:
                        raise ValueError("CORRECTION_BASELINE_MISMATCH")
                    effective = calculate_effective(
                        resolved,
                        block.get("overrides", {}),
                        config,
                        risk_evaluation=final["risk_evaluation"],
                    )
                except (ValueError, KeyError, ArithmeticError, TypeError):
                    problem("NP_GRADE_CONFIRM_CALC_FAILED", 409, "修正分数无法核验")
                block["system"] = resolved
                block["effective"] = effective
                coverage["operator_score_correction_v1"] = block
            else:
                effective = original
            if effective.get("grade") not in {"S", "A", "B", "C", "D", "Pass"}:
                problem("NP_GRADE_CONFIRM_INVALID_RESULT", 409, "当前等级无效")
            now = datetime.now(UTC)
            final["grade_before_confirmation_v1"] = original
            final["grade"] = effective["grade"]
            final["total"] = effective["total"]
            final["dimensions"] = deepcopy(effective["dimensions"])
            coverage["evaluation_final_snapshot"] = final
            record = {
                "status": "confirmed",
                "actor_id": actor,
                "confirmed_at": now.isoformat(),
                "rule_version": rule_version,
                "market_version": market.version,
                "correction_revision": revision,
                "effective_grade": effective["grade"],
                "effective_total": str(effective["total"]),
            }
            coverage["evaluation_grade_confirmation_v1"] = record
            perf.data_coverage_json = coverage
            perf.score = Decimal(str(effective["total"]))
            perf.grade = effective["grade"]
            perf.updated_at = now
            self._event(a, store, item, "grade_confirmed", actor, record)
            self.db.commit()
            return record
        except Exception:
            self.db.rollback()
            raise

    def save_manual_assessment(self, accounts, body, actor, *, commit=True):
        a, s, i = ident(body)
        self._listing(accounts, a, s, i)
        try:
            self.db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": "NP_ASSESSMENT_" + a + ":" + s + ":" + i},
            )
            perf = self.db.scalar(
                select(NewProductPerformanceCurrent)
                .join(
                    NewProductRegistry,
                    NewProductRegistry.id == NewProductPerformanceCurrent.registry_id,
                )
                .where(
                    NewProductRegistry.source_account_ref == a,
                    NewProductRegistry.store_id == s,
                    NewProductRegistry.item_id == i,
                )
                .with_for_update()
            )
            if perf is None or perf.grade is None or perf.score is None:
                problem("NP_ASSESSMENT_SCORE_REQUIRED", 409, "须先完成正式评分")
            coverage = dict(perf.data_coverage_json or {})
            confirmation = coverage.get("evaluation_grade_confirmation_v1")
            if isinstance(confirmation, dict) and confirmation.get("status") != "confirmed":
                problem("NP_ASSESSMENT_GRADE_UNCONFIRMED", 409, "请先确认等级")
            if (
                body.decision == "passed"
                and perf.grade in {"D", "Pass"}
                and not coverage.get("evaluation_manual_exception")
            ):
                problem("NP_ASSESSMENT_GRADE_NOT_PASSABLE", 409, "D/Pass 等级不能正常测评通过")
            if coverage.get("operator_assessment_v1") is not None:
                problem("NP_ASSESSMENT_ALREADY_LOCKED", 409, "人工测评结论已锁定，请走复核流程")
            if not isinstance(coverage.get("evaluation_final_snapshot"), dict):
                problem("NP_ASSESSMENT_SNAPSHOT_MISSING", 409, "正式评分历史快照缺失")
            record = {
                "decision": body.decision,
                "reason": body.reason,
                "actor_id": actor,
                "confirmed_at": datetime.now(UTC).isoformat(),
                "grade": perf.grade,
                "total": str(perf.score),
                "revision": 1,
            }
            coverage["operator_assessment_v1"] = record
            perf.data_coverage_json = coverage
            perf.updated_at = datetime.now(UTC)
            self._event(a, s, i, "operator_assessment_confirmed", actor, record)
            if commit:
                from app.modules.listing_rule_config.workflow_event_hooks import (
                    apply_new_product_event,
                )

                outcome = apply_new_product_event(self.db, key=(a, s, i), account_refs=accounts)
                self.db.commit()
                if outcome is not None:
                    return {**record, "listing_v3": outcome}
            else:
                self.db.flush()
            return record
        except Exception:
            self.db.rollback()
            raise

    def save_assessment_and_purchase(self, accounts, body, actor):
        from .schemas import AssessmentWrite, PurchaseWrite

        # Construct validated DTOs without passing purchase-only fields to the
        # strict standalone assessment schema.
        common = dict(
            source_account_ref=body.source_account_ref,
            store_id=body.store_id,
            item_id=body.item_id,
        )
        assessment = AssessmentWrite(**common, decision="passed", reason=body.reason)
        purchase = PurchaseWrite(
            **common,
            requested_qty=body.requested_qty,
            reason=body.purchase_reason,
            expected_rule_version=body.expected_rule_version,
        )
        # Validate account/store/Item ID authorization before the archive lookup.
        self._listing(accounts, body.source_account_ref, body.store_id, body.item_id)
        try:
            # Purchase() validates the saved final score,
            # effective rule and recommended quantity.
            # Do not require an unrelated operating archive.
            self.save_manual_assessment(accounts, assessment, actor, commit=False)
            purchase_result = self.purchase(accounts, purchase, actor, commit=False)
            from app.modules.listing_rule_config.workflow_event_hooks import apply_new_product_event

            outcome = apply_new_product_event(
                self.db,
                key=(body.source_account_ref, body.store_id, body.item_id),
                account_refs=accounts,
            )
            self.db.commit()
            result = {
                "decision": "passed",
                "assessment_saved": True,
                "purchase": purchase_result,
            }
            if outcome is not None:
                result["listing_v3"] = outcome
            return result
        except Exception:
            self.db.rollback()
            raise

    def purchase(self, accounts, body, actor, *, commit=True):
        """Submit an existing human-approved assessment for purchase review."""
        a, s, i = ident(body)

        # Existing identity and source-account isolation remain mandatory.
        self._listing(accounts, a, s, i)

        if self._final_decisions([(a, s, i)]).get((a, s, i)) is not None:
            problem(
                "NEW_PRODUCT_PURCHASE_FINAL_LOCKED",
                409,
                "最终打品结果已锁定，不允许再次申请",
            )

        try:
            # Lock this item before checking or inserting the application.
            self.db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": "PR337_PURCHASE_" + a + ":" + s + ":" + i},
            )

            if self._final_decisions([(a, s, i)]).get((a, s, i)) is not None:
                problem(
                    "NEW_PRODUCT_PURCHASE_FINAL_LOCKED", 409, "最终打品结果已锁定，不允许再次申请"
                )
            if self.write_repo.active_purchase(a, s, i, lock=True):
                problem(
                    "NEW_PRODUCT_PURCHASE_PENDING",
                    409,
                    "商品存在进行中的采购申请",
                )

            perf = self.db.scalar(
                select(NewProductPerformanceCurrent)
                .join(
                    NewProductRegistry,
                    NewProductRegistry.id == NewProductPerformanceCurrent.registry_id,
                )
                .where(
                    NewProductRegistry.source_account_ref == a,
                    NewProductRegistry.store_id == s,
                    NewProductRegistry.item_id == i,
                )
                .with_for_update()
            )

            coverage = dict(perf.data_coverage_json or {}) if perf is not None else {}
            manual = coverage.get("operator_assessment_v1")

            if not isinstance(manual, dict) or manual.get("decision") != "passed":
                problem(
                    "NP_PURCHASE_MANUAL_PASS_REQUIRED",
                    409,
                    "须先确认人工测评通过",
                )

            final = coverage.get("evaluation_final_snapshot")
            final = final if isinstance(final, dict) else {}

            grade = (
                perf.grade if perf is not None and perf.grade is not None else manual.get("grade")
            )
            total = (
                perf.score if perf is not None and perf.score is not None else manual.get("total")
            )

            confirmation = coverage.get("evaluation_grade_confirmation_v1")
            if isinstance(confirmation, dict) and confirmation.get("status") != "confirmed":
                problem("NP_PURCHASE_GRADE_UNCONFIRMED", 409, "等级未确认，禁止采购")
            if grade in {"D", "Pass"} and not coverage.get("evaluation_manual_exception"):
                problem("NP_PURCHASE_GRADE_NOT_PASSABLE", 409, "D/Pass 等级不能正常申请采购")

            # The stored evaluation is evidence, not a new scoring task.
            # Rule changes and missing operating archives do not block
            # the submission of a human-approved request.
            rule_version = final.get("rule_version")
            if not isinstance(rule_version, int):
                rule_version = body.expected_rule_version

            evaluation = {
                "grade": grade,
                "total": str(total) if total is not None else None,
                "rule_version": rule_version,
                "dimensions": dict(final.get("dimensions") or {}),
                "missing": [],
            }

            risk_record = final.get("risk_evaluation")
            blocked_risk = (
                isinstance(risk_record, dict) and risk_record.get("recommend_not_pass") is True
            )
            if grade in {"D", "Pass"} or blocked_risk:
                problem(
                    "NP_PURCHASE_RISK_BLOCKED",
                    409,
                    "D/Pass或高风险不通过商品不能直接提交采购",
                )

            cfg, _ = self._config()
            qty_archive = coverage.get("evaluation_operating_archive_v1")
            archive_matches = (
                isinstance(qty_archive, dict)
                and qty_archive.get("rule_version") == rule_version
                and type(qty_archive.get("suggested_qty")) is int
            )

            suggested = (
                qty_archive["suggested_qty"]
                if archive_matches
                else self._suggested_quantity(evaluation, cfg)
            )
            suggested = suggested if suggested is not None else 0

            if body.requested_qty != suggested and len("".join(body.reason.split())) < 10:
                problem(
                    "NEW_PRODUCT_PURCHASE_REASON_REQUIRED",
                    422,
                    "申请数量不同于系统建议时，调整原因至少10个非空白字符",
                )

            # Preserve manually selected risks for the approver.
            latest_risk_event = self.db.scalar(
                select(ActionEvent)
                .where(
                    ActionEvent.source_account_ref == a,
                    ActionEvent.store_id == s,
                    ActionEvent.item_id == i,
                    ActionEvent.event_type == "market_score",
                )
                .order_by(ActionEvent.created_at.desc())
                .limit(1)
            )
            risks = (
                (latest_risk_event.payload_json or {}).get("risk_conditions", [])
                if latest_risk_event is not None
                else []
            )

            current = {
                "identity": {
                    "source_account_ref": a,
                    "store_id": s,
                    "item_id": i,
                },
                "facts": dict(coverage.get("new_products_score_facts_v2") or {}),
                "evaluation": evaluation,
                "rule_version": rule_version,
                "rule_source": "saved_manual_assessment",
                "manual_assessment": dict(manual),
                "risk_conditions": list(risks or []),
            }

            # NP_PURCHASE_SCORE_GRADE_EVIDENCE_V1: snapshot the locked evidence,
            # not a live score. Historical applications remain immutable.
            correction = coverage.get("operator_score_correction_v1")
            original = final.get("grade_before_confirmation_v1")
            if isinstance(original, dict):
                current["grade_before_confirmation"] = deepcopy(original)
            if isinstance(correction, dict):
                current["score_correction"] = deepcopy(correction)
            elif isinstance(confirmation, dict) and confirmation.get("correction_revision") == 0:
                # An explicit confirmed zero revision is evidence of no corrections.
                baseline = {
                    "dimensions": deepcopy(evaluation["dimensions"]),
                    "grade": grade,
                    "total": evaluation["total"],
                    "rule_version": rule_version,
                }
                current["score_correction"] = {
                    "revision": 0,
                    "system": deepcopy(baseline),
                    "effective": deepcopy(baseline),
                    "history": [],
                    "overrides": {},
                }
            if isinstance(confirmation, dict):
                current["grade_confirmation"] = deepcopy(confirmation)

            row = PurchaseApplication(
                id=uuid4(),
                source_account_ref=a,
                store_id=s,
                item_id=i,
                status="submitted",
                version=1,
                requested_qty=body.requested_qty,
                suggested_qty=suggested,
                request_reason=body.reason.strip(),
                score_snapshot=serialized(current),
                score_rule_version=rule_version,
                applicant_id=actor,
                created_at=datetime.now(UTC),
            )
            self.db.add(row)

            self._event(
                a,
                s,
                i,
                "purchase_submitted",
                actor,
                {
                    "application_id": str(row.id),
                    "requested_qty": body.requested_qty,
                    "suggested_qty": suggested,
                    "rule_version": rule_version,
                    "risk_conditions": list(risks or []),
                },
            )

            if commit:
                self.db.commit()
            else:
                self.db.flush()

            return {
                "application_id": str(row.id),
                "status": row.status,
                "version": row.version,
            }
        except Exception:
            self.db.rollback()
            raise

    def approvals(self, accounts, *, page=1, page_size=50, status="submitted", applicant=None):
        stmt = select(PurchaseApplication).where(
            PurchaseApplication.source_account_ref.in_(accounts)
        )
        if applicant is not None:
            stmt = stmt.where(PurchaseApplication.applicant_id == applicant)
        if status:
            stmt = stmt.where(PurchaseApplication.status == status)
        total = self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = self.db.scalars(
            stmt.order_by(PurchaseApplication.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        payload = {
            "items": [
                {
                    "id": str(r.id),
                    "source_account_ref": r.source_account_ref,
                    "store_id": r.store_id,
                    "item_id": r.item_id,
                    "status": r.status,
                    "version": r.version,
                    "requested_qty": r.requested_qty,
                    "suggested_qty": r.suggested_qty,
                    "reason": r.request_reason,
                    "rule_version": r.score_rule_version,
                    "score_snapshot": r.score_snapshot,
                    "applicant": r.applicant_id,
                    "created_at": r.created_at,
                    "reviewed_by": r.reviewed_by,
                    "reviewed_at": r.reviewed_at,
                    "review_reason": r.review_reason,
                }
                for r in rows
            ],
            "total": int(total),
            "page": page,
            "page_size": page_size,
        }
        return redact_payload(payload, field_access_of(accounts))

    def decide_purchase(
        self, accounts, approval_id, body, actor, *, allow_self=False, real_purchase_test=False
    ):
        try:
            row = self.db.scalar(
                select(PurchaseApplication)
                .where(
                    PurchaseApplication.id == approval_id,
                    PurchaseApplication.source_account_ref.in_(accounts),
                )
                .with_for_update()
            )
            if not row:
                problem("NEW_PRODUCT_APPROVAL_NOT_FOUND", 404, "申请不存在")
            if row.status != "submitted" or row.version != body.expected_version:
                problem("NEW_PRODUCT_APPROVAL_CONFLICT", 409, "申请已被处理或版本已变化")
            if row.applicant_id == actor and not allow_self:
                problem("NEW_PRODUCT_SELF_REVIEW", 403, "不能审核自己提交的申请")
            if body.decision == "rejected" and len(body.reason.strip()) < 5:
                problem("NEW_PRODUCT_REJECTION_REASON_REQUIRED", 422, "驳回原因至少5字")
            from .purchase_plan_service import create_and_record_local_plan, ensure_no_attempt

            # A durable Lingxing attempt blocks ALL later decisions on this application.
            ensure_no_attempt(self.db, row)
            lingxing_receipt = None
            if body.decision == "approved" and not real_purchase_test:
                problem("NP_LX_USE_WORKBENCH", 409, "Use the local real-write workbench flow")
            # SZZSBJ_PURCHASE_APPROVE_STORE_QTY_V1
            # Never mutate source store identity or the frozen scoring snapshot.
            approved_qty = None
            purchase_store_id = None
            if body.decision == "approved":
                approved_qty = (
                    body.approved_qty if body.approved_qty is not None else row.requested_qty
                )
                purchase_store_id = body.purchase_store_id or row.store_id
                if approved_qty < 1 or approved_qty > 100000:
                    problem(
                        "NP_PURCHASE_APPROVED_QTY_INVALID", 422, "批准采购数量应在1至100000之间"
                    )
                if body.purchase_store_id is None or body.approved_qty is None:
                    problem(
                        "NP_LX_APPROVAL_FIELDS_REQUIRED",
                        422,
                        "Select store and quantity explicitly",
                    )
                lingxing_receipt = create_and_record_local_plan(
                    self.db, row, actor, purchase_store_id, approved_qty
                )
            row.status = body.decision
            row.approved_qty = approved_qty
            row.version += 1
            row.reviewed_by = actor
            row.reviewed_at = datetime.now(UTC)
            row.review_reason = body.reason.strip()
            self._event(
                row.source_account_ref,
                row.store_id,
                row.item_id,
                "purchase_" + body.decision,
                actor,
                {
                    "application_id": str(row.id),
                    "reason": row.review_reason,
                    "snapshot_rule_version": row.score_rule_version,
                    "source_store_id": row.store_id,
                    "purchase_store_id": purchase_store_id,
                    "requested_qty": row.requested_qty,
                    "approved_qty": approved_qty,
                    "lingxing_receipt": lingxing_receipt,
                },
            )
            self.db.commit()
            return {
                "id": str(row.id),
                "status": row.status,
                "version": row.version,
                "lingxing_receipt": lingxing_receipt,
            }
        except Exception:
            self.db.rollback()
            raise

    def save_tracking(self, accounts, body, actor, *, commit=True, allow_revision=False):
        from .tracking_archive import EMPTY, lock, states

        a, s, i = ident(body)
        key = (a, s, i)
        historical = (
            historical_snapshots(self.db, accounts, [key]) if isinstance(self.db, Session) else {}
        )
        self._listing(accounts, a, s, i, **({"historical": historical} if historical else {}))
        # NP_TRACKING_TWO_RESULTS_V12: only these explicit manual conclusions are writable.
        if body.decision not in ("打品成功", "打品失败"):
            problem("NP_TRACKING_RESULT_INVALID", 422, "请选择打品成功或打品失败")
        if len("".join(body.reason.split())) < 10:
            problem(
                "NEW_PRODUCT_TRACKING_REASON_REQUIRED", 422, "复盘说明 / 判定依据至少填写10个字"
            )
        if not allow_revision and not self.repo.first_wfs_date(a, s, i):
            problem("NEW_PRODUCT_TRACKING_NOT_STARTED", 409, "WFS首次可售证据缺失，不能人工判定")
        try:
            # Use the same ordering as the existing combined replenishment flow.
            self.db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": "PR337_PURCHASE_" + ":".join(key)},
            )
            lock(self.db, key)
            if states(self.db, [key]).get(key, EMPTY)["archived"]:
                problem("NP_TRACKING_ARCHIVED", 409, "请先恢复归档，再修改打品结果")
            if allow_revision:
                # Match tracking_read enrollment exactly, even without a WFS date.
                # A sample label alone must not enroll a product by writing a result.
                from .tracking_read import _saved_decisions

                saved = _saved_decisions(self.db, [key]).get(key, {})
                decision = saved.get("final_result")
                if decision not in FINAL_RESULTS:
                    decision = saved.get("manual_decision")
                if not (
                    key in historical
                    or int(saved.get("approved_qty") or 0) > 0
                    or saved.get("purchase_status") == "approved"
                    or decision not in (None, "", "等待开售", "未判定")
                ):
                    problem("NP_TRACKING_NOT_FOUND", 404, "商品不在打品跟踪范围内")
            row = self.write_repo.tracking(a, s, i)
            v = row.version if row else 0
            if body.expected_version != v:
                problem("NEW_PRODUCT_TRACKING_CONFLICT", 409, "打品结果已被其他用户修改")
            # Revisions are available only through the explicit result-edit endpoint.
            prior = self._final_decisions([key]).get(key)
            if prior is not None and not allow_revision:
                problem("NEW_PRODUCT_TRACKING_FINAL_LOCKED", 409, "请通过修改打品结果单独修订")
            if prior is not None and isinstance(self.db, Session):
                if not _same_tracking_database(self.db, self.repo.session):
                    problem(
                        "NP_TRACKING_SOURCE_SPLIT",
                        409,
                        "经营读取库与业务写入库未能验证为同一数据库，已阻止最终结果修改",
                    )
                self._tracking_shared_database_verified = True
                # Re-read through the authoritative write transaction after
                # proving identity; do not reuse a different session's snapshot.
                prior = load_final_decisions(self.db, [key]).get(key)
                if prior is None:
                    problem(
                        "NEW_PRODUCT_TRACKING_CONFLICT", 409, "打品结果已变化，请刷新后重新修改"
                    )
            registry_id = self.db.scalar(
                select(NewProductRegistry.id).where(
                    tuple_(
                        NewProductRegistry.source_account_ref,
                        NewProductRegistry.store_id,
                        NewProductRegistry.item_id,
                    )
                    == key
                )
            )
            current = self.db.get(NewProductTrackingCurrent, registry_id) if registry_id else None
            before = {
                "decision": prior.result if prior is not None else (row.decision if row else None),
                "reason": row.reason if row else None,
                "version": v,
                "decided_by": row.decided_by if row else None,
                "decided_at": row.decided_at if row else (prior.decided_at if prior else None),
                "rule_version": row.rule_version if row else None,
                "evaluated_facts": row.evaluated_facts if row else None,
                "final_snapshot": prior.snapshot if prior else None,
                "current_final_result": current.final_result if current else None,
                "current_final_result_at": current.final_result_at if current else None,
                "current_final_snapshot": current.final_result_snapshot_json if current else None,
                "current_final_review_id": current.final_review_application_id if current else None,
            }
            # Preserve the original evaluation snapshot during a final-to-final correction.
            # Reopening removes the final cutoff, not the approved initial grade or purchase.
            score = (
                prior.snapshot
                if prior is not None
                and isinstance(prior.snapshot, dict)
                and isinstance(prior.snapshot.get("facts"), dict)
                and isinstance(prior.snapshot.get("evaluation"), dict)
                else (
                    self.persisted_score(accounts, a, s, i)
                    if historical
                    else self.score(accounts, a, s, i)
                )
            )
            rv = self.write_repo.rule_version("tracking")
            ver = rv.version if rv else 0
            now = datetime.now(UTC)
            captured = serialized(score["facts"])
            if body.decision in FINAL_RESULTS:
                captured["__test_final_score_v2"] = serialized(score)
            if row:
                row.decision = body.decision
                row.reason = body.reason.strip()
                row.version += 1
                row.rule_version = ver
                row.evaluated_facts = captured
                row.decided_by = actor
                row.decided_at = now
            else:
                row = TrackingDecision(
                    id=uuid4(),
                    source_account_ref=a,
                    store_id=s,
                    item_id=i,
                    decision=body.decision,
                    reason=body.reason.strip(),
                    version=1,
                    rule_version=ver,
                    evaluated_facts=captured,
                    decided_by=actor,
                    decided_at=now,
                )
                self.db.add(row)
            if current is not None and prior is not None:
                current.final_result = body.decision if body.decision in FINAL_RESULTS else None
                current.final_result_at = (
                    (prior.decided_at if prior is not None and prior.decided_at else now)
                    if current.final_result is not None
                    else None
                )
                current.final_result_snapshot_json = (
                    serialized(score) if current.final_result is not None else None
                )
                # A prior review remains in its own immutable historical application.
                current.final_review_application_id = None
                current.updated_at = now
            self._event(
                a,
                s,
                i,
                "tracking_decision",
                actor,
                {
                    "before": before,
                    "decision": body.decision,
                    "reason": body.reason.strip(),
                    "version": v + 1,
                    "rule_version": ver,
                },
            )
            from app.modules.listing_rule_config.workflow_event_hooks import apply_new_product_event

            outcome = apply_new_product_event(self.db, key=key, account_refs=accounts)
            if commit:
                self.db.commit()
            else:
                self.db.flush()
            result = {"decision": body.decision, "version": v + 1, "rule_version": ver}
            if outcome is not None:
                result["listing_v3"] = outcome
            return result
        except Exception:
            self.db.rollback()
            raise


# SZZSBJ_PURCHASE_APPROVE_STORE_QTY_V1
