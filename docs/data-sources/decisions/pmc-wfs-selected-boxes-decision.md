# 待创建货件按单取整箱的数据源决策

接口总体状态：READY_FOR_PRP。限逐单选箱、列表原箱规展示与数量核验，不决定装箱覆盖、发货地址或分仓服务。

| 前置调查项 | 依据与决策 |
|---|---|
| 旧页面 | 新系统 PendingCreationPage、PendingCreationTable 和 CreationDialog。无旧系统读取。 |
| 旧 API | pending-packing 下 rows、allocation-preview、creation-operations，复用现有读和确认链路。 |
| 旧接口文件位置 | backend/app/modules/pmc_wfs/pending_router.py、pending.py、allocation.py、creation_service.py、creation_schemas.py |
| 读取表 | ops_domestic_packing_orders、ops_domestic_packing_box_sets、ops_domestic_packing_box_lines、ops_wfs_box_holds |
| 表写入方 | 仓库维护装箱版本。CreationService.confirm 锁定并保存票、箱位和操作事件。 |
| cron / 脚本 / 外部 API | 不新增。拆箱纯本地分配，确认沿用既有 V3 异步链路。 |
| 人工写库入口 | 不适用。PMC 仅选择本次出货的箱数。 |
| 外部平台重新获取可能性 | 不适用，Walmart 不掌握未发出的国内仓箱号。 |
| 少量配置数据可行性 | 不适用，动态占箱不能使用静态配置。 |
| 短期策略 | 每单可用箱位按行号、箱序号排序，剔除占用，按单截取，再组合分票。 |
| 长期策略 | 原订单及箱行保持唯一权威；创建结果的冻结范围用于回查，剩余量重新计算。 |

## 分类与血缘
NEW_SYSTEM_OWNED。L8 仓库打包事实 → L9 选箱预览 → 确认事务内重算 → L8 ops_wfs_creation_tickets、ops_wfs_box_holds，L11 evt_wfs_creation_events。未提交的选择只留在本次页面。无旧库、迁移、二次同步或人工改库存。
- 数量为正整数，箱位键为 line_id 与 ordinal。总件数按每条实际箱位的 units_per_box 累加，不能按平均数拆。尺寸 cm、单箱毛重 kg 均使用源精度，缺失为未知。
- order_id 和两种版本由后端核验。账号、店铺、测试属性不混用，统一按原权限取数。占用冲突、来源变化、箱数不足即拒绝，不能用别单补齐。
- 原 allocation.py 先拼全单再取总数。新旧语义必须显式区分。旧请求和历史快照不做改写。退出时先关闭新选择入口，保留按单约束解析直到在途请求退出。

按箱规选择沿用现有箱行 ID、版本、可用数量和占箱记录。客户端只提交箱行与数量，服务端核实归属并按行内可用箱序取箱。无新数据源。
