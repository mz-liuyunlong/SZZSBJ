# 待创建货件 · 每张打包单按数量拆出整箱

状态：负责人已确认方案，实施基线 b80e73f4。基线 d4dbaa71。需求见 pmc-wfs-pending-ui-initial.md。

## 1. Goal
保留现有待创建列表，按单选定本次发货数量，预览与确认使用相同箱位。

## 2. Why
当前全局取前 N 箱不能表达每张打包单选几箱，有跨单错配风险。

## 3. Scope
原始装箱数据展示、拆箱、预览和确认数量约束。尺寸修正、地址及网关预览独立决策。禁止生成 SP。

## 4. Navigation / Page
PMC → WFS → 待创建货件。复用 PageShell 和原帮助入口。

## 5. Permissions
继承原 view、preview、create、batch 以及店铺、账号数据范围。提交重新校验。无新增写权限，拆箱本身不写库。

## 6. Data Source
[按单取箱决策](../docs/data-sources/decisions/pmc-wfs-selected-boxes-decision.md) 为 READY_FOR_PRP。箱位以仓库已完工箱行扣除有效占用为准，不复制原打包单。

## 7. API Contract
/api/pmc/wfs/pending-packing 下 GET /rows 展示可用箱行数量、每箱件数、原尺寸和重量。POST /allocation-preview 与 /creation-operations 共享可选逐单选择量 selected_boxes，顶层和 additional_selections 全传或全部省略。全省略保持旧契约及旧摘要；新模式每单正整数，不大于本单剩余。逐单总和、shipping_boxes 和分票之和相等。混传、浮点、重复单和非法数量 422；版本、预览哈希、占箱或可用量冲突 409；沿用统一错误结构。下单锁内重建范围并比对预览，纳入幂等摘要，禁止忽略新增字段后按全局模式发送。

## 8. UI Requirements
沿用 PendingCreationTable、Ant Design Modal/InputNumber/Table。箱/件旁显示装箱数据，多个箱规逐行展示。可用大于 1 时可拆，1 至 N−1，全部发货勾原行。弹窗展示本次和剩余的箱件数；确认后原行标注本次和余量，支持恢复全部。切店、版本变更、冲突或刷新使过期预览失效。只展示两位小数，整数及标识保持原样。

## 9. SOP / API Docs
更新 pmc-wfs-pending-creation-api、OpenAPI、数据接口登记、帮助、交接，说明拆箱不改库存、提交后才占箱。

## 10. Implementation Plan
先写分配回归用例和兼容契约，后端按单截取可用箱位，前端接入按单选择。按同一业务切片独立分支和 PR。前端使用新模式前确认后端已识别逐单选择。

## 11. Validation Gates
pytest 及隔离 PG 验证 22 拆 8、极限、布尔、超量、非连续占用、混合箱规、并发冲突、旧幂等重放。跨单逆序 PK，A 取 8/22，B 取 3/8，按 5 和 12 件分别合计 76 件。Vitest、Playwright 模拟接口核对禁用状态、汇总、清空、报错和重选。Ruff、tsc、ESLint。

## 12. Forbidden Actions
禁止真实建单、物流写回、修改仓库事实和释放未决占箱，不新增 SSH 通路。

## 13. Rollback Plan
先回退页面，保留兼容解析直至所有新请求退出。旧服务不得处理携带逐单数量的请求。历史票与占箱持续可查。

## 14. Acceptance Checklist
- [ ] 无法通过前端或直接提交超过某单上限，其他打包单不会填补差额。
- [ ] 22 箱拆 8 箱显示 40 件与剩余 70 件，未提交不占箱。
- [ ] 新旧契约、权限、历史回查和打印回归通过。

本次按用户要求补充逐箱规拆箱。BoxDialog 逐行填数，列表和 SelectedProducts 复用同一选择。BoxSelection 扩展可选 selected_lines，allocate 在原有版本和权限校验之后限定箱行。保留旧请求，不涉及新路由、表、任务、网关或权限。测试跳过首行、逐行上限和跨单选择。
