# Listing V3 — 新品结果与再次到货证据（第四批本地）

基线 `15a382bc09897832a8d4a7e3ad99e9337b10983d`，保留前三批。不改变正式 V2 路径。

- 测评读取 `biz_new_product_performance_current.data_coverage_json.operator_assessment_v1`，仅接受正式 `passed` / `failed`，需要确认人、时间。
- 打品读取 `biz_new_product_tracking_current`、`biz_new_product_tracking_decisions` 与 `biz_new_product_action_events` 的 `tracking_decision`。明确最终结果、人工修订和结果冲突；历史审批结果需匹配已通过的 review application。原服务修订会保留 `final_result_at`，所以必须用事件修订证据恢复实际结果转换时间。
- 失败→通过重启再次到货观察起点；通过→通过只改复盘说明不重置。同一事件不得重复进入启动期，成熟历史商品不能被旧结果重放覆盖。清货/归档中的反转先返回待协调，不能直接撤销审批历史。
- `ReceiptEvidence` 是内部已验证入库事件契约，必须实际 WFS 正数入库、对应 account/store/item、时间严格晚于通过且在 LA 截止日内。未连接真实收货来源，不能把采购、国内入库、库存上升或估算日期视为再次到货。
- `ListingNewProductEvidenceService` 是按 scope 的只读 ORM 接入；`evaluate_startup` 将已验证入库日传给第二批 V3 shadow。默认没有入库证据，维持待再次到货。决策计划不写 Listing、不创建审批、不归档。真实审批/归档、反转补偿、事件幂等持久化需要后续跨模块事务接入。
- 现有新品 API、权限、财务、每日销售、生产任务保持不变。没有新 API、表、迁移或外部调用。未执行真实 ORM/PostgreSQL 集成测试。
