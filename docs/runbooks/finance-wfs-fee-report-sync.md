# 运行手册：WFS 费用报表自动拉取（WF-1）

接口与规则：`docs/api/finance-wfs-fees.md`「自动拉取」。所有生产操作由部署AI 按已批准票据执行，发布由刘云龙做。
任何一步调沃尔玛（下单、补拉）都要 Rocky 书面批准；429 不重试；不改通道配置。

## 财务公共网关切换（本地验证，生产另批）

共存模式 protected-shared-coexist 下，按批准的店号设置 `<项目前缀>_FINANCE_WALMART_GATEWAY_WFS`，多店用英文逗号分隔。空值保留原线路，星号覆盖所有店，单店试点不用星号。严格模式 protected-shared 强制全量使用公共网关。旧模式禁止配置迁移店。已迁移店失败时禁止回退旧线路。

WFS 费用与评价报名使用 walmart-finance-wfs。已切店按审核映射、网关授权、任务开关和操作人数据权限筛选，无需 FINANCE_WFS_REPORT_STORES 或 SSH 主机别名。未切店仍需原财务白名单、别名和映射。评价报名保留独立开关。先应用 0131 迁移。已有 request_id 直接续查，新申请先保存 submission_ref，同店报表共用写入台账。429 等公共恢复流程核实，未决或查询不完整时禁止重发。

部署前核对 API、任务调度与执行进程的模式、配置和网关授权一致。异常时先暂停对应任务，核实在途请求、回执和审计，确认兼容后再按票撤回代码或配置。切换线路不授予真实调用、历史补拉或重算权限。

## 1. 上线前

1. 核实公共网关版本、店号与授权，按票部署兼容版本。
2. 先核对迁移和在途任务，保留范围快照与申请引用。
3. **查 Celery 池**：integration 队列的 worker 必须是 prefork，`time_limit` 才能硬杀卡住的一步
   （票 `20261212_sp-wf1-check_v1`，12-12 查：integration 队列 worker 未指定 --pool，即默认 prefork，并发 1，和 media、operation-logs 共用；任务中心执行队列 integration-sync 另一 worker，并发 1）。
   不是 prefork 时只有 `soft_time_limit` 生效（抛异常收尾），硬杀不可依赖，先停下交导师定。
4. 一轮投几步：任务中心这条配置的 `batch_size`，默认 1（并发 1 的一半取 1），最多 8。下载每轮最多 1 步。worker 加并发后再调。

## 2. 登记（全关）

```
WALMART_WFS_FEE_BOOTSTRAP_AUTHORIZED=true python scripts/bootstrap_walmart_wfs_fee_governance.py
```

期望输出：`interface_status=created|updated|unchanged`、`config_enabled=false schedule_enabled=false`。
线上若还留着 PR 2 时登记的同名接口，脚本把 handler 改成 `walmart.wfs_fee_reports.v2`，已有配置不覆盖——
**打开前先核对这条配置是关着的**。

## 3. 试跑一家店（Rocky 批准后）

1. 按下方 CN2501 试点步骤核对获批试点店、网关授权及候选范围。其他店可能仍有原线路或在途任务，试点期间保持定时关闭。
   任务中心打开这条的「启用」，不开「定时」；在任务中心点「立即同步」，选择获批店铺、报表和期间，核对预览后提交。每次运行最多投 `batch_size` 步。
2. 每 5 分钟手动点一次（或短时开定时），看任务表：`queued → submitted → imported / empty`。
3. 核对：行数、账期、和领星账单仓储费合计的差额；任务 `warnings` 里 `known = false` 的条目逐条看。
4. **开定时前必须记录（审核 P2-1、P3-2）**：每店结算报表（45 天）的 ZIP 大小和下载步耗时（任务 `finished_at` 和 Celery 日志）；
   「列请求」返回的条数、有没有下一页（nextCursor）。ZIP 接近 3.5MB 或下载步接近 120 秒：把结算报表回看天数调小
   （环境变量，全名见 `PRPs/finance-wfs-fees-v1.md` §17，只认 14～45），超限的报表任务会直接记 `WFS_REPORT_TOO_LARGE` 不重试。

## 3A. 页面「立即拉取」（WF-2）

- 财务 → WFS 费用明细 →「立即拉取」：有 `action:finance:wfs-fees:sync` 权限才显示。沿用原财务页一键全拉语义，
  拉所有能拉的店（按各店线路核验）今天该有的报表，今天已经排过的跳过；确认框写店数和类型。
- 按钮置灰的原因写在提示里：任务中心没打开 / 没有能拉的店 / 正在拉 / 今天都拉过且没有未完成的任务。
- 一次手动运行只排期 + 推进一步；后面的查状态、下载、导入靠任务中心定时。定时没开时（试跑阶段），页面提示「点一次只推进一步，报表生成要 7～20 分钟，请隔几分钟再点」，再点不会被拒，每点一次推进一步（终审 P1）。
- 「拉取记录」看每份报表的状态和错误码；页面上方提示线路未就绪（每 15 分钟自动重试）、近 7 天失败、最近一次运行失败。
- 试点指定的历史期间请使用任务中心的定向补拉入口；财务页仍按当天自动窗口取数。

## 4. 任务中心定向补拉与 CN2501 试点

1. 共存模式下试点配置 <项目前缀>_FINANCE_WALMART_GATEWAY_WFS=CN2501。确认网关映射与授权覆盖该店。
2. 先检查候选店和预览。没有可运行店时按诊断核对配置，实际申请、历史补拉须 Rocky 另行书面批准。
3. 数据中心 → 任务中心 → 财务 → 此任务行「立即同步」，只选 CN2501。结算选 2026-11-01～11-30，仓储选 2026-11，分别核对预览。12 月 22 日自动 45 天结算窗口起于 11 月 7 日。选择“已复用”时核对其期间、原件和导入记录。
4. 检查每个 job 的状态、远端请求号和文件。无定时时按同一范围再次点击以推进；有定时时由每五分钟扫描推进。UTC cron 为 */5 * * * *。每天北京时间 00:30 的配置只推进已有步骤，不能排日任务。修改已存配置由部署方按票操作。
5. 财务在报表导入后核对 11 月整月的仓储 SKU 明细、天数、合计及 11/06、13、20、27 账单，记录与 USD 2,281.44 的差额。空报表、汇总差异和缺少 SKU 的项目逐项留待核对。
6. 若异常，先关闭启用和定时，核对在途步骤与回执。代码回退前须处置全部定向待办，旧 Worker 无法执行范围快照或复查发起人授权。在待办已处理或经授权隔离前保持暂停，勿用旧 Worker 恢复扫描。保留运行、快照、报表和审计；无需降级数据库。

## 5. 打开定时

任务中心打开「定时」，cron `*/5 * * * *`。排期在上海 01:00 以后的第一次运行写，之后幂等。

## 6. 头两周观察

- 每天比较同一窗口结算报表的行数变化（数据晚到多少）。
- 生成时间：`finished_at - submitted_at`；同一店同一类有时在沃尔玛那边排很久，仓储费满 1 小时仍为 RECEIVED 或 INPROGRESS 则在下次调度重新申请，保留原任务和超时记录，已 READY 直接下载。仓储费提交满 3 次仍超时或结算报表满 6 小时没好记 `WFS_REPORT_NOT_GENERATED`，第二天重排。
- 同一店连续 `WFS_REPORT_STEP_TIMEOUT`：这家店的通道卡住，记下交 Rocky（不改通道配置）。
- **media、operation-logs 队列的排队时间**（导师回复 24）：integration worker 并发 1、三个队列共用，本任务每步通常 2～5 秒，
  下载步软限 420 秒、硬限 450 秒。真看到这两个队列被拖慢，再开工单（单独队列或加并发），由刘云龙定；上线时不改。

## 6A. 原件存档

- 结算报表**每次都存原件**，不适用「无新行不存」：配送费（FulfillmentFee）行不入表，但新卖家补贴基数要从原件里读这些行
  （`_fulfillment_base`）。每店每天一份、几百 KB～1MB，一年 9 店约 1～3GB，可接受；以后嫌大再加「超过 N 天的重复原件压缩归档」。
- 仓储费报表、空报表：导完没有新行就不另存原件，文件行记 `archive_skipped = true`、`storage_path` 为空。

## 7. 失败怎么办

| 错误码 | 含义 | 处理 |
|---|---|---|
| WFS_REPORT_LIST_INCOMPLETE | 已检查的远端请求列表还有后页，当前页无可复用报表 | 保留失败记录，交线路负责人核查，避免重复申请 |
| `WFS_REPORT_RATE_LIMITED` | 429 | 自动顺延 61 分钟，不算失败 |
| `WFS_REPORT_STEP_TIMEOUT` | 一步超时 / 被杀 / 消息丢了 | 自动重试，连续 12 次失败 |
| `WFS_REPORT_GATEWAY_REQUIRED` | 已有公共网关申请引用 | 暂停，核实原线路和申请状态，禁止切回 SSH |
| `WFS_REPORT_RECEIPT_UNVERIFIED` / `WFS_REPORT_RECEIPT_MISSING` | 回执与台账证据不一致或缺失 | 保留未决，核对请求号和任务引用 |
| `WFS_REPORT_REMOTE_*` / `WFS_REPORT_HTTP_*` | 网关拒绝 / 非 2xx | 同上 |
| `WFS_REPORT_WALMART_ERROR` | 沃尔玛请求 ERROR | 第二天自动重排（结算报表换窗口；仓储费重排一次） |
| `WFS_REPORT_NOT_GENERATED` | 仓储费单次满 1 小时或结算满 6 小时未生成 | 同上 |
| `WFS_REPORT_PII_BLOCKED` | 疑似个人信息（只记列名） | 不存不导、不自动重排；交 Rocky 看报表版式 |
| `WFS_STORAGE_DAYS_MISMATCH` | 仓储费天数和账期不符 | 不导入、不自动重排；财务核对报告覆盖的日期后再处理 |
| `WFS_REPORT_IMPORT_REJECTED` | 导入拒收（原因在 `warnings`） | 照原因处理，和手动导入一样 |
| `WFS_REPORT_PAUSED` | 任务中心关了 / 店铺线路不可用 | 不调沃尔玛、不计失败；开关回来自动继续 |
| `WFS_REPORT_ROUTE_*`（`NOT_ROUTED` / `SSH_FAILED` / `EXECUTOR_MISMATCH` / `TOKEN_UNAVAILABLE`） | 线路没就绪，一定没发出 | 不计失败、15 分钟后再试；超过 1 小时任务中心标红：查子服务器、脚本指纹、Token 云函数 |
| `WFS_REPORT_ROUTE_NO_REPLY` / `_RESULT_UNKNOWN` | 请求已交给子服务器、没拿到可信答复 | 计一次远端失败；下单时任务记 `SUBMIT_UNKNOWN`，下一轮先列请求找它，未核实前禁止重下 |
| `WFS_REPORT_EXEC_*` | 子服务器脚本拒绝或下载出错（如 `DOWNLOAD_HOST_DENIED`） | 计一次远端失败；拒绝类（QUERY / BODY / OPERATION_DENIED）说明代码和脚本版本不一致，交代码AI |
| `WFS_REPORT_TOO_LARGE` | 报表超过通道体积上限（ZIP 3.5MB） | 直接失败不重试；调小结算报表回看天数后重新拉取 |
| `WFS_REPORT_SUBMIT_EXHAUSTED` | 同一任务下单 3 次都没拿到请求号 | 第二天重排 |

## 8. 评价加速器（单独开关，默认关）

按同一店铺线路规则执行。接口约定已放开（Rocky「放开」）：请求体只许 `{"filter": {"itemStatus": 枚举, "dateRange": "7DAYS" | "30DAYS"}}`，
业务端和执行端都按这个形状校验。12-07 那次 400「filter must not be null」是发了空请求体。

上线顺序：
1. **HK2612 只读试拉一次**（Rocky 书面批，部署AI 按票，按获批线路）：`ENROLLED`、`7DAYS`，
   翻页到空为止（最多 10 页）；只打条数、字段名、状态分布，不打商品 ID / SKU / 名称，不入库。
2. 核对返回里**装商品的键、下一页 scrollId 的键**是不是代码认的写法（`review_accelerator.ITEM_KEYS` / `SCROLL_KEYS`），
   不是就先改代码。
3. 按票打开环境变量开关（全名见 `PRPs/finance-wfs-fees-v1.md` §17），每店每周一次；第一次拉完核对快照行数。

## 列表 HTTP 400 与任务进度

公共网关查询最近 30 天的报表申请，requestSubmissionStartDate 与 requestSubmissionEndDate 使用 UTC 秒级时间戳，详见 [Walmart 报表列表契约](https://developer.walmart.com/us-marketplace/reference/getrequestsstatus)。该窗口按申请时间计算，与选择的结算业务日和仓储自然月相互独立。列表失败禁止提交创建请求。
任务中心「已调度」和调度计数只反映本轮执行。定向补拉日志按关联事件展示每份报表当前状态，自动任务关联实际领取的步骤。没有关联时到财务拉取记录核实。活动任务出现 HTTP 400 时保留原任务，修复并核实线路后由下一轮到期扫描续跑。
生产切换须另按授权窗口执行。检查 CN2501 两个 11 月任务仍可续跑、其他店未启用，再从任务中心把原 UTC 30 16 * * * 调为 */5 * * * *。记录配置变更和上下次运行。白天扫描还会创建日常报表，核对实际范围、远端请求号、原文件及入库行。若继续出现 400，暂停调度并检查脱敏错误，禁止循环手动申请。回退恢复原 cron，保留在途任务、申请引用与审计。

## 9. 回滚

关闭任务和定时，独立关闭评价报名。核对在途步骤、请求号、范围快照和公共台账。存在申请引用时禁止降级 0131，保留列和审计，优先向前修复。已有引用的任务禁止切回 SSH 续跑。
