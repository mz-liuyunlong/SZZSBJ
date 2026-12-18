# 打品跟踪归档与判定修订

- `GET /api/new-products/tracking/listings`：`archive_status=active|archived`，默认 active；`tracking_archive` 返回归档状态、版本、操作者、时间及原因。看板只统计 active；导出复用同一个筛选参数。
- `PUT /api/new-products/tracking/archive`：完整来源账号、店铺、Item ID，`archived`、`expected_version`、可选 `reason`。现有 `page:products:launch-tracking:view` 与原账号范围同时校验；冲突返回 409，归档和恢复均追加审计事件 `tracking_archive_state_v1`。来源为既有应用库 `biz_new_product_action_events`（人工业务事件），不写 MART、Listing 管理或采购。无需 DDL。
- `PUT /api/new-products/tracking/decision`：人工判定不要求 WFS 首次可售，但必须已进入打品跟踪；保留复盘说明至少 10 字、版本及范围保护。该接口允许修改已确认结果。合并提交采购的原有首次可售条件不变。原结果、理由、版本、历史快照及人员时间写入原操作事件。归档记录需先恢复。现有补货接口不获得最终判定修订权限，采购历史不删除、不回滚；历史初始评级保持。
- 成功/失败互改保留原有冻结证据，转继续观察/需要优化解除打品最终结果冻结，不解除新品初始评级及采购保护。归档与恢复不改变最终结果。
- 不新增本地预览、数据源、生产配置、外部请求或调度。若部署环境启用了既有生产隧道写保护，仍由该保护拦截写操作。
- 验收：同 SKU 两店铺单独归档、恢复、看板/详情/导出一致；四种结果修订；刷新后状态持久；旧版本拒绝；采购记录不变；无权限或跨账号拒绝；真实 PostgreSQL 与 CI 待验收。
