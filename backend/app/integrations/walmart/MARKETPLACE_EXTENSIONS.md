# 美国站新增操作核对与发布

[逐项核对表](../../../tests/marketplace_extensions_review.csv)列出 88 个 API 和报表操作、21 个新 Feed。方法、路径和请求字段按对应美国站参考页核对，限额另查[官方限流表](https://developer.walmart.com/us-marketplace/docs/rate-limiting)。多个操作可以共用同一路径。表中的额外参数不重复列出网关生成的令牌、市场、服务名和请求跟踪号。请求体列只列无条件必填的顶层字段，条件校验以契约和测试为准。保守值和店铺实际可用额度可能不同。

## 参考资料中的差异

- 美国站的 [WFS 订单](https://developer.walmart.com/us-marketplace/docs/get-all-orders)使用 `GET /v3/orders`，指定 `shipNodeType=WFSFulfilled`。新入口为 `orders_wfs_list`，与普通订单共用限额。原始清单保留历史路径供追溯。
- WFS 的单接口参考与汇总限额表在部分版本和方法上存在差异。采用接口页的路径、方法和版本头。建议发货量支持 GTIN 或 SKU 列表，参考页在 GTIN 选项下标为必填。联调分别验证这两种请求。
- [生成标签](https://developer.walmart.com/us-marketplace/docs/generate-label)接收 PDF。[下载标签](https://developer.walmart.com/us-marketplace/docs/download-label)收到 202 时等待后再查，不存空文件。
- 两种激励报名按 Feed 表较低的日限额处理。通用商品上传和限额表确认了部分 Feed 名称，未提供全部专属样例。上传前按业务项目和品类版本验证文件内容，尤其是 OMNI_MAINTENANCE、MP_ITEM_PRICE_UPDATE、MP_WFS_MAINTENANCE。文件类操作离线检查上传封装、类型和大小。
- 报表创建新增入口共用本地每分钟一次的上限。调用方还需按报表类型控制申请频率、保存申请编号和回查，不能把查询类 POST 当作已授权写入。

## 已有接口的兼容性调整

原有 119 项与新增 109 项合计 228 项，按请求方法和路径去重后为 196 组。原操作名保留。自定义调用方升级前请检查以下变化。

- WFS 货件查询使用 `fromCreateDate` 和 `toCreateDate`，传 UTC 时间，如 `2026-10-01T00:00:00.000Z`。库存流水使用 `startDate` 和 `endDate`，传年月日。采集和货件回查已同步调整。创建入库单须提供退货地址，询价须传版本头，预计发货日按月/日/年填写。
- SEM 活动创建、更新使用 `metadata` 和 `itemsOperations`，业绩查询支持筛选、排序和分页。账单同步继续使用 `page`。选品、评价加速、商品质量、激励、商品查询和报表等参数样例见[回归测试](../../../tests/integrations/walmart/test_us_registry_catalog.py)。
- 配送设置查询改用 `/v3/settings/shippingprofile`，与配送资料查询共享额度。库存多节点查询的两个名称也共享额度。商品规格查询按较低的每分钟 3 次执行。商品搜索的 SPEC 模式还受每日 1000 次限制。
- 以下为本地保护值，仍需根据店铺实际响应调整。单笔退货与列表共享每分钟 50 次，对账日期和 JSON 明细与旧文件共享每分钟 100 次，商品质量计数和 WFS 数量更新各每分钟 1 次。常规报表申请共享每分钟 1 次，SEM_PERFORMANCE、WFS_STORAGE_FEE、SETTLEMENT 三类已有任务分别按每分钟 1 次控制。
- 单品改价仍不支持按 offer 覆盖促销，单品改库存不开放可售日期，通知状态更新不允许更换回调地址或凭据。更新请求格式不会自动授予写权限。

## 限流、写入校验与文件传输

- 商品搜索 SPEC 每次同时扣减店铺的分钟和每日额度。沃尔玛只返回一个剩余数时，无法判断属于哪个周期。SPEC 响应不据此覆盖两份余额。遇到 429 或剩余数为 0，只暂停该店的 SPEC 搜索。优先遵守重试或补充时间，缺失时等待 60 秒。并发到达的旧响应不能缩短已有等待时间。
- 发货、取消、订单退款、退货退款和多仓库存更新按明细校验。重复行号、重复仓号、请求体与路径的订单号冲突会被拒绝。发货使用毫秒时间戳，订单退款按美元负金额传递，多仓库存允许清零。调用方仍须回查订单状态、可退金额和实际库存。请求样例见[写入测试](../../../tests/test_walmart_marketplace_extensions.py)。
- 本次新增的 17 个批量上传和 11 个文件返回操作支持两种模式。未配置文件暂存时，小文件使用签名请求直接传输。上传请求体最多 2,800,000 字节，每个 multipart 文件预留 1,024 字节，下载原文件最多 3 MiB。较低的单接口上限、完整事件大小限制、授权和审计仍然有效。超限不截断，写入后遇到响应超限先回查，不盲目重试。
- 大文件需要独立、经批准的 TLS Redis 暂存服务，不能复用审批或限流服务。主项目、策略发布端、独立审批端和 SCF 执行端都要启用 `SZZSBJ_WALMART_FILE_STAGE_APPROVED=1`，分别按角色配置 `SZZSBJ_WALMART_FILE_STAGE_REDIS_URL`，执行端还要按店铺隔离。凭据只通过受控环境注入。启用或填写了暂存地址后，缺项、无权限或服务异常均停止传输，不自动切回小文件模式。原有专用暂存接口保持原要求。
- 传输模式和体积上限参与签名。切换模式前核对各进程配置，刷新缓存并按下节同步审批策略。验收要覆盖小文件、超限拒绝、授权和大文件往返，使用合成数据先演练。

## 发布与验收

1. 先构建、测试并发布配套的 SCF 执行包。旧执行包不能识别新增的签名字段。仅在已签名的契约指定时，执行端才使用该店已有凭据生成 Basic 请求头。业务方不能自行上传凭据。
2. 需要以下操作时，在主项目、策略发布进程和独立审批端设置相同的私有环境变量 `SZZSBJ_WALMART_MARKETPLACE_IDENTITIES`。内容是按店铺代码索引的 JSON 对象，每家店的值为下表所列字符串字段的集合。禁止把原值写进仓库和日志。SCF 无需设置此变量，签名契约只包含按店计算的摘要。
3. 如使用限制环境变量的发布工具，先确认它能在受控环境读取该配置。重启相关进程以刷新缓存，按现有流程预览、核对并同步审批策略。确认没有意外撤销原有操作，使用只读请求做验证。未配置某店所需字段时拒绝该店对应操作，其他入口不受缺项影响。
4. 上线前验证标签文件、跨店拒绝、分页和实际限流响应。写操作沿用逐店授权、幂等和回查流程。离线验证不证明店铺权限、真实文件内容或写入结果。

| 操作 | 私有配置字段 | 调用参数 |
| --- | --- | --- |
| tax_forms、tax_form_download | wm_partner_id、wm.tenant_id | WM_PARTNER_ID、WM.TENANT_ID |
| mcs_channel_get | loggedinuser、partnerId | loggedInUser、partnerId |
| mcs_channel_update | loggedinuser | loggedInUser |
| wfs_unpublished | wm_audit.origin_source | wm_audit.origin_source |
