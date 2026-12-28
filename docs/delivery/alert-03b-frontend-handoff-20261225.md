# ALERT-03B 前端部署交接包（相对基线 d93349f0）

## 1. 工作树与范围

- 工作树：`alert-03b-20261225`
- 分支：`alert-03b-20261225`；基线 HEAD：`d93349f0e68ce75cdb114cc96e645d72ae34b84f`
- 页面状态：`building`（只读运营业绩报表）；本交接仅涉及前端源码、前端 mock/回归测试与交付文档。
- 未执行：Git 提交/推送、部署、连接真实数据库、真实后端联调、权限配置写入、外发、修改 `.env`/端口/网关、修改 `old-system/`、修改共享图标/布局（仅按架构师指示修改前端菜单/路由权限对齐所需的 `navigation.ts`/`mockAccess.ts` 及对应测试）。

## 2. 相对基线 d93349f0 的改动清单

### 修改的已跟踪文件（6 个）
- `frontend/src/config/navigation.ts`：新增可选 `viewPermissionKeys?: string[]`；运营业绩报表声明同时要求报表+订单利润两项页面权限。
- `frontend/src/shared/permissions/mockAccess.ts`：新增 `getPagePermissionKeys` 与多页面权限全满足校验，保留单键页面与超管 `*` 行为。
- `frontend/src/router/routes.tsx`：既有报表面板接线（`PerformanceReportPage` + `viewerKey`），本轮权限对齐未改其内容。
- `frontend/src/router/routes.test.tsx`：新增直接路由双页面权限守卫回归。
- `frontend/src/layouts/components/secondaryMenuItems.test.tsx`：运营业绩报表菜单双页面权限回归。
- `docs/frontend/PAGE_REGISTRY.md`：登记双页面权限校验及第三轮/权限对齐说明。

### 新增前端代码与资源（未跟踪文件）
- `frontend/src/pages/sales/performance-report/`：
  - `PerformanceReportPage.tsx`、`PerformanceReportPage.css`、`PerformanceReportPage.test.tsx`
  - `performanceReportApi.ts`、`performanceReportApi.test.ts`
  - `performanceReportTypes.ts`、`performanceReportFormat.ts`、`performanceReportFormat.test.ts`
  - `performanceReportPeriod.ts`、`performanceReportPeriod.test.ts`
  - `components/PerformanceReportSummaryCards.tsx`、`PerformanceReportTrendChart.tsx`、`PerformanceReportTrendChart.test.tsx`、`PerformanceReportRankingTable.tsx`、`PerformanceReportDataQuality.tsx`、`PerformanceReportToolbar.tsx`
- `frontend/e2e/performance-report.spec.ts`（22 个离线 Playwright 场景）
- `frontend/public/help/performance-report.html`（帮助 SOP）

### 新增交付文档与证据
- `docs/delivery/alert-03b-performance-report-frontend-20261225.md`（实现/修复/测试/风险/截图说明）
- `docs/delivery/alert-03b-frontend-handoff-20261225.md`（本交接包）
- `docs/delivery/alert-03b-screenshots/`（27 张构建版实测截图，见交付文档 §4.1/§5）
- `docs/delivery/alert-03b-change-manifest-d93349f0.txt`（全量修改/新增文件及 SHA256 清单）
- 历史版本中的 `docs/delivery/alert-03b-frontend-d93349f0.patch`（相对基线的统一 diff 补丁，含前端与交付文档；见 §6）

## 3. 源码路径、构建产物与关键 SHA256

### 源码路径
根目录 `frontend/`，入口 `frontend/src/main.tsx`，报表源码 `frontend/src/pages/sales/performance-report/`；导航/路由配置 `frontend/src/config/navigation.ts`、`frontend/src/router/routes.tsx`、`frontend/src/shared/permissions/mockAccess.ts`。

### 关键源码 SHA256（最终版本）
| 文件 | SHA256 |
|---|---|
| `frontend/src/config/navigation.ts` | `fb7ad92bef153849d3762d0f34231a909549a0e76d242f3f4b417517c8401065` |
| `frontend/src/shared/permissions/mockAccess.ts` | `865aa8f942ca4ec470d1fba8e6cf1765de5c258ed9b0107ebadeef165c8a52e5` |
| `frontend/src/router/routes.tsx` | `2231b2d29e5d27b8b9ba7c1e0557b25ea22c5a328ef5ef730dcdb4a923df873e` |
| `frontend/src/router/routes.test.tsx` | `f19f38b4a329c73f9187551c17ce5d57bde765d31aded91b51dabdb5ef551f1d` |
| `frontend/src/layouts/components/secondaryMenuItems.test.tsx` | `b54f55eee466c82aab45f3d93bf38c11ed5ea12f7ed852417422f06e0997eeff` |
| `frontend/src/pages/sales/performance-report/PerformanceReportPage.tsx` | `83b2f036e4499a8bf11b002b190f2e34746c9930f808b0fb6549dff099866280` |
| `frontend/src/pages/sales/performance-report/PerformanceReportPage.test.tsx` | `86eaea7a346d4c50ba63e6e0a225a465499d98acc65d1496bfe12723109c7718` |
| `frontend/src/pages/sales/performance-report/performanceReportApi.ts` | `979a06b807b30efdcdf5e94e12c5b682bb15a2dbb4d62ee2cc54793365f0e865` |
| `frontend/e2e/performance-report.spec.ts` | `8b2c377c10dfb028c184a743cc9bb0f10c9f76468a26e98e66aaccdd13460ee4` |
| `docs/frontend/PAGE_REGISTRY.md` | `675dc77cdb8fe4b7f524f324e91ce8dc00e035250bb562e5ebd192a7ada75549` |
| `docs/delivery/alert-03b-performance-report-frontend-20261225.md` | 见清单文件（文档生成后以清单记录为准） |

所有修改/新增前端与交付文档文件的 SHA256 见 `docs/delivery/alert-03b-change-manifest-d93349f0.txt`。

### 构建产物路径与关键 SHA256
- 构建命令：`cd frontend && npm run build`（`tsc -b && vite build`，exit 0，vite 8.2.2）。
- 构建目录：`frontend/dist/`（静态站点；未提交，已被 gitignore 忽略；含 `index.html`、`assets/`、`favicon.ico`、`default-avatar.png`、`icons.svg`）。
- 交付部署方请直接取 `frontend/dist/`；关键文件：
| 产物 | SHA256 | 大小 |
|---|---|---|
| `frontend/dist/index.html` | `5f318c600740e65af9b1b5cdbddcfdd57660d27e1f43aa6750be9730f0553b96` | 474 B |
| `frontend/dist/assets/index-BxBiMSob.js` | `9fdc839d1d18f4ba3519d975bccc3356b9014087d399d17f85c095f98b511d97` | 6417557 B |
| `frontend/dist/assets/index-ZwEOqKtv.css` | `f649b62f0776096e05914acd25b2fbf48c8580c40c4013cb19f1be6dc79cb532` | 946194 B |
| `frontend/dist/favicon.ico` | `17d25968e8082cd1a3531ed151956a8cb58445b0f18f6cf9590d5b641a25ad07` | 639796 B |

## 4. 菜单/路由双页面权限核对与最小修复证据

### 后端要求（只读核对 ALERT-03A 并行工作树）
- `alert-03a-20261225/backend/app/modules/alert_scripts/report_router.py` 第 37–39、114–115 行：`PAGE="page:sales:performance-report:view"`、`ORDER="page:sales:order-profit:view"`，接口同时执行两个 `require_permission`。
- 该工作树 `docs/delivery/alert-03a-api.md` 第 5 行：必须同时具备两项页面权限；`action:sales:performance-report:view-all` 独立控制查看全部，缺少它仍可用本人视图。

### 修复前前端不一致（已复现）
- `navigation.ts` 的 `sales_performance_report` 仅配置单个 `viewPermissionKey: "page:sales:performance-report:view"`。
- `mockAccess.ts` 的 `getPagePermissionKey()/isMockPageVisibleForRole()/isMockPageAccessibleForRole()` 只校验单个页面键；`MainLayout.tsx` 菜单过滤、`routes.tsx` 直接路由守卫与 `firstAccessibleBusinessPath()` 均复用该单键校验。
- 结果：仅持报表页面权限、无订单利润页面权限时，菜单可见且直接路由放行，但 `GET /api/sales/performance-report` 返回 403 `FORBIDDEN`；仅持订单利润权限时菜单隐藏/路由重定向（该方向本来正确）。

### 最小修复（仅前端可选项，不改共享权限键/权限目录/后端）
- `frontend/src/config/navigation.ts`：`NavigationPage` 新增可选 `viewPermissionKeys?: string[]`；`sales_performance_report` 声明 `["page:sales:performance-report:view", "page:sales:order-profit:view"]`；其他页面未声明，行为不变。
- `frontend/src/shared/permissions/mockAccess.ts`：新增 `getPagePermissionKeys(page)` 与内部 `hasAllPagePermissions`，声明多键时要求全部键满足；`hasPermission` 对系统超管 `*` 的旁路保持不变；`getPagePermissionKey` 返回首个键（报表键）以兼容既有调用。
- `action:sales:performance-report:view-all` 不在页面键中：同时具备两项页面权限但缺少 view-all 时菜单/路由仍可用，页面按本人视图展示。
- 后端权限校验/拒绝行为、权限目录/角色授权数据、其他页面单键规则均未改动。

### 回归结果
- 菜单测试：`secondaryMenuItems.test.tsx` 断言报表页声明两项页面权限；仅报表键、仅订单利润键均 `isMockPageVisibleForRole=false` 且 `isMockPageAccessibleForRole=false`；两项键（无 view-all）均为 true；超管 `*` 为 true；无权限 false。
- 路由测试：`routes.test.tsx` 直接访问 `/sales/performance-report`，仅报表权限与仅订单利润权限均不渲染报表壳并重定向；同时具备两项页面权限时渲染报表壳并保持路径；原有超管 `*` 场景继续通过。
- 相关定向 Vitest：94/94 PASS；全量 Vitest：168 文件/1030 项 PASS；tsc/eslint/build/Playwright 22 场景通过（见 §7）。

## 5. 页面路由、菜单与部署/API 要求

- 页面 key：`sales_performance_report`；标题：`运营业绩报表`；菜单分组：`销售`；菜单顺序：`每日销售` → `订单利润` → `运营业绩报表` → `评价加速器` → 其余销售页面；页面 status：`building`；只读。
- 路由：`/sales/performance-report`；应用使用 `HashRouter`，实际访问 URL 为 `/#/sales/performance-report`（直接访问/刷新由 Hash 路由处理，静态服务只需提供 `frontend/dist` 静态文件）。
- 权限键：页面访问必须同时具备 `page:sales:performance-report:view` + `page:sales:order-profit:view`（或超管 `*`）；查看全部 `action:sales:performance-report:view-all` 可选；字段 `field:sales:order-profit:gross-profit` / `field:sales:order-profit:profit-margin` 控制利润/利润率数据。
- 帮助：顶部 `? 帮助` 打开 `/help/performance-report.html`（由 `frontend/public/help/performance-report.html` 构建到 `dist/help/performance-report.html`，部署静态资源时一并提供）。
- API 契约：同源相对路径 `GET /api/sales/performance-report`（查询参数 `period=day|week|month`、`start_date_la`、`end_date_la`、可选 `store_id`、`owner_ref`；不传币种参数；ALERT-03A USD 契约）。`frontend/` 未硬编码后端主机/端口/env；开发态 `vite.config.ts` 代理 `/api` → `http://127.0.0.1:8010`；生产部署需要同源 `/api` 反向代理到后端服务（沿用现有网关/代理，不修改端口/环境/网关配置）。
- 静态资源：`vite build` 默认 `base: "/"`，`dist/index.html` 引用 `/assets/index-*.js|css`；部署到根路径或保持现有静态资源前缀。`dist/` 由最终源码构建，未包含任何真实密钥/环境变量。

## 6. 统一 diff 补丁

- 补丁文件：历史版本中的 `docs/delivery/alert-03b-frontend-d93349f0.patch`（相对基线 `d93349f0`，包含全部前端修改/新增文件、帮助页、E2E、截图与交付文档；使用临时 Git index 生成，未改变工作树真实 Git index/未提交）。
- 复核/应用方式（在干净基线副本或测试部署副本中）：`git apply --binary alert-03b.patch`；若仅部署构建产物，直接使用 `frontend/dist/` 并核对 §3 SHA256。补丁不包含 `frontend/node_modules`、`frontend/dist` 或被忽略缓存。

## 7. 已跑检查与未完成项

- 已通过：`tsc -b` PASS；`eslint` 改动文件无输出、全量 0 errors（6 项既有 warnings）；定向 Vitest 7 文件 94/94 PASS；全量 Vitest 168 文件 1030 项 PASS（964.55s，Node 26 带 `--no-experimental-webstorage`）；`npm run build` exit 0；生产构建 `vite preview` Playwright 22/22 PASS（54.2s，`PLAYWRIGHT_PREVIEW_EXIT=0`）。
- 交付物：源码、`frontend/dist/`、`docs/delivery/alert-03b-screenshots/`（27 张）、交付说明、交接包、全量清单、统一补丁。
- 未完成/不属于本角色：247 测试环境实际部署与地址核实、真实 ALERT-03A 后端接口联调/真实账号权限矩阵、真实数据库/订单利润金额一致性对账、真实 E2E；页面保持 `building`，未提交、未部署、未外发。

历史补丁保留在原提交中。在包含该提交的仓库根目录用 Git Bash 提取到新文件，再按原基线复核。

```bash
git show aee83fd7aaf917eac4b8e733eda397ef14609ae1:docs/delivery/alert-03b-frontend-d93349f0.patch > alert-03b.patch
```
