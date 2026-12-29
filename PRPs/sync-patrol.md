# SYNC-PATROL-1229 · 极简巡检 V1 · 负责人已批准本地实现与测试，测试环境仅限已有只读连接
[初始需求](sync-patrol-initial.md) · [数据源决策](../docs/data-sources/decisions/sync-patrol-decision.md) · [提示词](../docs/api/sync-patrol.md)
## 1. Goal
一个 GET 供任意已授权 Agent 每 15 分钟检查同步运行异常，文档可直接复制巡检指令。
## 2. Why
现有 sync-runs 只按创建时间查询，单选状态且含错误原文。单查 failed 会漏掉终态子项失败。
## 3. Scope
仅运行级失败、已判定超时和成功但失败子项非零。排除取消、处理中、漏跑、未映射到运行的独立任务、业务数据质量异常。没有自动重试、写操作、Webhook、改派或任务页面改版。
## 4. Navigation / Page
数据中心 → API文档，复用现有文档页。状态 planned。
## 5. Permissions
沿用 integrations:read（实际请求由既有策略映射 page:data-center:task-center:view）+ require_source_account_scope，先过滤再统计，文档权限单独校验。Agent 使用用户指定只读连接，不共享个人会话。真实环境另授权。
## 6. Data Source
READY_FOR_PRP，NEW_SYSTEM_OWNED，无待定数据集。单表、分层、字段、粒度与生命周期见决策。无旧库、迁移、缓存。
## 7. API Contract
GET /api/integrations/sync-failures，固定时间窗 from_at、to_at（带时区，左闭右开，上限 24 小时），page、page_size（最多 100）。返回统一信封、来源 gov_integration_sync_runs、total 与 request_id。每项字段见决策，异常类别 timeout / partial / failed。超时优先，失败且部分完成也标 partial。401/403、422、服务错误分别处理。历史失败不代表当前仍未恢复。
## 8. UI Requirements
接口详情展示独立提示词，支持复制，不传入认证值。复用 API 文档组件。
## 9. SOP / API Docs
[使用说明与通用提示词](../docs/api/sync-patrol.md)，实施同步 OpenAPI、API文档页和数据接口登记。
## 10. Implementation Plan
确认后在隔离工作树实现 integration_sync 路由、schema、service、repository、权限登记、测试及配套文档。只读巡检使用本地 Codex 定时任务，不新增模型调用服务。先模拟验收，再按指定环境验证连接，验证成功后启用。连接未就绪不空跑。
## 11. Validation Gates
验证范围隔离、无权限、非终态、超时、部分失败、窗口边界、分页、脱敏、重试链、文档复制和中断补查。测试使用模拟数据。生产发布不在范围。
## 12. Forbidden Actions
不得改调度、历史记录、权限授予、环境配置、密钥、生产服务，不发送第三方通知。
## 13. Rollback Plan
先停 Agent，回退接口与文档变更。无数据库回滚。
## 14. Acceptance Checklist
- [ ] 权限、字段和分页测试通过，OpenAPI 与文档一致。
- [ ] 复制提示词可在绑定连接后运行，重复巡检不重复报告，离线不误报正常。
- [ ] 指定环境首次巡检与定时状态验证，交接记录完整。

## 负责人补充批准 · 247 白名单与 PR
沿用运行级只读投影，新增仅限测试环境的 SSH 命令入口，独立于网页登录。主机校验 SSH 身份、命令摘要和文件权限，服务程序限定 staging 和数据库只读事务。来源快照与当前配置取交集，排除 system 与 shopify，新增来源不自动开放。巡检不接受调用方指定来源、路径、方法或任意 SQL。不创建业务账号，不调整 HTTP 鉴权，不对网络开放额外端口。最近 24 小时起步，固定窗口分页、离线补查、按运行与类别去重。通过实测后启用本地每 15 分钟巡检，授权提交 PR，未授权合并或生产发布。新增范围包括 backend/scripts/staging_sync_patrol.py、对应测试、运行说明和部署端白名单命令。
