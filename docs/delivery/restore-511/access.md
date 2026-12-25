# 授权差异与回退

## 角色和人员影响

- 有效超管由会话关联的用户标记识别，普通用户名即使叫 admin 也不获此待遇。可自行经办、初审、终审和撤回。已锁月、账期和过期版本仍按业务规则处理。
- 已获 WFS 三项撤销键的角色在功能恢复后能直接执行原先被统一拦下的操作。上线前需复核已有三键绑定和人员范围。账期页面仍要求金额字段、来源 primary 和可访问的店铺。
- 现有普通用户、财务、混岗、经办、初审和主管不默认获得下表任何动作。财务若只需剔除，配置资金流水页、指定资金账户和剔除。恢复单独配置。已审核的流水需要对应撤审权。撤销终审和终审通过是两个动作。同步及查看同步状态需显式全部资金账户，包含未来新增账户。
- 业务配置各动作要求业务配置页面。授权编辑连接器意味着能改变后续发送目的地，需按职责授予。群或机器人公开字段由配置人显式选定，不能借更换群沿用。发送记录不提供密钥。
- 验收使用合成角色。未访问生产，无法据此断言具体人员当前是否已获三项 WFS 授权。此 PR 不含生产人员清单，不对任何真实人员补权。旧版批量工具的 40 个授权及范围只用于演练，不作为本次自动发放清单。

## 0147 新增目录

|功能|权限键|
|---|---|
|日记账 · 撤销初审|`action:finance:cash-flow:journal-review1-undo`|
|日记账 · 撤销终审|`action:finance:cash-flow:journal-review2-undo`|
|日记账 · 剔除流水|`action:finance:cash-flow:journal-exclude`|
|日记账 · 撤销剔除|`action:finance:cash-flow:journal-unexclude`|
|日记账 · 整批导入作废|`action:finance:cash-flow:journal-void-import`|
|日记账 · 导出 Excel|`action:finance:cash-flow:journal-export`|
|编辑通知规则|`action:settings:business-config:notice-edit`|
|通知试发|`action:settings:business-config:notice-trial`|
|通知发送|`action:settings:business-config:notice-send`|
|查看通知实例|`action:settings:business-config:notice-instances`|
|查看通知投递|`action:settings:business-config:notice-deliveries`|
|查看连接器审计|`action:settings:business-config:connector-audit`|
|查看 AI 用量明细|`action:settings:business-config:ai-usage`|
|管理连接器|`action:settings:business-config:connector-edit`|
|测试连接器|`action:settings:business-config:connector-test`|
|管理通知路由|`action:settings:business-config:route-edit`|
|管理通知模板|`action:settings:business-config:template-edit`|
|编辑 Decodo 配置|`action:settings:business-config:decodo-edit`|
|批准群与机器人公开字段|`action:settings:business-config:notice-channel`|
|管理旧版通知规则|`action:settings:business-config:notice-legacy`|
|执行旧版通知发送|`action:settings:business-config:notice-dispatch`|
|执行 AI 请求|`action:settings:business-config:ai-generate`|

WFS 沿用 `action:finance:wfs-fees:` 下的 amount-revoke、review1-revert、review2-revert。仅改原占位说明。普通人修改角色后用同一个登录会话复核生效，不能只核对菜单。

## 回退手册

1. 停止受影响写操作、通知调度和派送，保留登录路径。先记录已提交的流水、授权版本、队列状态和审计，确认并发提交是否完成。
2. 先回退前端和服务到 #511 对应兼容版本。优先保留可兼容的新权限目录。确需降级时，先核对新键是否已经分配，按批次清单收回未被后续修改的新增项。遇到后续修改、目录冲突或数据不一致就停止。禁止清空角色或覆盖个人范围。
3. 在隔离环境通过 Alembic 降至 20261224_0146_wfs_actions，复核旧服务能读取流水，比较业务表指纹及队列。重新升级到 20261225_0147_restore_actions，再比较同一组数据。通知待发引用保留且不自动重发。已发通知不可撤回。
4. 业务事件继续保留。合法剔除可从详情撤销，已审核变更按顺序重审。作废仅在确认原始文件和批次归属后另行重导。禁止批量纠正历史审核、删除事件、替换历史经办人。
5. 本手册没有授予生产发布、改库或回退权限。
