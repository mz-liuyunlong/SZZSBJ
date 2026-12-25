# #511 恢复验收记录

专项验收使用 247 独立 Compose 网络与合成数据，全仓回归另在本地执行。前端页面使用 Playwright 和拦截的接口，登录、逐项鉴权和写入另在 PostgreSQL 实例上验证。未连接生产，未发送真实飞书、调用真实外部采集或改变真实角色。

## 对照和执行范围

- [逐文件对照](files.tsv) 按 0bb3f4e5 → 74c05c58 冻结 215 个文件，逐项归类。对其中后端运行文件计算路由装饰器的方法及相对路径集合，旧有 188 个条目均保留。此项只证明入口存在，行为由下列用例核实。
- 旧版空库迁移到 0139，旧日记账与 WFS 基线用例 112 项。#511 合并版单独迁移到 0146，候选版为 0147。两版结构导出剔除 pg_dump 随机会话标识后 SHA-256 相同，均为 748323ffa407ce4d3190c13e62b6b8d43d1ccf8561cb1c182e562b46948b36d3。
- 既有 alembic check 报告 95 张历史表等差异。按负责人本轮口径，未新增结构变化的历史问题不处理。并未修改旧迁移。
- [角色差异和回退](access.md) 列出受影响的权限、授权前提及不变项。测试角色及范围不等于线上人员。

## 40 组核对索引

|组|核对对象|证据入口|
|---|---|---|
|01|文件、入口与版本|files.tsv，旧/新路由集合及基线套件|
|02|角色为空的有效超管|restore_rehearsal.py 用合成密码登录后提交真实 API，核对审核和导出审计|
|03|单动作、缺页、仅页面、撤权与范围|restore_rehearsal.py 原会话连续换权，test_rbac1_j01_g/h/s、test_rbac1_a06|
|04|初审两分支撤回|test_journal.py 及 HTTP 流水状态链|
|05|终审两分支撤回|同一会话对通过、驳回分别撤回|
|06|两级撤回、重新审核与事件追加|test_postgresql.py，restore_rehearsal.py|
|07|整笔、手工流水剔除|journal-restore.spec.ts，真实手工流水 HTTP 用例|
|08|部分金额、四位精度、异常金额|test_exclude_amount_rules，详情 2.3456 提交|
|09|批量、跳过、重试|journal-restore.spec.ts、JournalBatch、事件版本和幂等测试|
|10|手工恢复和规则分类|test_rule_x01_is_auto_excluded_and_manual_category_undoes_it，HTTP unexclude|
|11|退审权限与结果|test_auto_reset_needs_all_undo_actions，终审后剔除返回 todo|
|12|作废与共享归属|test_restore_void_counts_do_not_mutate_shared_lines，test_void_three_batches_falls_back_to_middle|
|13|独占已审、重复及越界|test_void_refused_while_only_here_lines_are_reviewed，test_voided_batch_rejects_more_files_and_second_void，服务层统一锁月检查|
|14|导出、撤权、过期数据|journal-restore.spec.ts，HTTP 403/409/200，journal.export.authorized|
|15|资金账户按月锁定|test_accounts_manual.py、test_final_line_locks_past_month_before_upload_or_pair、restore_month_lock.py 实际阻塞并重读|
|16|导入、手工、摘要、分类、拆分、配对、手续费、关联、异常|finance_cashflow 模块、journal-permissions.spec.ts 和前端日记账单测|
|17|普通用户职责分离与超管例外|test_rbac1_j01_r 及真实登录用例|
|18|同步全局范围和重试重验|test_sync_rechecks_active_user_permissions_and_full_scope，test_approvals_postgresql|
|19|WFS 金额预览、版本、冲突和撤销|test_preview_edit_replay_stale_reimport_revoke|
|20|WFS 撤初审|test_super_admin_can_handle_both_stages_without_skipping_state_checks|
|21|撤终审后账期已变与未变|test_auto_manual_revert_reject_and_separation、test_super_admin_can_handle_both_stages_without_skipping_state_checks|
|22|撤回、归属和重新审核|test_period_review 与 test_period_read，账期状态与金额独立校验|
|23|账期、来源、字段和跨店限制|wfs_fees 模块、finance-wfs-periods、finance-wfs-fees-import|
|24|模板字段、对象与链接|test_studio、test_m8_privacy，按接收权限重新渲染|
|25|模板试发与模拟|test_studio_pg，notification-studio.spec.ts|
|26|人员、群、机器人、负责人|test_m8_privacy、test_studio_pg 和 Webhook 桩|
|27|敏感字段、失效、模板注入|test_personal_delivery_rechecks_identity_fields_owner_and_source、显式群字段测试|
|28|队列、失败与版本冲突|test_trial_and_legacy_plaintext、test_studio_pg、隔离维护工具测试|
|29|Listing 批查、规则、评估和回滚|test_rbac1_a01/a02、test_listing*、listing-rule-config-preview，开发模式运行|
|30|清货申请、核对和规则|clearance 后端套件、clearance-native-mock|
|31|任务和异常处置|test_task_center_execution_isolation_20261208、test_rbac1_a03–a05|
|32|采集与恢复|test_rbac1_a04、walmart_scf，外部服务桩|
|33|ADS 来源与对账|test_ads_billing、ads-billing.spec.ts、混岗演练|
|34|业务配置与 Decodo|test_rbac1_a06、business_connectors、decodo、notification-metrics-catalog|
|35|角色授权与个人覆盖|test_rbac1_a07、iam、iam-user-data-scopes|
|36|页面、导航、帮助与缓存|rbac-phase1.spec.ts、前端路由和会话单测|
|37|混岗及拒绝优先|phase1_rehearsal.py 检查合成角色和原绑定|
|38|旧库、空库、结构差异|0139→0147，0146→0147，空库构建，pg_dump 对照|
|39|补权预览、重复、冲突、安全回退|23 个合成用户，40 项授权，51 项资金范围，并发一次提交一次无操作。授权存在时拒绝降级，后续修改冲突阻断|
|40|旧代码读取、财务与队列保留|见下方回退记录|

## 回退记录

使用一次性库，先生成真实合成登录事件，并保留三种队列状态。已分配新键时验证降级失败，再仅撤测试角色的新增动作。升级前、降级到 0146、回切旧代码读取及再次升级的窗口内无外发、无其他写入。比对事件、状态、流水、批次、原件、队列、通知版本、WFS 账期动作、金额版本、费用行和审计。另在独立授权库从 0139 升级、补权、撤回差集、降回 0139 后再升级，待初审、待终审、已终审各一笔保持不变。

## 验收证据摘要

- 候选实现按模块提交为 cf539257、c8eba7a6、70219643、47138956。验收在这些提交对应的工作树执行，接口文档与交接记录随后一并收录。旧版、候选版及回退的证据分别见上方基线、下列用例及回退记录。
- 247 测试库实际登录。未绑定角色的有效超管、单项授权普通账号、同会话撤权和缺少范围均使用合成账号。事件拒绝请求 865d7880-a60b-41f2-b39c-cf409adf0812 返回 403，导出拒绝请求 5b684ce7-f055-4f5d-8088-813276f828a4 返回 403，过期导出 0298f698-b28e-4409-b16f-bcd28bba4610 返回 409。正常导出通过并检查 journal.export.authorized，核对审核状态链，最终流水版本 16。另用两个数据库连接验证锁月后排队中的操作重新检查账月。
- 247 浏览器集成复测构建版 44 项中 42 项通过，2 项点中了表格隐藏占位行。改为定位实际流水后，日记账 10 项全通过，含 4 笔混合处理。撤权前成功 1 笔，第二笔拒绝，第三笔未执行，第四笔因缺少撤审权限在预览中跳过。仅授权导出也能勾选流水，不显示批量修改入口。另有 13 项在开发模式构建复测通过，含仅开发模式启用的 Listing 预览。复测集合存在重叠，不累加。
- 247 专项套件包括角色与外围模块 1195 项、权限和迁移等 226 项、通知及业务配置复测 44 项、通知数据库及指标 30 项。需显式开启的 IAM、Listing 和 Walmart 数据库用例另跑 11 项和 45 项。浏览器用合成接口，数据库用例独立检查持久化，未对每个角色和店铺做笛卡尔积测试。
- 0147 降级时已授权的权限触发 Revoke new grants before downgrade，收回测试授权后旧版可读。再次升级前后 11 组记录指纹一致，包括 23 条流水事件、3 条流水、3 个不同状态的通知、7 个 WFS 账期动作和 13 条审计。无历史审核纠正。

## 未验证范围

生产数据、真实人员授权、真实群及外部服务回执均未访问。PMC 创建 WFS 货件线路不属于本次 #511 变更。旧版基线以文件、接口与后端回归记录为准，未采集生产页面或旧版全站截图。247 浏览器截图为合成测试的页面结果，未逐笔录屏。

## 结果

T01–T40 在上述专项范围内通过。财务与 WFS 741 项通过，另 2 项 WFS 迁移测试在专用 PostgreSQL 集群复测通过。通知维护命令 10 项在内部端口 55432 的专库通过。演练结束后停止本次隔离数据库。

本地 Linux、Python 3.13 全仓 pytest 6940 项通过、1049 项跳过、10 项子测试通过、3 条警告。跳过项不计入通过，相关数据库场景以上述 247 分组执行结果为准。ruff check . 通过，alembic heads 仅 0147。全库结构检查的历史差异见前文。

Node 24 执行 npm run build（含 tsc -b）、npm run lint、vitest run、npm run test:e2e。构建通过，有包体积提示。ESLint 0 错误、6 条既有警告。Vitest 163 文件共 965 项通过。Playwright 81 项通过、7 项依赖独立装箱或关键词环境的用例跳过。
