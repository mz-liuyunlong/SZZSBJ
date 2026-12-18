# 采购计划失败通知试点 API

所有接口在 `/api/business-rules/notification-rules/pilot` 下，使用 `{ success, data, error, meta, request_id }`。后端要求超管权限 `*`，读取与投递均限部署绑定的采购计划试点；请求不能覆盖目标群、账号或测试消息。

| 方法 | 后缀 | 请求 | 成功数据 |
| --- | --- | --- | --- |
| GET | 空 | 无 | `configured, rule_id, rule_version, activated_at` |
| POST | `/activate` | `{rule_id: UUID, expected_version: integer}` | 绑定规则的当前试点状态 |
| POST | `/pause` | 无 | 暂停后的试点状态 |
| POST | `/test` | `{request_id: UUID}` | 已持久化的投递记录；重发相同请求 ID 返回同一记录 |
| GET | `/deliveries` | `limit=1..100`，默认 50 | 独立投递记录列表 |

投递字段包括 `id, source_run_id, rule_id, rule_version, status, attempts, reason, provider_message_id, created_at`。尝试状态包括 `queued`、`retry`、`sent`、`failed`、`unknown`、`blocked`、`skipped`。手工试发的来源运行和规则为空。只有飞书成功响应包含 `message_id` 时才显示已发送。

- 401/403 鉴权未通过。
- 409 包括 `NOTIFICATION_PILOT_DISABLED`、`NOTIFICATION_PILOT_STORAGE_UNAVAILABLE`、`NOTIFICATION_PILOT_SOURCE_NOT_APPROVED`、`NOTIFICATION_PILOT_RULE_CHANGED`、`NOTIFICATION_PILOT_PAUSE_FIRST`、`NOTIFICATION_TEST_TARGET_CHANGED`。
- 422 包括框架字段校验及 `NOTIFICATION_PILOT_RULE_UNSUPPORTED`、`NOTIFICATION_PILOT_RULE_NO_MATCH`。
- 429 `NOTIFICATION_TEST_RATE_LIMIT`。同群手工试发间隔一分钟，每滚动 24 小时最多三次。

来源、试点目标与持久记录边界见[数据源决策](../data-sources/decisions/notification-purchase-plan-failure.md)。启用、试发与回滚见[操作说明](../frontend/notification-purchase-plan-pilot.md)。
