# 告警脚本 · 详细交接（2026-12-25）

文中环境变量的 {项目前缀} 为占位符。实际全名请查 backend/app/modules/alert_scripts/ 下 tasks.py、recipients.py 和 smoke.py 中对应的变量后缀。

交接对象：接手“16 条告警（原表）→ 现有系统能配的部分分析 → 告警脚本第一批 → 未实现规划 → 交互预览”的同事。
截至时间：2026-12-25 15:30 (Asia/Shanghai)。**未部署、未跑迁移、未开启自动外发。**

## 0. 一句话状态

1. 原表 16 条 × 现有可配置能力做了分析：**0 条能 100% 用通知规则中心原样配出来**（5 条近似、11 条不能）。
2. 已实现**第一批 5 个 Celery Beat 任务 / 8 条规则**（SALE-01/02/03/04、ARR-03/04/05、PROD-09），代码+单测+线上快照试跑完成。
3. 其余 8 条出了可行性规划：**立即可做 REPORT-03~05；SALE-11、WFSFEE-01 要补前置；ADS-04、REPORT-01/02 暂时做不了**。
4. 出了交互预览：个人私信、群通报、WFSFEE-01 飞书交互卡草案（HTML 可点）。
5. 没有部署，没有执行 Alembic 0132，没有打开自动外发；只在测试群发过**手工试跑**消息。

## 1. 用户原表怎么理解

用户给了一张 16 条规则表，列：规则编号 / 业务分类 / 推送规则名称 / 触发条件与阈值 / 排除或静默规则 /
运行时点 / 接收对象 / 发送方式 / 消息后动作写回 / 是否保留 / **是否调整规则** / 通知方式 / 现有规则能否配置。
本次所有“条件”都按「是否调整规则」那一列（调整后的口径）做，不按原触发条件。
原表里：SALE-01/02/03、SALE-04、SALE-11、PROD-09、WFSFEE-01、ARR-03、ARR-04、ARR-05、ADS-04、REPORT-01~05。

## 2. 已完成的交付物（按时间顺序）

### 2.1 ① 现有系统覆盖分析

文件：`exports/notification-alert-rule-coverage-analysis-20261225.md`

- 现有唯一真正可配置告警入口是「设置 → 业务配置 → 通知规则」（通知规则中心 V2，`/api/business-rules/notification-studio`），
  「数据中心 → 预警中心」只有导航项无路由（`routes.tsx:255-257` 落 ComingSoon）。
- 能力边界：12 个数据源、159 字段；条件 1~12 条（全部/任一），数值 5 种比较 + 枚举 属于/不属于；
  不能公式/聚合/跨页；发送只有 立即 / 每日定时 HH:MM / 每小时汇总；无周几；`owner` 动态收件人只有 `pmc_purchase_board` 有；
  文本消息，无交互卡/写回；`maxAge` 1~10080 分钟。
- 结论：16 条无 1 条能 100% 直接配置。近似 5 条（SALE-01/02/03/04、ARR-03），其余 11 条不能。
  具体逐条判断在文件“三、逐条对照”表；可回填「现有规则能否配置」列的一句话在“五”。

### 2.2 ② 第一批 alert_scripts 实现（核心代码）

目录 `backend/app/modules/alert_scripts/`（全部新文件）：

| 文件 | 内容 |
|---|---|
| `pure.py` | 纯函数：`classify_no_order`（7>5>3 互斥）、`weighted_margin_pct` / `is_low_margin`、`is_wfs_first_available`、`evaluate_no_ads`。无 I/O，可单测。 |
| `service.py` | 只读 SQL evaluator + 消息组装：`evaluate_sale_no_order`(227) / `evaluate_sale_low_margin`(309) / `evaluate_wfs_arrival`(385) / `evaluate_wfs_no_ads`(448) / `evaluate_prod_09`(558)；`_group_messages`/`_owner_grouped_broadcast` 负责按负责人分块并插入 `<at user_id="ou_...">姓名</at>`。 |
| `tasks.py` | 5 个 Celery task + `_claim`（`ops_alert_script_runs` 同日只跑一次）、`_finish`、`_deliver`（默认 dry-run；`{项目前缀}_ALERT_SCRIPTS_OUTBOUND_ENABLED=true` 才发） |
| `recipients.py` | `{项目前缀}_ALERT_SCRIPTS_TARGETS_JSON` 解析（PROD-09 两个管理群 / ARR-05 升级接收人）；ARR-05 未配时从 `app_users` 里按 `display_name/username/feishu_name='黄少如'` 解析 `feishu_open_id` |
| `smoke.py` | 手工测试发送：读 `{项目前缀}_ALERT_SCRIPTS_TEST_WEBHOOK_URL`，按 8 条规则发带`【测试 · 规则号】`的样例；URL 只读 env 不写盘 |

`backend/app/celery_app.py` 的 3 处接线（这是唯一改的 tracked 代码文件）：
- `TASK_IMPORTS` (line 41) 加 `app.modules.alert_scripts.tasks`
- `TASK_ROUTES` (line 58) 加 `alert_scripts.*` → `notifications` 队列
- `beat_schedule` (line 179-200) 加 5 条（下条）

**Beat 表**（Celery 配置 timezone=UTC；UTC+8 → 台北）：

| beat key | task | schedule (UTC) | 台北 | 覆盖 |
|---|---|---|---|---:|
| `alert-scripts-sale-no-order` | `alert_scripts.sale_no_order` | `crontab(hour=1,minute=0)` | 每日 09:00 | SALE-01/02/03 |
| `alert-scripts-sale-low-margin` | `alert_scripts.sale_low_margin` | `crontab(hour=1,minute=45,day_of_week="1,4")` | 周一/周四 09:45 | SALE-04 |
| `alert-scripts-wfs-arrival` | `alert_scripts.wfs_arrival` | `crontab(hour=1,minute=20)` | 每日 09:20 | ARR-03 |
| `alert-scripts-wfs-no-ads` | `alert_scripts.wfs_no_ads` | `crontab(hour=1,minute=30)` | 每日 09:30 | ARR-04/05 |
| `alert-scripts-prod-09` | `alert_scripts.prod_09` | `crontab(hour=1,minute=50,day_of_week="1,4")` | 周一/周四 09:50 | PROD-09 |

**5 个 task 的判定（按调整后口径）**
- `sale_no_order`：取 `mart_daily_sales_item_day` 最新 `business_date_la`（=data_date，start7=data-6 / start5=data-4 / start3=data-2），按 `(account,store,item)` 求 `order_count` 3 个窗口；`classify_no_order` 返回 7→5→3 互斥。
  过滤：`listing_archive_states.is_archived` 排除（1694）；`listing_status` 非在线枚举（92）；`wfs_available_quantity>0 or available_quantity>1`（注意：`available_quantity` 是旧口径的“非WFS可售”，旧 `noOrderInventoryRule.ts:8-13` 有写）；
  按 `dwd_lingxing_sku_product_info_current.owner_uid/owner_name` 匹配本地 SKU 找负责人（不是用 `mart_listing_management_current.owner_ref`）。未匹配负责人跳过（40 个）。
  消息：按负责人一条，「负责人：<at user_id=ou_...>名字</at>（共 N 个）」+ 每行 `[近7天没出单/近5天没出单/近3天没出单] 店铺 / SKU / MSKU / 品名（WFS x，非WFS y）`。
- `sale_low_margin`：data_date = 台北今天−2（T-2），7 天窗口 `sum(gross_profit_amount)/sum(sales_amount)*100 < 8`（含亏损）。排除 `is_archived`、`lifecycle_status in (测品期,清货期)`。按负责人消息，「毛利率 x%（销售额 y）」。
- `wfs_arrival`：`fact_walmart_listing_inventory_daily` 最新快照 c 与前一快照 p：`c.wfs_available_quantity>5` 且 (`p` 无值或 p=0)（`is_wfs_first_available`）；按负责人。
- `wfs_no_ads`：以 `listing_wfs_first_stock.launch_date_cn` 为可售日，`fact_walmart_ad_item_sp_daily` 自可售日至 `data_through=max(business_date_la)`：`ad_spend_amount` 或 `num_ads_shown` 任一 >0 为 resolved；
  `no_ads_days<=30`→ARR-04 每日提醒（按负责人私信）；`no_ads_days>=3 且 ad_row_count==0 且 ops_alert_script_marks 未升级`→ARR-05 广播（`broadcasts['ARR-05']`）。
- `prod_09`：`mart_listing_management_current`：`disabled_reason` 空（active 近似）、`listing_status` ∈ UNPUBLISHED 枚举（离线/下线/未上架/UNPUBLISHED/unpublished/OFFLINE/offline）、未归档、`lifecycle_status` 非测品期/打品期、`wfs_available_quantity=0`、`inbound_quantity=0` → 群广播 `broadcasts['PROD-09']`（按负责人分块 @）。

**数据状态与去重（新表，迁移 `backend/alembic/versions/20261225_0132_alert_script_state.py`，rev=`20261225_0132_alert_script_state`，down_revision=`20261222_0131_wfs_ref`，当前 alembic head）**：
- `ops_alert_script_runs(rule_code varchar32, run_date date PK, status, summary jsonb, started_at, finished_at)`：`_claim` 同一 rule+date 只跑一次。
- `ops_alert_script_marks(rule_code, object_key PK, marked_on, created_at)`：ARR-05 已升级一次标记（只在 OUTBOUND_ENABLED=true 时写，dry-run 不写）。
- **迁移未执行**；`alembic heads` 已验证唯一 head 为 `20261225_0132_alert_script_state`。

**环境变量**
- `{项目前缀}_ALERT_SCRIPTS_OUTBOUND_ENABLED`（默认 unset/false，fail-closed；只有 =true + `FeishuService.from_settings().enabled` 才真发；否则返回 dry-run 计数）。
- `{项目前缀}_ALERT_SCRIPTS_TARGETS_JSON`：`{"PROD-09":["oc_...","oc_..."],"ARR-05":["ou_..."]}`。非负责人型接收人（PROD-09 两个管理群；ARR-05 升级接收人）；ARR-05 未配时会用 app_users 黄少如。
- `{项目前缀}_ALERT_SCRIPTS_TEST_WEBHOOK_URL`：手工 smoke/试跑专用飞书自定义机器人 webhook；不进库不写文档。
- 已写入 `backend/.env.example`（3 项均空/ false）；**没有改 `.env` / `.env.prod`**。

**已修正的接收对象（重要，别回退）**
- 原表不是“全发群”：SALE-01/02/03 对应负责人（私信）、SALE-04 对应运营负责人（私信）、ARR-03/04 产品负责人（私信）、ARR-05 升级接收人（配置，默认黄少如）、PROD-09 两个管理群。
- 上一版把 PROD-09 也发负责人、ARR-05 也发负责人是错的，已改成 `broadcasts`（群/配置）并用 `_owner_grouped_broadcast`。
- owner 口径：`dwd_lingxing_sku_product_info_current.owner_uid/owner_name`（产品管理）→ `ops_lingxing_owner_user_mappings` → `app_users.feishu_open_id`（只且仅当唯一 active）。不能退回用 `mart_listing_management_current.owner_ref`。
- 旧快照没 `ops_lingxing_owner_user_mappings` 时 `_owner_open_ids` 有 fallback：`owner_name == app_users.display_name/feishu_name`（用在 本地业务快照库）；正式库有映射表走原路。
- 消息 @ 语法：飞书 text content `<at user_id="ou_xxx">张三</at>`（user_id 可 open_id）；代码见 `_group_messages`。

### 2.3 ③ 测试 & 试跑（实际做过）

单测 `backend/tests/modules/alert_scripts/test_alert_scripts.py`：**10 passed**（包含 pure 判定、beat key、recipients JSON、@ mention/SKU、smoke 样例）。
- `pytest tests/modules/alert_scripts/test_alert_scripts.py tests/core/test_celery_app.py -q -k "not task_modules_are_importable"` → 27 passed, 1 deselected。
- `pytest tests/core/test_celery_app.py -q` 的 `test_task_modules_are_importable` 在 Windows 失败：`app/integrations/walmart/scan_recovery.py:5 import fcntl`（**既有环境问题，与本次无关**）；其余 17 通过。
- `ruff check` / `ruff format --check` 通过；`python -m compileall` exit 0；`alembic heads` 唯一。

**测试消息（用户给的测试群 webhook）**
- 第一轮 smoke：`python -m app.modules.alert_scripts.smoke` 用 `{项目前缀}_ALERT_SCRIPTS_TEST_WEBHOOK_URL` 发 8 条 `【测试 · 规则号】`样例 + 1 条完成，9/9 success。
- 第二轮“线上快照匹配”：用 `本地业务快照库`（最新 business_date 12-16；SALE-04 as-of 用 12-18 让 today-2=12-16），5 个 evaluator 实际命中，发 **26 条告警正文 + 1 条抬头，27/27 success**：
  - SALE-01/02/03：bucket7=233, bucket5=26, bucket3=49 = 308 候选；owner 未匹配 40 → 268 个、13 条负责人私信。
  - SALE-04：48 个、8 条私信（rows98 − archived7 − lifecycle43）。
  - ARR-03：3 个、2 条私信。
  - ARR-04：remind41，owner_unmatched18 → 23 个、1 条私信。
  - ARR-05：escalate23，owner_unmatched4 →19 个、1 条升级广播。
  - PROD-09：rows21，owner_unmatched3 →18 个、1 条群广播。
- 说明：线上 `15432` 只读隧道连接超时（tried `.env.prod`, host 127.0.0.1:15432，connect timeout）；所以“线上数据”用的是本机 `本地业务快照库` 全量快照；`本地开发库` 小样本(312 daily)只有零星。**没有连生产库、没有写任何数据库。**
- 试跑代码在临时命令里直接调用 evaluator + `smoke.post_text`（未写成正式脚本，复现可照报告）。“{项目前缀}_ALERT_SCRIPTS_TEST_WEBHOOK_URL”的 URL 不进任何文件/文档（在会话/进程 env）。

### 2.4 ④ 未实现 8 条 feasibility 报告

文件：`docs/delivery/unimplemented-alert-scripts-feasibility-20261225.md`（逐条证据+规划）

| 档位 | 规则 | 关键 |
|---|---|---:|
| 立即可做 | REPORT-03/04/05 | `mart_daily_sales_item_day` 66,135 行，最新日 139 全 owner 有值；可 sales_amount/gross_profit_amount by store/owner 汇总；0.5~1人日；等确认时间/业绩群/测试店 |
| 补前置 | SALE-11 | D级+WFS>0+非归档+非测品/清货/断货 → 52 candidate；但 `ops_manual_operation_logs`/`ops_system_operation_events` 快照无表、dev 0 行，不能算连续5个有日志日。最新评估快照 D70 vs mart product_grade D58 不一致。 |
| 补前置 | WFSFEE-01 | fact_wfs_fee_actual 102,770 行、9店794MSKU；`dws_product_management_pricing_current` 0、wfs 范围 verified 20/58、无 case/evidence 表/交互卡；3~5人日 |
| 暂时不能 | ADS-04 | 无 ods_walmart_sem_performance_daily；`WalmartSemPerformanceDaily.item_id` NOT NULL + ^[0-9]+$ 装不了空 item_id；无 manual map |
| 暂时不能 | REPORT-01/02 | 无经营周报/月报模块/报告数据，等周报板块 |

### 2.5 ⑤ 交互预览（用户让“想做什样，有交互吗”时做的）

`exports/alert-interaction-preview.html`（4 tab：①负责人私信 ②群通报 ③WFS 费用异常交互卡 ④交互/写回规则；③的按钮可点一点），及截图：
- `exports/alert-interaction-preview.png`（私信）
- `exports/alert-interaction-preview-group.png`（群通报）
- `exports/alert-interaction-preview-wfs-card.png`（WFS 交互卡）

内容：WFSFEE-01 飞书交互卡草案（店铺/MSKU/实际单件费率/人工WFS配送费/单件差异/预估多收/影响件数/最新结算日；按钮「跟进」「无需跟进」(选原因)「查看证据」→ 状态 跟进中/已关闭，落 `ops_alert_script_actions(rule_code,object_key,action,actor,reason,created_at)` 建议表）。**这是草案，不是已实现**。
仓库目前只有 `FeishuService._send_interactive_card` 的发送能力，**没有**飞书 `card.action` 回调端点/签名校验/幂等/审计；要做需另起 API 走 PRP。其它规则无交互（纯文本）；SALE-11 的告警/消警是系统状态，不是人点按钮。

## 3. 本次改动的文件（只列本线程产生/修改的，别动其他 pre-existing dirty）

新增：
- `backend/app/modules/alert_scripts/{__init__.py,pure.py,service.py,tasks.py,recipients.py,smoke.py}`
- `backend/tests/modules/alert_scripts/test_alert_scripts.py`
- `backend/alembic/versions/20261225_0132_alert_script_state.py`
- `docs/delivery/alert-scripts-implementation-20261225.md`（实现记录+测试+试跑）
- `docs/delivery/unimplemented-alert-scripts-feasibility-20261225.md`（未实现规划）
- `docs/delivery/alert-scripts-handoff-20261225.md`（本文件）
- `exports/notification-alert-rule-coverage-analysis-20261225.md`（第一轮覆盖分析）
- `exports/alert-interaction-preview.html`、`exports/alert-interaction-preview{,-group,-wfs-card}.png`

修改（只是追加小段，其余原有改动属之前任务）：
- `backend/app/celery_app.py`: 41/58/179-200 三处
- `backend/.env.example`: 末尾 3 个 env 名
- `docs/BACKEND_MODULE_CATALOG.md`: 末尾追加 Alert Scripts 条目

**重要：工作区本来就有很多 dirty/untracked（notification-studio字段覆盖、四组覆盖、pmc_wfs、frontend 等，上十项），不要回滚/覆盖它们；本线程没 commit。**

## 4. 验证命令（可复跑）

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest tests/modules/alert_scripts/test_alert_scripts.py -q
# 10 passed
.\.venv\Scripts\python.exe -m pytest tests/core/test_celery_app.py -q -k "not task_modules_are_importable"
# 17 passed
.\.venv\Scripts\python.exe -m ruff check app\modules\alert_scripts tests\modules\alert_scripts app\celery_app.py alembic\versions\20261225_0132_alert_script_state.py
.\.venv\Scripts\python.exe -m ruff format --check ...
.\.venv\Scripts\python.exe -m alembic -c alembic.ini heads
# 20261225_0132_alert_script_state (head)
```
浏览器看预览：打开 `exports/alert-interaction-preview.html`（file 直接打开）；截图已生成。
测试发送：`set {项目前缀}_ALERT_SCRIPTS_TEST_WEBHOOK_URL=...;  python -m app.modules.alert_scripts.smoke`（会真发，不要对生产群乱试）。

## 5. 风险 / 未验证 / 待拍板

- 未部署：没改线上、没跑 Alembic 0132、没打开 `{项目前缀}_ALERT_SCRIPTS_OUTBOUND_ENABLED`；现在 Beat 里这些 task 只在部署后出现，且 outbound off 只会 dry-run。
- 上线顺序：先审代码+迁移 0132 → 跑 alembic → 配 env `TARGETS_JSON` / outbound → 重启 beat/worker → 观察。需 owner 单独批准。
- `{项目前缀}_ALERT_SCRIPTS_TARGETS_JSON` 还没值：PROD-09 两个管理群 chat_id 需用户给；ARR-05 未配会 fallback 黄少如（app_users 可解析）。测试只用测试群 webhook。
- 已知口径缺口（第一版）：SALE-04 “已审批清货”没接清货审批状态（只按 lifecycle_status 测品期/清货期+归档）；ARR-04/05 “变体产品/listing异常除外”没做；PROD-09 active 用 disabled_reason 空近似、UNPUBLISHED 枚举是 normalize 口径；SALE-01/02/03 在售用 listing_status 在线枚举近似。
- 差异：`biz_listing_evaluation_snapshots` 最新 D=70 vs `mart_listing_management_current.product_grade` D=58 不一致，SALE-11 时要定。
- 线上数据口径：用了 `本地业务快照库` 快照（最新 12-16），没有与真实生产直连（15432 timeout）。它可能是旧快照，正式验收需生产授权。`本地开发库` dev 库只有 312 daily 行。
- `test_task_modules_are_importable` 的 Windows fcntl failure 是既有（不在本次改）。
- 安全：webhook URL 只在会话与进程 env，不在仓库；**不要再把 URL 写入文档**。feishu发送是外部 API：实际发了 8+1 + 26+1 条到测试群（用户明确要求）。
- 未使用的 Skill：无。old-system 只读参考（noOrderNotify/lowProfitNotify/checkOpsInactionAlert/wfsArrivalRule/checkSemNamingCompliance/performanceSummaryReport/noOrderInventoryRule）未改。

## 6. 下一步（建议）

1. 推进第一批上线：owner 批 → `alembic upgrade` 到 0132 → 配 env → 部署 → 开 `{项目前缀}_ALERT_SCRIPTS_OUTBOUND_ENABLED` → 看 `ops_alert_script_runs.summary` / 第一次结果。
2. 老板拍板 `{项目前缀}_ALERT_SCRIPTS_TARGETS_JSON`（PROD-09 两群），并向用户确认 `{项目前缀}_ALERT_SCRIPTS_OUTBOUND_ENABLED`。
3. 下一批做 REPORT-03~05（见规划 report §一）；确认日报时间/业绩群/测试店。
4. 之后 SALE-11、WFSFEE-01 按规划补前置；ADS-04 REPORT-01/02 等待。
5. 交互卡（WFSFEE-01 按钮）没做：先看 `exports/alert-interaction-preview.html`；要做需新增飞书 card.action 回调 API。

## 7. 参考文档（本线程实际读过）

- `docs/api/notification-studio.md`（13/21/53-64）
- `backend/app/modules/notification_rules/studio_sources.py`（DATA 42-231、SCOPES 436-449、Spec 462-526）
- `backend/app/modules/notification_rules/studio_runtime.py`（due 184-193、scoped_source 252-279、owner 372-377）
- `docs/design/notification-cross-page-alert-proposal.md`（跨页不支持）
- `docs/api/wfs-fee-anomaly-auto-detection.md`（line3 状态 approved_for_implementation，未部署）
- 旧系统只读：`old-system/source/src/noOrderNotify.ts`、`lowProfitNotify.ts`、`checkOpsInactionAlert.ts`、`notifyRules/wfsArrivalRule.ts`、`checkSemNamingCompliance.ts`、`performanceSummaryReport.ts`、`notifyRules/noOrderInventoryRule.ts`
- `backend/app/modules/data_pages/models.py`、`backend/app/modules/sem_ads/models.py`（item_id 约束）
- 数据快照：`本地业务快照库`（main）、`本地开发库`（dev small）
