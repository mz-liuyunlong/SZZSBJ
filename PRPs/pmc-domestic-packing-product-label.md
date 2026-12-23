## 2026-12-23 已确认的模板修订

负责人确认第一张样张及 [数据源决策](../docs/data-sources/decisions/pmc-warehouse-label-title-decision.md) 的严格匹配与阻断方案。以下要求取代原版式和仅快照取数的描述。

- 50×30 mm，Code128 仍编码快照 GTIN14。号码下加英文标题，超长保留开头、三个点、最后两字符。底部左侧快照 SKU，右侧 CN。MSKU 仅用于身份校验和原下载文件名。
- 列表、详情、PDF、产品标签计次统一检查。沿用原权限和来源账号范围。匹配失败或不能排印时禁用并返回 422，普通打包单不受影响。
- 测试覆盖码字、版面、长标题、错配、只读和计次，按样例渲染核对，仓库另行试打扫码。无新增表、迁移和依赖。

## 以下为 2026-12-18 版本记录

# PRP · 打包单（仓库）产品标签

状态：开发（2026-12-18，PMC 代码AI）。设计审 v2（2026-12-16）：v1 审核「需修改」（P1×1、P2×2、P3×3），v2 逐条改完，见文末「审核意见处理」。决策依据：Rocky 2026-12-16（打包单加产品标签、一张单 1 张、看样张确认版式、打开次数「记，和打包单分开计」）；标签版式 2026-10-10 定稿（8088 在用的标签生成器）。

## 0. 决策
| 项 | 定稿 |
|---|---|
| 问题 | 以前仓库拿的是领星海外仓备货单（OWS），附件 / 备注里有产品标签 PDF；新系统打包单（PK…）只有「打包单」打印，没有产品标签 |
| 入口 | 「打包单（仓库）」每行在「打包单」按钮旁加「产品标签」按钮，点开 = 这张打包单的标签 PDF（新窗口预览，可下载） |
| 份数 | 一张打包单只出 **1 张**标签，份数仓库在打印机上自己设 |
| 版式 | 50×30mm 单页；Code128，内容 = 14 位 GTIN（不足 14 位左补 0）；条码下居中 GTIN 号；底行左 MSKU、右 "Made in China"；不印品名；**不画静区**（与 make_label.py quiet=False、官方样张一致）。与 8088 在用的标签生成器（reportlab 版 make_label.py，不在本仓库）一致（10-10 已按 3 张 Seller Center 官方样张解码核对）；Rocky 12-16 10:30 看样张确认 |
| GTIN 来源 | 只用打包单审批快照里的 `gtin`（按该单 ItemID 取）；MSKU 同取快照 `msku`。**快照没有 GTIN 时不回退**去查当前 Listing（换店铺 / 换链接 = 作废重建新 PK、新 GTIN，回退会贴错） |
| 不出标签 | 4 种原因，按钮置灰 + 原因，接口 422 同码，**不生成错误标签**：`GTIN_MISSING`（快照无 GTIN）、`GTIN_INVALID`（不是 12～14 位数字或 GS1 校验位不对；GTIN-8 不收）、`MSKU_MISSING`、`MSKU_INVALID`（含可打印 ASCII 以外的字符）。列表 / 详情的 `label_ready` / `label_block_reason` 与接口**用同一个校验函数** |
| 计次 | **记**，和打包单打印分开计（Rocky 12-16）：每打开一次产品标签记一笔；行上显示「标签打开 N 次 · 最近 时间 人」，与「打包单打印 N 次」并列 |

## 1. 范围
- 生成 PDF 只读；唯一的写 = 打开标签时记一笔次数（与打包单打印同一张记录表，加类型区分）。
- 迁移 1 个：`ops_domestic_packing_print_logs` 加列 `kind`（`packing_slip` / `product_label`，非空，默认 `packing_slip`，已有行即为 `packing_slip`）+ CHECK。编号 0132（`20261223_0132_domestic_packing_print_kind`，接 20261222_0131_wfs_ref；合并前若 main 又进了新迁移，按 main 最新 + 1 重排）；有 `product_label` 行时拒绝 downgrade、不删数据。
- 不调领星 / 沃尔玛；不改打包单打印内容；不写回领星备货单；不做批量下载。

## 2. 接口
1. `GET /api/pmc/domestic/packing-warehouse/orders/{ident}/product-label.pdf`
   - 权限：`page:pmc:domestic-warehouse-board:view` + 来源账号范围（同 `GET /orders/{ident}`），不加新权限点。
   - 只认「已审批」打包单（同打印打包单）；其他状态 / 看不到 → 404（同一套错误封装）。
   - 成功：`200 application/pdf`；`Content-Disposition: inline; filename="<MSKU>_<GTIN14>.pdf"`（MSKU 清洗为 `[A-Za-z0-9_-]`，其他字符换 `_`；纯 ASCII，不用 `filename*`）；`Cache-Control: no-store`；`X-Content-Type-Options: nosniff`。
   - 不能出：`422`，`code` = `PACKING_LABEL_GTIN_MISSING` / `PACKING_LABEL_GTIN_INVALID` / `PACKING_LABEL_MSKU_MISSING` / `PACKING_LABEL_MSKU_INVALID`。
   - 本接口不写库（计次见下）。
2. 计次：现有 `POST /print-logs`（打包单打印计次）请求体加可选 `kind`（`packing_slip` 默认 / `product_label`）；`product_label` 每次只许 1 张单，且该单必须 `label_ready`（否则 422 同码）。写保护、只追加、批次号与现有一致。
3. 列表 `GET /orders` 每行、详情 `GET /orders/{ident}` 加只读字段：`label_ready: bool`、`label_block_reason: Literal[4 个码] | None`、`label_open_count: int`、`label_last_opened_at`、`label_last_opened_by`；原有打印次数字段只统计 `kind = packing_slip`（口径不变）。

## 3. 生成
- 新文件 `backend/app/modules/pmc_domestic/product_label.py`：纯 Python 生成单页 PDF（Code128 编码、矢量条、标准 14 字体 Helvetica，不嵌字体），**不加新依赖**（reportlab 不在依赖里，锁文件不动）。
- Code128：14 位数字一律 Subset C：Start C(105) + 7 对数字 + 校验字符 + Stop，共 112 模块（含 Stop 的 13 模块）；校验字符 = (105 + Σ 位置×值) mod 103。
- 几何照搬 8088 生成器：条码总宽 = 50mm × 0.86、模块宽 = 总宽 / 112 ≈ 0.384mm、条高 12.5mm、条码底边 15.5mm、水平居中、不画静区；GTIN 11pt 居中、基线 11mm；底行 MSKU 10.5pt 左距 3mm、"Made in China" 9pt 右距 3mm、基线 3.2mm。
- GTIN 校验：12～14 位数字，左补 0 到 14 位后算 GS1 校验位（补 0 不改变结果），与 make_label.gtin_ok 等价。

## 4. 前端
- 后端只认 `Authorization: Bearer`，不能 `window.open(接口地址)`。按现有写法（PackingFeePanel.tsx 的下载）：点「产品标签」→ `backendRequest` 带头 GET 拿到 blob（`application/pdf`）→ `window.open(URL.createObjectURL(blob))` 预览（被浏览器拦弹窗时退回 `a.download` 下载）→ 成功后调 `POST /print-logs {kind: "product_label", order_ids: [id]}` 记一笔、刷新该行计次；拿到 422 时按码提示原因。
- `label_ready` 为假 → 按钮置灰，Tooltip 显示原因（码 → 中文：没有 GTIN / GTIN 不对 / 没有 MSKU / MSKU 有特殊字符）。
- 行上「标签打开 N 次」与「打印 N 次」并列显示；页面帮助加一句「产品标签：50×30mm，一张打包单 1 张，份数在打印机设置」。

## 5. 测试与验收
- 编码层（CI）：用 reportlab 离线算出的固化夹具（3 个公开示例 GTIN，不放真实商品号）的 Code128 码字序列、校验字符和 112 位模块串写成常量，比对自写编码器逐位一致；另加结构断言（Subset C、105 起头、长度 112、校验字符公式）。
- 几何层（CI）：解析 PDF 内容流：MediaBox = 50×30mm、条形矩形最左到最右 = 43mm、模块宽 ≈ 0.384mm、条高 12.5mm、条底 15.5mm、无静区。
- 文本层（CI）：pypdf 提取文字含 GTIN14、MSKU、Made in China；单页。
- 校验：GTIN 对 / 错 / 12 / 13 / 14 位 / 8 位；MSKU 空 / 非 ASCII；文件名清洗。
- 接口：已审批单 200 + application/pdf + nosniff + no-store；4 种原因各 422 同码；未审批 / 越权账号 404；无权限 403。**一致性**：列表 `label_ready=true` 的单接口必 200、`false` 的必 422 且码 = `label_block_reason`。
- 计次：`kind=product_label` 记一笔且不影响打包单打印次数；不 ready 的单 422；迁移升级默认值、有标签记录时拒绝 downgrade（PG 用例，进隔离库作业）。
- 前端：按钮可用 / 置灰 + 原因；点击发出带 Authorization 的 GET，拿到 application/pdf 后打开，并发 `POST /print-logs kind=product_label`。
- PR 证据：同一样例与 8088 生成器输出各渲染成图逐像素比对（条码区 0 差异）。

## 6. 文档
`docs/api/` 打包单（仓库）接口文档加 GET 标签、`/print-logs` 的 `kind`、列表 / 详情新字段；数据表文档加 `kind` 列。

## 7. PR 与上线
- 单个 PR（迁移 1 个）；PRP 随 PR 移到 `PRPs/pmc-domestic-packing-product-label.md`。
- 上线前：用生产真实 1 张打包单出 1 张标签给仓库在标签打印机试打、扫码，对了再告诉仓库使用。

## 审核意见处理（v1 → v2）
- P1 新窗口打不开（无 Authorization）→ §4 改 backendRequest 取 blob 再打开；§5 加前端用例。
- P2-1 MSKU_INVALID 不一致 → §0 / §2 / 字段枚举补齐；同一校验函数；§5 一致性用例；详情也返回。
- P2-2 验证方式 → §5 固化夹具 + 结构 / 几何 / 文本三层 CI 断言，zbar 比对作 PR 证据；§3 写明不画静区；§7 加试打。
- P3-1 打印计次 → Rocky 12-16 定「记，和打包单分开计」，§0 / §1 / §2 / §4 / §5 相应加；因此多 1 个迁移。
- P3-2 nosniff、filename 纯 ASCII → §2。
- P3-3 快照无 GTIN 不回退、校验口径 → §0 / §3。

## 实现对照（2026-12-18）
| 设计 | 实现 |
|---|---|
| 生成 | `backend/app/modules/pmc_domestic/product_label.py`：`block_reason`（唯一校验）、`codewords` / `modules` / `bars`、`render_label`（手写 PDF，同输入同字节）、`filename` |
| 接口 | `GET /orders/{ident}/product-label.pdf`（`warehouse_router.py`），`WarehouseService.product_label`：先 404 后 422 |
| 计次 | `POST /print-logs` 加 `kind`；`packing_print.record_prints(..., kind)`：`product_label` 只许 1 张、须能出标签；`print_counts(..., kind)` 分开算 |
| 字段 | 列表 / 详情 `label_ready`、`label_block_reason`、`label_open_count`、`label_last_opened_at`、`label_last_opened_by` |
| 迁移 | `20261223_0132_domestic_packing_print_kind`：加 `kind`（默认 `packing_slip`）+ CHECK `packing_print_kind`；有 `product_label` 行拒绝 downgrade |
| 前端 | `backendApi.backendFile`（带登录头取文件）；操作列「产品标签」按钮（点击时先开新窗口，取到 PDF 放进去，被拦则下载），「产品标签」列显示打开次数 / 不能出的原因 |
| 测试 | `tests/modules/pmc_domestic/test_product_label.py`（编码 / 几何 / 文本 / 校验）；`test_packing_product_label_postgresql.py`（接口、一致性、分开计次、迁移，Domestic chain 作业）；前端 `packingProductLabel.test.ts`、`PackingWarehouseTable.test.tsx` |
| 视觉核对 | 同一 GTIN / MSKU 与 8088 生成器各渲染 600dpi：条码区 0 像素差异，整张只有文字抗锯齿 48 像素差异 |
