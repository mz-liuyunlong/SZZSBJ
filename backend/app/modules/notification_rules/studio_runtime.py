"""Account-bound execution, durable transitions and retry-safe Feishu outbox."""

import json
import logging
import os
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import AppEnvironment, get_settings
from app.db.session import get_session_factory
from app.modules.iam.feishu_service import FeishuDeliveryError, FeishuService
from app.modules.iam.rbac_repository import RbacRepository

from . import live_targets, quarantine
from . import studio_privacy as privacy
from .capabilities import PAGE, PREFIX
from .studio_sources import DATA, QUERIES, TASK, TOKEN, Spec, bound, evaluate

logger = logging.getLogger(__name__)
LOCAL = ZoneInfo("Asia/Taipei")
LA = ZoneInfo("America/Los_Angeles")
CURRENT = """SELECT v.*,h.checked_at,h.error_code FROM ops_notice_heads h
 JOIN ops_notice_versions v USING(rule_id,version)"""
TITLES = dict(
    zip(
        DATA,
        (
            "采购看板",
            "任务中心",
            "Listing管理",
            "每日销售",
            "订单利润",
            "WFS费用异常",
            "产品管理",
            "库存预警",
            "SEM 广告活动",
            "评价加速器",
            "新品表现",
            "打品跟踪",
        ),
        strict=True,
    )
)


def delivery_enabled(*, trial: bool) -> bool:
    """Explicit global stop wins. Never enable the legacy dispatcher from here."""
    master = os.getenv("BUSINESS_NOTIFICATIONS_OUTBOUND_ENABLED")
    if master is None:
        if get_settings().app_env != AppEnvironment.PRODUCTION:
            return False
    elif master != "true":
        return False
    key = "NOTICE_STUDIO_TRIAL_ENABLED" if trial else "NOTICE_STUDIO_AUTO_ENABLED"
    return os.getenv(key, "true") == "true"


def application_ready() -> bool:
    s = get_settings()
    return bool(
        s.feishu_bot_enabled
        and s.feishu_app_id
        and s.feishu_app_secret
        and s.feishu_base_url.rstrip("/") == "https://open.feishu.cn"
    )


def channels_ready(targets: list[str], *, trial: bool = False) -> bool:
    return delivery_enabled(trial=trial) and (
        all(t.startswith("webhook:") for t in targets) or application_ready()
    )


class DirectorySnapshot:
    """One fresh snapshot per worker batch. Do not reuse an API process cache for delivery."""

    def __init__(self, *, refresh: bool):
        self.refresh = refresh
        self.ids: set[str] | None = None

    def visible(self) -> set[str]:
        if self.ids is None:
            directory = live_targets.fetch_live_targets(refresh=self.refresh)
            self.ids = {
                row["id"]
                for group in ("groups", "people")
                for row in directory[group]
                if row["enabled"]
            }
        return self.ids


def valid_targets(db: Session, targets: list[str], directory: DirectorySnapshot) -> bool:
    """Accept only targets available to the notification editor, never raw URLs."""
    directory_ids: set[str] = set()
    for target in sorted(targets):
        if target.startswith("webhook:"):
            if not connector(db, target):
                return False
        elif target.startswith("ou_"):
            active = db.scalar(
                text("""SELECT bool_and(is_active::int=1)
                FROM app_users WHERE feishu_open_id=:target"""),
                {"target": target},
            )
            if active is False:
                return False
            if active is None:
                directory_ids.add(target)
        elif target.startswith("oc_"):
            directory_ids.add(target)
        else:
            return False
    if not directory_ids:
        return True
    return directory_ids <= directory.visible()


def accounts(db: Session, actor: str, action: str | None = None) -> set[str]:
    if not actor.isdecimal():
        return set()
    repo = RbacRepository(db)
    user = repo.get_user(int(actor))
    if not user or not user["is_active"]:
        return set()
    configured = repo.list_configured_source_account_refs()
    if user["is_super_admin"]:
        return configured
    keys = repo.permissions_for_roles(repo.user_role_keys(int(actor)))
    if PAGE not in keys or (action and PREFIX + action not in keys):
        return set()
    scope = repo.resolve_user_data_scope(user_id=int(actor), scope_type="source_account")
    return configured if "*" in scope else configured & scope


def can_run(db: Session, actor: str, spec: Spec) -> bool:
    return bool(
        spec.maxAge
        and spec.to
        and bound(spec.account)
        and bound(spec.account) <= accounts(db, actor, "notice-send")
        and (not spec.groupFields or bound(spec.account) <= accounts(db, actor, "notice-channel"))
        and channels_ready(spec.to)
    )


def resolve_owner(db: Session, account: str, uid: str | None) -> str | None:
    if not uid:
        return None
    matches = db.scalars(
        text("""SELECT DISTINCT u.feishu_open_id
        FROM ops_lingxing_owner_user_mappings m JOIN app_users u ON u.id=m.app_user_id
        WHERE m.source_account_ref=:a AND m.owner_uid=:uid AND u.is_active::int=1"""),
        {"a": account, "uid": uid.strip()},
    ).all()
    return matches[0] if len(matches) == 1 and matches[0] and matches[0].startswith("ou_") else None


def enqueue(
    db: Session,
    ident: UUID,
    actor: str,
    spec: Spec,
    target: str,
    body: str,
    now: datetime,
    rule_id: UUID | None = None,
    version: int | None = None,
) -> None:
    db.execute(
        text("""INSERT INTO ops_notice_outbox
    (id,actor,title,target,body,created_at,due_at,status,rule_id,version)
    VALUES (:i,:actor,:title,:target,:body,:now,:now,'queued',:rid,:v)
    ON CONFLICT(id) DO NOTHING"""),
        dict(
            i=ident,
            actor=actor,
            title=privacy.TITLE,
            target=target,
            body=body,
            now=now,
            rid=rule_id,
            v=version,
        ),
    )


def due(spec: Spec, now: datetime, last: datetime | None) -> bool:
    t = now.astimezone(LOCAL)
    if spec.quiet and not 8 <= t.hour < 22:
        return False
    if spec.timing == "立即发送":
        return True
    prior = last.astimezone(LOCAL) if last else None
    if spec.timing == "每日定时":
        return t.strftime("%H:%M") >= spec.time and (prior is None or prior.date() < t.date())
    return prior is None or prior.strftime("%Y%m%d%H") != t.strftime("%Y%m%d%H")


def render(spec: Spec, row: dict[str, Any]) -> str:
    label = str(row["label"])[:180]
    fields = DATA[spec.k]
    values = {"业务对象": label, "页面": TITLES[spec.k], "规则名称": spec.name}
    for key, f in fields.items():
        v = row.get(key)
        raw = str(v).lower() if isinstance(v, bool) else str(v)
        values[f.label] = "暂无数据" if v is None else f.choices.get(raw, raw) + f.unit
    keys = (
        spec.messageFields
        if spec.messageFields is not None
        else dict.fromkeys(c.key for c in spec.conditions)
    )
    items = [fields[k].label + "：" + values[fields[k].label] for k in keys]
    body = TOKEN.sub(lambda m: values[m[1]], spec.body)
    return label + (" · " + "，".join(items) if items else "") + "\n" + body


def connector(db: Session, target: str):
    return (
        db.execute(
            text("""SELECT config,secret_ciphertext FROM biz_connectors
        WHERE id=:id AND kind='feishu_webhook' AND enabled
        AND config::jsonb->>'webhook_endpoint_ciphertext' IS NOT NULL FOR UPDATE"""),
            {"id": UUID(target.split(":")[1])},
        )
        .mappings()
        .first()
    )


def send_hook(db: Session, item, now: datetime):
    from app.modules.business_connectors.router import _post_feishu

    row = connector(db, item["target"])
    if not row:
        return "blocked", "RULE_OR_TARGET_CHANGED"
    cfg = row["config"]
    used = db.scalar(
        text("""SELECT count(*) FROM ops_notice_outbox
        WHERE target=:target AND first_attempt_at>=:day"""),
        {
            "target": item["target"],
            "day": now.astimezone(LOCAL).replace(hour=0, minute=0, second=0, microsecond=0),
        },
    )
    if used >= int(cfg.get("daily_limit", 100)):
        return "blocked", "DAILY_LIMIT"
    try:
        _post_feishu(row, item["body"])
    except Exception:
        # Webhooks have no provider idempotency key. Never auto-retry ambiguous sends.
        return "unknown", "FEISHU_RESPONSE_UNKNOWN"
    return "sent", None


def scoped_source(page: str, scope: str) -> str:
    # Restrict before joining any dimension. Only closed adapters supply SQL identifiers.
    query = QUERIES[page].replace(":account", "boundary.ref")
    join = ""
    if scope == "owner" and page != "pmc_purchase_board":
        join = """ JOIN (
          SELECT source_account_ref, btrim(lingxing_sku_code) sku,
             max(nullif(btrim(owner_uid),'')) owner_uid,
             max(nullif(btrim(owner_name),'')) owner_name
          FROM dwd_lingxing_sku_product_info_current
          WHERE source_account_ref=ANY(CAST(:refs AS text[]))
          GROUP BY source_account_ref,btrim(lingxing_sku_code)
          HAVING count(DISTINCT nullif(btrim(owner_uid),''))=1
        ) product ON product.source_account_ref=boundary.ref
          AND product.sku=nullif(btrim(data.local_sku),'')"""
    code, label = {
        "store": (
            "data.store_id::text",
            "data.store_name" if page != "warehouse_wfs_fee_alert" else "NULL",
        ),
        "owner": ("owner_uid::text", "owner_name"),
        "sku": ("data.local_sku", "NULL"),
        "all": ("NULL::text", "NULL::text"),
    }[scope]
    return f"""SELECT boundary.ref AS origin,data.*,btrim({code}) AS scope_code,
      coalesce(nullif(btrim({label}),''),btrim({code})) AS scope_label
      FROM unnest(CAST(:refs AS text[])) boundary(ref)
      CROSS JOIN LATERAL ({query}) data {join}"""


def scan(db, head, spec, now):
    day = now.astimezone(LA).date()
    keys = dict(rid=head["rule_id"], v=head["version"])
    lower = max(head["created_at"], now - timedelta(minutes=spec.maxAge or 0))
    # Reject inconsistent UTC overdue snapshots in the purchase adapter.
    rows = (
        db.execute(
            text(f"""WITH src AS ({scoped_source(spec.k, spec.scope)})
        SELECT src.*,jsonb_build_array(src.origin,src.obj)::text scoped_key,
        s.matched,s.notified_at,s.observed_at FROM src
        LEFT JOIN ops_notice_states s ON s.rule_id=:rid AND s.version=:v
            AND s.object_key=CASE WHEN :legacy THEN src.obj
            ELSE jsonb_build_array(src.origin,src.obj)::text END
        WHERE src.observed BETWEEN :lower AND :now
        AND (:unfiltered OR EXISTS (
          SELECT 1 FROM jsonb_to_recordset(CAST(:chosen AS jsonb)) pick(ref text,code text)
          WHERE pick.ref=src.origin AND pick.code=src.scope_code))
        ORDER BY src.observed,src.origin,src.obj LIMIT 10001"""),
            dict(
                **keys,
                refs=sorted(bound(spec.account)),
                legacy=isinstance(spec.account, str),
                unfiltered=spec.scope == "all",
                chosen=json.dumps([item.model_dump() for item in spec.selections]),
                lower=lower,
                now=now,
                business_day=day,
                previous_day=day - timedelta(days=1),
            ),
        )
        .mappings()
        .all()
    )
    return rows


PAGE_PATHS = {
    "products_product_management": "/products/management",
    "products_listing_management": "/products/listing-management",
    "products_new_product_analysis": "/products/new-product-analysis",
    "products_launch_tracking": "/products/launch-tracking",
    "sales_daily_sales": "/sales/daily-sales",
    "sales_order_profit": "/sales/order-profit",
    "sales_review_accelerator": "/sales/review-accelerator",
    "warehouse_inventory_alert": "/warehouse/inventory-alert",
    "warehouse_wfs_fee_alert": "/warehouse/wfs-fee-alert",
    "ads_sem_campaigns": "/ads/sem/campaigns",
    "pmc_purchase_board": "/pmc/purchase-board",
    "data_center_task_center": "/data-center/task-center",
}


def delivery_text(spec: Spec, row: dict, access) -> str:
    # Never interpolate a value that has not passed recipient checks.
    uid, grants = access
    if not privacy.safe_config(spec) or uid == "group":
        return privacy.message(spec, row, access)
    fields = DATA[spec.k]
    permitted = {
        k
        for k in fields
        if (k in grants if uid == "channel" else privacy.visible(spec.k, k, grants))
    }
    safe = {k: row.get(k) for k in permitted}
    safe["label"] = "业务提醒" if uid == "channel" else row.get("label", "业务提醒")
    return render(spec, safe)


def rebuild(db, item, active, now):
    if item["title"] != privacy.TITLE:
        return None
    target = item["target"]
    if not item["rule_id"]:
        if not item["body"].startswith("trial-ref:"):
            return privacy.TRIAL if item["body"] == "trial-v2" else None
        ref = item["body"].removeprefix("trial-ref:")
        raw = db.scalar(
            text("""SELECT spec FROM ops_notice_versions WHERE rule_id::text=:ref
            AND version=1 AND actor=:actor AND status='草稿'
            AND created_at>=:since"""),
            dict(ref=ref, actor=item["actor"], since=now - timedelta(minutes=30)),
        )
        if not raw:
            return None
        trial = Spec.model_validate(raw)
        if (
            target not in trial.to
            or not bound(trial.account) <= accounts(db, item["actor"], "notice-trial")
            or (
                trial.groupFields
                and not bound(trial.account) <= accounts(db, item["actor"], "notice-channel")
            )
            or not privacy.safe_config(trial)
        ):
            return None
        sample = {key: f.sample for key, f in DATA[trial.k].items()}
        sample["label"] = "示例记录"
        body = (
            delivery_text(trial, sample, ("channel", set(trial.groupFields)))
            if trial.groupFields and not target.startswith("ou_")
            else render(trial, sample)
        )
        return "【试发】" + trial.name + "\n" + body + "\n/app#" + PAGE_PATHS[trial.k]
    if not active or active["actor"] != item["actor"]:
        return None
    spec = Spec.model_validate(active["spec"])
    try:
        refs = json.loads(item["body"])
    except ValueError:
        return None
    if (
        not isinstance(refs, list)
        or not 1 <= len(refs) <= 10000
        or not all(isinstance(x, str) for x in refs)
    ):
        return None
    wanted = set(refs)
    rows = scan(db, active, spec, now)
    if len(rows) > 10000:
        return None
    messages = []
    for data in rows:
        row = dict(data)
        if not isinstance(spec.account, str):
            row["obj"] = row["scoped_key"]
        if target not in spec.to and (
            "owner" not in spec.to
            or resolve_owner(db, row["origin"], row.get("owner_uid")) != target
        ):
            continue
        access = privacy.authorize(db, spec, row, target)
        if not access:
            continue
        ref = privacy.reference(spec, row, target, access[0])
        if ref not in wanted or evaluate(spec, row) is not (spec.trigger != "恢复正常时"):
            continue
        wanted.remove(ref)
        messages.append(delivery_text(spec, row, access))
    if not messages or wanted:
        return None
    if not target.startswith("ou_") and not spec.groupFields:
        return privacy.GENERIC
    title = spec.name if privacy.safe_config(spec) else TITLES[spec.k]
    more = "\n仅展示前 5 条" if len(messages) > 5 else ""
    return (
        title
        + f" · 共 {len(messages)} 条\n"
        + "\n".join(messages[:5])
        + more
        + "\n/app#"
        + PAGE_PATHS[spec.k]
    )


def collect(db: Session, head: dict[str, Any], now: datetime) -> None:
    spec = Spec.model_validate(head["spec"])
    rid, v, actor = head["rule_id"], head["version"], head["actor"]
    keys = {"rid": rid, "v": v}

    def mark(reason: str | None) -> None:
        db.execute(
            text("""UPDATE ops_notice_heads SET checked_at=:now,error_code=:reason
            WHERE rule_id=:rid AND version=:v"""),
            dict(**keys, now=now, reason=reason),
        )

    if not can_run(db, actor, spec):
        mark("ACCOUNT_OR_TARGET_UNAVAILABLE")
        return
    if not due(spec, now, head["checked_at"]):
        return
    start = now.astimezone(LOCAL).replace(hour=0, minute=0, second=0, microsecond=0)
    remaining = spec.limit - int(
        db.scalar(
            text("""SELECT count(*) FROM ops_notice_outbox
        WHERE rule_id=:rid AND created_at>=:start"""),
            dict(rid=rid, start=start),
        )
        or 0
    )
    if remaining <= 0:
        mark("DAILY_LIMIT")
        return
    rows = scan(db, head, spec, now)
    if len(rows) > 10000:
        mark("SCAN_LIMIT")
        return
    interval = {"30 分钟": 30, "1 小时": 60, "6 小时": 360, "24 小时": 1440, "仅首次": 0}[
        spec.cooldown
    ]
    reason = None if rows else "NO_FRESH_DATA"
    buckets: dict[str, list[str]] = defaultdict(list)
    changes = []
    for data in rows:
        row = dict(data)
        if not isinstance(spec.account, str):
            row["obj"] = row["scoped_key"]
        if row["observed_at"] and row["observed_at"] > row["observed"]:
            continue
        hit = evaluate(spec, row)
        if hit is None:
            reason = "MISSING_FACTS"
            continue
        last = row["notified_at"]
        should = (
            row["matched"] is True and not hit
            if spec.trigger == "恢复正常时"
            else hit and (not row["matched"] or spec.trigger == "每次满足时")
        )
        if last and (spec.k == TASK or not interval or now - last < timedelta(minutes=interval)):
            should = False
        if should:
            targets = set(spec.to)
            if "owner" in targets:
                targets.remove("owner")
                owner = resolve_owner(db, row["origin"], row.get("owner_uid"))
                if not owner:
                    reason = "OWNER_UNAVAILABLE"
                    continue
                targets.add(owner)
            allowed = {
                t: access for t in targets if (access := privacy.authorize(db, spec, row, t))
            }
            if not allowed:
                reason = "NOTICE_TARGET_DENIED"
            targets = set(allowed)
            extra = len(targets - set(buckets)) if spec.timing != "立即发送" else len(targets)
            if remaining < extra:
                reason = "DAILY_LIMIT"
                continue
            remaining -= extra
            for target in targets:
                msg = privacy.reference(spec, row, target, allowed[target][0])
                if spec.timing == "立即发送":
                    token = json.dumps([v, row["obj"], target, now.isoformat()], ensure_ascii=True)
                    enqueue(
                        db,
                        uuid5(rid, token),
                        actor,
                        spec,
                        target,
                        json.dumps([msg]),
                        now,
                        rid,
                        v,
                    )
                else:
                    buckets[target].append(msg)
            if targets:
                last = now
        if row["observed_at"] != row["observed"] or should or hit != row["matched"]:
            changes.append(
                dict(**keys, obj=row["obj"], observed=row["observed"], hit=hit, last=last)
            )
    for target, items in buckets.items():
        body = json.dumps(items)
        enqueue(
            db,
            uuid5(rid, f"{v}:{target}:{now.isoformat()}"),
            actor,
            spec,
            target,
            body,
            now,
            rid,
            v,
        )
    if changes:
        db.execute(
            text("""INSERT INTO ops_notice_states
          (rule_id,version,object_key,matched,notified_at,observed_at)
          VALUES (:rid,:v,:obj,:hit,:last,:observed)
          ON CONFLICT(rule_id,version,object_key) DO UPDATE SET
          matched=excluded.matched,notified_at=excluded.notified_at,
          observed_at=excluded.observed_at"""),
            changes,
        )
    mark(reason)


def dispatch(
    db: Session, now: datetime, sender: FeishuService, directory: DirectorySnapshot
) -> bool:
    item = (
        db.execute(
            text("""SELECT * FROM ops_notice_outbox WHERE status IN ('queued','retry')
        AND due_at<=:now ORDER BY due_at,id LIMIT 1 FOR UPDATE SKIP LOCKED"""),
            {"now": now},
        )
        .mappings()
        .first()
    )
    if item is None:
        return False
    ok = channels_ready([item["target"]], trial=item["rule_id"] is None) and bool(
        accounts(db, item["actor"], "notice-send" if item["rule_id"] else "notice-trial")
    )
    active = None
    if item["rule_id"]:
        active = (
            db.execute(text(CURRENT + " WHERE h.rule_id=:id"), {"id": item["rule_id"]})
            .mappings()
            .first()
        )
        ok = bool(
            ok
            and active
            and active["status"] == "运行中"
            and active["version"] == item["version"]
            and can_run(db, item["actor"], Spec.model_validate(active["spec"]))
        )
    attempts = item["attempts"]
    receipt = None
    if ok and item["rule_id"] and active:
        current_spec = Spec.model_validate(active["spec"])
        if current_spec.quiet and not 8 <= now.astimezone(LOCAL).hour < 22:
            ok = False
    rebuilt = rebuild(db, item, active, now) if ok else None
    ok = bool(rebuilt)
    item = dict(item, body=rebuilt)
    reason = "RULE_OR_TARGET_CHANGED" if not ok else None
    if ok:
        try:
            if not valid_targets(db, [item["target"]], directory):
                reason = "NOTICE_TARGET_DENIED"
        except live_targets.FeishuTargetsError:
            reason = "FEISHU_DIRECTORY_READ_FAILED"
    if reason:
        status = "blocked"
    elif now - item["created_at"] > timedelta(minutes=30):
        status, reason = ("unknown" if attempts else "blocked"), "DELIVERY_EXPIRED"
    elif item["target"].startswith("webhook:"):
        status, reason = send_hook(db, item, now)
        if status != "blocked":
            attempts += 1
    else:
        attempts += 1
        try:
            receipt = sender.send_notice_text(
                chat_id=item["target"], message=item["body"], delivery_id=item["id"]
            )
            status = "sent"
        except (FeishuDeliveryError, TimeoutError) as exc:
            retryable = (
                isinstance(exc, TimeoutError)
                or exc.reason_code in {"network_error", "invalid_json", "missing_message_id"}
                or (exc.http_status or 0) >= 500
                or exc.http_status == 429
                or exc.provider_code in {99991400, 230020}
            )
            status = (
                "retry"
                if retryable and attempts < 3
                else ("unknown" if retryable or attempts > 1 else "failed")
            )
            reason = "FEISHU_RESPONSE_UNKNOWN" if retryable or attempts > 1 else "FEISHU_REJECTED"
    db.execute(
        text("""UPDATE ops_notice_outbox SET status=:status,
        body=CASE WHEN :status='retry' THEN body ELSE '[redacted]' END,
        title=CASE WHEN :status='retry' THEN title ELSE '系统通知' END,attempts=:n,reason=:reason,
        first_attempt_at=CASE WHEN :n>0 THEN coalesce(first_attempt_at,:now) END,
        receipt=:receipt,sent_at=CASE WHEN :status='sent' THEN :now END,
        due_at=:due WHERE id=:id"""),
        dict(
            id=item["id"],
            status=status,
            n=attempts,
            reason=reason,
            receipt=privacy.fingerprint(receipt)[:16] if receipt else None,
            now=now,
            due=now + timedelta(minutes=2**attempts),
        ),
    )
    return True


def run_studio_tick() -> None:
    auto = delivery_enabled(trial=False)
    if not auto and not delivery_enabled(trial=True):
        return
    factory = get_session_factory()
    with factory.begin() as db:
        if not db.scalar(text("SELECT to_regclass('ops_notice_heads') IS NOT NULL")):
            return
        ids = (
            db.scalars(text("SELECT rule_id FROM ops_notice_heads ORDER BY rule_id")).all()
            if auto
            else []
        )
    for rid in ids:
        try:
            with factory.begin() as db:
                quarantine.acquire_write_lock(db)
                quarantine.assert_writes_allowed(db)
                row = (
                    db.execute(
                        text(CURRENT + " WHERE h.rule_id=:id AND v.status='运行中'"), {"id": rid}
                    )
                    .mappings()
                    .first()
                )
                if row:
                    collect(db, dict(row), datetime.now(UTC))
        except quarantine.QuarantineError:
            return
        except Exception as exc:
            logger.error("notice_scan_failed rule=%s type=%s", rid, type(exc).__name__)
            with factory.begin() as db:
                quarantine.acquire_write_lock(db)
                quarantine.assert_writes_allowed(db)
                db.execute(
                    text("UPDATE ops_notice_heads SET error_code='SCAN_FAILED' WHERE rule_id=:id"),
                    {"id": rid},
                )
    sender = FeishuService.from_settings()
    directory = DirectorySnapshot(refresh=True)
    for _ in range(20):
        with factory.begin() as db:
            quarantine.acquire_write_lock(db)
            quarantine.assert_writes_allowed(db)
            if not dispatch(db, datetime.now(UTC), sender, directory):
                break
