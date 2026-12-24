# 通知规则字段覆盖 · 247 测试环境白屏热修记录

| 项 | 值 |
|---|---|
| 时间 | 2026-12-24 09:45 +08:00 |
| 现象 | 用户点击 设置 → 业务配置 → **通知规则** 后显示「页面暂时无法显示 / 前端页面发生未知错误，请返回首页后重试。」 |
| 直接错误 | `TypeError: crypto.randomUUID is not a function`（`index-DtsnOkfU.js`，`NotificationStudio` 初始化） |
| 根因 | `crypto.randomUUID` 只在安全上下文（HTTPS / localhost）存在；247 测试站通过明文 `http://192.168.50.247` 访问，`window.crypto.randomUUID` 为 undefined。原测试（jsdom/localhost）与该次部署前检查都没有真实浏览器登录态覆盖，漏掉了此路径。 |
| 修复 | 新增 `frontend/src/pages/settings/safeUuid.ts`：优先 `crypto.randomUUID()`，无该 API 时用 `crypto.getRandomValues()` 生成 RFC 4122 v4 UUID（再退化为 Math.random）。`NotificationStudio.tsx` 4 处、`NotificationPilotPanel.tsx` 1 处改用 `randomId()`。新增 `safeUuid.test.ts` 覆盖 missing 与 present 两分支。 |
| 重新发布 | 仅前端：`/opt/<project>/frontend/releases/20261224014612010278129-5c0fc5cb`（快照提交 `5c0fc5cb57de29ed693bbb543cfc08934fa8d7b7`）；后端镜像仍为 `<project>-backend:notifcov-20261224`，未变。回滚点：上一前端 `releases/20261224012831762702462-a350706f`。 |

## 验证（登录态、真实 247 页面）

用临时 admin 会话（只在内存、验证后已删除）通过 Playwright 实际打开 `http://192.168.50.247/#/settings/business-config` → 通知规则：

- 页面正常显示「通知规则」列表，`pageerror` 0、console error 0、HTTP >=400 0。
- 业务菜单→数据源页面：全部 8 个页面可切换（采购看板、任务中心、Listing管理、每日销售、订单利润、WFS费用异常、产品管理、库存预警）。
- 新字段可搜索到并可选：采购交期、触发、划线价、平均售价、头程运费、平均评分等（每页逐项通过）；`采购交期` 搜索返回 3 个选项。
- 打开模拟验证 tab 正常，无异常。
- 新增规则 → 填规则名 → 保存草稿成功（返回 `规则已保存 · 草稿`），列表出现 1 条草稿；随后已把该验证草稿从 staging 数据库清理（`ops_notice_heads`/`ops_notice_versions` 各删 1，均归 0；未留测试数据）。临时 `app_sessions` 会话已删除。
- 前端测试：`npx vitest run NotificationStudio.test.tsx safeUuid.test.ts` → 2 files / 6 passed；`npm run build` 成功（新 bundle `index-CSzxiRIP.js`）。

## 结果与边界

- 仅重发 247 测试环境前端；未动后端、DB 结构/迁移、生产、ads487 预览。
- 这是对 09:28 首次部署白屏的纠正；首次部署记录中「未登录点击」的缺口即本次漏检点。
