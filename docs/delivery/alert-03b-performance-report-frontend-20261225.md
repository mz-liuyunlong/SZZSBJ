# Done

ALERT-03B 运营业绩报表前端只读页面已实现（工作树 `alert-03b-20261225`，分支 `alert-03b-20261225`，基线 `d93349f0 fix(operations): 按系统超管身份放行运营日志并统一负责人筛选 (#522)`）。后续已按最新口径取消币种选择器、统一美元 `$` 两位小数展示，并补齐离线 Playwright 实测与页面截图。2026-12-25 晚接测试专家第一轮验收报告（`C:/Users/herring/AppData/Local/Temp/qa03b_7cfac9/REPORT.md`），已修复 P1 权限降级/403 后旧查询缓存回流和 P2 375×812 趋势图图例压住 USD 轴标签/刻度两项缺陷。随后接第二轮独立验收报告（`C:/Users/herring/AppData/Local/Temp/qa03b_3bd171/REPORT.md`），已修复其阻断项 A（403 重鉴权降权后未清除失效负责人筛选）、B（首次本人升查看全部后数据范围标签/字段/控件与响应不同步）与 C（重鉴权重试未先重新验证身份）。再按第三轮独立验收报告（`C:/Users/herring/AppData/Local/Temp/qa03b_52e736/REPORT.md`）修复 A 时序缺陷（401/403 重验期间暂停后续报表查询，仅按最新筛选/权限发一次请求）与 B 快照冲突缺陷（auth/me 与报表能力范围不一致时阻止展示，有限次对称重验后同步，覆盖双向冲突与重验失败恢复），并补构建版回归与截图。另按架构师新指示只读核对后端预检提示，确认运营业绩报表菜单/路由原本只校验报表页面权限而接口要求报表+订单利润两项页面权限，已在报表前端范围做可选多页面权限最小对齐修复；页面保持 `building`。未提交 Git、未合并/推送/部署、未修改 `old-system/`、未改 `.env`/密钥、未连接数据库或外部 API。

## 1. 前置核查与 Demo/契约

- 已读 `AGENTS.md`、`AI_DAILY_RULES.md`、`docs/ui/ADMIN_LAYOUT_RULES.md`、`docs/ui/UI_COMPONENT_USAGE_RULES.md`、`docs/frontend/*`、`docs/API_COMPONENT` 相关规则、`skills/react-component-architect/SKILL.md`，以及 `docs/delivery/alert-scripts-*.md`、`unimplemented-alert-scripts-feasibility-20261225.md`。
- **未找到「运营业绩报表」已确认的 UI Demo/预览**：`exports/`（主树 `exports`）只有 `alert-interaction-preview*.html/png`（飞书通知交互预览，与业绩报表无关）；`docs/delivery/` 无业绩报表 Demo；主树无 `exports` 业绩页面文件。按要求记录并回报，未凭空编造 Demo。
- 找到并行后端工程师 ALERT-03A 的最新契约与实现（只读参考其工作树 `alert-03a-20261225`）：
  - `docs/data-sources/decisions/sales-performance-report-decision.md`（READY_FOR_PRP）
  - `PRPs/alert-03a.md`
  - `docs/delivery/alert-03a-api.md`（当前契约）
  - `docs/delivery/alert-03a-handoff.md`
  - 后端实现：`backend/app/modules/alert_scripts/report_router.py`、`report_schemas.py`、`report_scope.py`、`performance_report.py`，以及 `permission_catalog_v2.py` / `permission_policy_v2.py` 的权限键登记。
- ALERT-03A 在 18:33 更新了最终美元口径：`currencies` 为空或仅含 USD，查询参数不含币种（传 `currency`/`currency_code` 返回 422），响应新增顶层 `data.warnings`（两期异常币种行数提示，空结果也必须展示）。本前端已在实现中按最终契约调整，并在 18:46 复核契约文件未再变化。
- 后续协调消息（msg_210d5622ddbc / msg_365e07bb5222 / msg_1ba2e127c9f2 / msg_267f82729a44 / msg_0b0caeb17a60）进一步明确：取消币种选择器、统一美元展示、请求不传币种参数、空集展示顶层 `warnings`、不可比显示 —、真实零值保留（含下降至零 `-100.00%`），并补离线 Playwright 与 1280px/375px 截图证据。以上均已落实。
- 已只读核查 QA 证据目录 `C:/Users/herring/AppData/Local/Temp/qa03b_7cfac9/`：`REPORT.md`、`visual.log`、`repeat.log`、`mobile.log`、`bridge.py`、`real.mjs`、`visual.mjs`、`repeat.mjs`、`mobile.mjs`、`chartOpen.png`、`chartClosed.png`。P1 为构建版同一会话内权限降级/403 后旧 scope 缓存被 30 秒 staleTime 复用；P2 为 375px 侧栏展开/折叠时 ECharts 内部图例与 USD/利润率轴名、刻度重叠。共享页头品牌图标破图仅按要求观察，未越界修改 `MainLayout`/favicon。
- 已只读核查第二轮 QA 证据目录 `C:/Users/herring/AppData/Local/Temp/qa03b_3bd171/`：`REPORT.md`、`bridge.py`、`check.mjs`、`extra.mjs`、`race.mjs`、`charts.mjs`、`icon*.mjs`、`extraRequests.jsonl` 及同名 txt/png。第二轮确认旧金额回显与 P2 遮挡可关闭、共享图标为本地 Playwright 路由拦截造成的假象（基线/构建 favicon 字节一致），但指出 A/B/C 三项新缺陷；本轮均已修复。共享图标与 P2 图例未再改动。
- 已只读核查第三轮 QA 证据目录 `C:/Users/herring/AppData/Local/Temp/qa03b_52e736/`：`REPORT.md`、`bridge.py`、`cases.mjs`、`fast.mjs`、`charts.mjs`、`summarize.mjs`、`changes.mjs`、`cases.log`、`fast.log` 及同名 txt/png。第三轮确认常规 A/B/C、C 与图表均通过；指出 A 在慢鉴权 + 快速切期/重置时仍重发旧 Other、B 在 auth/me 与报表能力快照冲突时把团队金额标成本人且不恢复，本轮均已修复。
- 已只读核对后端双页面权限证据：并行 ALERT-03A 工作树 `alert-03a-20261225` 的 `backend/app/modules/alert_scripts/report_router.py` 第 37–39、114–115 行（同时要求 `PAGE` 与 `ORDER`）及 `docs/delivery/alert-03a-api.md` 第 5 行；并核对本工作树 `frontend/src/config/navigation.ts`、`frontend/src/shared/permissions/mockAccess.ts`、`frontend/src/layouts/MainLayout.tsx` 菜单过滤、`frontend/src/router/routes.tsx` 路由守卫与 `firstAccessibleBusinessPath`。
- 因此本次前端没有凭空定义业务口径；按 ALERT-03A 契约建立集中类型化 API 层。由于该契约在另一工作树且尚未合并/部署，后续合并时需以最终合入的后端契约为准复核下面“接口假设”。

## 2. 接口契约（已对齐 ALERT-03A，位于集中 API 层）

- 文件：`frontend/src/pages/sales/performance-report/performanceReportApi.ts`、`performanceReportTypes.ts`。
- 路由：`GET /api/sales/performance-report`（沿用登录认证与 `backendRequest` 请求封装）。
- 查询参数（单值、无重复键、未知键会 422）：
  - `period=day|week|month`
  - `start_date_la`、`end_date_la`（`YYYY-MM-DD`，America/Los_Angeles 闭区间；日报同日、周报完整周六至周五、月报完整自然月；上一期后端自动取）
  - 可选 `store_id`（精确单值）、`owner_ref`（精确单值，仅具备查看全部权限时发送；本人模式不传）
  - 不传账号/身份覆盖参数；**不传币种参数**（契约规定传 `currency`/`currency_code` 返回 422）；页面已按要求移除币种选择器与切换交互，统一按后端返回的美元（USD）展示 `$` 两位小数。
- 权限键：
  - 页面：`page:sales:performance-report:view`（导航入口/路由），并需 `page:sales:order-profit:view`（后端强制）
  - 查看全部：`action:sales:performance-report:view-all`（本人模式不展示负责人筛选/负责人排名）
  - 字段：`field:sales:order-profit:gross-profit`（利润、广告费及相关缺项/提示）、`field:sales:order-profit:profit-margin`（利润率）
  - 系统超级管理员沿用 `*` 旁路；`hasPermission` 已支持 `*`。
- 响应数据（`data`）：
  - `period, start_date_la, end_date_la, previous_start_date_la, previous_end_date_la, can_view_all, can_view_profit, can_view_margin, options{stores[{store_id,store_name}],owners[]}, warnings[], currencies[]`
  - `Currency{currency_code:"USD", current, previous, change_pct{sales,order_profit,ads_including_sem}, trend[{date_la,totals}], stores[{rank,key,totals}], owners[{rank,key,totals}]}`；`currencies` 为 `[]` 或仅一项 USD。顶层 `data.warnings` 为两期异常币种行数提示（例如授权与筛选后的非 USD 行数），页面在结果区与空结果分支前完整展示。
  - `Totals{rows, sales, order_profit, margin_pct, ads, sem, ads_including_sem, missing, warnings}`
  - 金额/百分比为 Decimal 字符串（`margin_pct` 与 `change_pct` 已乘 100）；展示固定两位小数，不先转 Number，避免原始精度丢失；整数计数（行数/缺项数/排名）按整数展示。
- 错误处理映射（`performanceReportErrorInfo`）：
  - 401 `UNAUTHORIZED` → 登录失效提示，不重试。
  - 403 `FORBIDDEN` → 无页面/订单利润权限，展示 403 Result，不重试。
  - 403 `DATA_SCOPE_DENIED` → 范围不足/本人映射不可用；若本次携带 `owner_ref`，提供「清除负责人筛选并重试」。
  - 422 `VALIDATION_ERROR` → 日期/筛选参数无效提示。
  - 5xx/网络/超时 → 可重试错误。
  - 空 `currencies` → 仍先展示顶层 `data.warnings`，再展示空状态，不编造 0 金额；当期无行 → 显示「—」并提示空集不表示 0。

## 3. 接口假设（供协调者与后端合并/联调对齐）

1. `options.owners` 的字符串标签可直接作为 `owner_ref` 查询值，且与 `owners[].key` 相同（后端 `report_router.py` 以 `_key(row.owner_ref)` 分组，符合该假设）。
2. `options.stores[].store_id` 与 `stores[].key` 相同（后端按 `_key(row.store_id)` 分组，符合该假设）。
3. 币种无查询参数；契约当前仅统计 USD，`currencies` 为空或仅含 USD。页面已移除币种选择器，直接取回包唯一美元组展示 `$` 两位小数，不发送 `currency`/`currency_code`；格式化与币种选择逻辑集中在 `performanceReportFormat.ts`（`preferredCurrency` 优先 USD），便于后续契约若新增币种时调整，但当前不会出现 CNY 等其他币种组；其他币种异常行通过顶层 `data.warnings` 提示且必须在空结果之前展示。
4. `can_view_all` 为后端权威；首次响应前前端用当前用户权限 `action:sales:performance-report:view-all` 预判是否显示负责人筛选，并仅在该权限存在时发送 `owner_ref`。若前后端权限不同步导致 403 `DATA_SCOPE_DENIED`，页面提供清除负责人筛选重试。
5. 利润/广告/利润率无字段权限时：后端返回 `null` 并省略相关 `missing` 键/`warnings`；页面显示「无权限」锁定卡，并明确说明相关缺项提示未返回、不能据此判断数据完整。
6. `missing` 键集合按契约展示（`sales_amount`、`gross_profit_amount`、`ad_spend_amount`、`sem_ad_spend_amount`、`incomplete_cost`、`currency`、`currency_mismatch`）；未知键按原始键名完整展示，不丢弃。
7. 顶层 `data.warnings` 与 `Totals.warnings` 均原样完整展示：顶层提示固定显示在工具栏下方（空结果也显示）；当期/上期 `Totals.warnings` 在数据质量卡与排名表每行完整展示，同时展示该行 `missing` 计数。
8. 趋势图只使用 `trend`（当期有行日期升序）；图表绘制用 Number 仅作像素坐标，tooltip 与所有指标文本仍用原始 Decimal 字符串格式化；`margin_pct` 无 `change_pct` 字段，页面只展示上期值，不自行编造利润率环比。
9. 排名直接使用后端 `rank` 与顺序，不在前端重排；`key=null` 展示「未归属」。本人模式渲染时隐藏负责人筛选与负责人排名（后端本人模式也仅返回本人授权行，`options.owners=[]`）。
10. 当前 `field:sales:order-profit:gross-profit`、`profit-margin` 的实际返回以当前后端实现为准；若后续契约调整响应字段名/嵌套，仅需改 `performanceReportTypes.ts` 与 `performanceReportApi.ts`（页面不散落接口字符串）。

## 4. 实现的页面/组件/路由/权限

- 页面：`frontend/src/pages/sales/performance-report/PerformanceReportPage.tsx`
- 子组件：
  - `components/PerformanceReportToolbar.tsx`：日报/周报/月报切换、日期（日/周参考日、月份）、店铺单值、负责人单值（仅查看全部时显示）、重置；显示当前完整统计区间。**不含币种选择器/切换交互**。
  - `components/PerformanceReportSummaryCards.tsx`：销售额、订单利润、利润率、广告费（含 SEM）四张 KPI 卡；金额统一使用美元 `$` 与固定两位小数（不丢 Decimal 精度），百分比固定两位小数；展示环比、上期值、缺项提示；无权限显示锁定状态。
  - `components/PerformanceReportTrendChart.tsx`：ECharts 趋势图（销售额、订单利润、利润率，双 Y 轴，按权限显示）；内部 ECharts 图例已移除，改为画布上方独立 HTML 图例（可换行，不遮挡画布）；Y 轴刻度采用两位小数紧凑格式（`250.00`/`1.23K`/`1.23M`），空趋势使用 EmptyState。
  - `components/PerformanceReportRankingTable.tsx`：店铺业绩、负责人业绩及排名表；排名、金额/百分比、行数、每行数据质量（缺项计数 + 提示全文）。
  - `components/PerformanceReportDataQuality.tsx`：当期/上期 `Totals.warnings` 完整列表、缺项计数对照表（含未知键）、无利润权限/无利润率权限说明、缺失与零值阅读提示；顶层 `data.warnings` 由页面放在结果区与空结果分支之前展示。
- 纯函数：
  - `performanceReportFormat.ts`：字符串级 Decimal 两位小数四舍五入（不丢精度）、金额/百分比/整数格式、币种偏好、缺项标签与对照表、提示清理。
  - `performanceReportPeriod.ts`：LA 今日、周六至周五完整周、自然月、默认最近完整周期。
- 导航/路由/权限：
  - `frontend/src/config/navigation.ts`：销售下新增「运营业绩报表」`/sales/performance-report`（`status: building`，`readOnly: true`，`viewPermissionKey: page:sales:performance-report:view`，帮助 `/help/performance-report.html`，`sourceTables: ['mart_daily_sales_item_day']`）。
  - `frontend/src/router/routes.tsx`：`sales_performance_report` 渲染 `PerformanceReportPage` 并传入 `activeUser.permissions`。
  - `frontend/public/help/performance-report.html`：页面 SOP/帮助（口径、权限、周期、字段、缺失说明、错误说明）。
  - `docs/frontend/PAGE_REGISTRY.md`：新增页面登记行。
  - 未修改后端权限目录（ALERT-03A 已在其分支登记 `page:sales:performance-report:view` 与 `action:sales:performance-report:view-all`）；本前端只按权限键消费。
- 权限行为：无页面权限时导航/路由按现有 `isMockPageAccessibleForRole` 拦截；无查看全部权限时隐藏负责人筛选与负责人排名并标注本人视图；后端 403/数据范围拒绝有专门页面状态与重试/清除负责人筛选动作。
- 组件复用：PageShell、Ant Design Card/Statistic/Table/Select/DatePicker/Radio/Alert/Result/Skeleton/Tag/Space/Typography、EmptyState、ResetButton、ECharts (`echarts-for-react`)；未引入新依赖/未新增第二套 UI 库。

### 4.1 离线 Playwright 验证与页面截图证据

- 可复跑测试：`frontend/e2e/performance-report.spec.ts`（**22 个串行场景**，全部用 `page.route("**/api/**")` 拦截并 mock `/api/auth/me` 与 `/api/sales/performance-report`，含状态化权限降级/403/重鉴权 503/升级/恢复/竞态/慢鉴权时序/双向快照冲突场景，不连真实后端/数据库/外部网络；本机已安装的 `@playwright/test 1.62.1` 与 `%LOCALAPPDATA%\ms-playwright\chromium-1234` 浏览器直接复用，未安装依赖、未联网）。
- 运行命令（`frontend/`）：

```powershell
cmd /c "node_modules\.bin\playwright.cmd test e2e/performance-report.spec.ts --workers=1 --reporter=line"
```

- 实际结果（最终版本已分别对 Vite dev 与生产构建预览 `vite preview` 验证）：
  - 生产构建预览（`npm run build` 后 `vite preview --host 127.0.0.1 --port 4173 --strictPort`，Playwright 复用该本地预览）：**22 passed (52.7s)，PLAYWRIGHT_PREVIEW_EXIT=0**；27 张最终截图全部由构建版生成。
  - Vite dev（`playwright.config.ts` 自带 webServer）：第三轮新增场景后 **22 passed (1.2m)，PLAYWRIGHT_EXIT=0**。
- 逐个场景断言并截图：

| 场景 | 关键断言 | 截图（`docs/delivery/alert-03b-screenshots/`） |
|---|---|---|
| 授权人员全部视图（日报） | `period=day`、无 `currency`/`currency_code`/`owner_ref` 参数；无币种选择器；有负责人筛选；KPI `$54,196.90` / `$9,739.38` / `17.97%` / `$5,047.43`、环比 `+12.91%/+14.58%/+17.38%`、上期值、顶层 warnings、趋势图 canvas、店铺/负责人排名、数据质量全文；1280 与 375（折叠侧栏前后）无横向溢出 | `alert-03b-view-all-1280.png` (1280x2083)、`alert-03b-view-all-375.png` (375x2902) |
| 普通运营本人视图 | 无 `owner_ref` 参数；无负责人 combobox；无「负责人业绩及排名」卡片；不出现他人「本人」行；展示本人数据视图说明与店铺业绩；1280 与 375 无横向溢出 | `alert-03b-self-1280.png` (1280x1969)、`alert-03b-self-375.png` (375x2871) |
| 空集含顶层 warnings | 空 `currencies` 仍显示顶层「币种异常提示」两条与空状态；不出现 `$0.00` | `alert-03b-empty-with-warnings-1280.png` (1280x1044) |
| 混币/不可比环比 | 全量权限与全量能力一致；销售额 `$25.00` 与环比 `0.00%`；利润/广告当前值 `—`、`环比 —`、上期值保留；不出现伪造 `$0.00`；`币种不一致` 缺项与顶层 warning | `alert-03b-mixed-uncomparable-1280.png` (1280x2021) |
| 真实零值与下降至零 | 全量权限与全量能力一致；三项环比 `-100.00%`；销售额/订单利润/广告费 `$0.00`；销量为零时利润率 `—` 而非伪造 0 | `alert-03b-real-zero-minus100-1280.png` (1280x1749) |
| 403 缺少页面权限 | 显示「无权限查看运营业绩报表」，无重试按钮 | `alert-03b-403-1280.png` (1280x1044) |
| 401 登录失效 | 显示「登录状态已失效」 | `alert-03b-401-1280.png` (1280x1044) |
| P1 权限降级（QA 复现路径） | 浏览器权限快照保持全量；先加载全量日报，服务端降为本人+收回字段后切周报：重鉴权并清除旧 scope；30 秒内切回日报会发起新请求，无负责人筛选/负责人排名/旧利润/`Other`（本 fixture 为李四）/`$54,196.90`；`/api/auth/me` 至少调用 1 次；利润卡显示无权限 | 无独立截图（断言通过；原有全量/本人截图见上） |
| P1 403 拒绝后旧缓存失效 | 全量日报后选择负责人李四，服务端改为 `DATA_SCOPE_DENIED`；周报 403 后切日报重新发起请求并仍为 403 错误，不回落旧全量数据；服务端恢复本人后点「清除负责人筛选并重试」得到本人 `$80.00`，无负责人控件/负责人排名/旧 `$54,196.90` | 无独立截图（断言通过） |
| P2 375×812 侧栏展开/折叠趋势图 | 长金额周报（销售 `$1,234,567.89`、趋势 `1.23M` 等）；HTML 图例位于 canvas 上方（图例底边 <= canvas 顶边），375 展开/折叠两侧栏均无页面级横向溢出；折叠后 canvas 宽度明显增加（>展开 +20px）；图例 3 项可读 | `alert-03b-chart-375-open.png` (375x812)、`alert-03b-chart-375-closed.png` (375x812) |
| P2 隐藏字段与日/周/月趋势 | 仅 `[VIEW, ORDER]` 权限 + `can_view_profit=false`：趋势图例仅 1 项「销售额」，利润/利润率/广告卡显示无权限；周报/月报/日报逐一切换均发起对应 period 请求、图表可见、无旧数据与横向溢出 | `alert-03b-chart-375-hidden.png` (375x812) |
| B 首次本人升为查看全部 | 初始 `/auth/me` 与日报为本人 `$80.00`、无负责人控件/排名、利润锁定；服务端升全部后切周报：`/auth/me` 返回全部权限，重鉴权期间仅骨架屏（无 `$80.00`/`$54,196.90`）；完成后「全部业绩视图」、负责人筛选与排名、KPI `$54,196.90`/`$9,739.38`/`$5,047.43`/`17.97%` 同步出现，无「本人数据视图」、无「无权限」、无旧 `$80.00` | `alert-03b-promoted-full-1280.png` (1280x900) |
| A1 403 重鉴权降为本人 | 全量权限下选负责人李四；服务端降为本人后切周报，403 → `/auth/me` 返回仅双页面权限：自动清除负责人筛选并重算 scope，周报随后不带 `owner_ref` 自动成功，显示 `$80.00`、无负责人控件/负责人排名/李四/旧 `$54,196.90`/「数据范围不足」；后续切日报也不带 `owner_ref` | `alert-03b-403-downgraded-self-1280.png` (1280x720) |
| A2 仍有全部权限的单项越界 | 全量权限选李四，服务端仅对该负责人返回 `DATA_SCOPE_DENIED`；`/auth/me` 仍返回全部权限：不自动清除筛选、不自动重取；保留错误「数据范围不足」、负责人筛选显示「李四（当前筛选）」及清除/重试按钮；点重试仍仅重发带 `owner_ref=李四` 的周报请求 | `alert-03b-403-owner-retained-1280.png` (1280x720) |
| C1 重鉴权 503 与重试 | 降为本人且 `/auth/me` 返回 503：页面仅显示「重新验证登录与权限失败」，无旧/新金额；点重试先再次请求 `/auth/me`（仍 503）且报表请求数不变、错误保持；恢复鉴权后点重试先重验成功再取本人数据 `$80.00`，无负责人控件、无旧金额 | `alert-03b-reauth-503-error-1280.png` (1280x720)、`alert-03b-reauth-recovered-self-1280.png` (1280x720) |
| C2 撤利润率并经 503 恢复 | 全量日报后收回利润率权限并切周报，`/auth/me` 503：保持错误且无金额；持续 503 重试不重发报表；鉴权恢复返回 `[page, order-profit, view-all, gross-profit]` 后重试成功：显示「全部业绩视图」、负责人筛选/排名、订单利润 `$10.00`、利润率「无权限」与「利润率未返回」，无旧 `$54,196.90`/`19.00%` | `alert-03b-reauth-recovered-gross-1280.png` (1280x720) |
| 竞态晚到旧全量响应 | 旧的全量周报响应延迟 1600ms；期间降为本人并切月报完成新 scope 鉴权与本人 `$80.00` 渲染；旧响应晚到后页面仍为本人、无 `$54,196.90`/李四/负责人控件/排名；再切周报会重新请求并保持本人，不复用旧缓存 | `alert-03b-race-self-1280.png` (1280x720) |
| 第三轮 A 慢鉴权快速切期+重置 | 全量选李四后降本人，周报 403 触发 `/auth/me` 延迟 1450ms；鉴权挂起时依次切月报→日报→重置，300ms 内无新报表/鉴权请求且保持骨架屏、负责人控件隐藏；慢鉴权返回本人后仅发送 1 个最新日报请求（无 `owner_ref`），展示 `$80.00`，无李四/旧全量/数据范围错误；全过程仅 2 次带 `owner_ref`（选负责人 + 被拒周报） | `alert-03b-third-a-slow-auth-self-1280.png` (1280x720) |
| 第三轮 A 普通 FORBIDDEN 慢鉴权切期 | 全量选李四后服务端仅保留报表页权限，周报 403 触发 `/auth/me` 延迟 1450ms；挂起时切月报，300ms 内无新请求；鉴权返回 `[VIEW]` 后仅发送 1 个最新月报请求（无 `owner_ref`）并直接显示「无权限查看运营业绩报表」，不重复重验、不残留负责人/李四/旧金额 | `alert-03b-third-a-forbidden-1280.png` (1280x720) |
| 第三轮 B auth 旧本人 vs 报表新全员 | 初始本人 `$80.00` 一致；报表改全员但 `/auth/me` 仍返回本人：周报后仅 2 次 auth 与 2 次周报请求（初始 + 一次有界重验）即进入「权限范围与报表数据不一致」，无 `$54,196.90`/`$80.00`/李四/负责人控件/排名；解除冲突后切日报触发重验并展示全部业绩视图 `$54,196.90`/负责人排名/字段 | `alert-03b-third-b-conflict-auth-old-1280.png` (1280x720)、`alert-03b-third-b-conflict-recovered-1280.png` (1280x720) |
| 第三轮 B auth 新全员 vs 报表旧本人 | `/auth/me` 返回全员但日报响应仍为旧本人能力：仅 3 次 auth 与 2 次日报请求（初始 + 一次重验）后进入冲突阻止态，无 `$80.00`/`$54,196.90`/负责人控件/排名；报表恢复全员后点重置触发重验并展示全部业绩视图 | `alert-03b-third-b-conflict-auth-new-1280.png` (1280x720)、`alert-03b-third-b-conflict-auth-new-recovered-1280.png` (1280x720) |
| 第三轮 B 冲突重验 503 与恢复 | 本人初始后报表改全员且 `/auth/me` 返回 503：仅 1 次鉴权与 1 次周报请求即保持「重新验证登录与权限失败」，无任何金额/负责人控件；恢复鉴权为全员后点重试先重验成功再取周报，展示全部业绩视图 `$54,196.90`/负责人排名/字段 | `alert-03b-third-b-reauth-failure-1280.png` (1280x720)、`alert-03b-third-b-reauth-recovered-1280.png` (1280x720) |

- 无横向溢出断言内容：`window.innerWidth`、`documentElement/body scrollWidth <= width+1`、`.performance-report` 与 `.page-shell` 内容区 `scrollWidth <= clientWidth+1`、页面块级元素（页头、工具栏卡、KPI 卡、图表/排名/数据质量卡、指标网格）边界均位于 `.performance-report` 内。375px 下 App 侧栏默认展开时页面内容区仅约 183px，页面也已适配；截图在点击「折叠侧边栏」后拍摄以便阅读，折叠前后均执行了同一套无溢出断言。排名表与缺项表在极窄宽度下仅在卡片内部横向滚动，不产生页面级横向溢出。
- 截图已人工查看确认：1280 全视图包含页头标签、顶层 warnings、4 张 KPI、双轴趋势图、店铺与负责人排名、数据质量提示；375 视图工具栏与卡片单列换行、无页面级横向滚动；本人视图无负责人筛选及负责人排名。
- 第二轮新增截图已人工查看：`promoted-full` 为全部业绩视图且 4 项指标/负责人控件/排名齐全；`403-downgraded-self` 为本人 `$80.00`、无负责人控件、利润/广告/利润率锁定；`403-owner-retained` 为错误页同时保留「李四（当前筛选）」及清除/重试按钮；`reauth-503-error` 无任何业务金额；`reauth-recovered-gross` 保留负责人筛选/排名、利润 `$10.00`、利润率无权限且趋势仅销售额与订单利润。
- 第三轮新增截图已人工查看：`third-b-conflict-auth-old` 为冲突阻止态（无任何金额/负责人控件，仅错误与重试）；`third-a-forbidden` 停在最新月报、无负责人筛选且显示无权限；`third-b-conflict-recovered` 恢复为全部业绩视图且 KPI/负责人筛选齐全。

### 4.2 QA 验收缺陷修复说明（P1 / P2）

- **P1 权限/授权缓存回流（已修复）**：
  - 查询键按身份与授权隔离：`["sales","performance-report", scopeKey, query]`，`scopeKey` 包含 `viewerKey`（路由传入 `activeUser.id:username`）、当前 props 权限签名、服务端重鉴权后的权限签名、已观察服务端能力（`can_view_all`/`can_view_profit`/`can_view_margin` 签名）、`authEpoch` 和手动刷新 `refreshNonce`。
  - `staleTime` 从 30 秒改为 0；组件仅在 `!isPending && !isFetching && !isError && !reauthing && !authRevalidateError && !sessionExpired` 时绘制数据；切换周期/筛选/重置命中任何缓存时先显示骨架屏，不绘制旧值。
  - 页面能力 = 当前权限快照（重鉴权返回的 `/auth/me` 权限优先于过期 props，见 4.3 B）∩ 已观察服务端能力；任何服务端响应改变已观察能力（降权或重新授权）时，立即清除其他旧查询缓存，调用 `fetchCurrentUser()` 重新鉴权；在鉴权完成前保持加载态且不渲染数据；鉴权完成后才以新 scope 重新请求并展示。重新鉴权失败/登录失效显示错误态且不回落旧值。
  - 401/403：清除除当前错误查询外的全部报表缓存，并清空当前查询已缓存的 `data`，调用 `fetchCurrentUser()` 重新验证会话并应用最新权限（见 4.3 A）；`DATA_SCOPE_DENIED` 在仍有全部权限时保留「清除负责人筛选并重试」；原 30 秒旧日报缓存不再可用。
  - 请求竞态：每个请求记录发起时 `authEpoch`；若较新的窄权限响应已提升 epoch，迟到的旧全量响应直接抛 `STALE_AUTH_SCOPE` 丢弃，不写入/不绘制。
  - 重置：`refreshNonce` 变更强制新 scope 与新请求（即使筛选状态原本已是默认值），并移除旧 scope 缓存。
  - 切换用户/权限：外层按 `viewerKey + 权限签名` 重建内容组件，effect 移除所有旧 scope 查询；回归测试断言 QueryClient 仅保留新 viewer 的查询片段且无旧值闪烁。
  - 单独收回字段权限（仅收回 `gross-profit` 或仅收回 `profit-margin`，view-all 保留）：同样触发重鉴权与新 scope，旧日报缓存删除；返回日报重新请求并显示对应锁定卡（仅利润权限收回时负责人控件仍保留；仅利润率收回时利润仍展示、利润率锁定）。
  - 回归覆盖：`PerformanceReportPage.test.tsx` 新增 9 项（降级后返回日报、重鉴权未完成不绘制旧值、403 后旧日报缓存失效、并发请求竞态、重置强制刷新、切换用户缓存隔离、仅收回利润字段、仅收回利润率字段、服务端恢复授权后重新鉴权恢复全量）；`performanceReportApi.test.ts` 新增能力签名/交集测试 3 项；`PerformanceReportTrendChart.test.tsx` 3 项。
- **P2 375×812 趋势图图例遮挡（已修复）**：
  - 移除 ECharts 内部 `legend`，图例改为卡片内画布上方的 HTML `role="list"` 行（色条+文字，`flex-wrap` 自动换行），与 canvas 完全分离，不再占用/覆盖绘图区。
  - `grid` 调整为 `top:42, left:54, right:48(含利润率)/16(仅金额), bottom:24`；左右 Y 轴刻度字号 11、`margin:4`；轴名 `align:"right"` 并位于画布顶部分离区域。
  - 金额刻度使用 `Intl.NumberFormat("en-US", { notation:"compact", minimumFractionDigits:2, maximumFractionDigits:2 })`：`250.00`/`1.23K`/`1.23M`，长金额不挤占绘图区；百分比仍保留两位小数（`12.34%`）。
  - 375×812 实测（侧栏展开与折叠、长金额、日/周/月、隐藏字段）已截图并人工查看：展开时图例两行位于 canvas 上方、USD 轴名及左右刻度均不重叠；折叠后 canvas 宽度由窄变宽，图例单行；隐藏字段仅显示「销售额」图例与单序列。
- **共享页头标识破图（P3）**：仅观察未修改 `MainLayout`、`/favicon.ico` 或静态资源；属于共享外壳观察项，按任务要求不越界修改。

### 4.3 第二轮 QA 验收缺陷修复（A / B / C）

- **B（首次本人升为查看全部后页面仍标本人并与新响应错配）**：
  - 根因：重鉴权返回的新权限与过期登录 props 取交集，导致服务端已授权全部但客户端能力仍被旧 self 快照锁住，新响应金额（含他人/团队）与旧标签、隐藏控件、锁定字段混在同一画面。
  - 修复：`clientCapabilities = performanceReportCapabilities(freshPermissions ?? permissions)`，重鉴权结果优先于过期 props，并继续与已观察服务端响应能力取交集以保证安全；能力变化时等待 `/auth/me` 完成，同一批更新 `freshPermissions`、`observedCapabilities`、`authEpoch`、`ownerRef` 后才解除加载态并请求新 scope。重鉴权挂起期间保持骨架屏，不绘制旧本人值或新全量值；完成后「全部业绩视图」标签、负责人筛选/排名、全部 KPI/利润/利润率/广告字段与数据同步出现。`freshPermissionsRef` 供请求内比较与重试使用。
- **A（403 重鉴权降为本人后仍显示并重发负责人 Other）**：
  - 根因：401/403 分支调用 `/auth/me` 后丢弃结果，未更新客户端权限/清理失效筛选；错误页工具栏仍按旧全量权限展示并重发 `owner_ref`。
  - 修复：401/403 catch 中 `await fetchCurrentUser()`（期间进入加载态），成功后对比新权限能力与当前客户端能力：
    - 若本次请求携带 `owner_ref` 且重鉴权结果显示已无查看全部权限：立即应用新权限与新观察能力、清空 `ownerRef`、提升 `authEpoch` 并清除其他 scope 缓存；原错误查询被新 scope 取代，自动以不带 `owner_ref` 的条件重新请求并展示本人视图，后续切周期/重置均不再带旧负责人。
    - 若重鉴权仍包含查看全部权限（如单个负责人越界/无数据）：保留当前负责人筛选与错误页，不清筛选、不自动重取，继续提供「清除负责人筛选并重试」「重试」按钮；重试仍按保留的筛选重新请求。
    - 普通 403 `FORBIDDEN` 也应用重鉴权后的字段/页面能力；若能力变化会更新 scope 与工具栏控件，旧筛选不再残留；冗余一次请求后稳定在错误态。
    - `/auth/me` 在 403 分支失败进入 `authRevalidateError` 且不发报表请求；无会话返回 401 进入登录失效态。
- **C（重鉴权 503 后重试只重发报表请求，未重新验证身份）**：
  - 根因：`authRevalidateError` 的「重试」仅清空错误并刷新报表，未重新调用 `/auth/me`；鉴权仍失败时仍用旧权限渲染响应。
  - 修复：新增 `retryAuthorization()` 与 `reauthingRef` 防重入；`authRevalidateError` 存在时报表查询保持 `enabled: false`；点击「重试」先 `await fetchCurrentUser()`，期间显示骨架屏且不绘制任何旧值。鉴权持续失败（如 503）时保持 auth 错误态且不发起报表请求；鉴权成功后应用新权限（含 `freshPermissionsRef` 优先）、提升 `authEpoch`/`refreshNonce`、按无查看全部权限时清空负责人筛选，再解除禁用并请求新 scope 数据。错误态下重置、周期、日期、店铺、负责人操作同样先触发重新鉴权，避免绕过。
- **竞态与回归覆盖**：
  - 保留 `authEpoch` 请求代际守卫：晚到的旧全量响应在 `authEpoch` 已变化时直接丢弃（`STALE_AUTH_SCOPE`），不写入当前 scope；新 Playwright 场景用延迟 1600ms 的旧周报响应在本人月报完成重鉴权后到达验证不回写/不重绘。
  - 新增单元测试 7 项（B 升级；A1 403 降级清筛选不重发；A2 仍有全部权限单项越界保留筛选；A3 FORBIDDEN 应用新权限；C1 503 重试重鉴权并恢复本人；C2 重置错误态重新鉴权恢复全量；C3 撤利润率 503 后恢复按新字段权限展示），页面测试由 20 增至 27。
  - 新增 Playwright 场景 6 项（B、A1、A2、C1、C2、竞态），Playwright 场景由 11 增至 17；均可针对生产构建预览复跑。
  - 共享页头品牌图标经 QA 第二轮确认系 Playwright 拦截 `/favicon.ico` 导致的测试假象（基线与构建字节一致），本轮未修改共享图标或 `MainLayout`。

### 4.4 第三轮 QA 验收缺陷修复（A 时序 / B 权限快照冲突）

- **A 慢鉴权期间重发旧筛选（已修复）**：
  - 新增授权挂起机制 `beginAuthHold`/`endAuthHold`/`waitForAuthHold`：任何 401/403 重鉴权开始时挂起后续报表查询；`queryFn` 在发起请求前必须等待挂起解除，并检查 `signal.aborted`、`authBlockedRef`、`requestEpoch` 与 `requestConditionsVersion`。周期、日期、店铺、负责人、重置和权限清理都会递增同步 `conditionsVersionRef`。
  - 403 重验返回后先在挂起内应用最新权限/观察能力、清除失效 `ownerRef`、递增 `authEpoch` 与条件版本并更新 `verifiedAuthEpoch/conditions`，随后才释放挂起；快速切期或重置期间创建的旧查询在放行时因 epoch/条件或 abort 不匹配直接丢弃，不会以旧 `owner_ref` 发请求；仅当前最新条件的查询发出一次。若重验结果与当前观察/客户端能力一致（如普通 `FORBIDDEN` 或单项越界），更新后新查询在同 epoch/条件下再次 403 时不再重复鉴权/加载闪动。
  - 覆盖快速切换（月→日）、重置、迟到鉴权、403 降权与普通 FORBIDDEN：单测见 `A-timing`；Playwright 见第三轮 A 两个场景（慢鉴权 1450ms）。
- **B `auth/me` 与报表能力快照冲突（已修复）**：
  - 保持 `observedCapabilitiesRef` 与最近一次已确认的权限快照一致（403 重验、重试鉴权、能力同步成功均同步更新）。任何 200 响应能力与观察快照不一致时，不直接应用/展示：先清除其他缓存并挂起后续查询，在加载边界内执行有界对称重验（`MAX_CAPABILITY_RECONCILE_ROUNDS = 1`）——先重查 `/auth/me`（覆盖 auth 旧→新），若仍不一致再以原筛选重取报表（覆盖报表旧→新）；只有双方能力完全一致才在同一批次应用权限、能力、epoch 并返回数据。
  - 若重验期间 `/auth/me` 失败（如 503）：记录 auth 错误态、禁用报表查询并保持无数据；会话失效（401/undefined）进入登录失效；若有限重验后仍不一致：进入「权限范围与报表数据不一致」阻止态，不展示任一方快照/旧金额/团队数据，不混配标签和业务值；`freshPermissionsRef`/观察能力/缓存均按安全交集收窄。
  - 冲突阻止态下点击重试，或在错误态切换周期/日期/店铺/重置，都先重新调用 `/auth/me`；成功后将观察能力更新为该已确认权限并提升 epoch/非刷新计数，再请求最新筛选的报表；若报表能力匹配则恢复展示，若继续冲突则再次有界重验后保持阻止态。这样 auth 旧/报表新、auth 新/报表旧两个方向均被拦截，且解除冲突后可经切日或重置恢复。
  - 单测覆盖 B1（auth 旧/报表新持久冲突→阻止→切日恢复）、B2（auth 新/报表旧持久冲突→阻止→重置恢复）、B3（auth 追上报表有界同步）、B4（报表追上 auth 有界同步）、B5（冲突重验 503→错误态→重试恢复）；Playwright 覆盖 B 三组构建版场景。相关既有单测/Playwright mock 已改为让 `/auth/me` 权限与对应报表能力一致（正常降权/字段撤销/禁用字段/本人视图），冲突仅由专门场景制造。
- **竞态与回归覆盖（第三轮）**：
  - 页面单测由 27 增至 33（新增 A-timing 1 项、B 冲突/同步/失败恢复 5 项）；Playwright 场景由 17 增至 22（新增慢鉴权 403/ FORBIDDEN 2 项、双向冲突+恢复 2 项、冲突重验 503 恢复 1 项）；新增 8 张构建版截图。

### 4.5 菜单与路由双页面权限对齐（架构师核对指示）

- **只读核对结论（不一致已复现）**：
  - 后端 ALERT-03A（只读查看并行工作树 `alert-03a-20261225`）：`backend/app/modules/alert_scripts/report_router.py` 第 37–39、114–115 行定义 `PAGE = page:sales:performance-report:view`、`ORDER = page:sales:order-profit:view`，并同时 `require_permission(PAGE)(user)` 与 `require_permission(ORDER)(user)`；`docs/delivery/alert-03a-api.md` 第 5 行明确「必须同时有 page:sales:performance-report:view 和 page:sales:order-profit:view」。仅缺 `action:sales:performance-report:view-all` 时后端仍允许本人视图。
  - 修复前前端：`frontend/src/config/navigation.ts` 的 `sales_performance_report` 只设置单个 `viewPermissionKey: 'page:sales:performance-report:view'`；`frontend/src/shared/permissions/mockAccess.ts` 的 `getPagePermissionKey`/`isMockPageVisibleForRole`/`isMockPageAccessibleForRole` 只校验单个页面键；`MainLayout` 菜单过滤、`routes.tsx` 路由守卫及 `firstAccessibleBusinessPath` 都复用该单一校验。因此仅持报表页面权限而无订单利润页面权限时，菜单可见且直接访问路由通过，但 `GET /api/sales/performance-report` 返回 403 `FORBIDDEN`；仅持订单利润权限时菜单隐藏/路由重定向（该方向原本正确）。
- **最小修复（仅前端、可选项，未改共享权限键/后端/权限配置）**：
  - `NavigationPage` 新增可选 `viewPermissionKeys?: string[]`，仅 `sales_performance_report` 声明 `['page:sales:performance-report:view', 'page:sales:order-profit:view']`；`viewPermissionKey` 仍保留报表键用于元数据兼容。其他页面未声明该字段，继续按原单键逻辑，行为完全不变。
  - `mockAccess.ts` 新增 `getPagePermissionKeys(page)` 与内部 `hasAllPagePermissions`：有 `viewPermissionKeys` 时要求全部键均满足，`hasPermission` 对系统超管 `*` 的旁路保持不变；`getPagePermissionKey(page)` 返回首个键（报表键）以兼容既有调用/测试；菜单可见性 `isMockPageVisibleForRole`、路由可访问性 `isMockPageAccessibleForRole`（含 `MainLayout` 菜单过滤、路由守卫、`firstAccessibleBusinessPath`）统一走多键全满足校验。
  - `action:sales:performance-report:view-all` 不在页面键列表中，因此同时拥有两项页面权限但缺查看全部权限时菜单/路由仍可用，页面按本人视图展示；后端拒绝行为与超级管理员规则未改动，未触碰后端 `permission_catalog_v2.py`、角色授权数据或共享权限模型。
- **回归与证据**：
  - 菜单单测更新：`sales_performance_report` 声明两项页面权限；仅报表键、仅订单利润键时 `isMockPageVisibleForRole`/`isMockPageAccessibleForRole` 均为 false；同时具备两项页面权限（无 view-all）时为 true；`admin` + `*` 为 true；无权限 false。
  - 路由单测新增：直接访问 `/sales/performance-report`，仅报表权限与仅订单利润权限均不会渲染报表页面壳并发生重定向；同时具备两项页面权限时渲染报表页面壳且路径保持 `/sales/performance-report`；原有全权限 `*` 路由用例继续通过。
  - 重跑结果见 §6：定向 Vitest 94/94、全量 Vitest 168 文件 1030 项、tsc/eslint/build、生产构建预览 Playwright 22/22 均通过；授权用户的页面 UI 未变，27 张截图仍由最终构建生成。

### 4.6 ALERT-05 部署交接包

- 交接说明：`docs/delivery/alert-03b-frontend-handoff-20261225.md`（相对基线 `d93349f0` 的改动清单、源码与 `frontend/dist` 关键 SHA256、双页面权限核对/最小修复证据、页面路由/菜单/API 代理/权限键说明、检查与未完成项）。
- 全量改动清单：`docs/delivery/alert-03b-change-manifest-d93349f0.txt`（前端修改/新增文件、帮助页、E2E、27 张截图、交付文档，共 53 项及 SHA256；清单与补丁自身不计入）。
- 统一补丁：历史版本中的 `docs/delivery/alert-03b-frontend-d93349f0.patch`（使用临时 Git index 生成，包含二进制截图；不改真实 Git index/不提交；已在基线 `d93349f0` 归档副本上通过 `git apply --check --binary`）。
- 247 测试环境部署由已授权角色执行；本前端角色未执行部署、未修改端口/环境/网关、未连接真实库或真实后端，页面保持 `building`。

## 5. Files changed

新增：
- `frontend/src/pages/sales/performance-report/PerformanceReportPage.tsx`
- `frontend/src/pages/sales/performance-report/PerformanceReportPage.css`
- `frontend/src/pages/sales/performance-report/performanceReportTypes.ts`
- `frontend/src/pages/sales/performance-report/performanceReportApi.ts`
- `frontend/src/pages/sales/performance-report/performanceReportFormat.ts`
- `frontend/src/pages/sales/performance-report/performanceReportPeriod.ts`
- `frontend/src/pages/sales/performance-report/components/PerformanceReportToolbar.tsx`
- `frontend/src/pages/sales/performance-report/components/PerformanceReportSummaryCards.tsx`
- `frontend/src/pages/sales/performance-report/components/PerformanceReportTrendChart.tsx`
- `frontend/src/pages/sales/performance-report/components/PerformanceReportRankingTable.tsx`
- `frontend/src/pages/sales/performance-report/components/PerformanceReportDataQuality.tsx`
- `frontend/src/pages/sales/performance-report/performanceReportFormat.test.ts`
- `frontend/src/pages/sales/performance-report/performanceReportPeriod.test.ts`
- `frontend/src/pages/sales/performance-report/performanceReportApi.test.ts`
- `frontend/src/pages/sales/performance-report/PerformanceReportPage.test.tsx`
- `frontend/src/pages/sales/performance-report/components/PerformanceReportTrendChart.test.tsx`
- `frontend/e2e/performance-report.spec.ts`（离线 Playwright 场景与截图脚本）
- `frontend/public/help/performance-report.html`
- `docs/delivery/alert-03b-performance-report-frontend-20261225.md`（本文）
- `docs/delivery/alert-03b-screenshots/`（27 张实测截图：view-all 1280/375、self 1280/375、empty-with-warnings、mixed-uncomparable、real-zero-minus100、403、401、chart 375 open/closed/hidden、promoted-full、403-downgraded-self、403-owner-retained、reauth-503-error、reauth-recovered-self、reauth-recovered-gross、race-self、third-a-slow-auth-self、third-a-forbidden、third-b-conflict-auth-old/recovered、third-b-conflict-auth-new/recovered、third-b-reauth-failure/recovered）

修改（仅相关）：
- `frontend/src/config/navigation.ts`
- `frontend/src/shared/permissions/mockAccess.ts`
- `frontend/src/router/routes.tsx`
- `frontend/src/layouts/components/secondaryMenuItems.test.tsx`
- `frontend/src/router/routes.test.tsx`
- `docs/frontend/PAGE_REGISTRY.md`

未改动 / 未暂存其他任务文件；`frontend/node_modules` 为本地 `npm ci --offline` 生成，未提交。

## 6. Commands run 与结果

前端依赖：`frontend/` 下 `npm.cmd ci --offline --no-audit --no-fund` → **PASS**（added 520 packages，离线使用本机 npm cache；未联网）。环境为 Node v26.15.0、npm 11.21.3（项目规则指定 Node 24 LTS，存在环境版本差异）。

| 命令（`frontend/`） | 结果 |
|---|---|
| `.\node_modules\.bin\tsc.cmd -b` | **PASS**（无输出） |
| `.\node_modules\.bin\eslint.cmd src\pages\sales\performance-report e2e\performance-report.spec.ts src\config\navigation.ts src\router\routes.tsx src\layouts\components\secondaryMenuItems.test.tsx src\router\routes.test.tsx` | **PASS**（无输出；含 QA 修复后的页面、图表测试、E2E 与路由/导航测试） |
| `cmd /c "set NODE_OPTIONS=--no-experimental-webstorage&& node_modules\.bin\vitest.cmd run src/pages/sales/performance-report src/layouts/components/secondaryMenuItems.test.tsx src/router/routes.test.tsx"` | **PASS**：7 个测试文件、**94 项通过**（`VITEST_EXIT=0`）；其中 `performance-report` 5 文件 62 项（页面 33、API 9、format 11、period 6、TrendChart 3），导航 16、路由 16（新增双页面权限路由守卫用例） |
| `$env:NODE_OPTIONS='--no-experimental-webstorage'; .\node_modules\.bin\vitest.cmd run`（全量） | **PASS**：**168 个测试文件、1030 项测试全部通过**（Duration 964.55s，exit 0；本机 Node 26 需带 `--no-experimental-webstorage`，见说明；含双页面权限对齐新增路由守卫用例） |
| `.\node_modules\.bin\eslint.cmd .`（全量） | **PASS**：0 errors，6 项既有 warnings（SyncTaskLogDrawer、ClearanceCenterPage、ListingManagementPage、NewProductManualRisk、NewProductPages、TrackingRuleConfigPanel，均为本次未改动的既有文件）；最终版本已重跑 |
| `cmd /c "npm run build"`（`tsc -b && vite build`） | **PASS**：`BUILD_EXIT=0`，vite v8.2.2 构建成功（第三轮 A/B 修复后最终构建，预览 Playwright 使用的即此构建；仅有既有单 chunk >500 kB 提示；`dist/` 被 gitignore 忽略） |
| `cmd /c "node_modules\.bin\playwright.cmd test e2e/performance-report.spec.ts --workers=1 --reporter=line"`（dev） | **PASS**：22 个离线场景全部通过（1.2m，`PLAYWRIGHT_EXIT=0`，第三轮修复后；双页面权限对齐后以生产构建预览复跑）；本地 Vite dev + API route mock，复用本机 Chromium 1234，未联网/未安装 |
| 同上，Playwright 复用 `vite preview`（生产构建预览） | **PASS**：22 个场景全部通过（双页面权限对齐前 52.7s、对齐后最终构建复跑 54.2s，`PLAYWRIGHT_PREVIEW_EXIT=0`）；在 `npm run build` 后的 `dist` 预览服务上验证并生成 27 张截图（见 4.1） |
| 真实后端联调 / 真实 Playwright E2E | **NOT RUN**：ALERT-03A 未合并部署、无真实后端与数据；当前 E2E 全部为 mock 契约响应，待合并后补真实联调与同筛选范围订单利润金额对账。 |

说明：Node v26 默认启用 experimental Web Storage，会遮蔽 jsdom 的 `localStorage`，导致既有 jsdom 测试（如 `src/router/routes.test.tsx`）在 `localStorage.clear()` 处失败；加 `--no-experimental-webstorage` 后即正常。该参数只是本机 Node 26 环境适配，不改项目测试逻辑；CI 的 Node 24 预期不受影响。

## 7. Context / docs checked

- `AGENTS.md`、`AI_DAILY_RULES.md`
- `docs/ui/ADMIN_LAYOUT_RULES.md`、`docs/ui/UI_COMPONENT_USAGE_RULES.md`
- `docs/frontend/FRONTEND_DATA_ACCESS_RULES.md`、`TABLE_COLUMN_AND_REPORT_RULES.md`、`UI_COPY_AND_STATUS_TEXT_RULES.md`、`PAGE_REGISTRY.md`
- `docs/delivery/e2e-playwright-standard.md`、`docs/delivery/ai-ci-first-standard.md`
- 主树 `docs/delivery/alert-scripts-handoff-20261225.md`、`alert-scripts-implementation-20261225.md`、`unimplemented-alert-scripts-feasibility-20261225.md`
- ALERT-03A 并行工作树：`docs/data-sources/decisions/sales-performance-report-decision.md`、`PRPs/alert-03a.md`、`docs/delivery/alert-03a-api.md`、`docs/delivery/alert-03a-handoff.md`、`backend/app/modules/alert_scripts/report_router.py`、`report_schemas.py`、`report_scope.py`、`performance_report.py`、`backend/app/modules/iam/permission_catalog_v2.py` 差异。
- 现有销售/财务页面模式：`OrderProfitPage`、`OrderProfitToolbar`、`OrderProfitCharts`、`OrderProfitSummaryCards`、`ReviewAcceleratorPage`、`OrderProfitPage.test.tsx`、`ReviewAcceleratorPage.test.tsx`、`secondaryMenuItems.tsx`、`PageShell.tsx`、`backendApi.ts`。
- Playwright 规范与配置：`frontend/playwright.config.ts`、`frontend/e2e/permissions-only.spec.ts`、`frontend/e2e/settlement-profit-scroll.spec.ts`；`docs/delivery/e2e-playwright-standard.md`；本机 `@playwright/test 1.62.1` 与 `%LOCALAPPDATA%\ms-playwright\chromium-1234`。
- 协调消息（本轮追加要求）：msg_210d5622ddbc、msg_365e07bb5222、msg_1ba2e127c9f2、msg_267f82729a44、msg_0b0caeb17a60。
- 测试专家独立验收证据（只读）：`C:/Users/herring/AppData/Local/Temp/qa03b_7cfac9/REPORT.md`、`visual.log`、`repeat.log`、`mobile.log`、`bridge.py`、`real.mjs`、`visual.mjs`、`repeat.mjs`、`mobile.mjs`、`chartOpen.png`、`chartClosed.png` 及相关 png/txt。
- 第二轮测试专家独立验收证据（只读）：`C:/Users/herring/AppData/Local/Temp/qa03b_3bd171/REPORT.md`、`bridge.py`、`check.mjs`、`extra.mjs`、`race.mjs`、`charts.mjs`、`icon.mjs`、`icon2.mjs`、`icon3.mjs`、`extraRequests.jsonl`、`response*.jsonl` 及同名 png/txt。
- 第三轮测试专家独立验收证据（只读）：`C:/Users/herring/AppData/Local/Temp/qa03b_52e736/REPORT.md`、`bridge.py`、`cases.mjs`、`fast.mjs`、`charts.mjs`、`summarize.mjs`、`changes.mjs`、`cases.log`、`fast.log`、`raceRequests.jsonl`、`fastRequests.jsonl` 及同名 png/txt。

## 8. Risk check

- 是否修改 `old-system`：否。
- 是否连接数据库：否。
- 是否修改 `.env`：否（未改任何密钥/环境配置）。
- 是否调用外部 API：否（只调用新系统同源 `/api/sales/performance-report` 契约，测试 mock 响应，无真实外部调用/飞书外发）。
- Playwright 是否联网/安装/连真实后端：否（本地 Vite dev + `page.route` mock `/api/**`，复用本机已安装浏览器；未执行 `playwright install`）。
- 是否修改共享外壳/静态图标：否（第二轮 QA 已确认图标破图是 Playwright 拦截 `/favicon.ico` 的测试假象，基线/构建字节一致；未修改 `MainLayout`、`/favicon.ico` 或静态资源）。
- 是否影响权限：前端新增导航权限键与按权限隐藏入口/401/403 处理；第三轮起将「已确认的 `/auth/me` 权限能力」作为展示前置条件，报表能力与身份快照不一致时阻止展示并有界重验；本轮在 `NavigationPage`/`mockAccess` 增加可选多页面权限校验，仅报表页启用两项页面权限全满足，其他页面单键行为与超管 `*` 不变；未改后端权限模型、权限目录或角色授权数据。最终安全性由后端 ALERT-03A 强制校验。
- 是否影响数据库迁移：否。
- 是否使用外部 Skill：否（按仓库内技能文档规范执行，未启用外部 AI Skill）。
- 是否修改 main/dev：否，仅当前工作树 `alert-03b-20261225`。
- 是否提交 Git：否。

## 9. Acceptance checklist

- [x] 销售菜单新增「运营业绩报表」入口与路由，只读 `PageShell` 页面。
- [x] 日报/周报/月报切换，日期自动生成合法完整周期（同周六至周五、自然月）。
- [x] 日期、店铺、负责人（仅查看全部）；按要求取消币种选择器与切换，金额统一美元 `$` 固定两位小数；普通运营不显示负责人入口与负责人排名。
- [x] 按最终 ALERT-03A 契约：仅 USD、不传币种参数；顶层 `data.warnings` 在空结果分支前完整展示。
- [x] 核心指标销售额、订单利润、利润率、广告费（含 SEM）固定两位小数展示，不丢 Decimal 精度；整数不强行小数。
- [x] 环比（change_pct）与上期值展示；上期/缺失/零基数显示「—」。
- [x] 趋势图展示销售额、订单利润、利润率（按权限）。
- [x] 负责人业绩及排名（仅查看全部模式）、店铺业绩表；null 键显示未归属。
- [x] 数据质量 warnings 与 missing 计数完整展示；无权限时说明缺失提示未返回；缺失值不以 0 冒充。
- [x] 403 无权限/数据范围、422、5xx/网络错误处理与重试；带负责人筛选的 `DATA_SCOPE_DENIED` 可清除重试。
- [x] 帮助入口 `? 帮助` 配置与 `/help/performance-report.html`。
- [x] P1 修复：权限/授权按身份与能力隔离缓存；降权/403 清除旧查询缓存并重新鉴权；重新鉴权与重新请求完成前不绘制旧值；覆盖请求竞态、重置、切换用户、单独收回利润/利润率字段及恢复授权回归。
- [x] P2 修复：375×812 侧栏展开/折叠趋势图图例移至画布上方 HTML 行，不再压住 USD/利润率轴标签与刻度；长金额紧凑刻度、隐藏字段单序列、日/周/月切换均实测并截图。
- [x] 第二轮 QA B 修复：重鉴权权限优先于过期 props，首次本人升查看全部后标签/金额/控件/排名/字段经重鉴权后同步更新，不在重新鉴权完成前混配响应与旧视图。
- [x] 第二轮 QA A 修复：403 重鉴权降为本人时自动清除失效负责人筛选并按无 `owner_ref` 重取，后续不再重发；仍拥有全部权限的单项越界保留筛选与错误操作。
- [x] 第二轮 QA C 修复：重鉴权失败时禁用报表请求，重试先重新调用 `/auth/me`；持续失败保持错误不绘制旧值，恢复成功按新权限展示；重置/筛选操作在错误态也先重新鉴权。
- [x] 第二轮回归：覆盖 B、A1、A2、A3、C1、C2、C3 与竞态；页面单测 27 项、performance-report 5 文件 56 项、定向 87 项；Playwright 17 场景（含 6 项新增）在 dev 与生产构建预览通过，19 张截图已更新。
- [x] 第三轮 QA A 时序修复：401/403 重验期间挂起全部后续报表查询；快速切期、重置、迟到鉴权后仅按最新筛选/权限发一次；普通 FORBIDDEN 重验后不重复鉴权/加载闪动；验证 1450ms 慢鉴权场景。
- [x] 第三轮 QA B 冲突修复：auth/me 与报表能力不一致（auth 旧/报表新、auth 新/报表旧）时阻止展示并最多执行 1 轮对称重验；仍冲突则显示「权限范围与报表数据不一致」且不混配任何金额/控件；解除冲突后切期/重置/重试可重新验证并恢复一致视图；重验 503 保持错误并可从重试恢复。
- [x] 第三轮回归：页面单测 33 项（新增 6 项）、performance-report 5 文件 62 项、定向 93 项；Playwright 22 场景（新增 5 项）在 dev 与生产构建预览通过，27 张截图已更新。
- [x] 菜单/路由双页面权限对齐：运营业绩报表菜单与路由同时要求 `page:sales:performance-report:view` + `page:sales:order-profit:view`；仅报表键或仅订单利润键均不可见/重定向；同时具备两项页面权限且缺查看全部权限仍可访问本人视图；超管 `*` 与后端拒绝行为保留；`getPagePermissionKeys` 可选项不影响其他页面。
- [x] 单元测试（最终 94 项定向通过；全量最终结果见 §6）、类型检查、lint、build 通过；离线 Playwright 22 场景在 dev 与生产构建预览均通过，并生成 27 张截图（含 3 张 375×812 趋势图截图、7 张第二轮 A/B/C/竞态截图、8 张第三轮时序/冲突截图）。
- [x] 离线 Playwright 验证：授权全部视图、普通运营本人视图、空集 warnings、混币不可比 —、真实零 -100.00%、403/401、P1 权限降级、P1 403 旧缓存、P2 375 侧栏展开/折叠与隐藏字段、B 提权、A1/A2 403 区分、C 503 重试恢复、竞态晚到响应、第三轮慢鉴权快速切期/重置与 FORBIDDEN、双向快照冲突阻止与恢复、冲突重验 503 恢复；1280/375 无页面级横向溢出（375 折叠侧栏前后均验证）。
- [ ] 真实后端联调、真实数据库权限矩阵、同筛选范围与订单利润金额一致性对账、真实 E2E/页面 `ready` 标记与 SOP 验收：待 ALERT-03A 合并部署后另做。
- [ ] 已确认 UI Demo/预览：仓库未找到，已记录；页面视觉按现有销售/财务报表页与 Ant Design 规范实现。

## 10. Next step

1. 提交测试专家复验第三轮 A 时序、B 双向快照冲突修复以及菜单/路由双页面权限对齐（含新源码/构建指纹与差异）；页面保持 `building`，未提交、未部署。
2. 协调者合并/联调 ALERT-03A 后，用真实环境复核 `/api/sales/performance-report` 的字段、顶层与币种 `warnings` 文案、权限键与数据范围；若契约有变只改 `performanceReportApi.ts` / `performanceReportTypes.ts`。
3. 后端部署后用真实数据补真实 Playwright E2E（权限回收/恢复、跨周期、403、数据质量提示），并核对「相同日期、店铺、负责人及权限范围下运营业绩报表与订单利润金额一致」，再视情况将 `status` 从 `building` 调整为 `testing/ready`。共享页头图标经第二轮 QA 确认为 Playwright 拦截假象，无需改动。

历史补丁保留在原提交中。在包含该提交的仓库根目录用 Git Bash 提取到新文件，再按原基线复核。

```bash
git show aee83fd7aaf917eac4b8e733eda397ef14609ae1:docs/delivery/alert-03b-frontend-d93349f0.patch > alert-03b.patch
```
