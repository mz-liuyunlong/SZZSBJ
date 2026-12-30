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

## 分仓预览与建单请求

按票汇总同一卖家 SKU 的整箱商品，itemQty 为总件数，innerPackQty 为每箱件数，vendorPackQty 为箱数。件数须整除，合计箱数须等于本票分配数。来源见 [Walmart Create Inbound Shipment](https://developer.walmart.com/us-marketplace/reference/createshipment)。这里是请求字段，平台回查结果沿用上表的独立读取规则。

新确认快照保存 case_count_version = 1。旧快照回查同时核验新旧两种精确请求摘要，仍须核对店铺、操作、原单号、审批引用和执行身份。旧算法仅用于匹配历史摘要，不再用于发送。

## 目的仓判定

按 [Walmart 分仓预览](https://developer.walmart.com/us-marketplace/docs/fetch-inbound-preview) 的 shipToAddress.fcName 识别仓码，领星历史取 fc_code。保留原始显示值。规则在 destination_rules.py 中集中维护。仓码为空时不判异常。非默认仓与大件仓相互独立，不使用州、货件类型或仓码后缀推算仓型。

isSortable / isNonSortable 仅是本次方案的分拣属性。按业务展示约定，严格布尔 true / false 提示标准仓，false / true 提示大件仓；其他组合为待核实。这是推定，不是永久仓库档案。已核实映射优先，对照表如下，不把示例或本次预览写回历史。无新增落库字段。

### 货件管理仓码对照

依据业务方 2026-12-30 提供的 WFS 仓库分布图，按图中标签和颜色录入。图片没有生效日期，标准、大件的汇总为 13、9，逐码计数为 14、10，以下按逐码识别，后续以业务核实为准。

| 仓型 | 仓码 |
| --- | --- |
| 标准仓 | LAX1S LAX2S PHX1S DFW5S DFW6S ORD1S IND3S KY1S MEM1S ATL1S MCO1S PHL1S PHL5S NJ3S |
| 大件仓 | SMF1N SLC1N LAX2N DFW2N IND2N CVG1N BNA1N ATL2N MCO2N PHL2N |
| 中转仓 | SMF1T LAX2T IND2T NJ3T |
| 混合仓 | MCI1 ATL3 PHL4 |
| 退货仓 | KY1R PHL2R |

仅 LAX2T 正常。未列出的非空仓码也提示异常。仓型提醒不改变创建、计费或取消规则。
