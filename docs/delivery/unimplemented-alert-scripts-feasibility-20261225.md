# 未实现 8 条告警 · 可行性规划报告

> 本文中的 `ALERT_SCRIPTS_*` 表示环境变量后缀。配置时请加上 `backend/app/modules/alert_scripts/tasks.py` 中 `ALERT_SCRIPTS_OUTBOUND_ENABLED` 前的完整项目变量前缀（含下划线）。

日期：2026-12-25
范围：原表 16 条中尚未实现脚本的 8 条：SALE-11、WFSFEE-01、ADS-04、REPORT-01~05
性质：只读分析（查代码/查本机可读的线上快照 `本地快照库`），本轮未改业务代码、未发消息。

## 一、结论（按能不能落地）

| 档位 | 规则 | 一句话结论 |
|---|---|---|
| **立即可做掉** | REPORT-03、REPORT-04、REPORT-05 | 数据齐、纯汇总，同一个 `业绩播报` 脚本做日/周/月三个 task；只差确认时间、群、测试店铺名单 |
| **有基础，补前置后可做** | SALE-11 | 候选池（D级、WFS>0、剔除测品/归档/清货/断货）能算：过滤后 52 个；但 **运营日志没有数据**，测不了“连续5个有日志日无实质动作” |
| **有基础，补前置后可做** | WFSFEE-01 | `fact_walmart_wfs_fee_actual` 有 102770 行实际费用，但标准费/可验证的 WFS 范围/异常案件表/交互卡都缺，属于中等偏大工程 |
| **暂时做不了** | ADS-04 | 线上快照没有 SEM 明细表；新表模型 `item_id` 非空且必须数字，根本装不下“item_id 为空”的 case；也无人工归属映射表 |
| **暂时做不了** | REPORT-01、REPORT-02 | 依赖的“经营周报/月报”模块和报告数据不存在（原表也写“周报板块出来后重新设定”） |

**总结：8 条里今天能独立开工并做掉的只有 REPORT-03~05 这 3 条；SALE-11、WFSFEE-01 要先补数据；ADS-04、REPORT-01/02 现在做不了。**

建议顺序：**REPORT-03~05 → SALE-11 → WFSFEE-01 → ADS-04 → REPORT-01/02**。

## 二、数据依据（`本地快照库`，最新业务日 2026-12-16）

- `mart_daily_sales_item_day`：66,135 行，2026-05-01 ~ 2026-12-16；最新日 139 行 `owner_ref` 全有值（139/139），有 `store_name`、`sales_amount`、`gross_profit_amount`。→ REPORT-03~05 可汇总。
- `biz_listing_evaluation_snapshots`：41,819 行；最新 cutoff 2026-12-14：A 310 / B 47 / C 30 / **D 70** / E 42 / 空 3435；`biz_listing_evaluation_runs` 最新 schedule 2026-12-16、status=partial。`mart_listing_management_current.product_grade` 的 D 是 58（与快照 D 70 不一致，口径要负责人确认看哪个）。
- SALE-11 过滤后：`product_grade='D'` 且 `wfs_available_quantity>0` 且未归档 52 个（再剔测品期/清货期/断货期仍 52）。
- `ops_manual_operation_logs`、`ops_system_operation_events`：`本地快照库` **没有这两张表**；`开发库`（dev 库）有表但 **0 行**。→ 没有任何“有日志行/实质动作”的可用数据。
- `fact_walmart_wfs_fee_actual`：102,770 行，2026-10-09～2026-11-27，9 个 store、794 个 MSKU；`gov_wfs_settlement_collections` 58 条只有 20 条 `verified/verified_wfs`；`dws_product_management_pricing_current` **0 行**；`mart_daily_sales_item_day.wfs_fee_actual_total_amount/wfs_fee_variance_amount/wfs_fee_variance_rate` **全 0 行有值**（`wfs_fee_expected_unit_amount` 65,223/66,135 有值）；`ops_wfs_fee_anomaly_cases`、`ops_wfs_fee_detection_evidence` 在线上快照不存在。
- `ods_walmart_sem_performance_daily`：`本地快照库` 不存在；dev `开发库` 有表 0 行。新模型 `WalmartSemPerformanceDaily.item_id` 是 `NOT NULL` + 正则 `^[0-9]+$`（models.py:93,104）→ 无法保存 item_id 为空的记录。
- `weekly/monthly/report`：两个库都没有任何经营报告/业绩报表相关表。

## 三、逐条怎么做（规划）

### REPORT-03 / 04 / 05 · 业绩日报 / 周报 / 月报播报 —— 建议下一批直接做

- 数据：`mart_daily_sales_item_day`（business_date_la、store_name、owner_ref、sales_amount、gross_profit_amount）。
- 口径：
  - REPORT-03 日报：取一个业务日，按店铺/负责人汇总 `sales_amount`、`gross_profit_amount`。
  - REPORT-04 周报：业务周 = 最近周五结束，上周六至周五（按执行日算 end=最近周五，start=end-6）。
  - REPORT-05 月报：上一个自然月（1日～月末）。
  - `排除指定测试店铺`：新增一个配置名单（如 `ALERT_SCRIPTS_EXCLUDED_STORES`，旧脚本是 `CN2502-...`）；无数据静默。
- 发送：业绩群（`ALERT_SCRIPTS_TARGETS_JSON` 配 "REPORT-03/04/05" 的群 id）；文本汇总，可按店铺/负责人在一条里给 Top、总数；需要“表格式卡片”的话再升级。
- 待负责人确认：①“日报入口时间待核”——建议每天 09:00~09:30 某个时间，需给定；②业绩群 chat id；③“销售/毛利”是否就用 sales_amount/gross_profit_amount；④测试店铺名单。
- 估：1 个共享汇总函数 + 3 个 task + 测试，约 0.5~1 人日。风险低，纯读、无新表。

### SALE-11 · 重点产品连续无动作 —— 先补“运营日志”数据

- 已具备：`biz_listing_evaluation_snapshots`（最新 D 70）或 `mart_listing_management_current.product_grade`（D 58）；`wfs_available_quantity`；`listing_archive_states.is_archived`；`lifecycle_status`（值含 测品期/打品期/清货期/断货期/已归档等）。过滤条件可落：D 级 + WFS>0 + 未归档 + 非测品/清货/断货 → 52 个候选。
- **做不了的部分**：`ops_manual_operation_logs` / `ops_system_operation_events` 线上快照不存在（dev 0 行）。没有「有日志行」的日志日，无法算「连续5个有日志行的日志日无实质动作」（旧口径：有行且 log_content 非空且不在无动作白名单 {今日无运营,今日无操作,无运营,无操作} 才算实质动作）。
- 补前置：先上线/填充运营日志数据（两个日志表）；确定 `product_grade` 用最新评估快照（12-14）还是 mart 的 58 个 D 的差异；确认D级、豁免测品期/新品期的完全口径。
- 之后：一个 daily 09:30 任务，状态表记 alert/resolve（“告警/消警”）；已告警未解除不重复，出现有实质动作日解除。估 2~3 人日（不含日志数据补齐）。
- 目前可先做的：纯 `candidate_preview`（列出 52 个）不产生告警；等日志数据到位再做完整触发。

### WFSFEE-01 · WFS 实收费率多收 —— 先补标准费/范围证据，属于中等偏大

- 已具备：`fact_walmart_wfs_fee_actual` 102,770 行，字段 `actual_fee_amount/sales_num/business_date_la/store_id/msku/...`（可算实际单件费率）；`gov_wfs_settlement_collections` 58 条（只有 20 条 `verified_wfs`，其余 unverified/partial/failed→不能作为可验证范围）。
- 缺：① `dws_product_management_pricing_current` 0 行（`wfs_fulfillment_fee_usd` 无标准费率；`mart_daily_sales_item_day` 的 `wfs_fee_expected_unit_amount` 有 65,223 行，但 actual/variance 0 行有值）；② 线上快照无 `ops_wfs_fee_anomaly_cases`、`ops_wfs_fee_detection_evidence`（仓库有 `approved_for_implementation` 的检测代码，未合并未部署）；③ 状态机（waiting/done/closed 不重开）、交互卡“跟进/无需跟进”及回调都不存在。
- 规划：先补标准费（产品管理定价）和 WFS 范围验证（`wfs_scope_status=verified_wfs`），跑 dry-run 检测；再建 evidence/case 表（迁移）；最后做首发通知+状态机；交互卡需新回调。估 3~5 人日，且要 Owner 批数据源/迁移/上线。**现在不建议直接用脚本硬算**。

### ADS-04 · SEM 命名不合规首报 —— 数据源要先改模型

- 线上快照无 `ods_walmart_sem_performance_daily`（dev 有表 0 行）；新模型 `WalmartSemPerformanceDaily.item_id` `NOT NULL` + `~ '^[0-9]+$'` → 根本不能存“item_id 为空”的 campaign；无 `dim_sem_campaign_item` 的 manual 归属映射表。
- 要做需：补 SEM 每日性能数据、允许 `item_id` 为空（改模型/迁移）、建人工归属映射（manual）、定义“最新数据日 campaign_type=sem”、08:00–22:00 扫描窗口、SEM 运营群。估 1~2 人日后 + 数据源。
- 目前不能做。旧 `checkSemNamingCompliance.ts` 依赖的 `fact_ads_product_daily` / `dim_sem_campaign_item` 新系统没有对应。

### REPORT-01 / REPORT-02 · 经营周报 / 月报发送 —— 等“经营周报板块”

- 需要 “近24小时最新成功且未推送的 weekly/monthly 报告” + 群发整体摘要 + 负责人私信个人摘要 + `notify_json`；两个库均无任何报告/周报/月报表，也没有报告生成模块。原表也写“需要周报板块出来后重新设定”。
- 结论：现在不做。等经营周报/月报模块上线后，按它的成功报告与 notify_json 接入一个发送 task 即可（可参考 REPORT-03~05 的 send 框架）。

## 四、优先排期（建议）

| 顺序 | 内容 | 前置 | 预估 |
|---|---|---|---:|
| 1 | REPORT-03 / 04 / 05 业绩播报 | 确认时间、业绩群、测试店铺名单 | 0.5~1 人日 |
| 2 | SALE-11 候选池 +（等日志数据后）连续5日志日 | 该日志数据上线并有人填 | 2~3 人日 |
| 3 | WFSFEE-01 实收费率多收 | 标准费、WFS 范围验证、检测/案件表 | 3~5 人日 |
| 4 | ADS-04 SEM 命名不合规 | SEM 数据源 + 允许空 item_id + 人工映射 | 1~2 人日 |
| 5 | REPORT-01 / 02 经营周报/月报 | 等经营周报/月报模块 | 待定 |

## 五、待负责人拍板

1. REPORT-03~05 的“日报入口时间”具体几点；业绩群 chat_id；要排除的测试店铺名单。
2. `product_grade` 用最新 `biz_listing_evaluation_snapshots`（D 70）还是 `mart_listing_management_current.product_grade`（D 58）——两者不一致。
3. SALE-11 的日志数据何时上线/是否先做候选池 preview。
4. WFSFEE-01 是否立项做检测链路（含迁移、标准费、WFS 范围确认）。
