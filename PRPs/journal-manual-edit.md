# 财务日记账手工编辑

负责人已限定仅实施手工编辑。需求见 journal-manual-edit.initial.md。

## 1. Goal
在原流水上纠错，不新增类别。
## 2. Why
减少剔除重录，保留流水身份及修改轨迹。
## 3. Scope
仅有效、未提交审核、未锁账的手工流水。已拆分、剔除、已配对、关联审批或手动调整折人民币的记录先解除相关状态。导入流水保持现状。
## 4. Navigation / Page
财务 → 日记账 → 行操作 → 编辑。
## 5. Permissions
沿用 page:finance:cash-flow:view、action:finance:cash-flow:journal-manual-entry 和账户范围，改类别及摘要备注另校验已有分类及文本权限。拟允许范围内编辑他人手录，后端逐笔校验。
## 6. Data Source
[数据源决策](../docs/data-sources/decisions/journal-manual-edit.md) 为 READY_FOR_PRP。沿用现有流水、事件及类别。
## 7. API Contract
拟 PATCH /manual-lines/{line_uid}。复用新增字段校验，禁止更换账户和币种。提交日期、收支方向、正金额、摘要、对方、备注、类别、修改原因、预期版本和幂等键。统一响应返回流水 ID 与新版本。403 权限，404 不存在，409 状态冲突或锁账，422 字段错误。
## 8. UI Requirements
复用 ManualEntry、现有行操作、类别字典及请求刷新逻辑。回填有效值，保存前确认差异，冲突提示刷新。金额显示两位，保留存储精度。仅使用已有类别。
## 9. SOP / API Docs
同步账户 API、OpenAPI、API 文档页、日记账帮助、接口登记和交接记录。
## 10. Implementation Plan
无迁移。事务内按固定顺序锁原月和目标月、复核来源与版本，更新有效流水和关联展示、追加审计，保留创建记录。刷新折算、余额、汇总、导出及配对结果，银行原始余额不变。
## 11. Validation Gates
pytest 覆盖来源、权限、双月锁、并发、幂等、审计及余额。Vitest、类型检查、ESLint、Playwright 用隔离样本验证编辑与类别。PR 前执行项目预检。
## 12. Forbidden Actions
不覆盖导入原件、不改已结历史、不连接生产。
## 13. Rollback Plan
先撤入口再停写，保留审计。错误编辑按相同权限及月锁追加更正。
## 14. Acceptance Checklist
- [ ] 现金和银行手录均可编辑，刷新后仍为同一笔，后续余额与导出一致。
- [ ] 导入及受限记录无法通过新入口或直接请求修改，失败无部分写入。
- [ ] 类别字典及导入流水不变。
