# ADS账单 · 八店查询及 CN2501 本机设备试点

已验证本机八店历史文件导入。设备接口仅限本机 CN2501，八店生产更新采用受控导入。产品范围见 [试点 PRP](../../PRPs/ads-billing-cn2501.md)，字段血缘见 [数据源决策](../data-sources/decisions/ads-billing-decision.md)。

## 入口与权限

任务中心 → 广告 → 沃尔玛 ADS 账单同步 · CN2501。复用 integration_sync 的配置、执行和来源范围权限，配置键 walmartAdsBilling。注册函数 app.modules.ads_billing.task.register(session) 仅用于迁移 0133 后的隔离库，默认同步和定时都关闭。客户端只在操作员明确启动时运行。禁止在批量采集期间启动。不得在生产加载测试映射。

页面入口为 /#/ads/sem/ads-billing。普通用户须具备 page:ads:billing:view、来源及财务店铺范围。系统超管可查全部已配置且映射有效的广告店铺。正式库取 ads:店铺编码，隔离库取 pilot:店铺编码，两者禁止混用。姓名从 store_names 读取。本机需单独准备 store_id 为 pilot:CN2501 的测试维表行。未向任何业务角色授权。操作说明见 [页面帮助](../../frontend/public/help/ads-billing.html)。

## API

下列路径以 /api/ads/billing 为前缀。统一返回 success、data、error、meta、request_id，金额原币 USD 保留 4 位小数。设备入口严格限定独立身份，使用短期进程凭据 ADS_PILOT_DEVICE_TOKEN 和每次任务的 X-ADS-Lease。仅限本机回环，禁止将本地接口暴露给公网。真实跨机传输需另行配 HTTPS、轮换及撤销机制。

| 方法与路径 | 输入 | data |
|---|---|---|
| POST /device/claim | 空对象 | 空任务或 run_id、lease、store_code、advertiser_id、start、end。日期为洛杉矶业务日，含首尾，最近 365 天至当天 |
| POST /device/{run_id}/heartbeat | 领取凭据 | 当前阶段，30 秒续约，租期 180 秒 |
| POST /device/{run_id}/result | Batch 或字符串 ADS_CAPTURE_FAILED | received、failed 或已发布回执。接收不表示发布 |
| GET /device/{run_id}/receipt | 领取凭据 | 阶段、inserted、updated、unchanged、lines、total |
| GET /invoices | 当前用户 | stores 列出授权店铺、编码和广告主，invoices 按 store_id 关联；返回币种和范围内最近成功时间。超过 4000 张显式报错 |
| GET /invoices/{invoice_id} | 版本 UUID | 当前版本活动行，按收费降序 |

Batch 包含账号、币种、日期窗口、UTC 采集时间、分段核对账单号 verified_ids 和 invoices。每单保留账单号、交易日、账期、状态、支付方式、票种、金额、投放总额、净额、税额、抵扣和 lines。每行含 campaign_id、campaign_name、source_system、source_system_id、charge、ad_spend。单店设备仅接收已支付普通账单、两种确认的支付渠道，禁止原始支付工具、登录信息、截图或 PDF。首轮不展示卡尾号。遇到空批、未知票种、疑似截断或金额差异时停止，不推测业务含义。

## 失败、恢复和回滚

401/403 检查身份、账户范围或设备配置；404 版本不可见；409 ADS_LEASE_CONFLICT 禁止旧领取者覆盖或同任务更换报文；413/422 检查单包大小与结构。ADS_REVIEW_REQUIRED 保留上次发布。设备掉线时先核查任务状态，未过期可续传相同批次。过期需重新授权，禁止改写待传包。任务中心每次同步按事件记录。核对失败时整批回滚，成功后清空暂存正文。

停止客户端及该任务调度，撤销试点身份。保留账单历史，禁止自动修改财务数据。仅对空或已备份且获准销毁的隔离库使用 Alembic 降级至 0132，显式处理既有配置。云端、正式店铺映射、跨机证书、常驻服务及多店并发不在试点内。

## Windows 已下载文件回传

2026-12-23 确认先处理 CN2501 的现成文件，保持原采集脚本不变。仅限本机隔离试点。此模式没有紫鸟调用或 PDF 处理，也不安装开机启动项。

1. 准备隔离 PostgreSQL、Redis、本机 API（127.0.0.1 端口 58123）和监听 integration 队列的 Celery Worker。若启用专用执行或控制队列，另行启动对应消费者。注册单店配置，启用任务并保留定时关闭。在 API 与 Windows 启动会话中注入相同的独立 ADS_PILOT_DEVICE_TOKEN，禁止写进 BAT。Windows 需预装 uv 和 Python 3.13。
2. 运行 scripts\ads_billing\listen_files.bat，前台每 15 秒通过 claim 查询待领任务。加 once 只查一次，按 Ctrl+C 停止。监听器在当前 Windows 用户下加锁。中断时保留加密待传包，使用同一用户、隔离库及相同身份重新运行。设备不直接访问 Redis 或 PostgreSQL。
3. 在任务中心手动执行 CN2501。服务器通过 Celery 派发，交接表保存 waiting 状态。取得租约后，设备只读 D:\ziniao_downloads\by_store 下唯一的 CN2501-* 目录。可用 ADS_EXPORT_ROOT 指定同结构根目录。按 store_status.json 核对批次完成状态、广告主、笔数、行数和合计，核对 payment_activity_raw.json、payment_activity_summary.csv 和 invoice_details_json 中的逐单明细。文件间核对不证明平台无漏单。文件无效时直接失败，不切换到浏览器。
4. result 请求的 source 默认 live。windows_export 使用原列表文件修改时间作为采集时间证据，限手动任务、洛杉矶业务日与任务截止日一致。只允许新增或完全一致的重放。已有账单变更时整批回滚，需要另行复核。接收事件 ADS_EXPORT_RECEIVED。后台核账通过后，账单与活动明细在同一事务内写入 fact_ads_billing_invoices 和 fact_ads_billing_invoice_items，清空暂存正文，回执 published 才计为成功。
5. 试点完成后停监听并关闭任务。247 演示站不开放设备接口。多店以及跨机传输尚未启用。

## 八店受控导入和生产验收

后续确认范围以 PRPs/ads-billing-cn2501.md 的八店扩展为准。0134 合并迁移分支，0135 只登记 page:ads:billing:view，不自动分配。GET 列表和明细均按现有 source_account 权限筛选。无授权返回 403，不可见版本或跨店明细返回 404，映射漂移返回 409。每店导入时登记默认关闭的配置。正式来源为 ads:店铺编码，维表须能按 primary 来源、Walmart 平台与编码前缀唯一匹配正式店铺。负责人确认现有八个 Walmart 广告账户的账单均为 USD。按店铺编码与广告主 ID 绑定校验美元批次及明细。领星店铺币种仅为主数据属性，不作为广告账单币种或换汇依据。保留正式店铺唯一匹配、金额核对和来源权限。单店领取、续约和设备回传在生产始终拒绝。

本机运行 scripts/ads_billing/import_files.py，参数依次为 baseline 或 observe、by_store 目录、受限状态目录、原采集脚本目录。需使用 Python 3.13 及 backend 依赖，PYTHONPATH 指向 backend。此入口仅允许回环隔离库 ads_cn2501_files。baseline 读取原有成功导出，observe 复用本地适配器逐店查询完整历史至当天，按两个子窗口比对 ID，补拉新增、变化及未支付明细。若窗口被占用，退出码 20。仅存必要金额和活动数据，不写入项目目录。成功后每个批次以 run_id 归档；失败的 pending 文件禁止发布。财务汇总与结算表均不修改。

正式导入前由发布负责人确认目标提交已部署、迁移完成、具备恢复点。使用已部署代码和受控标准输入逐店传递白名单 StoreBatch，不复制原始目录。每包包含 store_code、advertiser_id、currency_code、captured_at 和 invoices，最多 500 张。不得以单店设备凭据或数据库直连替代受控导入。运行 python -m app.modules.ads_billing.store_import 默认执行预演并回滚，在核对映射、笔数、金额、差异后同一包加 --commit 才正式写入。导入顺序为基线、日期递增的成功回执，按店事务，失败暂停该店、保留旧版。已发布的同内容重放不重复写入，版本变化需比当前采集时间新。核对来源、run_id、已发布张数与活动行、可见店铺和越权拒绝。出现异常先停止导入，使用保留的历史版本按审批方案纠正，不直接删除事实。

平台交易金额允许展示抵扣前或抵扣后的值。含税净额使用 net_billable_amount + tax_amount，只有 PAID 进入按支付方式统计的净额，PENDING、FAILED 仍可查看。空抵扣值仅在投放额等于净额时按零核对。

## 八店每日派发与日志

八店正式来源使用专用 Redis 设备通道，开启条件及回退见 [运维步骤](../runbooks/ads-daily-queue.md)。上面的 CN2501 设备 HTTP 端点和 listen_files.bat 仅适用于本机试点，不能用来启动正式监听。

读取需 integrations:read 与对应 ads:店铺编码的来源范围，沿用统一信封和任务中心原有分页。设备凭据不授予网页权限。

- GET /api/integrations/sync-tasks/dashboard 的 latest_runs 及 GET /api/integrations/sync-runs 的 items 提供可选 ads_billing_progress、ads_execution。可按 interface_key=walmartAdsBilling、source_account_ref=ads:CN2501、trigger_type=schedule 过滤列表。
- GET /api/integrations/sync-runs/{run_id} 对已授权的运行附加 ads_execution.steps。store 为维表店名或编码，progress 为阶段，captured_at 是每日成功批次的采集时间，received_at 是最近记入服务端的步骤时间或运行终态时间。成功时 inserted、updated、unchanged 为账单数，lines 为该批明细总行数。失败与等待期间不返回虚假的零值。
- steps 按顺序最多 200 条。at 为接收时间，action 为服务端白名单动作，elapsed_ms 为本次采集累计毫秒，count 和 http 为汇总数量及响应状态，未记录时取零。设备心跳、凭据、完整浏览器日志、路径与账单正文不进入展示字段。
- 401 未登录，403 无读取权限，404 运行不存在或不在来源范围，422 参数错误。ADS_OFFLINE 表示六小时未领取，ADS_BUSY 表示专机被占用，ADS_BLOCKED 表示平台拦截，ADS_TIMEOUT 或 SYNC_LOCK_LEASE_EXPIRED 表示超时。ADS_VALIDATION 和 ADS_STORAGE 表示未通过数据校验或写入失败，保留原发布版本。
