# PMC 货件管理交接

- PMC → WFS → 货件管理。原 created-shipments 保留带参数跳转。操作、导出、打印、整单取消沿用原授权与审计。双权限用户在同一行查看入仓进度，单权限保留各自范围。右上帮助见 pmc-wfs-shipment-board.html。
- 前端入口 ShipmentBoardPage，货件操作 CreatedShipmentsPage，后端 pending_router → CreationRows → shipment_tracking。入仓信息用当前发布数据按账号、店铺、货件号匹配。产品继续使用原查询。未同步时可查本系统记录。
- [仓码清单及数量差异](../../data-sources/pmc-wfs-creation-v3-fields.md#货件管理仓码对照)。只提示，不拦截。更新仓码需同步 destination_rules.py 和测试。
- 247 临时容器及 PostgreSQL 隔离验证 97 项通过，覆盖 created_shipments、shipment_board_postgresql、inbound_preview、creation_flow 和 shipment_board_rules。使用合成数据，未触发平台真实操作，已清理。WSL 下本地预检通过，浏览器模拟接口验收 9 项通过，构建及 ESLint 通过。
- 无数据库迁移。前后端一起更新，回滚本 PR 即可。未部署生产。
