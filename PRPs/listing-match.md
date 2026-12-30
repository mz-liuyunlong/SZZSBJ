# Listing 跨店跟卖
[数据源决定 READY_FOR_PRP](../docs/data-sources/decisions/listing-match.md)。负责人已确认交互和真实单品验证路径，授权开发和 PR，不授权上线。
Component Reuse Plan：复用 ListingManagementTable 行操作和 ReportTableSelectionBar、Ant Design Modal/Drawer/Table、backendRequest。权限单独授予，源和目标均检查账号/店铺，记录遵循同范围。
按商品和目标持久化。异步 MP_ITEM_MATCH 零库存，核实回执、变体、售价、所有库存节点后 OMNI_WFS，回读 WFS，结果不明禁止重发。沿用 V3、独立审批和写账本。仅用户确认的普通无危险品 Count 类商品。验收覆盖并发、去重、失败续查、越权、PostgreSQL、前端及 E2E。回退见 SOP。
