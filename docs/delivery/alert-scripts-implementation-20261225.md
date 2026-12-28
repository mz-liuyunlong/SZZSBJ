# 告警脚本第一批（Celery Beat）实现记录

文中环境变量的 {项目前缀} 为占位符。实际全名请查 backend/app/modules/alert_scripts/ 下 tasks.py、recipients.py 和 smoke.py 中对应的变量后缀。

日期：2026-12-25　状态：本地实现，未部署、未执行迁移、未开启外发。

## 背景

「通知规则中心 V2」只能按单页单行字段比较，无法覆盖 3/5/7 天窗口聚合、跨日状态和归档/下架等状态。
本批把其中能用现有表直接算出的 8 条告警做成定时脚本，接在 Celery Beat。

## 已实现（8 条 / 5 个任务）

| 任务（beat key） | 覆盖规则 | 计划（UTC → 台北） | 判定要点 |
|---|---|---|---|
| `alert-scripts-sale-no-order` → `alert_scripts.sale_no_order` | SALE-01 / SALE-02 / SALE-03 | 每日 01:00 UTC = 09:00 | 取 `mart_daily_sales_item_day` 最新数据日，7/5/3 天 `order_count` 求和；7→5→3 互斥分桶。`mart_listing_management_current` 要求 WFS可售>0 或 非WFS可售>1（`wfs_available_quantity` / `available_quantity`，旧口径 `noOrderInventoryRule.ts:8-13`）、`listing_status` 在在线枚举、`listing_archive_states.is_archived=false`。按负责人 open_id 发个人消息；未匹配负责人跳过。 |
| `alert-scripts-sale-low-margin` → `alert_scripts.sale_low_margin` | SALE-04 | 周一/周四 01:45 UTC = 09:45 | 结束日 = 台北今天 −2（T-2），前 7 日起 `sum(gross_profit_amount)/sum(sales_amount)*100 < 8`（含亏损）；剔除 `lifecycle_status` 为测品期/清货期、`listing_archive_states.is_archived`。按负责人发。 |
| `alert-scripts-wfs-arrival` → `alert_scripts.wfs_arrival` | ARR-03 | 每日 01:20 UTC = 09:20 | 比较 `fact_walmart_listing_inventory_daily` 最新与上一快照：`wfs_available_quantity` 从 0/无前值 → >5。按负责人发。 |
| `alert-scripts-wfs-no-ads` → `alert_scripts.wfs_no_ads` | ARR-04 / ARR-05 | 每日 01:30 UTC = 09:30 | 以 `listing_wfs_first_stock.launch_date_cn` 为可售日；`fact_walmart_ad_item_sp_daily` 自可售日至数据日的 `ad_spend_amount`/`num_ads_shown` 都为 0 才提醒，`no_ads_days<=30` 为 ARR-04 每日提醒，`no_ads_days>=3 且 ad_row_count=0` 为 ARR-05 升级（`ops_alert_script_marks` 只升一次）。有广告即 resolved。 |
| `alert-scripts-prod-09` → `alert_scripts.prod_09` | PROD-09 | 周一/周四 01:50 UTC = 09:50 | `mart_listing_management_current`: `disabled_reason` 为空、`listing_status` 为 UNPUBLISHED 枚举、未归档、`lifecycle_status` 非测品期/打品期、WFS库存=0、无在途库存 → 清理归档提醒。 |

## 接线

- `backend/app/celery_app.py`: `TASK_IMPORTS` 加 `app.modules.alert_scripts.tasks`；`TASK_ROUTES["alert_scripts.*"]` → `notifications` 队列；`beat_schedule` 加 5 条（见上表）。
- `backend/app/modules/alert_scripts/pure.py`: 纯判定函数（可单测）。
- `backend/app/modules/alert_scripts/service.py`: 只读 SQL 与消息组。
- `backend/app/modules/alert_scripts/tasks.py`: 5 个 Celery 任务 + 每日运行记录 + 发送。
- `backend/alembic/versions/20261225_0132_alert_script_state.py`: 新增 `ops_alert_script_runs`（`rule_code, run_date` 主键，同日只跑一次；保存 summary）、`ops_alert_script_marks`（ARR-05 一次性升级标记）。

## 开关与边界

- 默认 **不对外发送**：必须 `{项目前缀}_ALERT_SCRIPTS_OUTBOUND_ENABLED=true` 且 `FeishuService.from_settings().enabled`（现有飞书应用凭据）；否则只算不发改算 dry-run（任务 summary 的 `dry_run` 是待发消息数）。
- 使用现有 `FeishuService.send_notice_text` 发应用机器人文本，目标为 `ops_lingxing_owner_user_mappings` + `app_users.feishu_open_id` 解析出的单人 open_id；一个 owner 多个 open_id 视为歧义跳过。
- 不依赖老系统；不读 old-system；不写 .env；不调外部 API（除已启用飞书发送）；不改表结构以外的数据库。
- 数据缺失（最新数据日不存在或 T-2 未到）返回 skipped，不把缺失当零。

## 本批未实现（8 条）

SALE-11（无运营日志数据源、D级/连续日志日/实质动作无字段）、WFSFEE-01（WFS费用异常检测未上线、无通知、无交互卡）、
ADS-04（SEM 表无 campaign_type；item_id 不在 DATA 白名单）、REPORT-01~05（无经营周报/月报、业绩报表模块）。
需要先补数据源或独立模块，不能靠本脚本乱猜。

## 已知不完整（待下一轮确认）

- SALE-04 的“已审批清货”语义尚未接 `clearance` 审批状态，当前只按 `lifecycle_status` 的 测品期/清货期 与归档剔。
- ARR-04/05 的“SKU标签为变体产品、listing异常除外”未实现（当前可读字段里没有稳定标签）。
- PROD-09 的 active 用 `disabled_reason` 为空近似；UNPUBLISHED 枚举来自 data_pages 的 normalize 口径。
- SALE-01/02/03 的“在售”用 `listing_status` 在线枚举过滤；“未匹配负责人”已跳过。

## 验证（本地）

- `python -m pytest tests/modules/alert_scripts/test_alert_scripts.py -q` → 10 passed
- `python -m pytest tests/core/test_celery_app.py -q -k "not task_modules_are_importable"` → 17 passed
  （全量该文件在 Windows 因第三方 `fcntl` module 不可用报错，属既有平台问题，和本次无关）
- `python -m ruff check app/modules/alert_scripts tests/modules/alert_scripts app/celery_app.py alembic/versions/20261225_0132_alert_script_state.py` → All checks passed
- `python -m ruff format --check ...` → 7 files already formatted
- 未连数据库、未跑 Alembic 迁移、未跑真实 Celery Beat/Worker、未发真实飞书消息。

## 测试发送（2026-12-25）

- 新增 `backend/app/modules/alert_scripts/smoke.py`：从环境变量
  `{项目前缀}_ALERT_SCRIPTS_TEST_WEBHOOK_URL` 读取飞书自定义机器人地址（不写文件、不进仓库），
  按 SALE-01 → SALE-02 → SALE-03 → SALE-04 → ARR-03 → ARR-04 → ARR-05 → PROD-09 的顺序，
  逐条发送带「【测试 · 规则号 …】」前缀的样例文本。
- 已用该环境变量把 8 条逐条发送到用户指定的飞书群机器人，8/8 返回 success；未把 URL 写入代码或文档。
- 本地库 evaluator 试跑（只读）：SALE-01/02/03 有 2 条 7 天候选但无 owner 映射跳过（本地底库无
  `dwd_lingxing_sku_product_info_current` 负责人数据）；SALE-04 为 NO_T2_SALES_DATA；ARR-03
  为 NO_INVENTORY_SNAPSHOT；ARR-04/05 为 NO_AD_DATA；PROD-09 有 15 条候选但无 owner 映射。
  说明本地库只有 2026-12-16 的小样本，其余需正式环境数据才能跑出命中。

## 接收对象修正（按用户原表）

上一轮 smoke 把 8 条样例都发到同一个测试 webhook，只是验证通道；不等于按表接收对象。
按原表，第一批已实现的 8 条中：

- `SALE-01/02/03` → 对应负责人（应用机器人私信，按行负责人）
- `SALE-04` → 对应运营负责人（应用机器人私信）
- `ARR-03`、`ARR-04` → 产品负责人（应用机器人私信）
- `ARR-05` → 升级接收人（配置，默认黄少如）——不再发给行负责人
- `PROD-09` → 两个管理群——不再发给行负责人

行负责人取自「产品管理」的负责人口径：`dwd_lingxing_sku_product_info_current.owner_uid /
owner_name` 按 `本地 SKU` 关联 → `ops_lingxing_owner_user_mappings` → `app_users.feishu_open_id`。
不再用 `mart_listing_management_current.owner_ref` 兜底。消息正文先按负责人汇总 SKU（店面 / SKU
/ MSKU / 品名），并用飞书文本 @ 语法 `<at user_id="ou_...">姓名</at>`。

非负责人型接收人用环境变量 `{项目前缀}_ALERT_SCRIPTS_TARGETS_JSON`：
`{"PROD-09": ["oc_..."], "ARR-05": ["ou_..."]}`；ARR-05 未配置时按 `app_users` 里活跃且名为
「黄少如」的用户解析 `feishu_open_id`。未配置 PROD-09 的群 id 时 `broadcast_unconfigured`
会标出来，不静默地当成已发。

## 线上数据试跑（2026-12-25，测试群）

- 数据：本机可读的线上数据快照 `本地业务快照库`（业务日最新 2026-12-16；SALE-04 用 T-2 = 2026-12-16，
  试跑 as-of 用 2026-12-18）。未改库，只读。
- 按现逻辑命中并发送到用户测试群：**26 条告警正文 + 1 条抬头，27/27 success**。
- 计数：SALE-01/02/03：7天 233 + 5天 26 + 3天 49 = 308 个候选，40 个无负责人跳过 → 268 个、13 条负责人消息；
  SALE-04：48 个、8 条；ARR-03：3 个、2 条；ARR-04：41 个中 18 个无负责人 → 23 个、1 条；
  ARR-05：23 个中 4 个无负责人 → 19 个、1 条升级群通报；PROD-09：21 个中 3 个无负责人 → 18 个、1 条群通报。
- 方法：把每个 evaluator 的 `messages`（负责人私信正文，含 `<at user_id>姓名</at>` + SKU 分组）和
  `broadcasts`（群通报正文）原样逐条发到同一测试群。由于测试群不是真实的「两个管理群」，
  PROD-09/ARR-05 只做样式预览，正式目标仍需 `{项目前缀}_ALERT_SCRIPTS_TARGETS_JSON` 配。
- 为了在 `本地业务快照库` 这类旧快照里可验证：`_owner_open_ids` 在没有
  `ops_lingxing_owner_user_mappings` 表时回退为「产品管理 owner_name == app_users.display_name/feishu_name」；
  正式库有映射表时仍走映射表。`ops_alert_script_marks` 表缺时按无升级历史处理。
