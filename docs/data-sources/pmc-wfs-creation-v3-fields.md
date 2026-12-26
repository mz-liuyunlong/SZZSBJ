# WM-SSH-01 字段字典 v3

PMC 负责，范围为确认单、票和子货件。原始来源键和请求摘要沿用网关受控审计，按操作、原号、attempt、UTC 时间追溯。字符串原样保留前零，不模糊清洗。除注明外非空，缺失或冲突一例即隔离，枚举未知禁写。件与箱正整数整除守恒，无币种。UTC 存储、台北展示、洛杉矶业务日，原发货日期规则不变。

|规范字段|类型和粒度|来源、转换、空值|
|---|---|---|
|source_account_ref / store_id|字符串 128 / 64，操作|本地打包单和审核映射唯一相等|
|inbound_order_id|字符串 40，票|本地分配后固定，平台 inboundOrderId 精确相等，分配前可空|
|shipment_id|字符串 32，货件|官方 shipmentId，同店同号唯一|
|platform_status|字符串可空，货件|官方 status 原值，缺省未知，不推断受理|
|fc|字符串可空|shipToAddress.fcName 优先，其次 shipNodeName|
|cartons|整数可空|shipmentItems 各 itemQty / vendorPackQty 求和，不可证禁止取唛|
|label_state|货件枚举|本地 labels.state，PENDING / FAILED / READY，核验后保存 PDF 和摘要|
|delivery_state|票枚举|本地提交证据 NOT_SENT_PROVEN / ACCEPTED / REJECTED，缺证 UNRESOLVED|
|retry_allowed|票布尔|整批状态、确认、权限、任务和通道交集，默认否|
|retry_block_code|票字符串可空|后端拒绝原因，允许才为空|
|capabilities|店铺动作对象|create / reconcile / labels 按独立动作计算|
|enabled / reason_code|布尔 / 可空字符串|有权且技术条件成立才启用并返回空原因|
