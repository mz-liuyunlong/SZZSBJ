# 接口 · PMC WFS 货件看板（PR-4）

- PRP：`PRPs/pmc-wfs-shipment-board-pr4.md`（上位 `PRPs/pmc-wfs-shipment-board.md` §6.3～§6.5、§7）
- 迁移：`backend/alembic/versions/20261223_0133_pmc_wfs_shipment_board.py`（接续 0132，建表时不授予角色权限）
- 代码：`backend/app/modules/pmc_wfs/board_rules.py`（规则常量）、`board_sources.py`（来源适配）、`board_builder.py`（计算 + 发布）、`board_tasks.py`（定时检查）、`board_router.py`（接口）、`board_models.py`（表）
- 页面：`/pmc/wfs/shipments`（`frontend/src/pages/pmc/wfs/ShipmentBoardPage.tsx`）
- 业务规则：`docs/business-rules/pmc-wfs-shipment-board.md`；使用说明：`docs/sop/pmc-wfs-shipment-board.md`

## 权限与范围

所有接口都要 `page:pmc:wfs-shipment-board:view`（迁移只登记、不授给任何角色；权限里有 `*` 的管理员默认有，其他人在角色权限页勾）+ 来源账号范围 + 店铺数据范围（同待创建货件：有 `*` 不限店；否则按用户的店铺数据范围，空 = 403）。看不到的店铺不出现在列表、汇总里；详情直接 404。

## 接口（前缀 `/api/pmc/wfs`，只读 GET，统一信封）

| 接口 | 说明 |
|---|---|
| `GET /shipments` | 货件维度。作废单不参与发货判断、主单选择或物流查询。有效单中优先选已发货的单据，按实际发货时间（缺失时用领星发货时间）从早到晚排列，无时间的排在同状态组最后，同时间按单号排序。明确待发货的单据不显示发货时间。`ship_date` 取主单 `actual_delivery_at`，缺失回退 `delivery_at`，按北京日期展示。参数：`store_id`、`status_group`、`shipment_type`、`in_transit`、`arrival_source`、`arrival_from` / `arrival_to`、`keyword`（货件号 / 入库单号 / 发货单号 / MSKU）、`show_cancelled`、`show_test`（默认都 false）、`sort`、`page`、`page_size`（≤ 200，超了 422）。`meta.published`、`meta.publication_id` |
| `GET /shipments/{store_id}/{shipment_id}` | 详情：货件行 + 商品行（上架状态、首批上架日、可售日）。不在店铺范围或当前发布里没有 → 404 |
| `GET /products` | 产品维度（来源账号 + 店铺 + ItemID；ItemID 未知按 `msku:<MSKU>` 归行）。参数：`store_id`、`segment`、`keyword`（ItemID / MSKU / SKU）、`page`、`page_size` |
| `GET /board/meta` | 当前发布时间、`as_of_date`、`flow_history_floor`、各来源状态、按账号和店铺范围统计的货件数、上架未知数、州未知 FC 数（排除测试及取消），不限店铺时另列授权账号下未映射货件数、最近一次失败、规则常量（页面「规则说明」直接显示） |

都读**当前发布**；还没有任何发布时返回 200、空列表、`meta.published=false`，页面提示先在任务中心跑领星同步。

## 表

| 表 | 内容 |
|---|---|
| `gov_wfs_board_publications` | 每次计算一行：`status`（published / failed）、`is_current`（部分唯一索引保证最多一份）、`built_at`、`as_of_date`（北京日期）、`flow_history_floor`、`sources`、`counts`、`error_code`。已发布留最近 7 份，失败行留 7 天 |
| `mart_wfs_shipment_board` | 货件维度结果（按发布版本） |
| `mart_wfs_shipment_item_board` | 货件 × 商品行结果 |
| `mart_wfs_product_board` | 产品维度分段件数 |

三张结果表都外键到发布表（`ON DELETE CASCADE`），删旧发布时结果一起删。只放件数、日期、状态，不放价格。

## 计算与发布

- Celery beat `pmc-wfs-shipment-board-tick` 每 5 分钟一次（队列 integration）：没变化只查一次就返回；以下任一成立才算——还没有发布、有来源同步比当前发布新、换了一天且今天已有领星货件同步成功、换了一天且已过北京 12:00（兜底）。
- 同一时间只算一份：PostgreSQL advisory lock（单独连接，`board_tasks.LOCK_KEY`），拿不到返回 `busy`，5 分钟后再看。
- 一次计算在一个事务里写新发布 + 全部结果行，再把 `is_current` 换过去；失败整体回滚，只记一条 failed 行，页面继续显示上一份并提示。
- 不调任何外部接口，只读已同步进来的表。

## 来源适配

`board_sources.SOURCES` 是唯一登记处：`walmart`（PR-2 沃尔玛入库货件：签收日、沃尔玛申报 / 已收）、`zhongyi`（PR-3 众壹：柜的签收、预计入仓、船期）。PR-4 内置「未接入」实现：没有这两类数据时按规则降级照常发布，页面写「未接入」。PR-2 / PR-3 合并时把自己的实现换进去并补用例。

## 货件看板店铺中文名

GET /api/pmc/wfs/shipments、/products 和货件详情按已授权的来源账号和店铺编号从 dim_lingxing_stores 取 Walmart 名称。store_name 可空，列表 meta.stores 返回当前发布内的可见选项。只读，沿用 page:pmc:wfs-shipment-board:view。

## 目的仓提醒（只读）

GET shipments 和货件详情返回 destination_info。列表 distribution 按本次筛选和权限范围在分页前汇总 fc、destination_info、total、active。active 排除 closed 和 cancelled。尚无已发布看板时沿用空结果。

- route_status 对应 destination_info.status。normal 为去除首尾空白且转大写后等于 LAX2T，exception 为其他非空仓码，pending 为缺失。
- warehouse_kind 对应 kind，取 standard、bulky、transfer、hybrid、returns 或 unknown（[仓码表](../data-sources/pmc-wfs-creation-v3-fields.md#货件管理仓码对照)）。basis 为 verified、preview 或 unknown。预览按本次目的仓的可分拣属性推定，只有一项为真且另一项为假才推断。已创建和看板只用已核实的仓码资料，未确认时均为 unknown。
- 沿用原店铺与账号范围、查看和预览权限。无需新权限。筛选参数不合法返回 422。创建请求、费用计算、地址、任务和审计不变。

### 货件管理

GET pending-packing/rows 使用 created_only=true 时返回 distribution（按筛选后全部页的 fc、destination_info、total、active 统计，active 排除关闭和取消）。具备原作业和看板查看权限时，支持 hide_tests、status_group、tracking_type、arrival_source、in_transit，并在 items[].tracking 返回当前发布的到仓、可售、签收日期及收货、上架数量等。未发布、来源账号或店铺或货件号不匹配、无看板权限时 tracking 为空。仅看板权限继续使用原只读接口。产品视角沿用原产品接口。动作权限不变。
