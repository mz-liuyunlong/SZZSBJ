# 运行手册：WFS 费用报表自动拉取（WF-1）

接口与规则：`docs/api/finance-wfs-fees.md`「自动拉取」。所有生产操作由部署AI 按已批准票据执行，发布由刘云龙做。
任何一步调沃尔玛（下单、补拉）都要 Rocky 书面批准；429 不重试；不改通道配置。

## 0. 线路（刘云龙终审 #427）

- 所有沃尔玛请求**只走店铺子服务器**：主服务器取短期 Token → SSH 交给该店子服务器上的执行脚本 → 子服务器请求沃尔玛 → 一行 JSON 回传。
  和 PMC 建货件共用公共层 `backend/app/integrations/walmart/store_server/`（见该目录 README）。**没有云函数直连的分支**。
- **能跑的店 = 财务白名单 `FINANCE_WFS_REPORT_STORES` ∩ 子服务器别名表（`*_WALMART_WFS_STORE_HOSTS`，和 PMC 共用）∩ 店铺映射。**
  白名单没设 = 一家都不跑（运行记成功、写明「没有可运行的店」）。白名单之外的店连任务行都不写。两个变量都由刘云龙在生产上设。
- **暂停即停**：每一步调沃尔玛之前重读任务中心开关、白名单、别名表；不满足就把任务退回排队（`WFS_REPORT_PAUSED`），不计失败、一次沃尔玛都不调。
- **线路没就绪**（没配子服务器、SSH 不通、脚本版本不对、取不到 Token）：一定没发出，任务留在原状态、不计入 12 次失败；
  同一家店连续超过 1 小时没就绪，任务中心这次运行标红（`WFS_REPORT_ROUTE_NOT_READY`，原因列出店铺代码和错误码），页面任务 `warnings` 里写「线路未就绪」。

## 1. 上线前

1. **【第一条，和 PMC 一起】同一个发布窗口，先把新的公共执行脚本放到每一台已配子服务器上**（现在只有 HK2612）：
   源文件 `backend/app/integrations/walmart/store_server/store_exec.py`，装到子服务器的目标路径不变（见 `store_server/transport.py` 的 `REMOTE_SCRIPT`，文件名 `wfs_store_exec.py`）
   （root 所有、0644），核 sha256 与本次发布一致、`python3 <脚本> --store HK2612 --self-test` 输出 PASS，**再**发布 / 重启后端和 worker。
   **不换脚本，PMC 建货件会 `WFS_STORE_EXECUTOR_MISMATCH` 停住。** 换完马上用 PMC 的就绪检查验一遍。PMC 原安装票的旧指纹 `9080d912…` 作废，按新文件重出。
2. 发布 WF-1（含迁移 0119）。迁移只加列、改一条白名单约束，不写数据。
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

1. 刘云龙设 `FINANCE_WFS_REPORT_STORES=HK2612`（别名表已有 HK2612），重启后端 / worker。只有这一家会排任务。
   任务中心打开这条的「启用」，不开「定时」；点「立即同步」：给 HK2612 排两类（结算报表、上个月仓储费）各一单，之后每次运行投 `batch_size` 步。
2. 每 5 分钟手动点一次（或短时开定时），看任务表：`queued → submitted → imported / empty`。
3. 核对：行数、账期、和领星账单仓储费合计的差额；任务 `warnings` 里 `known = false` 的条目逐条看。
4. **开定时前必须记录（审核 P2-1、P3-2）**：每店结算报表（45 天）的 ZIP 大小和下载步耗时（任务 `finished_at` 和 Celery 日志）；
   「列请求」返回的条数、有没有下一页（nextCursor）。ZIP 接近 3.5MB 或下载步接近 120 秒：把结算报表回看天数调小
   （环境变量，全名见 `PRPs/finance-wfs-fees-v1.md` §17，只认 14～45），超限的报表任务会直接记 `WFS_REPORT_TOO_LARGE` 不重试。

## 3A. 页面「立即拉取」（WF-2）

- 财务 → WFS 费用明细 →「立即拉取」：有 `action:finance:wfs-fees:sync` 权限才显示。等于在任务中心点一次「立即同步」，
  拉所有能拉的店（白名单 ∩ 子服务器 ∩ 店铺映射）今天该有的报表，今天已经排过的跳过；确认框写店数和类型。
- 按钮置灰的原因写在提示里：任务中心没打开 / 没有能拉的店 / 正在拉 / 今天都拉过且没有未完成的任务。
- 一次手动运行只排期 + 推进一步；后面的查状态、下载、导入靠任务中心定时。定时没开时（试跑阶段），页面提示「点一次只推进一步，报表生成要 7～20 分钟，请隔几分钟再点」，再点不会被拒，每点一次推进一步（终审 P1）。
- 「拉取记录」看每份报表的状态和错误码；页面上方提示线路未就绪（每 15 分钟自动重试）、近 7 天失败、最近一次运行失败。
- 试跑阶段（第 3 节）也可以用这个按钮代替任务中心「立即同步」；白名单只配试跑店时只会拉那一家。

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
| `WFS_REPORT_PAUSED` | 任务中心关了 / 店不在白名单 / 没子服务器 | 不调沃尔玛、不计失败；开关回来自动继续 |
| `WFS_REPORT_ROUTE_*`（`NOT_ROUTED` / `SSH_FAILED` / `EXECUTOR_MISMATCH` / `TOKEN_UNAVAILABLE`） | 线路没就绪，一定没发出 | 不计失败、15 分钟后再试；超过 1 小时任务中心标红：查子服务器、脚本指纹、Token 云函数 |
| `WFS_REPORT_ROUTE_NO_REPLY` / `_RESULT_UNKNOWN` | 请求已交给子服务器、没拿到可信答复 | 计一次远端失败；下单时任务记 `SUBMIT_UNKNOWN`，下一轮先列请求找它，一小时内不重下 |
| `WFS_REPORT_EXEC_*` | 子服务器脚本拒绝或下载出错（如 `DOWNLOAD_HOST_DENIED`） | 计一次远端失败；拒绝类（QUERY / BODY / OPERATION_DENIED）说明代码和脚本版本不一致，交代码AI |
| `WFS_REPORT_TOO_LARGE` | 报表超过通道体积上限（ZIP 3.5MB） | 直接失败不重试；调小结算报表回看天数，或卖家后台下载后手动导入 |
| `WFS_REPORT_SUBMIT_EXHAUSTED` | 同一任务下单 3 次都没拿到请求号 | 第二天重排 |

## 8. 评价加速器（单独开关，默认关）

同样只走店铺子服务器。接口约定已放开（Rocky「放开」）：请求体只许 `{"filter": {"itemStatus": 枚举, "dateRange": "7DAYS" | "30DAYS"}}`，
主服务器契约和子服务器脚本都按这个形状校验。12-07 那次 400「filter must not be null」是发了空请求体。

上线顺序：
1. **HK2612 只读试拉一次**（Rocky 书面批，部署AI 按票，经子服务器）：`ENROLLED`、`7DAYS`，
   翻页到空为止（最多 10 页）；只打条数、字段名、状态分布，不打商品 ID / SKU / 名称，不入库。
2. 核对返回里**装商品的键、下一页 scrollId 的键**是不是代码认的写法（`review_accelerator.ITEM_KEYS` / `SCROLL_KEYS`），
   不是就先改代码。
3. 按票打开环境变量开关（全名见 `PRPs/finance-wfs-fees-v1.md` §17），每店每周一次；第一次拉完核对快照行数。

## 9. 回滚

关任务中心「启用」、或把店从 `FINANCE_WFS_REPORT_STORES` 拿掉即停：还没开始的步骤一次沃尔玛都不调（`WFS_REPORT_PAUSED`），
已经在发的那一步最多 150 秒做完。

**代码回退要连子服务器脚本一起换回旧版**（2026-12-12 之前是 `9080d912…`，旧版本 release 目录里的 `pmc_wfs/wfs_store_exec.py`），
先换脚本再重启，否则 PMC 建货件会 `WFS_STORE_EXECUTOR_MISMATCH` 停住。迁移 0119 降级在有评价加速器任务、有跳过存档的文件、
或快照写了 `date_range` 时拒绝，只能往前修。
