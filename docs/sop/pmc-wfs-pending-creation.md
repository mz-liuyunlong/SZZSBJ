# 待创建货件 SOP（PMC → WFS → 待创建货件）

> 「模拟分箱」只核对数量，不占箱、不建单。「预览分仓」调用 Walmart 试算。弹窗自动核对分箱，调整箱数、计划票、地址、类型或日期后自动重新核对。核对通过即可点「确认创建」提交 Walmart，失败时可点「重新核对」。成功后在「已创建货件」查看。生产沿用动作权限、店铺授权、回查任务就绪和防重复校验。仅已确认未发送的失败票可按权限重试，结果未知先回查。

适用页面：`/pmc/wfs/pending-packing`（页面键 `pmc_wfs_pending_packing`）。页面帮助：`/help/pmc-wfs-pending-creation.html`。后端接口前缀：`/api/pmc/wfs/pending-packing`（保持 `/rows`、`/options`、`/creation-defaults`、`/allocation-preview`、`/creation-operations`、`/creation-operations/{id}`、`/creation-operations/{id}/actions`、`/creation-operations/{id}/labels/{shipment_id}` 及 `/print`）。

本页只调用同源后端接口；前端不直接连接 Walmart、领星、SSH 或任何外部服务，不新增业务路由。后端返回 `{ success, data, error, meta, request_id }`，能力与状态以后端 `meta` / 字段为唯一依据。

## 1. 页面做什么

- **待创建行**：国内仓打包完成、还有箱子没建 WFS 货件的打包单。被挡住的也会列出并写明原因，不能勾选。打包完成满 3 天还有箱子未建货件的标红（`overdue`，固定 3 天，不做设置）。
- **货件行**保留提交中和创建失败。成功及已发货记录移到 [已创建货件](pmc-wfs-created-shipments.md)，可查看分仓、下载打印箱唛及核对领星物流。
- **起算日**：只列打包完成日期不早于 `meta.pending_from` 的打包单；更早历史单不列入、不补建。
- 保留现有布局、筛选（店铺、状态、打包完成日期、关键字、只看测试单、重置）、统计卡、表格、创建弹窗和创建记录。

## 预览分仓

在原创建弹窗选择本店地址、预计到仓日和发货箱数，点击「预览分仓」。单票直接获取结果。多票时选好计划票，再点「预览本票」。本操作会把本票商品、数量、地址和日期发给 Walmart 试算，不占箱、不生成真实货件。

左侧为普通货件，右侧为 ITS。核对预计目的仓、每个 SKU 分配件数和 ITS 转运费。未提供表示平台未返回方案或费用，不代表免费。分仓和费用可能在正式建单时改变。

关闭后可调整地址、日期或箱数，再次点击获取新结果。测试单只能做本地测试。预览失败请先核对店铺权限、商品和箱规，限流时请稍后再试。请勿使用确认创建来测试预览。

## 2. 权限矩阵

权限键保持现有角色体系，不新增或修改授权。超级管理员以 `permissions` 含 `"*"`（或后端 `is_super_admin`）放行全部业务权限；网关委托、店铺映射、回查任务就绪、占箱和防重校验仍然生效。创建、分票、重试、回查、获取和补取箱唛均不读取业务开关环境变量。

| 动作 | 权限 |
|---|---|
| 页面 / 列表 / 选项 / 创建记录 / 详情 | `page:pmc:wfs-pending-packing:view` + 来源账号 / 店铺数据范围 |
| 勾选 / 默认值 / 分票预览 | view +（`preview` 或 `create`） |
| 单票创建 | view + `create` |
| 多票 / 批量 | view + `create` + `batch` |
| 失败重试 | view + `retry`（独立，不叠加 create / batch） |
| 立即回查 | view + `reconcile` |
| 补取箱唛 | view + `labels` |
| 下载箱唛 | view + `download` |
| 打印箱唛 | view + `print` |
| 「WFS 店铺设置」按钮 | `meta.can_view_store_settings` 或 `page:pmc:wfs-store-settings:view` |

动作权限键为 `action:pmc:wfs-pending-packing:<动作>`。前端 `may()` 保留 `"*"` 放行；后端仍逐请求校验。

## 3. 创建与预览

1. 勾选同一家店铺的待创建打包单（跨店铺不能同时勾选）。
2. 点「创建 WFS 货件」打开弹窗；默认值、退货地址、预计到仓日期和 ITS 按「WFS 店铺设置」（本店铺 → 全部店铺通用 → 系统默认）带出，弹窗内修改只影响本次。
3. 「核对分箱」按箱数和计划货件数量返回每票实际箱子和 `preview_hash`；确认创建时携带。箱规（长×宽×高 cm）与毛重（kg）仅展示固定两位小数（例如 `58.00×40.00×45.00 cm / 3.00 kg`），缺失或非法值显示 `—`；不改变输入、存储、计算精度、整数计数或接口字段。
4. 仅预览：有 `preview` 或 `create` 可勾选、预览、带出默认值；没有 `create` 时禁止「确认创建」，按钮旁和弹窗内常显原因。
5. 多票：确认创建需要同时具备 `create` + `batch`；无 `batch` 时候选弹窗提示且确认按钮禁用（预览后仍可核对分箱）。
6. 写入口只认 `meta.capabilities`，不由旧 `creation_enabled` / `creation_reason` 推断。旧字段仅兼容展示。

## 4. 状态与重试（禁止照搬旧逻辑）

### 4.1 新兼容字段

- `meta.capabilities`：`create` / `reconcile` / `labels` 各 `{ enabled: boolean, reason_code: string | null }`。**仅 `GET /creation-defaults` 与 `GET /creation-operations/{ident}`（操作详情）的 `meta` 含 `capabilities`**；`/rows`、`/options`、`POST /allocation-preview`、`POST /creation-operations`（确认）、`GET /creation-operations`（列表）、`POST .../actions`、箱唛下载 / 打印的 `meta` 均不含。前端分别读取：创建弹窗只用 defaults 响应的能力；创建记录为当前列表每个操作请求详情，用各操作**自己的详情响应**能力决定 retry/reconcile/labels（不合并列表、父页或动作响应 meta）；对应响应未载入 / 失败 / 缺失时 fail-closed。
- `tickets[]`：`delivery_state: "NOT_SENT_PROVEN" | "UNRESOLVED" | "ACCEPTED" | "REJECTED"`、`retry_allowed: boolean`、`retry_block_code: string | null`。只在 operations 相关响应（列表、详情、确认 / 动作返回）出现；`/rows` 的 `row.ticket` 不含这些字段，主表按“无权威明细只引导查看创建记录”处理，不推断、不显示重试。
- `shipments[]`：`platform_status: string | null`，可空，仅展示占位（缺失显示 `—`），不推断。

以上字段在 TS 类型中均为可选；缺失或类型不对时按缺失处理，不得当作安全可写。

### 4.2 规则

- **禁止**由旧 `status === "failed"`、`error_code`、轮询次数或旧 `FAILED` / `QUEUED` 状态推断可重试或可重建。
- `NOT_SENT_PROVEN`：唯一可能重试的状态；只有 `retry_allowed === true`、具独立 `retry` 权限、且同批无未决票、权威字段齐全时才能重试。
- `UNRESOLVED`：保持占箱；仅只读回查或转人工，不重发。
- `ACCEPTED`：禁止重建；只看记录、按权限下载 / 打印已存 PDF、按权限与能力补取箱唛。
- `REJECTED`：一律禁止重试、不重发；即使后端返回 `retry_allowed === true` 也不得显示或允许重试，只展示拒绝原因并引导查看创建记录或人工处理（批准 PRP §7.2）。
- **操作级重试**：入口只在创建记录（按一次确认创建的操作）展示「可重试 N 票」与「重试」；N 只统计 `NOT_SENT_PROVEN` 且 `retry_allowed === true` 的票（已拒绝不计入）。同批任一票为 `UNRESOLVED` 或权威字段缺失时不显示重试入口，并写明原因。后端复核整批集合并拒绝有未决票的提交。
- **详情新鲜度、身份、副单关联与权限隔离**：某操作的写入口（重试 / 回查 / 补取箱唛）只认该操作当前详情 queryKey 的最新成功结果（列表 / 详情 queryKey 均含查看者排序后权限签名与 scope，`refetchOnMount: "always"`、`gcTime: 0`）。首次加载、点击「刷新记录」、refreshAll、动作后重拉、15s 轮询或列表先回而详情仍挂起时一律视为未确认：不得用旧详情缓存或列表数据启用写入口，应禁用 / 隐藏写按钮、防御性不发任何 actions POST，并显示「正在（重新）获取操作详情与能力，暂不能重试、回查或补取箱唛」等原因；票的「投递与重试」列及操作列在该状态下不得残留旧/列表票据的「未发送已证实，可重试」「可重试 N 票」提示，改为待确认/刷新中/加载失败/身份不一致原因，待新详情成功且身份与能力均可解析后才按新 capabilities 与 tickets（含 `retry_allowed` / `retry_block_code`）重新判定（按操作分别生效）。详情刷新失败（503/500/网络）即使有旧成功缓存也按失败处理（禁用写入口+显示失败原因，不回退旧能力）。身份字段按后端 UUID 契约必填且严格（canonical 8-4-4-4-12 十六进制，大小写均可，不允许空白/畸形/非字符串）：CreationRecords 的 `orderId` prop 非 UUID 时不发起列表请求、不展示任何票据/动作并显示「当前所选订单身份无效，已拒绝加载与操作创建记录」；列表项 `op.id` 与 `op.order_id` 必须均为合法 UUID、`tickets` 必须为数组；列表项身份非法（缺失/空白/非 UUID/畸形）在构建详情查询前过滤（不展示其票据/货件、绝不请求 `GET /creation-operations/<非法id>`、不产生动作请求），显示「部分操作记录身份信息不完整或与当前打包单不一致，已拒绝展示与操作」，其他合法列表项仍正常。主单记录（`op.order_id === orderId`）完全保留现行列表/详情身份、fresh、能力与动作校验。副单关联记录（`op.order_id !== orderId` 的候选）按“箱段不重叠/逐关联票行/版本边界与占用上限”判定，取消“恰好一张含副单票”限制：a) 当前列表 queryKey 为新鲜 success（非 pending/fetching/error）且候选命中的当前列表结果；`orderId` 合法 UUID，当前 `/rows`（PendingCreationPage 传入 rows/rowsFresh/rowsError，必须 success 且非 pending/fetching/error）中恰有一条 `kind=pending`、`order_id=orderId`、`pending.order.id=orderId` 的所选待创建行；`occupied_boxes` 必须为有限正整数（`Number.isInteger && >0`）；`occupied_line_ids` 必须存在、为非空数组且每项为合法 UUID（任一缺失/0/负数/非整数/非数字/NaN/Infinity/空数组/非数组/含非 UUID 项即“列表或当前占箱证据不足”并预检拒绝）；`pending.order.box_set.version` 必须为正整数，`box_set.lines` 必须为非空数组且每项 `id` 为合法 UUID、`boxes` 为正整数、无重复 id；所选行 `store_id`（行与 pending.order 一致非空）与 `source_account_ref` 有效。b) 当前 `/rows` 中该操作所有 `kind=shipment` 行（`ticket.operation_id === op.id`）逐条校验：`ticket.operation_id`/`ticket.ticket_id`/`ticket.order_id`/`row.order_id` 均为合法 UUID、`ticket_id` 属于 `op.tickets`、`row.order_id === ticket.order_id === op.order_id`（主单 UUID）、行与票据 `store_id` 及票据 `source_account_ref` 与所选待创建行一致；任何一条畸形/不一致/不在 `op.tickets` 即冲突（即使还有其它合法行）。c) 对 `op.tickets` 中所有 `order_id===所选副单 orderId` 的每一个 range 逐条校验：`order_id`/`line_id` 为合法 UUID；`line_id` 必须 ∈ 当前 `occupied_line_ids` 且 ∈ 所选 pending 的 `box_set.lines`；`range.box_version === box_set.version`；`start`/`end`/`boxes` 均为正整数、`start<=end`、`boxes===end-start+1`、`end<=该 line.boxes`；任何一条缺失/非法/越界/未占用行均未确认（不得以 some 命中或混入未占行放行）。按 `(line_id, box_version, 箱序 start..end)` 展开副单箱段：同一箱序在同票或跨票/跨 range 重复出现即“副单分箱箱段重叠或重复”冲突未确认；同一 line 的不同箱序允许（合法拆票）；不同 line 不冲突。所有副单范围去重箱数并集不得超过当前 `selected.pending.occupied_boxes`（超过未确认；等于或小于且满足前置规则则允许）。含至少一个副单 range 的票为关联票（可多张合法非重叠票）；每张关联票在当前 `/rows` 中必须至少有一条身份一致的独立 shipment 行（`ticket.operation_id===op.id`、`ticket_id===该关联票 id`、`ticket.order_id===row.order_id===op.order_id` 主单、`row.store_id/ticket.store_id` 与 pending 行一致、`ticket.source_account_ref` 与 pending 行一致、UUID 合法）；同一关联票多条一致行（多货件）允许；非关联票不要求含副单且其行可缺失也可存在（若存在所有属于 op 的 shipment 行仍须一致且 ticket_id ∈ op.tickets）；任一关联票缺行/任一行畸形冲突/范围重叠/箱数超限/版本或边界不符/rows 或列表过期失败均预检拒绝，不请求详情。预检通过的 `LinkedEvidence` 携带关联票 ids、副单 lineIds、去重副单箱数、box 上下文（版本/行箱数/占箱上限/占箱行）与列表全部票据静态签名。d) 详情期间必须保持：详情票据 id 集合与当前列表 op 完全相同（无额外异票、无缺票、无替换 id）；对每张票校验 `number` 与 `allocation`（`boxes`、`units` 及 `ranges` 的 `order_id`/`line_id`/`box_version`/`line_no`/`start`/`end`/`boxes`/`units_per_box`/`units`/`pk`/`sku`/尺寸重量等稳定字段按稳定键规范化比较，忽略 `state`/`delivery_state`/`retry_allowed`/`retry_block_code`/`shipments`/`error_code`/`error_message`/`submissions`/`polls` 等动态字段）与当前列表同 id 票严格一致；全部关联票的副单 ranges 仍须通过上述逐 range/占用/版本/边界/重叠/箱数上限校验并与预检证据一致。详情 `data.id` 与 `data.order_id` 必须为合法 UUID 且分别严格等于 `op.id` 与主单 `op.order_id`。任一异票/缺票/替换 id/票号或 allocation/range 字段差异/line_id 缺失或改异 UUID/集合不一致/副单范围越界或混入未占用行/挂起/失败 → 整条详情拒用（不展示任何票/货件、不启用写入口、无残留重试提示、act 早退零 POST 且零动作请求）；仅详情 fresh 且静态票据/分箱与预检证据完全一致时才显示关联记录，其写动作仍针对完整 `op.id` 按最新详情 capabilities、原独立权限、整批无未决及逐票资格执行（不新增授权）；主单 READY PDF 下载/打印仍独立按 download/print 权限，副单仅在关联已验证显示后按 download/print 权限提供。凡证据不全/缺行/多票重叠或非重叠但任一不合法/任一行冲突/占箱证据不足/箱数超限/line_id 不符/过期/范围不含副单/详情票据或分箱不符的副单候选均不进入正常记录表、不展示票或货件、不发动作请求，单列「关联未确认 / 关联证据不足（已限制展示与操作）」安全摘要与原因，且不影响其它合法主单与已验证副单；恢复合法证据与详情后按新能力/票据恢复显示。`act` 及任何触发 getCreationOperation/recoverCreation 的路径在发送前再次校验 orderId/操作 ID 合法 UUID、详情与主单身份一致、当前预检证据（关联票 ids/lineIds/箱数/box 上下文/静态签名）与详情静态票据及分箱一致，非法立即早退；refreshAll/详情重取同样不能绕过票据集合/分箱/line_id 校验。查看者撤权时对应入口立即不可用；权限恢复后新 queryKey 下详情未确认前仍禁写，旧权限请求晚到不得作用于新权限状态。已存 READY PDF 下载 / 打印仍只按 `download` / `print` 权限使用列表内当前操作货件，不受详情刷新挂起、身份错配或失败影响。
- **不叠加创建/批量**：重试不要求 `create` 或 `batch` 权限，只要求 `retry`。停发创建本身不构成重试门槛（但旧后端缺能力信息时禁止重试）。
- 主表与创建记录统一隐藏不可重试入口；主表只展示投递状态与引导（查看创建记录 / 等待回查 / 人工核实），不提供基于旧状态的重试按钮。
- 创建记录渲染 / 计算权威票字段优先使用该操作详情数据；详情未载入、请求失败或缺失 capabilities 时，该操作写入口禁用并显示加载 / 缺失原因，不默认放行；动作完成后重新拉取操作列表和该操作详情（动作响应 meta 不合并）。
- 「部分成功」：保留逐票 / 逐货件行与操作标签，不新增汇总行 / 弹窗；成功票禁止重建。
- 十次空结果、超时、仅状态标记都不得自动判失败放箱或重发；结果不明保持占箱、只读回查或转人工；晚到成功归 `ACCEPTED` 且不重复建单。

## 5. 各动作的可用条件

- 创建按钮本身只按权限与选择启用（`preview` 或 `create` 可勾选 / 预览 / 打开弹窗；未选时提示先勾选；仅预览者原因常显按钮旁），不使用 `/rows`、`/options` 的 meta 置灰。创建能力在弹窗内只认当前店铺 `GET /creation-defaults` 的新鲜响应 `meta.capabilities`：请求未决 / 重新校验中（含缓存已有旧结果，如重新打开弹窗或切换店铺）确认禁用并显示加载 / 校验中原因；失败（503 / 网络等）确认禁用并显示错误；响应店铺 `store_id` 或 `source_account_ref` 与当前 `row.order` 不一致时确认禁用并显示身份不一致原因；已载入但 capabilities 缺失 / 非法时显示「后端未提供安全能力信息」；`capabilities.create.enabled = false` 时禁确认并显示原因；只有当前 query 成功且非 fetching、身份匹配、`create.enabled === true`、具 `create` 权限、多票 batch 条件满足且已核对分箱时才可确认。切换店铺 / 来源账号或 rows 身份变化时组件状态与查询隔离（queryKey 用 `rows[0].order.source_account_ref/store_id`，父页 key 与内部重置清空 filled/preview/error 等），前一店铺晚到响应与旧店缓存不得覆盖或放开当前禁用店铺。核对分箱 / 预览不因 create 能力关闭或 defaults 未决 / 失败而禁用。
- 停创建不挡已发 / 未决票只读回查：仅需 `view` + `reconcile` 权限，且该操作详情（`GET /creation-operations/{id}`）的 `meta.capabilities.reconcile.enabled = true`、详情 tickets 为 `UNRESOLVED`（或只读回查适用场景）时「立即回查」保持可用；不叠加 create / retry 能力或权限。停止创建、没有创建 / 重试权限都不阻挡回查。详情未载入 / 失败 / 缺失能力时 fail-closed 并显示原因。
- 补取箱唛按 `capabilities.labels.enabled` + `labels` 权限。全部外部写暂停时后端 `labels.enabled = false`，前端禁用补取并显示原因。
- 已存 READY PDF 的下载 / 打印始终只按 `download` / `print` 独立权限可用，不依赖能力、网关或停发状态。
- 预览：`preview` 或 `create` 均可保留预览入口（勾选 / 分票预览 / 默认值），仅预览者禁止确认创建并常显原因。

## 6. 旧后端 / 版本混用安全

- defaults 或操作详情响应的 `meta.capabilities` 缺失，或详情 `delivery_state` / `retry_allowed` 缺失时：不启用对应写入口；只显示「后端未提供安全能力信息，请更新后端或联系管理员」、详情加载失败或人工核实引导。
- 列表只读、创建记录查看，以及已存 READY PDF 的权限下载 / 打印可保留。
- 不得用旧 `creation_enabled`、旧 `FAILED` 状态、错误码或轮询次数推断新能力或可重试。

## 7. 错误提示（按动作）

提示按当前动作（创建 / 预览 / 重试 / 回查 / 补取 / 下载 / 打印 / 列表 / 创建记录）分别给出。已覆盖的关键错误码：

| 错误码 | 提示要点 |
|---|---|
| 409 `WFS_NO_ELIGIBLE_BOXES` | 没有可创建货件的箱子，请先选择可创建的货件箱子 |
| 409 `WFS_RETRY_UNSAFE` | 暂未确认原请求是否已发送，请先核实，禁止直接重试 |
| 409 `WFS_STORE_MAPPING_AMBIGUOUS` | 当前店铺尚未完成网关身份配置（映射不唯一） |
| 503 `WFS_WRITE_PAUSED` | 当前已暂停创建货件/写入 |
| 503 `WFS_GATEWAY_UNAVAILABLE` | Walmart 公共网关暂不可用 |
| 503 `WFS_READBACK_UNAVAILABLE` | 货件回查任务尚未就绪/回查不可用 |
| 503 `WFS_LABEL_UNAVAILABLE` | 货件已创建，箱唛获取失败，请补取箱唛；补取动作提示箱唛服务暂不可用 |
| 503 `WFS_EXECUTION_DISABLED` | 建 WFS 货件的功能还没打开；没有创建货件，也没有占用箱子 |
| 403（按动作） | 没有对应动作权限或不在数据范围；不再把全部 403 说成「没有创建权限」 |
| 旧码 | 保留 `WFS_STORE_NOT_MAPPED`、`WFS_STORE_NOT_ENABLED`、`WFS_SUBMITTING`、`WFS_BOXES_OCCUPIED_OR_INVALID`、`WFS_DISPATCH_FAILED`、`WFS_CREATION_TASK_NOT_READY`、`WFS_CONFIRMATION_REQUIRED`、`WFS_NOTHING_TO_RETRY`、分票/版本冲突、`WFS_PLATFORM_REJECTED` 等映射 |

未知错误码回退为按动作的安全通用提示，不猜测新字段；网络超时 / 结果不明提示先查看创建记录并等待回查，切勿重复创建。

## 8. 数据与审计边界

- 页面不写历史数据、不改 `.env` / 密钥、不连接生产或真实店铺、不直接调用 Walmart / 领星 / SSH。
- 创建、重试、回查、补取、补取 / 下载 / 打印记录均由后端校验并留痕；前端只按返回结果刷新。
- 本地测试与 E2E 全部 mock `/api/**`，不连接真实后端或生产数据库。

## 按箱规拆箱

同一打包单的 SKU 和品名合并显示，并标注箱规数量。每种箱规独立勾选，多选仍计为一张打包单。当前行可用箱数大于 1 时可点「拆箱」，填写本次发货箱数，须为正整数且小于当前行可用箱数，最多 9999 箱。核对本次与剩余箱数、件数后确认。整行发货可直接勾选，已拆箱时点「恢复本箱规全部」。拆箱和恢复均不影响其他行，确认创建才占箱。修改装箱数据时仍可查看整单箱规。

### 分仓预览只返回回执

本次预览未建单。需要比较方案时，请联系管理员核对该店铺的 Walmart 云函数版本。若已点过确认创建且结果待核验，请在创建记录中回查原票，不要另建新票。

## 目的仓提醒

LAX2T 为默认目的仓。其他仓均提示分仓异常，缺少仓码时显示待返回。大件仓单独标记，提醒核对商品尺寸和运费。提醒不会阻止创建。打开分仓预览后，普通货件和 ITS 分别标记目的仓。返回创建时按当前方案逐票提醒，切换方案会更新提示。调整分箱、地址或日期后请重新预览。未预览、未返回方案都不会额外限制创建。
