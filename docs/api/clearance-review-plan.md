# 单条清货审批调整

在[原清货数据源决策](../data-sources/decisions/clearance-center-20261106.md)和[原 PRP](../../PRPs/clearance-center-20261106.md)范围内扩展现有 POST /api/clearance/applications/{application_id}/review。审批工作台列表和详情共用此接口。

保留 decision、expected_version 和 note。仅 approved 可带以下可选字段。

| 字段 | 校验与行为 |
| --- | --- |
| approved_qty | 正整数，允许高于原申请，最多为提交时最新 WFS 可售库存。省略沿用原申请与库存的较小值。 |
| planned_completion_date | YYYY-MM-DD，按台北日期不得早于今天。省略沿用申请日期。 |

权限 action:products:clearance-center:review，沿用账号范围、待审状态、版本和系统强制清货限制。驳回须有原因。字段非法或驳回携带调整返回 422，版本冲突、库存未知或不足返回 409。库存为零按原逻辑关闭。成功响应沿用统一信封，data 中 status 为 running、rejected 或 stock_closed，approved_qty 为批准数量或空，latest_available 为最新可售库存。

原始数量和申请快照不变。批准数量写入原批准字段，调整日期与数量同事务写入清货及审批事件。列表和详情优先读取 running 事件日期，销售达标沿用批准数量。无迁移、无平台调价。回滚代码后旧版仍使用批准数量，但只显示申请日期，保留审批事件供复核。验收使用 test_review_plan.py 和 clearance-review-plan.spec.ts。
