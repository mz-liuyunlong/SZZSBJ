# PMC WFS 预览分仓交接

> 「模拟分箱」只核对数量，不占箱、不建单。「预览分仓」调用 Walmart 试算。正式建单请先点「核对分箱」，再点「确认创建」提交 Walmart。成功后在「已创建货件」查看。生产沿用动作权限、店铺授权、回查任务就绪和防重复校验。仅已确认未发送的失败票可按权限重试，结果未知先回查。

- 任务与执行角色为 PMC 真实分仓预览，后端工程师主责。
- 本地工作区 wfs-preview-1226，分支 codex/wfs-preview-1226，基线 ae6772de，未提交或创建 PR。按单拆箱与本店地址尚未合并。工作区含这两项的本地依赖副本。只评审增量补丁，不能将整个工作区当作本次新增。先集成 boxes、address，再接入本切片。
- 本次前端修改 CreationDialog，新增 InboundPreview、浏览器测试、帮助和 API 登记。后端修改 pending_router、gateway、walmart_gateway，新增 inbound_preview、OpenAPI 和模拟网关测试。权限与字段见 docs/api/pmc-wfs-pending-creation-api.md。
- 仅在用户点击时按票请求。普通和 ITS 同屏显示，试算不产生创建任务、占箱或快照。模拟验证使用临时 PostgreSQL 与拦截的 Walmart 传输。网关仅允许单店 wfs_inbound_preview，拒绝未委托、测试单、越权、过期分箱及响应不匹配。没有调整全局权限、限流、台账和审批策略。
- 本次无新增迁移，地址切片的 0152 为前置依赖。回滚时撤回入口和新增预览接口，保留审计台账。未开通生产店铺、未请求真实 Walmart、未部署。
- 验证通过的范围为 24 项后端、16 项前端、6 项浏览器，以及 TypeScript、ESLint 和 Ruff。Windows 后端测试中 fcntl 使用不可执行的导入占位，未测试平台文件锁。生产店铺委托、真实返回格式及计费仍待预览联调。前端只显示预计值，不将其作为正式分仓依据。
