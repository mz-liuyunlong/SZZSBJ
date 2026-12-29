# SYNC-PATROL-1229
## FEATURE
统一只读异常接口、每 15 分钟巡检、接口旁可复制的跨 Agent 提示词。
## BUSINESS RULES
只报授权范围内新异常或变化，失败不静默，禁止业务写入。
## NAVIGATION
数据中心 → API文档 → 同步异常巡检。
## PERMISSION
复用 integrations:read 与 source_account 范围。文档受 data_center.api_docs.view 控制。
## DATA SOURCE
见[决策](../docs/data-sources/decisions/sync-patrol-decision.md)。
## UI REQUIREMENTS
提示词作为独立可复制段落，不含密钥。
## API REQUIREMENTS
GET /api/integrations/sync-failures。
## DOCUMENTATION
Markdown、OpenAPI、API 文档与操作说明同版。
## TESTS
分页、范围、脱敏、超时、重复巡检、断线。
## FORBIDDEN
无重试、写库、Webhook、业务页面改动。
## ACCEPTANCE
更换 Agent 只需复制提示词，绑定已有只读连接与定时能力。
