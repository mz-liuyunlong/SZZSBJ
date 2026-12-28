# Integration Sync Task API

## 1. Boundary

The Sync Task page is a read-only governance view over persisted new-system metadata. Its frontend
adapter calls the backend only; it never calls Lingxing, requests a Token, reads RAW payloads, or
starts a sync. ProductInfo execution is a separate controlled write path and remains unavailable
from this page.

The page composes these bounded reads:

- `GET /api/integrations/interfaces?page_size=100`
- `GET /api/integrations/sync-configs?page_size=100`
- `GET /api/integrations/sync-runs?page_size=100`

Every response uses `{ success, data, error, meta, request_id }`. Empty sources return empty
`items` arrays. Nullable values remain `null`; the frontend does not invent schedules, success
counts, trends, errors, or timestamps.

## 2. Authentication, permission, and scope

All reads require authenticated permission `integrations:read`. Config and run reads are restricted
by the trusted non-secret source-account scope. Out-of-scope records are not returned.

For local Vite development only, the shared frontend API client may read
`VITE_PRODUCT_MANAGEMENT_PREVIEW_TOKEN` from the developer's untracked local environment and send it
as `X-Product-Management-Preview-Token` in DEV mode. Preview authentication is limited to GET on
`/api/integrations/interfaces`, `/api/integrations/sync-configs`, and
`/api/integrations/sync-runs`. It never authorizes mutation or execution routes. Never commit a real
preview token or a token-bearing `.env.local` file.

The backend also exposes separately protected mutation routes, but the Sync Task page does not call
them:

- `PATCH /api/integrations/sync-configs/{config_id}` requires `integrations:update`.
- `POST /api/integrations/sync-configs/{config_id}/run` requires `integrations:execute`.
- `POST /api/integrations/sync-runs/{run_id}/retry` requires `integrations:execute`.
- `POST /api/integrations/sync-configs/{config_id}/backfill` requires `integrations:execute`.

The page keeps execute, retry, enable/disable, schedule, and config-save controls disabled. Real
execution requires a separate Owner authorization and server-side gates; UI availability alone can
never authorize it.

## 3. Read contract

### Interfaces

`GET /api/integrations/interfaces` accepts `page`, `page_size`, optional `provider`, and optional
`enabled`. It returns registered interface identity, method, request kind, contract version, and
outbound-enabled state.

### Sync configurations

`GET /api/integrations/sync-configs` accepts `page`, `page_size`, optional `provider`, optional
`interface_key`, and optional `enabled`. It returns account-scoped enablement, schedule, bounded
page/batch controls, maximum attempts, retention-policy reference, and next/last schedule times.

### Sync runs

`GET /api/integrations/sync-runs` accepts `page`, `page_size`, optional provider/interface/status/
trigger filters, and an optional validated created-time range. It returns safe run references,
states, counts, timestamps, request ID, and stable error code/message. It does not return request
bodies, provider responses, business records, or RAW content.

Additional drill-down reads are available for an authorized run:

- `GET /api/integrations/sync-runs/{run_id}`
- `GET /api/integrations/sync-runs/{run_id}/work-items`
- `GET /api/integrations/sync-runs/{run_id}/raw-request-refs`

The last route returns metadata and hashes only, never the stored payload.

## 4. Frontend field metadata

| field | type | source_table | source_column | nullable | frontend_usage | source_status |
|---|---|---|---|---|---|---|
| `interfaceId` | UUID | `gov_integration_interfaces` | `id` | no | stable interface join | persisted |
| `interfaceName` / `taskName` | string | `gov_integration_interfaces` | `display_name` | no | table/filter | persisted |
| `provider` | string | `gov_integration_interfaces` | `provider` | no | row metadata | persisted |
| `taskType` | enum | `gov_integration_interfaces` | `request_kind` | no | row metadata | persisted |
| `status` | enum | governance interface/config | `outbound_enabled` / `is_enabled` | no | enabled state | persisted |
| `sourceAccountRef` | string | `gov_integration_sync_configs` / latest run | `source_account_ref` | yes | scoped row metadata | persisted non-secret reference |
| `autoSync` | boolean | `gov_integration_sync_configs` | `schedule_enabled` | no | schedule state | persisted; never toggled by this page |
| `frequency` | string | `gov_integration_sync_configs` | `schedule_cron` | yes | table/schedule drawer | persisted or manual-only label |
| `nextRunAt` | datetime | `gov_integration_sync_configs` | `next_run_at` | yes | table/schedule drawer | persisted |
| `lastStatus` | enum | `gov_integration_sync_runs` | `status` | yes | table/filter | latest persisted run, otherwise disabled state |
| `lastRunAt` / `lastRunFinishedAt` | datetime | `gov_integration_sync_runs` | `started_at` / `finished_at` | yes | table/log drawer | persisted |
| work-item counts | integer | `gov_integration_sync_runs` | `work_items_total/succeeded/failed` | no | summary/log | persisted counts |
| record counts | integer | `gov_integration_sync_runs` | `records_seen/written` | no | log drawer | persisted counts |
| `errorCode` | string | `gov_integration_sync_runs` | `error_code` | yes | safe failure summary | stable safe code only |
| `dryRun` | boolean | none | none | yes | config detail | `null`; not available from the current read contract |
| retry interval/notification fields | mixed | none | none | yes | disabled config form | `null`/empty; not available from the current read contract |

## 5. Error and redaction contract

Stable errors include `UNAUTHORIZED`, `FORBIDDEN`, `DATA_SCOPE_DENIED`, `NOT_FOUND`,
`VALIDATION_ERROR`, `IDEMPOTENCY_CONFLICT`, `TASK_DISPATCH_UNAVAILABLE`, and `INTERNAL_ERROR`.
Third-party text is never forwarded.

Responses and UI messages never contain RAW/payload content, request bodies, product values,
credentials, Token values, signatures, or authorization headers. The frontend shows only safe
governance metadata, counts, stable error codes, and timestamps.

## 6. ProductInfo relationship

The ProductInfo executor is a controlled write pipeline: after all production gates pass, it may
persist ODS references, ProductInfo DWD snapshot/current/images/source tags, the DWS base profile,
and the identity SKU code. This task API only reads the resulting governance run/config/interface
metadata. Neither this API nor its page invokes ProductInfo outbound execution.

## 7. Verified sample anomaly review

The existing account-scoped anomaly GET, history GET and PATCH routes under
`/api/integrations/sync-anomalies` are reused. The anomaly record's existing
`details` JSON carries allowlisted business evidence: affected product
identities, source order and line, previous/observed values of changed
verified sample fields, `sample_isolation_active`, and `financial_status`.
The frontend shows named business evidence, not raw provider responses.
Missing values remain unknown. An active sample isolation or pending financial
review cannot be marked resolved/dismissed by PATCH; it returns
`SYNC_SAMPLE_EVIDENCE_REVALIDATION_REQUIRED` (409).
Use the existing authorized task center backfill for the affected LA day.
No new endpoint, permission, or database migration is required.

## 8. Task lifecycle and polling hardening (#400)

Existing API paths, permissions, provider data and trigger semantics remain unchanged.
Queued runs are reserved before broker publication, duplicate scheduling for a config
with unfinished work is deferred, and older runnable runs receive dispatch priority.
Task execution has bounded worker deadlines; expired leases and managed orphan runs
are recovered with failed work-item state and audit evidence. Standalone historical
imports without worker-start evidence are not automatically failed on age alone.
The overview polls at 5 seconds while active and 60 seconds when idle; terminal run
detail polling stops when the refreshed log confirms the final status. See
`docs/operations/sync-control-worker-rollout.md` for mandatory deployment gates.


## 财务 WFS 定向补拉

GET `/api/integrations/sync-tasks/dashboard` 的 latest_runs、GET `/api/integrations/sync-runs` 及 `/api/integrations/sync-runs/{run_id}` 的运行记录增加可空 `wfs_reports`。仅对 Walmart 财务 WFS 显示。按当前账号和任务中心查看权限、店铺数据范围过滤，沿用接口原认证和信封。无可见关联时为 null。没有新写入接口。
每项是对应任务的当前状态，含 store_code、report_type、period_start、period_end、status、error_code、next_action_at。状态 queued / submitted / imported / empty / failed / pii_blocked 分别表示排队、拉取中、已入库、空报表、失败、被拦截。活动任务带错误码时要核对原因。next_action_at 是可再次推进的时间，实际执行依赖调度。调度状态 succeeded、投递数和今日成功数仍按运行统计，均不能作为入库证明。

预览与执行按当前店铺线路核验。公共网关店不依赖旧 SSH 配置，错误 WALMART_FINANCE_ROUTE_INVALID 表示切换配置非法。详见 [运行手册](../runbooks/finance-wfs-fee-report-sync.md)。

前缀 `/api/integrations/sync-configs/{config_id}/`，仅适用于 walmartWfsFeeReports。请求具备 action:data-center:task-center:execute、配置来源账号和有效店铺数据权。需要登录，响应沿用 success、data、error、meta、request_id 信封。

| 方法与后缀 | 请求与结果 |
|---|---|
| GET wfs-report-options | 返回 stores（店号 → 店铺代码）、store_names（仅可执行店铺，来自 primary 领星店铺维表）、storage_periods（每店实际账期 store_id、start、end、state）、diagnostic、schedule_cron（UTC，null 为关闭）。只做本地检查。 |
| POST wfs-report-preview | store_ids 必填；settlement={start,end} 与 storage_periods=[{store_id,start,end}] 至少一项。返回每店每类的 store_id、store_code、report_type、start、end、action。 |
| POST wfs-report-backfill | 可传 idempotency_key；同一操作人、配置及相同请求复用 run_id，换范围需换键。加入非空 reason 与 confirmed（按原顺序带回预览的范围字段，去除 action）。202 返回 run_id、trigger_type、status、retry_of_run_id。Worker 重查范围，确认一次后系统按原范围自动跟进，不依赖日常定时。执行状态见任务记录。 |

结算使用洛杉矶已结束日期，闭区间最多 45 天。仓储从 options 返回的已结束账期中选择，含起止日。仅 missing 可以补拉，covered、active、partial、review 分别表示已覆盖、处理中、部分重叠、待核。旧 storage_month 入参已移除，前后端须同版切换。提交、重试和出站均复查授权。options、preview 不调外部平台。403 表示授权不足；422 表示日期或选择无效；409 包括线路未就绪、范围变化、已阻塞或需要人工复核。旧运行没有范围快照时请重新选择。来源和步骤见[数据源决策](../data-sources/decisions/finance-wfs-report-backfill-decision.md)及[财务运行手册](../runbooks/finance-wfs-fee-report-sync.md)。

任务中心 WFS 进度沿用原任务，`wfs_reports[].download_ready` 来自任务最近一次 Walmart READY 状态。已提交时默认显示等待平台生成，就绪显示待下载。仓储费满一小时仍在生成则重新申请，每任务最多提交三次，详见 [WFS 报表运行手册](../runbooks/finance-wfs-fee-report-sync.md)。

### WFS 调度和同批进度

运行记录的 `wfs_reports` 仍只返回该轮事件关联的可见任务。新增可空 `wfs_batch_reports`，仅自动调度有可见的定时费用报表时，按财务来源、同次排期的 UTC 创建时间、报表类型、起止日关联同批任务，按当前任务来源和财务店铺范围过滤。手工、重试、评价报名和无可见关联时不扩展。两个数组均为查询时的状态，不能跨轮累加。

每份报表增加可空的 `submitted_at`、`finished_at`、`rows_new`、`rows_duplicate`。仅已入库且文件全部可核对时，汇总同来源同店的关联文件，按文件 ID 去重。未知为 null，零表示确认无新增或重复。未返回文件路径、平台凭证或费用内容。
