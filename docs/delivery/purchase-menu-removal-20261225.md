# 采购一级菜单去掉（2026-12-25）

负责人 2026-12-25 要求：把「采购」这个一级菜单去掉，不要了。

- `frontend/src/config/navigation.ts`：删除 `purchase` 一级分组（`采购计划`、`采购单` 两个页面入口），并移除不再使用的 `ShoppingOutlined` 图标导入。
- 该分组没有下游页面实现或路由引用；删除后 `/purchase/plan`、`/purchase/order` 不再由导航注册路由。
- 只改前端导航配置、导航测试和导航规范文档；不改后端接口、数据库、权限授权数据或 `old-system/`。

验证：导航相关 vitest 5 个文件 54 项通过，`tsc -b` 与 ESLint 通过。
