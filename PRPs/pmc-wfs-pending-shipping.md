# 待创建货件补充方案 A
承接 pmc-wfs-shipment-board.md §14 和负责人确认的方案 A。数据源见 docs/data-sources/decisions/pmc-wfs-pending-shipping-decision.md（READY_FOR_PRP）。

在原 rows 接口和待创建页，以单个货件为单位显示领星关联、SP、发货时间、物流商编号和运单。复用现有状态卡、表格、权限、店铺范围和箱唛操作。发货单全部已发才计已发货，混合时提示部分发货。验收覆盖拆票、多单、缺失、范围隔离、统计及筛选。只读，无迁移，无外部建单。跳转看板在 #471 处理。
