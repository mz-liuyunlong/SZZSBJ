# 系统超管业务权限复核与交接

基线 86c7e218，分支 codex/iam-superadmin-policy。沿用[已批准的权限专项](../../../PRPs/permissions-only.md)和[原数据源决策](../../data-sources/decisions/iam-permissions-only-decision.md)。本次仅调整业务资格，不更改角色配置、数据源、接口入参、财务计算、状态流转或任务开关。

## 身份和授权

1. 登录仍由 IAM 逐请求校验会话有效期、撤销和账号启用状态。真实超管由服务端有效用户 ID 和 is_super_admin 标记识别。IAM 已为其返回通配权限，页面、动作、字段沿用原判定。用户名或角色名 admin 不触发新增豁免。
2. 新业务入口使用 RbacRepository.resolve_business_scope(principal, scope_type=...)。系统超管得到全部业务范围，查询仍限定在已配置来源、有效映射及用户主动选中的资源内。普通用户继续使用原 resolve_user_data_scope，保留个人限制、角色合并、显式拒绝与财务店铺回退。读取原授权供管理、审计、目标用户核对和离线任务使用。
3. 同人审核、代办资格从请求主体的 is_business_super_admin 派生。服务内部参数默认关闭，客户端不能传入。保留实际操作者、原申请人、事件、请求号、版本、锁月、幂等与状态校验。审批按原顺序逐步办理。
4. 检索 backend/app 下全部业务模块和 frontend/src 的直接权限判断、数据范围读取、申请人/审核人比较以及菜单和按钮条件。重点跟踪命中项的调用路径。未对所有页面逐一进行真人验收。私人 AI 对话、账号停用及本人删除保护、设备身份、任务运行条件、预览身份、平台授权继续沿用原限制。

## 接口与操作说明

| 现有入口 | 系统超管行为 | 普通用户与保留条件 |
|---|---|---|
| GET /api/ads/billing/invoices、明细与 reconciliation | 无需另配财务店铺，可看所有有效映射店铺 | 账单页权限、对账附加权限、来源和财务店铺交集。映射不唯一仍报错 |
| GET /api/integrations/walmart-remote/jobs | 列表与单条任务使用相同的店铺资格 | 原读取权限、来源和店铺范围，任务执行仍校验真实店铺身份 |
| POST /api/finance/order-review/review、/api/finance/settlement-profit/store-items/review、adjustments/review | 可依次初审和终审，含调整终审驳回 | 原分级动作权限和双人校验。已结账、版本冲突、成本不全仍按原规则处理 |
| GET /api/approvals 及工作台 | 我的待审可见尚无审核人的历史 WFS 记录 | 普通审核人仍排除本人提交，已处理视图仍按审核人筛选 |
| POST /api/approvals/{approval_id}/supplement | 在待补充详情中填写说明和证据后可代交 | 普通用户仍校验动作和原申请人，快照或版本不符拒绝 |
| POST /api/clearance/applications/{application_id}/cancel | 可填写原因代撤他人待审申请 | 普通用户仍限本人，系统自动清货及已处理记录不允许直接撤销 |

日记账、WFS 费用、PMC 店铺默认设置、来源账户和全局动作复用同一业务范围解析，保留已有独立动作检查。没有增加或授予权限键。审批补充材料与清货代撤仍使用已有接口和事件记录。

## 防回归和回退

- tests/modules/iam/test_business_super_admin.py 覆盖数据范围、接口传参、同人审核、代办、状态约束和审计。架构测试阻止新业务文件直接调用原授权解析或读取范围表。既有允许文件需继续人工复核，动态 SQL 和其他类型的自定义判断不在此扫描保证内。
- tests/modules/iam/test_ads_scope_postgresql.py 限本机专用 iam_policy_test 库的合成数据，事务回滚。先无店铺授权，切换超管、普通、单店授权、显式拒绝、恢复超管、停用，依次断言全部、零、一、零、全部、无会话。测试固定来源集合，不验证线上来源注册或账单是否同步。
- 原角色及个人授权没有变化。代码按本次鉴权改动整体回退即可，不需要更新授权记录、重算或迁移。上线后真实执行的审核、撤销和补充记录不会随代码回退，按原业务流程核对审计。未发布到任何共享环境。

## 本地验证

- 基线 #532。WSL Python 3.13 离线锁定依赖，pytest 主回归 723 通过、21 个数据库用例跳过。后续 WFS 待审查询及审批补测 201 通过，含重叠项。Ruff 检查及格式检查通过。
- 仅本机回环地址的独立 PostgreSQL 合成数据。WFS 账期 18 通过、PMC 店铺设置 22 通过，覆盖上述 21 个跳过项。订单与店铺月度审核 87 通过，ADS 同会话授权切换 1 通过。临时服务已停止。Windows 迁移和涉及网关导入的本地测试仅使用空 fcntl 模块解决导入，未实现或调用文件锁，Linux 主测使用原生模块。
- Node 24.24.0。Vitest 147 通过，模拟 API 的 Playwright 21 通过，变更文件 ESLint、TypeScript 和 Vite 构建通过。浏览器有 Ant Design 静态提示警告。未实测真实外部请求、247 或生产账号。
- 基线之后主线增加 #533。对 f4c53af4 的相应文件执行 git apply --check 通过，未在该版本重跑测试。未暂存、提交、合并或发布。
