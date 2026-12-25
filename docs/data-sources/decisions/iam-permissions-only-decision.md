# 现有接口鉴权数据源决策

调查基线为本地 origin/main e54415d8，调查日期 2026-12-25，调查人 Codex。接口总体状态为 READY_FOR_PRP。无 NEED_OWNER_DECISION 数据集，负责人对实现的批准待确认。仅复用现有权威源，不新增业务数据集。依据仓库 docs/data-sources/decisions/restore-511.md 及现有 IAM 代码。

|方法与入口|数据集及粒度|分类、血缘与更新|失败与回退|
|---|---|---|---|
|GET /api/settings/permissions 及既有角色目录、角色保存接口|权限键、角色 × 权限|NEW_SYSTEM_OWNED。app_permissions、app_roles、app_role_permissions；IAM 目录与 Alembic 对齐，角色授权只走原保存入口|键冲突、失活或版本冲突拒绝；按净差撤回|
|GET、PUT /api/settings/rbac/roles/{role_key}/data-scopes 和 /api/settings/rbac/users/{user_id}/data-scopes|角色、用户 × 范围类型 × 值|NEW_SYSTEM_OWNED。app_role_data_scopes、app_user_data_scopes、app_user_data_scope_denials。复用当前来源、账户、店铺解析，沿用现有可见边界。若需开放 finance_store 编辑，只允许原类型和原有验证可以表达的值|不能用空集合隐式开放全店。无法表达拒绝时保留原状态并列为缺口，不自建新语义|
|所有纳入的原 GET、POST、PATCH、PUT、DELETE 及异步入口，见 PRP 分片表|会话 × 用户 × 角色 × 资源|NEW_SYSTEM_OWNED。有效会话关联 app_users、app_user_roles 及上述目录，每次请求按持久化状态判断。范围使用原服务取得的资源归属，不能信任客户端声明|无身份或失效拒绝，范围不明不扩权；保持原错误信封、业务校验与事务|
|现有 IAM 操作审计|操作者 × 对象 × 版本|NEW_SYSTEM_OWNED。iam_audit_events 和原业务留痕。保存时记录差异和请求号，不记密码、令牌或业务原文|保留历史，恢复动作新增审计，不覆盖历史|

不读旧系统，不接新外部数据源，不将运行参数、前端状态或历史预览当成授权事实。部署工具和监控机器身份不转成人员账号。若需新接口、新字段、新数据表或新的来源映射，先补充决策并单独评审，本稿不批准此类扩展。