# 沃尔玛 SEM 同步运行手册（PR-SEM-1）

## 做什么

登记在任务中心（数据中心 → 同步任务），接口 `walmart` / `walmartSemAds`。每次运行逐店两步，任务明细里每店两条（`店铺编码:billing`、`店铺编码:report`）：

| 表 | 内容 |
|---|---|
| `ods_walmart_sem_billing_records` | SEM 扣费记录：每店每天一笔扣费（负数），返还是正数行 |
| `ods_walmart_sem_performance_daily` | SEM 效果报表：日期 × 广告活动 × 商品的展示、点击、花费、销售额 |
| `ods_walmart_sem_report_requests` | 效果报表请求的状态和日期范围（提交 → 下载 / 失败 / 过期） |

本次 V3 切换候选使用 `protected-shared` 公共执行网关（须经负责人批准及云端验收后正式启用）；严格模式禁止旧通道及失败回退。只允许以下四个已审核路径；扣费 POST 是只读查询，提交报表 POST 会创建报表请求，必须独立精确授权、持久账本和后续回查：

- `POST /v3/advertising/sem/billing-history`（扣费记录）
- `POST /v3/reports/reportRequests?reportType=SEM_PERFORMANCE&reportVersion=v1`（提交报表请求；只是生成报表，不改卖家数据）
- `GET /v3/reports/reportRequests/{requestId}`（查报表状态）
- `GET /v3/reports/downloadReport?requestId=…`（下载报表 ZIP）

## 一次运行

1. **扣费记录**：每店全量翻页（请求体 `{"page": {"offset": 页码, "limit": 200}}`，`offset` 是页码，从 0 开始）。按「店铺 + 扣费时间」写入；全部拉齐（条数等于接口总数）才把本次没再返回的旧行记 `missing_since`（不删）。
   - 没拉完整（拉到的条数和接口总数对不上）：拉到的照常保存、不标缺失，这一步记失败 `WALMART_SEM_BILLING_INCOMPLETE`，运行也记失败，不会显示成功。
   - 接口返回 0 条、而库里这家店已有记录：当作接口异常，什么都不写、不标缺失，记失败 `WALMART_SEM_BILLING_EMPTY_UNEXPECTED`。从来没有记录的店返回 0 条算正常。
2. **效果报表**：
   - 这家店有上一次运行提交、还没下载的请求（3 天内）：先查一次，好了就下载（任务明细 `店铺编码:report_carry`），再照常提交这次的新请求；还没好就接着等它，这次不提交。超过 3 天的记过期，重新提交（沃尔玛报表文件保留 30 天）。默认不在任务里等时，每次运行下载的是上一次运行提交的报表。
   - 上一次提交在 65 分钟内：这次不提交（沃尔玛同类报表每店每小时 1 次），任务明细写明。
   - 补数据也会先查上一次的请求、好了就下载。碰上两种情况这一步记失败 `WALMART_SEM_BACKFILL_BUSY`：上一次的请求还没生成好；或者 1 小时内刚提交过。前一种等下一次定时运行跑完（它会把那份下载掉），后一种等 1 小时，然后在任务中心对这次补数据运行点「重试」（重试沿用原窗口）。
   - 查报表状态本身失败（网络、网关错误）：这一步记失败，这次不再提交新请求，旧请求留给下次运行再查。
   - 否则提交新请求。日期范围：定时 / 手动 / 重试 = 最近 35 天到昨天；补数据 = 运行窗口的日期范围（到昨天为止）。
   - 提交完先查一次全部在等的请求，READY 就下载写入，ERROR 记失败。要不要在任务里继续等、等多久、多久查一次，是配置项（见下面「等报表的配置」）；默认不等，还没好的留给下次运行下载，任务明细写明。实测生成约 12 分钟。
   - 写入：按「店铺 + 日期 + 广告活动 + 商品 ID」覆盖；请求的日期范围内本次没再出现的旧行记 `missing_since`，范围外的不动。报表为空（"No Content found"）时什么都不改；报表里有范围外的日期、或者任何一行商品 ID / 广告活动 ID / 日期 / 数字格式不对，整份拒绝：已有数据一律不动，这一步记失败，下次运行重新提交。
3. 临时故障先在这一步里重试（2026-12-14）：扣费记录翻页、查报表状态、下载报表这三类只读调用，碰上网关没答复（`WALMART_GATEWAY_UNAVAILABLE`）或沃尔玛 5xx（500 / 502 / 503 / 504 / 520 / 522 / 524），隔 15 秒、再隔 45 秒各重发一次，每次等之前先续租；三次都失败才记这一步失败。提交报表请求不重试（没答复时可能已经建了，重发会多建一份、还会撞 1 小时限流）；429 不重试。12-12～12-13 定时运行 5 次失败都是这两类一次性故障，下一次运行或重试就好了。
4. 任何一家店任何一步失败，运行记为失败（错误码 `WALMART_SEM_STORES_FAILED`，消息里列出店铺、步骤和错误码），其他店已写入的数据保留。

## 等报表的配置

| 环境变量（Celery worker） | 默认 | 范围 | 说明 |
|---|---|---|---|
| `WALMART_SEM_REPORT_WAIT_MINUTES` | 0 | 0 ~ 30 | 一次运行里最多等报表生成多少分钟。0 = 不等，下次运行再下载（每天 3 次时数据最多晚约 8 小时） |
| `WALMART_SEM_POLL_SECONDS` | 60 | 10 ~ 300 | 等报表时多久查一次 |

等报表期间会一直占着一个后台任务名额。所有同步（领星各接口、沃尔玛账单、成本流水、订单审核重算）都在同一个后台队列里，所以：

- 后台任务并发是 1 时，必须保持 0（不等），否则等报表期间其他同步和重算全部停住。
- 并发 2 及以上时，可以设成 15 ~ 20 分钟，当次运行就能拿到报表；改完要重启 Celery worker。

生产并发数见「生产环境记录」。

## 运行卡在「运行中」怎么办

SEM 使用任务中心专用 10 分钟租约（其他任务维持原租约）。受保护 SCF 调用的主服务器读取超时为 270 秒；每次调用前后（包括翻页、重试、报表请求、状态查询和下载）、等待轮询前后续租。业务数据、工作明细和运行结果提交前在同一事务中检查并锁住租约；已过期或已回收的租约不可续活。进程被杀（部署重启、内存不足等）后锁不再续，过期后：

- 任务中心的定时巡检会把这次运行记为失败（错误码 `SYNC_LOCK_LEASE_EXPIRED`），运行中的明细一并记失败；
- 或者下一次 SEM 运行开始时发现锁已过期，同样把旧运行记失败再开始。

所以不需要手改数据库。旧运行已提交的报表请求还在 `ods_walmart_sem_report_requests` 里，下一次运行会接着下载。

续租失败（锁已过期或被回收）时，这次运行立即停下、不再发布未提交数据，记为失败 `SYNC_LOCK_LEASE_LOST`；已提交店铺数据保留。若报表 POST 已发出但尚未确认，持久账本保持待核实，不得自动重发。

## 上线步骤（每一步都要负责人批准）

1. 合并并部署 PR-SEM-1（迁移 0106 新建三张表）。生产后台任务并发数确认之前，`WALMART_SEM_REPORT_WAIT_MINUTES` 保持 0（不设置即为 0），不要改。
2. 用服务正在运行的解释器执行 `backend/scripts/bootstrap_walmart_sem_governance.py`（需要授权环境变量，见脚本）。只登记任务，不调沃尔玛；登记后任务是关闭的。
3. 在任务中心打开这个任务，先手动运行一次，看任务明细和三张表。
4. 补历史：任务中心「补数据」，窗口填要补的效果报表日期范围（起始日期由 Rocky 定）。每家店一次请求拉整段；和别的运行间隔 1 小时以上，否则会被沃尔玛限流。
5. 打开定时：建议每天 3 次，cron `17 1,9,17 * * *`（UTC，即上海时间 09:17 / 17:17 / 01:17），任务中心里可以改。

关闭：任务中心关掉任务或定时即可，已拉到的数据保留。

## 检查

```sql
-- 各店最近一次报表请求
select distinct on (store_code) store_code, status, walmart_status, requested_at,
       data_start_date, data_end_date, row_count, error
from ods_walmart_sem_report_requests order by store_code, requested_at desc;

-- 各店扣费记录条数和最新扣费日期
select store_code, count(*), max(invoice_date) from ods_walmart_sem_billing_records
where missing_since is null group by store_code order by store_code;
```

## 常见错误码

| 码 | 说明 | 处理 |
|---|---|---|
| `WALMART_SEM_RATE_LIMITED` | 沃尔玛限流（HTTP 429，沃尔玛码 REQUEST_THRESHOLD_VIOLATED） | 不用处理，下次自动再来 |
| `WALMART_SEM_HTTP_<码>` | 沃尔玛返回非 2xx（内部错误时是 520）；5xx 在只读调用上已重试 2 次仍失败 | 连续出现时查这家店的接口权限 |
| `WALMART_GATEWAY_UNAVAILABLE` | 网关 / 云函数没答复；只读调用已重试 2 次仍失败（提交报表不重试） | 偶发不用处理，下次运行照常；连续出现时查网关和店铺子服务器 |
| `WALMART_GATEWAY_REJECTED…` | 云函数拒绝 | 查云函数和签名配置 |
| `WALMART_SEM_REPORT_ERROR` | 沃尔玛生成报表失败 | 下次自动重新提交 |
| `WALMART_SEM_REPORT_COLUMNS_CHANGED` | 报表列变了 | 停下来改解析，不要硬跑 |
| `WALMART_SEM_REPORT_ROW_INVALID` | 报表里有一行商品 ID / 广告活动 ID / 日期 / 数字不对，整份没写 | 下次运行自动重提；连续出现时停下来核对报表 |
| `WALMART_SEM_BILLING_INCOMPLETE` | 扣费记录没拉完整（已拉到的已保存） | 任务中心重试；连续出现时核对接口翻页 |
| `WALMART_SEM_BILLING_EMPTY_UNEXPECTED` | 接口突然返回 0 条扣费记录，库里原有数据没动 | 任务中心重试；连续出现时查这家店的接口权限 |
| `WALMART_SEM_REPORT_OUT_OF_RANGE` | 报表里有请求范围外的日期 | 停下来核对日期筛选写法 |
| `WALMART_SEM_BILLING_PAGING_MISMATCH` | 翻页参数不再生效 | 停下来核对接口文档 |
| `WALMART_SEM_CONFIG_DISABLED` | 任务中心里任务没打开 | 按上线步骤打开 |
| `SYNC_LOCK_LEASE_EXPIRED` / `SYNC_LOCK_LEASE_LOST` | 运行中进程被杀或租约被回收 | 不用处理，下次运行照常 |

## 生产环境记录

| 项 | 值 | 查询时间 |
|---|---|---|
| Celery worker 并发 | 待部署AI 查询后填写 | — |

## 回滚

迁移 0106 只新建这三张表。回滚前会检查：任何一张表有数据就拒绝回滚。确实要回滚：先在任务中心关掉任务，导出数据备份，经负责人确认后再处理。
