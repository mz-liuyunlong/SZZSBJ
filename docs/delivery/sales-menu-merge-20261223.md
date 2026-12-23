# 销售一级菜单合并（2026-12-23）

负责人 2026-12-23 要求：运营、销售、仓库三个一级菜单合并为「销售」一个一级菜单，不再分二级。

- `frontend/src/config/navigation.ts`：删除 `warehouse`、`operations` 两个一级分组，其全部子页面按原顺序接到 `sales` 分组末尾（先原销售页面，再仓库页面，最后运营页面）。
- `sales` 分组不配置 `sidebarSections`，二级菜单保持平铺，不新增二级分组。
- 页面 `key`、路由、帮助地址和权限点均保持原值：为 `warehouse_*` / `operations_*` 页面补上与原先由 group.key 推导结果一致的 `viewPermissionKey`，避免菜单归并后权限判断变化。
- `SECONDARY_MENU_HIDDEN_PAGE_KEYS` 未改，原有隐藏规则与可见菜单项保持不变。
- 只改前端导航配置与测试；不改后端接口、数据库、权限授权数据或 `old-system/`。

验证：导航相关 vitest 38 项通过，前端全量 vitest 157 个文件 933 项通过，`tsc -b` 与 ESLint 通过。
