# ADS账单 · CN2501 本机试点

状态为本地开发，尚未实采验收。产品范围见 [试点 PRP](../../PRPs/ads-billing-cn2501.md)，字段血缘见 [数据源决策](../data-sources/decisions/ads-billing-decision.md)。

## 入口与权限

任务中心 → 广告 → 沃尔玛 ADS 账单同步 · CN2501。复用 integration_sync 的配置、执行和来源范围权限，配置键 walmartAdsBilling。注册函数 app.modules.ads_billing.task.register(session) 仅用于迁移 0133 后的隔离库，默认同步和定时都关闭。客户端只在操作员明确启动时运行。禁止在批量采集期间启动。不得在生产加载测试映射。

页面入口为 /#/ads/sem/ads-billing。后端校验 page:ads:billing:view 和来源范围 pilot:CN2501，试点只服务此单店。姓名从 store_names 读取。本机需单独准备 store_id 为 pilot:CN2501 的测试维表行。未向任何业务角色授权。操作说明见 [页面帮助](../../frontend/public/help/ads-billing.html)。

## API

下列路径以 /api/ads/billing 为前缀。统一返回 success、data、error、meta、request_id，金额原币 USD 保留 4 位小数。设备入口严格限定独立身份，使用短期进程凭据 ADS_PILOT_DEVICE_TOKEN 和每次任务的 X-ADS-Lease。仅限本机回环，禁止将本地接口暴露给公网。真实跨机传输需另行配 HTTPS、轮换及撤销机制。

| 方法与路径 | 输入 | data |
|---|---|---|
| POST /device/claim | 空对象 | 空任务或 run_id、lease、store_code、advertiser_id、start、end。日期为洛杉矶业务日，含首尾，最近 365 天至当天 |
| POST /device/{run_id}/heartbeat | 领取凭据 | 当前阶段，30 秒续约，租期 180 秒 |
| POST /device/{run_id}/result | Batch 或字符串 ADS_CAPTURE_FAILED | received、failed 或已发布回执。接收不表示发布 |
| GET /device/{run_id}/receipt | 领取凭据 | 阶段、inserted、updated、unchanged、lines、total |
| GET /invoices | 当前用户 | 店铺、编码、广告主、币种、最近成功时间和当前账单；超过 500 张显式报错 |
| GET /invoices/{invoice_id} | 版本 UUID | 当前版本活动行，按收费降序 |

Batch 包含账号、币种、日期窗口、UTC 采集时间、分段核对账单号 verified_ids 和 invoices。每单保留账单号、交易日、账期、状态、支付方式、票种、金额、投放总额、净额、税额、抵扣和 lines。每行含 campaign_id、campaign_name、source_system、source_system_id、charge、ad_spend。只接收已支付普通账单、两种确认的支付渠道，禁止原始支付工具、登录信息、截图或 PDF。首轮不展示卡尾号。遇到空批、未知票种、疑似截断或金额差异时停止，不推测业务含义。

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
