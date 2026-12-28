# 待创建货件 · 发货地址下拉与新增

负责人已确认方案，实施基线 b80e73f4。需求见 pmc-wfs-pending-ui-initial.md。实现工作区从包含 #537 的 origin/main 建立，基线复核 aadf846d。一个弹窗切片，不改发货单流程。

## 1. Goal
店铺内检索、选择或新增一个美国地址。业务发货地址等于退货地址。

## 2. Why
避免重复填地址或误用其他店铺、其他目的仓地址。无需在 Walmart 后台创建履约仓。

## 3. Scope
限地址候选、本店持久保存、历史使用汇总及创建时映射。无跨店共享、编辑、删除、默认值改写、自动真实预览或提交。

## 4. Navigation / Page
PMC → WFS → 待创建货件 → 创建 WFS 货件。沿用原入口、帮助和弹窗。

## 5. Permissions
沿用 #537。读取使用页面权限及 preview 或 create，新增使用页面权限及 create，独立于店铺设置管理。服务端复核数据范围、来源账号与店铺映射；禁止通用店铺 * 写入。跨店 ID 不泄露存在性，未授权动作 403。正式提交继续复核批量和所有原有条件。

## 6. Data Source
[数据源决策](../docs/data-sources/decisions/pmc-wfs-shipping-address-decision.md) 为 READY_FOR_PRP。历史用已验证 Walmart 入仓归档，手工新增由本系统维护。按店铺去重。使用次数仅统计已同步的不同货件，显示覆盖范围，不对空档推断。

## 7. API Contract
以下路径基于 /api/pmc/wfs/pending-packing，拟用 FastAPI、严格 Pydantic、response_model、统一 envelope 与 request_id。
- GET /shipping-addresses 按 source_account_ref、store_id、可选 keyword 和分页查询，返回 items、total、同步覆盖信息。候选含稳定 address_id、结构化地址、use_count、last_used_at。未使用项日期可空。检索覆盖街道、城市、州、邮编。
- POST /shipping-addresses 输入账号、店铺、address_line1、可选 address_line2、city、state_code、postal_code、country_code=US。字符串去外空白，两行各至多 200 字符，城市上限 100，州为两位美国州码，邮编五位或 ZIP+4。相同地址重复保存返回同一候选。校验失败 422，冲突 409，保留输入。仅写本系统，审计失败回滚。
- POST /creation-operations 新客户端提交所选地址标识和 return_address。服务端按真实打包单归属匹配完整地址，不一致拒绝并要求重选。兼容既有请求与旧幂等摘要，历史快照保持原样。不得新增 shipFromAddress。预览和确认共用同一地址；更改失效旧预览和提交键。

## 8. UI Requirements
复用 CreationDialog 和 Ant Design Select、Modal、Form。按确认效果图展示一个带搜索的发货地址控件，显示本店频次和最近使用日，底部固定新增入口与同址提示。无候选时仍可新增。新增窗口保留街道、城市、州、邮编，保存并选用后返回原弹窗。无历史优先保留已选择的新增值，取消不丢商品、备注或日期。请求迟到不得覆盖新选择，切店清空旧值。未选有效地址禁提交。

## 9. SOP / API Docs
同步帮助、接口文档页、OpenAPI、数据登记、字段字典和交接，注明店铺可见性、历史范围与新增仅保存在本系统。

## 10. Implementation Plan
先验证归档样本映射、迁移及权限，再实现地址读写与投影、前端接入和独立回归。按项目要求使用独立分支、实施记录和 PR。联调仅用隔离样本。

## 11. Validation Gates
pytest 与隔离 PostgreSQL 覆盖同号异店、重复同步、并发新增、缺邮编、第二地址行、前导零、历史缺口、越权、审计回滚、旧请求兼容。Vitest 和模拟 Playwright 覆盖下拉搜索、新增、保存失败、重开可见、切店竞态、提交体和预览失效。Ruff、ESLint、tsc、迁移往返。

## 12. Forbidden Actions
禁止写生产、真实建单、真实分仓调用、领星写回、原始地址日志、变更旧设置或恢复已移除的权限开关。

## 13. Rollback Plan
先恢复前端旧输入方式，再停用地址接口和投影，保留历史与审计。不得在存在已提交关联时直接删表。

## 14. Acceptance Checklist
- [ ] 选用和新增均只需一份地址，重开本店可见，他店不可见。
- [ ] 地址变更不影响其他字段，旧预览不能继续提交。
- [ ] 模拟请求的 returnAddress 与选择一致，含门牌、单元和邮编。
- [ ] 权限、幂等、日志脱敏、迁移和文档验证通过。
