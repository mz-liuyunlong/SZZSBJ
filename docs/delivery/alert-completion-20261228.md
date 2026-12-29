# 告警补全 · T3 实现交付（2026-12-28）

- 任务：t3「告警补全：按合同实现可落地补全与缺口修复」
- 范围为告警补全合同 W-01 至 W-06。
- 集成基线为 197461bd。
- 分支为 fix/dec29-alerts。
- 边界：只改隔离 worktree；未部署、未写生产、未开外发、未改 .env；不新增迁移（复用 `ops_alert_script_runs` / `ops_alert_script_marks`）。

下文用环境变量后缀指代配置，完整变量名见 recipients.py、tasks.py 和 performance_broadcast.py。

## 1. 本轮落地的 6 个 W 项

| ID | 规则 | 改了什么 | 主要文件 |
|---|---|---|---:|
| W-01 | REPORT-03/04/05 | 新增 3 个 `alert_scripts.report_03/04/05` 定时任务 + 3 条 beat（UTC 01:05 = 台北 09:05）；读取 `mart_daily_sales_item_day` 按店铺/负责人汇总（复用 `performance_report._split/_totals` 的币种分段口径）；业绩群由 `ALERT_SCRIPTS_TARGETS_JSON["REPORT-03"]` 等配置，未配→`broadcast_unconfigured`；默认 outbound=false→dry_run；无数据 skipped=NO_DATA | `backend/app/modules/alert_scripts/performance_broadcast.py`（新）、`tasks.py`、`backend/app/celery_app.py`、`tests/modules/alert_scripts/test_report_broadcast.py`（新） |
| W-02 | SALE-04 | 低毛利候选构建增加「已审批清货」排除：`biz_clearance_applications.status IN ('running','done')` → `stats['clearance_skipped']`；表不存在不崩（`to_regclass` guard） | `service.py::evaluate_sale_low_margin` / `_clearance_excluded_keys` |
| W-03 | ARR-04/05 | 候选增加 `product_tags_json` 含 `变体产品` → `variant_skipped`、`listing_status='SYSTEM PROBLEM'` → `listing_abnormal_skipped`；`product_tags_match_status != 'matched'` 仅 `tag_unmatched` 计数不删 | `pure.py`（`product_tag_labels`/`is_variant_product`/`is_listing_abnormal`）、`service.py::evaluate_wfs_no_ads` |
| W-04 | ARR-03 | 库存同步成功并 `commit()` 后触发 `wfs_arrival.delay(snapshot_date=...)`；ARR-03 的 claim key 改用 snapshot_date（`run_date`），同一天新快照可再触发、同快照不重复；保留每日 09:20 beat 兜底（也按最新 snapshot_date key） | `data_pages_real_sync.py`（`notify_listing_inventory_synced` + 2 个 execute）、`data_pages_business_rules.py`、`execution.py`、`tasks.py::notify_listing_snapshot_committed`/`wfs_arrival` |
| W-05 | SALE-01/02/03 | `recipients.extra_targets_for_rule('SALE-01/02/03')` 读同一 `ALERT_SCRIPTS_TARGETS_JSON["SALE-01/02/03"]`；`_deliver` 给每个额外群/人 1 条群版汇总（`Evaluation.extra_body`），owner 私信不变，`summary['extra_targets']`；不重复给 owner | `recipients.py`、`service.py::evaluate_sale_no_order`、`tasks.py::_deliver` |
| W-06 | PROD-09 | `FeishuService.send_group_interactive_card(chat_id, card, delivery_id)`（`receive_id_type=chat_id` + `msg_type=interactive` + uuid）；`tasks._deliver` 对 `code=='PROD-09'` 发纯展示卡片（无按钮、无回调） | `backend/app/modules/iam/feishu_service.py`、`tasks.py::_prod09_card` |

## 2. 详细行为与口径（对照 T2 §6）

### W-01 REPORT-03/04/05 播报

- 窗口：`report_window(code, today)`：
  - REPORT-03：`max(business_date_la) <= today` 的最近业务日（单日）。
  - REPORT-04：最近周五（含当日）结束的周六..周五 7 天；例：2026-12-28 → 2026-12-19..2026-12-25。
  - REPORT-05：上一自然月；例：2026-12-28 → 2026-11-01..2026-11-30；2024-03-01 → 2024-02-01..2024-02-29。
- 候选：`mart_daily_sales_item_day.business_date_la BETWEEN start AND end`。读取 `store_id/store_name/owner_ref/sales_amount/gross_profit_amount/*_currency_code/cost_status/ad_spend_amount/sem_ad_spend_amount`。
- 排除：`ALERT_SCRIPTS_EXCLUDED_STORES`（逗号分隔）；未设时默认旧系统名单 `CN2502-悦斯电子(陈文胜）`；过滤在汇总前。
- 口径：`performance_report._split(row, True)` 的币种分段规则（sales/gross/ad currency 不同会拆段，不混加）；`_totals` 给出每段 rows/sales/order_profit/margin。`evaluate_performance_broadcast(session, code, now) -> Evaluation` 的 `broadcasts[code]` 文本含「合计：销售额/毛利/毛利率/行数 + 店铺 Top5 + 负责人 Top5」，`stats` 含 source_rows/excluded_rows/rows/currencies/stores/owners。
- 发送：`_deliver` 的 `evaluation.broadcasts` 循环 → `recipients.targets_for_rule(session, code)` → 无 target 记 `broadcast_unconfigured=["REPORT-03"]`（不静默当已发）；`ALERT_SCRIPTS_OUTBOUND_ENABLED=false`（默认）→ dry_run；`_claim/_save` 复用 `ops_alert_script_runs` 日去重（REPORT-03 用默认 run_date=当天上海日期）。
- 调度（默认建议，D-01 待负责人确认）：`alert-scripts-report-03` 每天 UTC 01:05 → 台北 09:05；`alert-scripts-report-04` 周一 UTC 01:05；`alert-scripts-report-05` 每月 1 日 UTC 01:05。queue 走既有 `alert_scripts.*` → `notifications` 路由。
- 无数据：`Evaluation(skipped="NO_DATA")`，无 message、无 broadcast_unconfigured。

### W-02 SALE-04 已审批清货

- 新增 `_clearance_excluded_keys(session)`：`to_regclass('biz_clearance_applications')` 不存在返回空集（snapshot 存在该表）；`SELECT source_account_ref,store_id,item_id FROM biz_clearance_applications WHERE status IN ('running','done')`。
- `evaluate_sale_low_margin` 的 candidate loop 在 lifecycle 排除之后、`is_low_margin` 之前命中即 `stats["clearance_skipped"] += 1; continue`；新增该 stats 初始为 0。
- 口径选择：工作集 = `biz_clearance_applications.status in ('running','done')`（T2 D-10 候选，与 `app_approval_requests.status='approved' and approval_type='clearance_request'` 在快照等价）；待负责人确认。
- 不得改 `biz_clearance_applications`（仅读）。

### W-03 ARR-04/05 变体/异常排除

- `evaluate_wfs_no_ads` SQL 增加 select `l.product_tags_json, l.listing_status, l.product_tags_match_status`，GROUP BY 顺延 9,10,11。
- candidate loop：`is_variant_product(product_tags_json)` → `stats["variant_skipped"] +=1; continue`；`is_listing_abnormal(listing_status)`（`SYSTEM PROBLEM`，T2 D-11 / `pmc-overview-decision.md:27`）→ `stats["listing_abnormal_skipped"] +=1; continue`；`product_tags_match_status != 'matched'` 仅 `stats["tag_unmatched"] +=1`，不删。两条件同一 candidate loop，同时作用于 ARR-04 remind 和 ARR-05 escalate。
- `product_tag_labels` 同时接受 JSONB 已解码 list 或 JSON 字符串；未知形状返回空集（不崩）。

### W-04 ARR-03 库存同步触发

- 触发路径（均在成功 commit 之后，未在 `_write_listings` 事务中调用）：
  1. `data_pages_real_sync.DataPagesRealSyncRunner.execute()` 的 `self.session.commit()` 之后 → `notify_listing_inventory_synced(self.session, self.summary.listing_rows)`。
  2. `data_pages_business_rules.DataPagesRealSyncRunner.execute()`（生产 data-pages 路径，继承同一个基类但没有 `super().execute()`）同位置。
  3. `execution.SyncRunExecutionService._execute_listing_management_run()` 的 `runner.session.commit()` 之后 → 同上（listing refresh 路径）。
- `notify_listing_inventory_synced` 只在 `listing_rows>0` 时走；懒 import 并调 `tasks.notify_listing_snapshot_committed(session)`；任何异常只 warning 不改写同步成功（best-effort）。
- `notify_listing_snapshot_committed(session)`：`SELECT max(snapshot_date_la) FROM fact_walmart_listing_inventory_daily` → `wfs_arrival.delay(snapshot_date=iso)`。
- **选择的 design**：把 ARR-03 的 claim key 从「上海当天日期」改为 **snapshot_date**（写 `ops_alert_script_runs.run_date = snapshot_date`）：`wfs_arrival(self, retry_day=None, snapshot_date=None)` 把 `claim_date=snapshot_date` 传给 `_run`；`_run` 对 ARR-03 无 explicit 时读 `max(snapshot_date_la)` 作为 run_date；同一天多个新快照→不同 snapshot_date 各自可评估；同 snapshot_date 再跑→`_claim` 返回 None→`already_ran`；每日 09:20 的 beat 仍保留（用同一 snapshot_date key，若当日同步已触发则 already_ran）。
- 事务失败：commit 抛异常时 `except` 回滚退出，不会走 notify（结构见 `test_listing_sync_notify_happens_after_commit_in_all_real_sync_paths`）。

### W-05 SALE-01/02/03 可配置额外群/人

- `recipients.extra_targets_for_rule(rule_code)`：只对 `SALE-01/02/03` 返回 `configured_targets(rule_code)`（同 env、同 oc_/ou_ 前缀过滤）。
- `service.evaluate_sale_no_order` 生成 `Evaluation.extra_body`（`【不出单产品通报】数据日 … （群版汇总，共 N 个）` + 全候选逐行；含未匹配负责人的 candidate，和 owner DM 用的 `_group_messages` 互不影响）。
- `tasks._deliver`：在 broadcasts 处理之后，若 `extra_targets and extra_body`，对 `dict.fromkeys(extra_targets)` 中每个 target（若已是 message.target 则跳过防重复）append 1 条 `AlertMessage(..., object_key=f"{rule}:extra", body=extra_body)`；`summary["extra_targets"]=len(extra_targets)`（`_run` initial summary 也带 0）。
- 未配置 → `extra_targets_for_rule` 空 → 不增 message、不报错，原有 owner 私信（12 条）不变。

### W-06 PROD-09 交互卡片

- 新 public method：`FeishuService.send_group_interactive_card(*, chat_id, card, delivery_id) -> str`；要求 enabled、`chat_id` 以 `oc_` 起且匹配 `^oc_[0-9a-zA-Z_-]{8,128}$`（否则 `FeishuDeliveryError("invalid_chat_id")`），POST `/open-apis/im/v1/messages?receive_id_type=chat_id`，payload `receive_id=chat_id, msg_type='interactive', content=json.dumps(card), uuid=str(delivery_id)`；成功返回 message_id。无按钮、无 callback。
- `tasks._deliver`：`code == "PROD-09"` 时改调 `sender.send_group_interactive_card(chat_id=target, card=_prod09_card(body), delivery_id=delivery_id)`，其余规则完全仍 `send_notice_text`。`_prod09_card(body)` = 宽屏、橙色 header `【下架待归档清理提醒】`、elements 一个 lark_md div（body）。无 target 仍 `broadcast_unconfigured=["PROD-09"]`。

## 3. 未做（如实 blocker，不伪造）

- SALE-11、WFSFEE-01、ADS-04、REPORT-01、REPORT-02：按 T2 B-01..B-05/D-xx 仍阻塞，**本轮不实现**（见 T2 报告 §5/§7）。
- B-06（生产外发/目标/owner map）未改；`ALERT_SCRIPTS_OUTBOUND_ENABLED` 仍默认 false。
- 未做按钮/卡片回调（无 callback 端点）；未做新增 alembic 迁移（复用 0132 两张表，当前链上 `20261225_0132_alert_script_state` 不是 head；未执行迁移）。

## 4. 验证

隔离环境下运行告警、Celery 调度和飞书发送保护测试，215 项通过。未验证真实外发。回滚时撤回本 PR 并保留已有运行记录。

## 5. 文件清单（本轮新增/修改）

- 新：`backend/app/modules/alert_scripts/performance_broadcast.py`
- 新：`backend/tests/modules/alert_scripts/test_report_broadcast.py`
- 新：`backend/tests/modules/alert_scripts/test_alert_completion_gaps.py`
- 改：`backend/app/modules/alert_scripts/service.py`、`pure.py`、`recipients.py`、`tasks.py`
- 改：`backend/app/celery_app.py`
- 改：`backend/app/modules/iam/feishu_service.py`
- 改：`backend/app/modules/integration_sync/data_pages_real_sync.py`、`data_pages_business_rules.py`、`execution.py`
- 改：`backend/tests/modules/alert_scripts/test_alert_delivery_retry.py`
- 本文档
