# WFS 待创建货件 API（C2a 只读列表 + C2b 建货件，迁移 0114）

> 「模拟分箱」只核对数量，不占箱、不建单。「预览分仓」调用 Walmart 试算。弹窗自动核对分箱，调整箱数、计划票、地址、类型或日期后自动重新核对。核对通过即可点「确认创建」提交 Walmart，失败时可点「重新核对」。成功后在「已创建货件」查看。生产沿用动作权限、店铺授权、回查任务就绪和防重复校验。仅已确认未发送的失败票可按权限重试，结果未知先回查。

2026-12-25 更新，见 [WM-SSH-01](../../PRPs/pmc-wfs-creation-v3.md)。复用统一 `SuccessEnvelope`。C2a 不调领星、不调 Walmart，也不写任何表。

## 权限与范围

前缀 `/api/pmc/wfs/pending-packing`。查看需 `page:pmc:wfs-pending-packing:view`。`action:pmc:wfs-pending-packing:create`用于确认创建。两个权限都不默认授予任何角色。打包单按用户的来源账号范围和店铺数据范围过滤。

## 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/rows` | 一行 = 一个打包单 × 一个货件。待创建行：惠州仓（16168）已审批、已点打包完成、还有箱子没被货件占用的打包单（被挡住的也列出并写明原因）；货件行：`ops_wfs_creation_tickets` 每票一行，建成后每个货件一行。参数：`store_id`、`keyword`（PK / SKU / ItemID / GTIN / MSKU / 单号 / 货件号；另可搜发货单号和运单号）、`only_test`、`completed_from` / `completed_to`（北京日期）、`statuses`（可重复：`pending` / `submitting` / `failed` / `created` / `shipped`）、`only_overdue`、`page`、`page_size`（≤200）。返回 `items`、`total`、`counts`（五种状态 + `overdue`）。 |
| GET | `/options` | 店铺下拉（`dim_lingxing_stores`）和标红天数 `overdue_days`（固定 3）。 |

## 预览分仓

POST `/api/pmc/wfs/pending-packing/inbound-preview`。请求沿用分票参数和订单版本，传入已核对的 preview_hash、source_account_ref、ticket_number（从 1 开始）、address_id、return_address、expected_delivery_at（含时区）和 idempotency_key（本次操作 UUID）。每次只预览一票，单票最多 20 个商品。货件类型无需传入，服务端不指定 ITS，比较同一响应中的可用方案。

需要页面查看和 preview 或 create。校验来源账号、店铺、订单属性与地址，拒绝测试单。后端通过公共网关 V3 使用仅限本店的 wfs_inbound_preview 操作，沿用委托、POST 审计、幂等和限流。只返回标准信封，meta.estimated 为 true。无建单、任务投递、占箱或 SP 写回。

| 字段 | 口径 |
|---|---|
| ticket_number、units | 计划票序号、本票商品件数 |
| ordinary、its | selfMirroring、inbound。status 为 available 或 unavailable |
| destinations | node、fc、address 来自 shipNode、shipToAddress.fcName 和地址分量 |
| items | sku、gtin、units 取 vendorSku、productId、itemQty。逐 SKU 和 GTIN 核对件数 |
| fee、total_fee | amount 为十进制字符串，currency_code 为币种。优先仓级费用，否则只合计完整同币种明细。缺失为 null |

拒绝越权 403，箱位或身份变化 409，非法参数 422，限流 429，平台返回无效 502，网关不可用 503。失败时不回退到建单。参考 [Walmart 美国站官方说明](https://developer.walmart.com/us-marketplace/docs/fetch-inbound-preview)。

## 起算日（Rocky 2026-12-08）

只列打包完成（北京日期）不早于起算日的打包单；更早的历史单不列入、不在系统里补建。起算日由服务器环境变量 `WFS_PENDING_FROM`（YYYY-MM-DD）设置，默认 2026-12-08（国内仓 D1～D4 生产上线当天）。因此生产首日页面只会出现 12-08 及以后在新系统里点了打包完成的单；在那之前仓库还用老办法装箱，生产库里没有这样的历史单。本机预览可把起算日调早以看演示数据。

两个端点的 `meta`：`creation_enabled`（兼容字段，网关可构建）、`creation_reason`（按钮置灰原因）、`can_create`、`can_view_store_settings`（决定是否显示「WFS 店铺设置」按钮）、`pending_from`（起算日）。

## 标红

打包完成（北京日期）到今天满 3 天、还有箱子没建货件的待创建行 `pending.overdue = true`（被挡住的单也算，Rocky 2026-12-08），页面标红「打包完成 N 天未建货件」。天数固定，不做设置页（Rocky 2026-12-08）。

打包完成人、确认创建人都显示姓名（`completed_by_name`、`created_by_name`，取 `app_users`）。

## 国内仓联动

一旦打包单有箱子被货件占用（`ops_wfs_box_holds` 有行），国内仓改装箱 / 换箱 / 改报关 / 打包完成 / 未装处置返回 409 `WFS_BOXES_OCCUPIED`；备注、补入库单、同步不受影响。

## 表（迁移 0114，不写数据）

`ops_wfs_creation_operations`（一次确认创建）、`ops_wfs_creation_tickets`（计划货件，`inbound_order_id` 唯一）、`ops_wfs_box_holds`（箱子占用，同一箱只能占一次）、`evt_wfs_creation_events`（只追加记录）。任一表有数据时拒绝回退到 0113。

## 公共网关 V3 · WM-SSH-01

所有操作均需页面查看权并校验来源账号、店铺和对象范围。下表动作前缀为 `action:pmc:wfs-pending-packing:`。系统认定的超级管理员放行业务权限，仍受网关、映射、箱位、租约、审批和台账约束。普通管理员依权限判断。沿用数据中心 API 文档入口及 `data_center.api_docs.view`。不返回网关地址、审批引用或原始报文。

|方法|路径|动作|语义|
|---|---|---|---|
|GET|/creation-defaults?source_account_ref=&store_id=|preview 或 create|店铺、通用、系统默认值依次回退，日期按北京原规则|
|POST|/allocation-preview|preview 或 create|同店多单 additional_selections，版本校验，返回 preview_hash|
|POST|/creation-operations|create，多票另需 batch|来源账号和 UUID 幂等，原内容返回原操作，异载荷拒绝。复核订单、分配和箱版本后占箱|
|GET|/creation-operations?order_id=|view|主单或参与分配的操作记录|
|GET|/creation-operations/{id}|view|本地票、货件、平台状态和能力|
|POST|/creation-operations/{id}/actions|与 action 同名|只接收 retry、reconcile 或 labels，禁止传待重发集合|
|GET|/creation-operations/{id}/labels/{shipment_id}|download|读取 READY 文件，不外呼|
|POST|/creation-operations/{id}/labels/{shipment_id}/print|print|读 READY 文件并记次数与操作者，不外呼|

JSON 沿用 success / data / error / meta / request_id，下载与打印返回受控二进制。defaults 和详情的 meta.capabilities 分 create、reconcile、labels，各返 enabled 布尔与 reason_code 字符串或 null。无店铺上下文禁用，旧 meta.creation_enabled 不代表单店可用。retry 独立于 create 和 batch，按 tickets[].retry_allowed 和 retry_block_code 判断。delivery_state 取 NOT_SENT_PROVEN、UNRESOLVED、ACCEPTED、REJECTED。shipments[].platform_status 可空，label_state 为 PENDING、READY、FAILED。旧字段缺失、未知或相矛盾不得推断可以写入。

### 恢复与任务中心

walmart / wfsCreationResultPoll 沿用执行族 wfs_creation。确认和重试前检查登记、出站、启用、每三分钟 cron 与最近七分钟成功定时消费记录。新建或重试只发已确认快照。立即派发使用版本、操作 ID 和动作，定时处理漏派发，任务重投不产生重试资格。每次平台调用前续验租约。

受保护公共工厂只用 V3，逐店映射唯一且须在网关委托范围，按动作限单店系统身份。系统识别的超级管理员拥有全部业务权限。普通用户按页面、动作、来源账号和店铺授权。单票需要 create，多票同时需要 batch。手动回查、重试、补唛分别要求 reconcile、retry、labels。创建成功后沿用自动取唛流程，下载和打印分别鉴权。旧的三个环境变量不参与决策。meta.creation_mode 仅为旧客户端兼容值（网关可用时 batch，否则 off），不得据此授予权限。

- 创建 POST wfs_inbound_shipment_create，原号固定，键 create:<原号>。先查冲突，出站前持久标记，202、429、断连、无法确认的拒绝及保存异常均保箱。成功或明确拒绝不再提交。仅本次调用前确证未发且无相悖台账才可释放；重试时锁定整批，逐票重算资格、核原摘要和版本并重新占箱，全批无未决才处理合格票。
- 回查 GET inbound_shipments，按提交日覆盖时间窗、店铺和原号逐页核对。网络错误、404 和解析异常不算空，180 秒间隔，十次空后 UNKNOWN 保箱转人工。晚到结果须核对台账店铺、动作、请求摘要、审批和调用身份。回查永不触发创建或取唛。
- 平台取唛 POST wfs_shipment_label，独立审批台账。按货件箱数守恒，混装归属不明禁取。受保护响应上限 6 MiB，封装后可用 PDF 空间可能更小。按货件号和可提取的 Box / Carton 序号及总数逐页校验，缺证或图像不可读时拒绝存档。存摘要和受控副本，READY 不覆盖。失败仅补唛。

### 错误

401 未登录，403 FORBIDDEN 或 DATA_SCOPE_DENIED，越域对象 404，参数 422。409 包含 WFS_NO_ELIGIBLE_BOXES、WFS_RETRY_UNSAFE、WFS_STORE_MAPPING_AMBIGUOUS、WFS_STORE_NOT_MAPPED、WFS_STORE_NOT_ENABLED、WFS_REVIEW_REQUIRED，既有冲突如 IDEMPOTENCY_KEY_REUSED 仍见 details.reason。503 包含 WFS_CREATION_TASK_NOT_READY、WFS_WRITE_PAUSED、WFS_GATEWAY_UNAVAILABLE、WFS_READBACK_UNAVAILABLE、WFS_LABEL_UNAVAILABLE。异步结果看票级 WFS_RESULT_UNKNOWN、WFS_REVIEW_REQUIRED、WFS_LABEL_UNAVAILABLE、WFS_LABEL_INVALID，不将失败状态当成重试许可。

建单成功后，取唛暂停时新文件保持 PENDING，不增加票级错误。已有失败原因及 READY 文件保留。服务拒绝、传输异常或无法确认箱数归属记 WFS_LABEL_UNAVAILABLE。收到文件后校验不合格记 WFS_LABEL_INVALID。上述情况均保持货件 SUCCEEDED。恢复后仅通过原 actions 的 labels 补缺，成功后清除箱唛错误，不触发 CREATE。

任务必须持有同一有效租约并处于运行中。失租后停止当前任务，不以票级平台错误覆盖已回收状态。已登记尝试未取得可靠终态的创建票保箱并按原号回查。主机最后校验后的冻结和云端转发仍有风险，采用方案 A 核对单票受理、保箱和新旧版本隔离。切换前隔离旧消费者和存量连接，核对未决任务。旧环境变量不能停写。

## 方案 A · GET /rows
成功货件的 shipping 提供 message、last_seen_at 和 dispatches。每张发货单含 code、status、shipped_at（优先 actual_delivery_at，其次 delivery_at）、provider_id、numbers 和 last_seen_at。时间按 UTC 返回。作废单不参与发货判断、主单选择或物流查询。有效单中优先选已发货的单据，按实际发货时间（缺失时用领星发货时间）从早到晚排列，无时间的排在同状态组最后，同时间按单号排序。明确待发货的单据不显示发货时间。货件头残留的单号仅在同账号、店铺、货件的明细确认作废时排除。仅有关联作废单时 dispatches 为空，状态为 created。无对应货件时仅提示等待同步。未映射店铺、缺失记录和不属于该来源账号的 SP 不作发货凭证。

已关联且单号齐全、所有有效 SP 均为已发货、已签收或已完成时计入 shipped。状态为空值且有发货时间可作为补充证据。部分发货或待核实仍计入 created。计数在状态筛选和分页前计算。账号、店铺及权限校验与原列表相同。回退本切片无需迁移。

## 按箱规拆箱

分箱请求主单和 additional_selections 各单可传 selected_lines 数组，每项含 line_id（本单装箱行 UUID）和 boxes（正整数）。行号不可重复，合计必须等于本单 selected_boxes。结构错误返回 422，行不属于本单或余量不足返回 409。按箱规行内可用箱序取箱，不跨行补足。省略数组沿用原顺序。

## 已创建货件

前缀为 `/api/pmc/wfs/pending-packing`。沿用 `page:pmc:wfs-pending-packing:view` 以及来源账号与店铺交集。无授权返回 403，不在范围返回 404。无数据库迁移。

- GET `/rows` 旧页显式传 statuses=pending、submitting、failed。新页传 created_only=true 及 statuses=created、shipped，合并成功票和当前已映射的领星历史货件（含已取消）。相同来源账号、店铺及货件号在筛选前优先保留成功票。历史行 source=lingxing，platform_status 为平台状态，history_items 含 sku、msku、gtin、product_name、declared_qty。按领星创建日期筛选，件数为申报合计，缺项留空。order_id 为分组键，不可用于请求本地创建记录。历史行 ticket、label_state 和箱数为空，不计入箱唛筛选及待处理数。其余行 source=system。可选 created_from、created_to（确认日期，台北时间含首尾）、shipment_type（normal/its）、destination、dispatch_filter（unlinked/linked/shipped）、label_filter（attention/ready/printed）。保留原 store_id、keyword、page 和 page_size（1 至 200）。统一响应 data 额外含 destinations 与 created_counts（all、unlinked、linked、shipped、attention，按非状态筛选统计）。items 含 shipment_type、shipment_boxes、shipment_units、group_count，未知数量为 null。旧票缺分仓件数仅在箱规一致且总量吻合时换算。原有订单和领星关联依据不变。
- POST `/label-batch` 请求样例 `{"action":"print","items":[{"operation_id":"00000000-0000-4000-8000-000000000001","shipment_id":"EXAMPLE1"}]}`。action 为 download 或 print，另需 `action:pmc:wfs-pending-packing:` 加对应动作。限 1 至 200 个不重复的操作与货件组合，源文件合计最多 64 MiB，返回合并 PDF 二进制。缺失、越权或损坏整批失败。打印复用 label_printed 事件和打印次数，按操作 ID 顺序加锁，合并成功后一次提交。422 为请求不合法或过大，409 为文件无效。重试打印前先核对打印次数。
- 导出本页在浏览器生成 Excel，仅对有 download 权限的用户显示，不追加读取。回滚时先回退前端再回退接口。历史打印审计保留。

## 分仓回执与创建箱数

预览只收到待核验回执时返回 HTTP 502，错误码 WFS_PREVIEW_RECEIPT_ONLY。没有方案可展示，未创建货件。管理员需核对店铺执行器版本及预览契约。创建收到此类回执时保留原票回查，不重发。

预览和创建按同一票计算箱数、每箱件数与总件数。例如 4 箱各 5 件对应 vendorPackQty 4、innerPackQty 5、itemQty 20。

若创建响应只含 shipmentId 而没有回显 inboundOrderId，按原单号立即回查，店铺、原单号和完整货件号集合一致才能确认。空结果或冲突保留待核验状态，不重发创建。

## 目的仓提醒（只读）

POST inbound-preview 的每个方案按目的仓返回 destination_info。GET rows 在 created_only=true 时支持以下两个筛选，并在分组计数和分页前生效。未创建的记录不参与筛选。

- route_status 对应 destination_info.status。normal 为去除首尾空白且转大写后等于 LAX2T，exception 为其他非空仓码，pending 为缺失。
- warehouse_kind 对应 kind，取 standard、bulky、transfer、hybrid、returns 或 unknown（[仓码表](../data-sources/pmc-wfs-creation-v3-fields.md#货件管理仓码对照)）。basis 为 verified、preview 或 unknown。预览按本次目的仓的可分拣属性推定，只有一项为真且另一项为假才推断。已创建和看板只用已核实的仓码资料，未确认时均为 unknown。
- 沿用原店铺与账号范围、查看和预览权限。无需新权限。筛选参数不合法返回 422。创建请求、费用计算、地址、任务和审计不变。

### 整票回查
POST `/api/pmc/wfs/pending-packing/creation-operations/{ident}/tickets/{ticket_id}/refresh`，需要页面查看和 reconcile 权限，按账号、店铺限制。返回 ticket_id、statuses、released_boxes、cancelled。409 表示关联或回查不完整，502/503 表示平台不可用。仅 Walmart 全部子货件已取消时原子释放本票占箱并记录 shipment_status。已取消再次刷新释放 0 箱。回退代码不会恢复占箱。

### 取消整张入仓单
POST `/api/pmc/wfs/pending-packing/creation-operations/{ident}/tickets/{ticket_id}/cancel`。需查看和 action:pmc:wfs-pending-packing:cancel，沿用账号店铺范围。提交 inbound_order_id、完整 shipment_ids、reason、confirmed=true，返回 ticket_id 和 state。requested 待任务回查审批条件，verifying 已进入发送阶段，cancelled 已取消。列表 cancellation=blocked 表示状态不允许。403 权限不足，409 单号、占箱或范围已变化，422 参数无效，503 任务或网关不可用。

### 货件管理

GET pending-packing/rows 使用 created_only=true 时返回 distribution（按筛选后全部页的 fc、destination_info、total、active 统计，active 排除关闭和取消）。具备原作业和看板查看权限时，支持 hide_tests、status_group、tracking_type、arrival_source、in_transit，并在 items[].tracking 返回当前发布的到仓、可售、签收日期及收货、上架数量等。未发布、来源账号或店铺或货件号不匹配、无看板权限时 tracking 为空。仅看板权限继续使用原只读接口。产品视角沿用原产品接口。动作权限不变。
