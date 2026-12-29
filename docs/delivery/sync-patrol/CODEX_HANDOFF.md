# SYNC-PATROL-1229 · 本地交接

feat/sync-patrol-1229，基线 2c5235b6。已获本地实现、247 测试发布、SSH 白名单巡检及提交 PR 授权。未授权生产与合并。见 [PRP](../../../PRPs/sync-patrol.md)、[接口及提示词](../../api/sync-patrol.md)。

integration_sync 的 router、schemas、service、repository、patrol_prompt 实现 GET /api/integrations/sync-failures。复用任务中心读权限和来源隔离。前端 ApiDocsPage 在该接口旁显示复制入口。无迁移、无写入、无新权限。接口页与 OpenAPI 提示词一致，Markdown 中用通用测试环境称呼。回滚先停定时任务，再撤下路由和文档改动。

## 测试与发布
- WSL Ubuntu Python 3.13 运行 test_sync_failures.py、test_api_tasks.py、test_staging_sync_patrol.py，41 项通过。Vitest 3 项通过，Playwright 复制和手动回退通过。ESLint、tsc、Ruff 通过。
- 247 保留当时结算利润预览，按已核对的基线叠加接口和文档，未切换其他服务。镜像路由、健康、静态资源和匿名 401 通过，构建产物使用模拟接口完成浏览器验证。HTTP 登录后的端到端调用未验证。未操作生产或业务数据。
- SSH 白名单采用固定命令，复用同一 IntegrationSyncService 查询服务，不依赖 HTTP 会话。12 个普通来源，数据库强制只读。非 SSH、额外参数拒绝。首次 24 小时 0 条；隔离检查点回查历史两条，重复读取新增 0 条。未用白名单验证其他接口。
- 设备端「测试环境同步异常只读巡检」每 15 分钟已启用。需保持本机可用及已有 SSH 连接器有效。受信连接器变化或丢失会停止读取，不能自动放宽校验。主机身份具有运维权限，非独立的 SSH 受限账号。程序白名单由受管入口执行，禁止共享该身份。通知端和检查点不在同一事务，传输中断时按历史记录核验。回滚先暂停本机任务，撤下巡检命令，再恢复先前 API 镜像及静态版本。无数据库迁移。
