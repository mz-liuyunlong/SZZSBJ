# WFS 看板显示店铺中文名

负责人已确认方案，实施基线 b80e73f4。单页切片，基线 d4dbaa71。

## 1. Goal
货件、产品、详情和筛选能识别中文店铺名。看板只辅助查询。

## 2. Why
店铺 ID 难辨识。SP、发货时间和物流由领星维护，不重复录入。

## 3. Scope
限看板查询、展示及已有关联结果回归。不得增加生成发货单、物流编辑或推送。

## 4. Navigation / Page
PMC → WFS → WFS 货件看板。沿用原路由、帮助及按店铺 ID、货件号进入详情的深链接。

## 5. Permissions
保留 page:pmc:wfs-shipment-board:view 和现有账号、店铺范围。所有候选及详情执行同一后端授权。切换账号清掉旧选项，禁止全量店铺名泄露。

## 6. Data Source
[数据源决策](../docs/data-sources/decisions/pmc-wfs-board-store-label-decision.md) 为 READY_FOR_PRP。L7 领星店铺维表补充 L9 当前授权看板。历史 SP 和跟踪号仍按原关联关系读取。

## 7. API Contract
GET /api/pmc/wfs/shipments、/products 的 items 和 /shipments/{store_id}/{shipment_id} 的 shipment 增加 store_name: string | null。GET /api/pmc/wfs/board/meta 补充已授权当前发布范围内的 stores 数组，含 store_id、store_name。只返回两种视角内存在的店铺，同 ID 无唯一名称则只展示 ID。原始 ID 继续精确过滤。保留统一 envelope、request_id、分页与错误语义，不改变既有调用方式。声明类型、文档与 mock 同步。

## 8. UI Requirements
复用 ShipmentBoardPage、现有表格、Ant Design Select 与详情抽屉。表格显示中文名，悬浮看 ID，详情二者并列。搜索匹配名称或 ID，提交 ID；无名称时回退 ID。保留原列顺序和筛选状态。

## 9. SOP / API Docs
同步 docs/api/pmc-wfs-shipment-board.md、页面帮助、数据接口登记和交接。标明名称来源及同步延迟。

## 10. Implementation Plan
后端批查、契约测试 → 两视角及详情展示 → SP 只读回归 → 文档、独立 PR。另建实现工作区，不与建单切片混改。

## 11. Validation Gates
pytest 覆盖同号异账号、跨平台重号、冲突、空名、权限空集、分页不变、无 N+1。Vitest 和 Playwright 使用模拟数据检查两视角搜索、清空、详情、原链接、长名称。回归作废单、部分发货、多运单、未关联和待发不显实际发货日期。运行 Ruff、ESLint、tsc。

## 12. Forbidden Actions
不写领星、Walmart、库存或数据库，不改角色、历史发货状态和生产配置。

## 13. Rollback Plan
先还原前端 ID 筛选，再去除可选字段；无迁移、无补数。

## 14. Acceptance Checklist
- [ ] 两个视角和详情同店同名，搜索不越权。
- [ ] 无名称时可按原 ID 操作，数量、顺序不变。
- [ ] 重复物流和作废 SP 无误关联，无新增外部调用。
- [ ] 测试、SOP、API 文档、交接完成。
