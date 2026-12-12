# 运行手册：WFS 费用报表自动拉取（WF-1）

接口与规则：`docs/api/finance-wfs-fees.md`「自动拉取」。所有生产操作由部署AI 按已批准票据执行，发布由刘云龙做。
任何一步调沃尔玛（下单、补拉）都要 Rocky 书面批准；429 不重试；不改通道配置。

## 1. 上线前

1. 发布 WF-1（含迁移 0119）。迁移只加列、改一条白名单约束，不写数据。
2. **查 Celery 池**：integration 队列的 worker 必须是 prefork，`time_limit` 才能硬杀卡住的一步
   （票 `20261212_sp-wf1-check_v1`，12-12 查：integration 队列 worker 未指定 --pool，即默认 prefork，并发 1，和 media、operation-logs 共用；任务中心执行队列 integration-sync 另一 worker，并发 1）。
   不是 prefork 时只有 `soft_time_limit` 生效（抛异常收尾），硬杀不可依赖，先停下交导师定。
3. 一轮投几步：任务中心这条配置的 `batch_size`，默认 1（并发 1 的一半取 1），最多 8。下载每轮最多 1 步。worker 加并发后再调。

## 2. 登记（全关）

```
WALMART_WFS_FEE_BOOTSTRAP_AUTHORIZED=true python scripts/bootstrap_walmart_wfs_fee_governance.py
```

期望输出：`interface_status=created|updated|unchanged`、`config_enabled=false schedule_enabled=false`。
线上若还留着 PR 2 时登记的同名接口，脚本把 handler 改成 `walmart.wfs_fee_reports.v2`，已有配置不覆盖——
**打开前先核对这条配置是关着的**。

## 3. 试跑一家店（Rocky 批准后）

1. 任务中心打开这条的「启用」，不开「定时」；点「立即同步」。第一次运行给每家店排两类（9 店 × 2 = 18 单），
   之后每次运行投 `batch_size` 步。只试一家店时，先在库里只保留这家店的任务行（票据写明），其余标 `failed`（错误码写票据号）。
2. 每 5 分钟手动点一次（或短时开定时），看任务表：`queued → submitted → imported / empty`。
3. 核对：行数、账期、和领星账单仓储费合计的差额；任务 `warnings` 里 `known = false` 的条目逐条看。
4. **开定时前必须记录（审核 P2-1、P3-2）**：每店结算报表（45 天）的 ZIP 大小和下载步耗时（任务 `finished_at` 和 Celery 日志）；
   「列请求」返回的条数、有没有下一页（nextCursor）。ZIP 接近 3.5MB 或下载步接近 120 秒：把结算报表回看天数调小
   （环境变量，全名见 `PRPs/finance-wfs-fees-v1.md` §17，只认 14～45），超限的报表任务会直接记 `WFS_REPORT_TOO_LARGE` 不重试。

## 4. 补历史（Rocky 书面批一次）

- 结算报表：不用补，第一次每天任务的 45 天窗口已覆盖 11 月起；10 月库里已有。
- 仓储费 10 月、11 月：每店两单（两个自然月），共 18 单，按批准单逐店插 `manual` 任务，走同一套扫描。
  HK2614 的 11 月有现成 READY 报表，会被复用、不下新单。

## 5. 打开定时

任务中心打开「定时」，cron `*/5 * * * *`。排期在上海 01:00 以后的第一次运行写，之后幂等。

## 6. 头两周观察

- 每天比较同一窗口结算报表的行数变化（数据晚到多少）。
- 生成时间：`finished_at - submitted_at`；同一店同一类有时在沃尔玛那边排很久，6 小时没好记 `WFS_REPORT_NOT_GENERATED`，第二天重排。
- 同一店连续 `WFS_REPORT_STEP_TIMEOUT`：这家店的通道卡住，记下交 Rocky（不改通道配置）。
- **media、operation-logs 队列的排队时间**（导师回复 24）：integration worker 并发 1、三个队列共用，本任务每步通常 2～5 秒，
  下载步最长 150 秒。真看到这两个队列被拖慢，再开工单（单独队列或加并发），由刘云龙定；上线时不改。

## 6A. 原件存档

- 结算报表**每次都存原件**，不适用「无新行不存」：配送费（FulfillmentFee）行不入表，但新卖家补贴基数要从原件里读这些行
  （`_fulfillment_base`）。每店每天一份、几百 KB～1MB，一年 9 店约 1～3GB，可接受；以后嫌大再加「超过 N 天的重复原件压缩归档」。
- 仓储费报表、空报表：导完没有新行就不另存原件，文件行记 `archive_skipped = true`、`storage_path` 为空。

## 7. 失败怎么办

| 错误码 | 含义 | 处理 |
|---|---|---|
| `WFS_REPORT_RATE_LIMITED` | 429 | 自动顺延 61 分钟，不算失败 |
| `WFS_REPORT_STEP_TIMEOUT` | 一步超时 / 被杀 / 消息丢了 | 自动重试，连续 12 次失败 |
| `WFS_REPORT_REMOTE_*` / `WFS_REPORT_HTTP_*` | 网关拒绝 / 非 2xx | 同上 |
| `WFS_REPORT_WALMART_ERROR` | 沃尔玛请求 ERROR | 第二天自动重排（结算报表换窗口；仓储费重排一次） |
| `WFS_REPORT_NOT_GENERATED` | 6 小时没生成 | 同上 |
| `WFS_REPORT_PII_BLOCKED` | 疑似个人信息（只记列名） | 不存不导、不自动重排；交 Rocky 看报表版式 |
| `WFS_STORAGE_DAYS_MISMATCH` | 仓储费天数和账期不符 | 不导入、不自动重排；财务核对后人工导入 |
| `WFS_REPORT_IMPORT_REJECTED` | 导入拒收（原因在 `warnings`） | 照原因处理，和手动导入一样 |
| `WFS_REPORT_TOO_LARGE` | 报表超过通道体积上限（ZIP 3.5MB） | 直接失败不重试；调小结算报表回看天数，或卖家后台下载后手动导入 |
| `WFS_REPORT_SUBMIT_EXHAUSTED` | 同一任务下单 3 次都没拿到请求号 | 第二天重排 |

## 8. 评价加速器（单独开关，默认关）

走 v4 通用通道（`call_walmart`），v4 不校验请求体，**不需要改通道约定、不需要重新打包云函数**（导师回复 26）。
12-07 那次 400「filter must not be null」是诊断脚本发了空请求体；本任务带 `{"filter": {"itemStatus", "dateRange"}}` 发。

上线顺序：
1. **一家店只读试拉一次**（Rocky 批准范围内，部署AI 按票）：选账单里有评价加速器费的那家店，`ENROLLED`、`7DAYS`，
   翻页到空为止（最多 10 页）；只打条数、字段名、状态分布，不打商品 ID / SKU / 名称，不入库。
2. 核对返回里**装商品的键、下一页 scrollId 的键**是不是代码认的写法（`review_accelerator.ITEM_KEYS` / `SCROLL_KEYS`），
   不是就先改代码。
3. 按票打开环境变量开关（全名见 `PRPs/finance-wfs-fees-v1.md` §17），每店每周一次；第一次拉完核对快照行数。

## 9. 回滚

关任务中心「启用」即停（在跑的一步最多 150 秒结束）。迁移 0119 降级在有评价加速器任务、有跳过存档的文件、
或快照写了 `date_range` 时拒绝，只能往前修。
