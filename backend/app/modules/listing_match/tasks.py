"""A single bounded tick. Never sleep in a worker or retry a POST after an unknown outcome."""

import os
import re
from datetime import timedelta
from time import monotonic

from sqlalchemy import func, select

from app.celery_app import celery_app
from app.core.api import ApiError
from app.db.session import get_session_factory
from app.integrations.walmart.gateway import public_execution_mode
from app.modules.walmart_scf.persistence import build_production_gateway

from .models import Match, now
from .provider import Exists, Later, Rejected, Remote, Stop, Unknown, ensure
from .service import DimensionError, check_scope, snapshot, source_rows


def settle(gw, j, outcome):
    attempt = gw.ledger.pending_attempt(j.key)
    if attempt and attempt.outcome == "unknown":
        gw.ledger.resolve_checked(
            attempt, outcome=outcome, evidence_ref="match:" + str(j.id) + ":" + j.phase
        )


def step(gw, j, remote):
    if not j.feed_id and j.status != "checking":
        # A crash between Walmart's response and our commit leaves the independently
        # committed V3 ledger. Even an accepted HTTP response is not permission to resend.
        if gw.ledger.status(j.key) is not None:
            raise Unknown("已有写账本但缺少 Feed ID，请人工核实")
        req = remote.prepare()
        j.feed_id = remote.send(req)
        j.event("已提交，等待回执")
        j.reason = ""
        j.polls = 0
        return
    try:
        if j.feed_id:
            remote.receipt()
        else:
            # Never infer failure from absence. Only a closed negative ledger
            # decision plus fresh read-back may unlock a new attempt.
            state = gw.ledger.status(j.key)
            if state == "failed":
                remote.confirm_not_applied()
                raise Rejected("账本已核实失败，目标店未落地")
            if state not in ("unknown", "ok"):
                raise Unknown("写入账本尚无结论，请核实原请求")
            remote.confirm_applied()
            if j.phase == "match" and remote.wfs(require_active=False):
                raise Unknown("已出现 WFS 记录，请核实执行阶段")
    except Rejected as e:
        settle(gw, j, "failed")
        j.event(str(e))
        j.status = "released" if j.phase == "match" else "failed"
        j.reason = str(e)
        j.feed_id = None
        j.attempt += 1
        return
    settle(gw, j, "ok")
    j.status = "running"
    j.event("商品、价格、库存已核验")
    j.feed_id = None
    j.reason = ""
    j.polls = 0
    if j.phase == "match":
        j.phase = "convert"
    else:
        j.status = "success"


def process(db, j, factory):
    j.next_at = now() + timedelta(seconds=20)
    checking = j.status == "checking"
    original_attempt = j.attempt
    gw = None
    try:
        access = check_scope(db, j)
        ensure(public_execution_mode(os.environ).startswith("protected-shared"), "需要正式 V3 网关")
        gw = build_production_gateway(factory)
        ensure(j.target_code in gw.delegated_stores, "目标店未开通独立审批")
        if not j.feed_id and not checking:
            account, rows, _ = source_rows(access, [j.listing_id])
            row = rows[j.listing_id]
            ensure(
                (account, row.store_id, row.item_id, row.local_sku)
                == (j.source_account_ref, j.source_id, j.item_id, j.sku)
                and snapshot(db, row) == j.snapshot,
                "源资料已变更，请核实",
            )
        step(gw, j, Remote(gw, j))
    except Later as exc:
        j.reason = str(exc)
        j.polls += 1
        j.next_at = now() + timedelta(seconds=min(180, 15 + 5 * j.polls))
        if j.polls >= 60:
            j.status = "failed"
            j.reason += "，等待超时"
    except Exists as exc:
        j.status = "skipped"
        j.reason = str(exc)
    except Unknown as exc:
        j.status = "review"
        j.reason = str(exc)
    except (Stop, DimensionError, ApiError) as exc:
        j.status = "failed"
        j.reason = (
            str(exc)
            if isinstance(exc, (Stop, DimensionError))
            else "请检查账号、店铺授权或源商品资料"
        )
    except Exception as exc:
        # Never log raw gateway/SQL errors or approval material.
        codes = re.findall(r"WALMART_[A-Z0-9_]+", str(exc))
        j.status = "failed"
        j.reason = "网关或数据校验异常 " + (codes[0] if codes else type(exc).__name__)
    if checking and j.status in ("checking", "failed", "skipped"):
        # A confirmed WFS rejection already advanced the attempt. Other
        # inconclusive read failures must not enable the normal retry path.
        if j.attempt == original_attempt:
            j.status = "review"
    if j.status == "failed" and not j.feed_id:
        if gw and gw.ledger.status(j.key) is not None:
            j.status = "review"
        elif j.phase == "match":
            j.status = "released"
    if j.status != "running":
        j.event(j.reason or "已完成")


@celery_app.task(name="listing_match.tick", ignore_result=True)
def tick():
    factory = get_session_factory()
    deadline = monotonic() + 12
    for _ in range(8):
        if monotonic() > deadline:
            break
        with factory.begin() as db:
            if not db.scalar(select(func.pg_try_advisory_xact_lock(8612238535))):
                break
            j = db.scalar(
                select(Match)
                .where(Match.status.in_(["running", "checking"]), Match.next_at <= now())
                .order_by(Match.next_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if j is None:
                break
            process(db, j, factory)
