# #511 需求 · 新增模块权限与自动补权

## FEATURE / BUSINESS RULES

负责人已采纳 [M1–M8 方向](../docs/delivery/rbac-phase1/main-permissions.md)，要求拆分 WFS 权限、限制店铺、保护通知内容，并同步升级受控补权工具。只在 #511 评审。先审 PRP，再开发。方案确认、发布、生产预览和生产执行分别授权。

## NAVIGATION / PERMISSION

沿用财务 WFS 费用明细、ADS 账单、设置中的角色管理、用户管理和通知配置。按经办、初审、终审及广告对账实际职责授予最小权限，保留个人拒绝。通知设置维持超管，普通收件人不继承配置人的权限。

## DATA SOURCE / API REQUIREMENTS

复用[新系统数据源决策](../docs/data-sources/decisions/rbac-phase1-m1-m8.md)。保护既有查询、导入、同步、审核、发送、重试及后台任务。补权仅走受控 CLI，禁止公开批量写入口。

## UI REQUIREMENTS / DOCUMENTATION

复用 PageShell、角色编辑器和原业务组件。无权限时不发起受限请求，不显示敏感数据。更新帮助、API 登记、授权清单及回退手册。

## TESTS / ACCEPTANCE / FORBIDDEN

247 隔离库用合成角色、店铺和假消息通道验证正常、越界、撤权、并发、故障和整批回退。保留原日记账 75 笔纠正、380 笔保护和 D1–D14。不得扩大真实名单、自动启用审核规则、接入旧库、实发或访问生产。
