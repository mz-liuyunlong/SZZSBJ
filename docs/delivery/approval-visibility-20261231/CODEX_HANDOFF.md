# 审批工作台权限交接 · 2026-12-31

## 测试发布记录 · 2026-12-31 12:52

负责人批准权限目录迁移和测试发布。仅在 192.168.50.247 应用，后端 `szzsbj-backend:approval-visibility-1231`，前端 `approval-visibility-1231`。下方开发阶段的待办以本节为准。生产未变动，代码尚未提交。

测试库原为 `20261225_0147_restore_actions`。只执行 `alembic upgrade 20261231_0168_approval_view`，单独登记一条权限。未运行其他业务迁移。`20261231_0169_approval_merge` 用于合并当前开发基线 0165 和权限分支，测试库没有执行该合并。合入新版主分支前，需要核对已存在的 0166、0167 及最新迁移头，调整尚未应用的合并节点。禁止对测试库直接执行全量升级。

临时 PostgreSQL 与权限测试合计 7 项通过。测试库目录 286 → 287，角色绑定保持 402，新权限绑定为零。运营角色尚未授权页面。已验证线上静态资源与本地构建哈希一致，API 健康，匿名工作台请求 401。通过测试容器内只读事务模拟三种身份，检查四个页签及分类合计。本人可读已通过 ARR-05，无关用户读详情返回 404，全量只读账号可读且无审批资格。未用真实运营账号登录或提交审批。

回退材料位于测试机 `/opt/szzsbj/state/alert-cards-20261230/visibility-1231`，已保留 `patch.before`、`image.before`、`frontend.before`。原镜像 `szzsbj-backend:alert-cards-drawer-20261231` 与原前端 `alert-cards-20261231-v7` 可用。若后续确需回退迁移，先在含 0168 的镜像中核对版本及绑定。降级保留权限行，避免误删已有角色使用的目录记录，清理需另行核实和授权。

## 本地开发阶段记录

本地候选位于 `codex/approval-visibility-1231`。从 `codex/alert-cards-20261230` 的 HEAD 建立独立工作树并带入当时未提交的告警基线。Git 相对 HEAD 的差异同时包含告警功能。合入前应按告警基线比对，避免重复提交前置改动。未切换原工作区，未提交、推送或部署。

## Files changed

- `backend/app/modules/approvals` 的访问判断、正式单与 WFS 条件、接口、合并读取和采购适配器。来源账号过滤先于业务关系过滤，先过滤后计数和分页。
- `alert_scripts/action_router.py` 校验 ARR-05 审批人、来源账号、申请人与状态。`clearance` 与 `new_products/replenishment.py` 统一处理个人与共同待办。IAM 目录登记动作，未绑定角色。
- 前端导航、工作台、详情抽屉、缓存和旧卡片路由。移除展示数据对真实数量的影响。参见[使用说明](../../../frontend/public/help/approval-workspace.html)和[接口文档](../../api/approval-workbench-unified-read-v1.md)。

## Commands run / Tests run

- 后端使用本地 Python 3.13 执行 pytest，覆盖审批、清货、告警、WFS 统一审批与修复回归、IAM 新权限，共 423 项通过。Windows 测试进程使用空模块替代系统缺失的 `fcntl` 导入，未验证 Linux 文件锁。
- `RUN_LOCAL_APPROVAL_PG=1` 启用 `test_relationship_postgres.py` 的临时 PostgreSQL 实例，仅回环地址、随机端口和合成记录，结束时停止实例。覆盖不同关系、跨账号、分页、搜索、详情、计数、只读全量、自审及重复处理。
- 前端 `npm exec -- vitest run src/pages/data-center/approval-workspace src/router/routes.test.tsx src/config` 通过 78 项，`npm run build` 通过。`e2e/approval-visibility.spec.ts` 模拟接口验证指定审批、全量只读、切换用户、右抽屉和无页面权限的旧卡片填写，3 项通过。定向 Ruff、ESLint 和 Git 差异检查已执行。

## Context / docs checked

依据项目负责人批准的审批可见范围 PRP 和接口数据源决策。指定业务使用已核实的账号身份，既有共同待办沿用对应业务动作。本人按申请人 ID 识别。处理历史取实际处理记录或步骤。旧 WFS 无明确身份的记录不推断申请人。原业务中心独立访问权限继续生效。

## Risk check

未更改旧系统、真实环境配置和数据库，未调用真实业务 API。仅用本地模拟数据。未执行迁移或修改现有角色。构建保留原有大包提示。

## Acceptance checklist / Next step

存量环境的角色管理使用 `app_permissions`。静态目录定义不会自动回填。上线前须另行批准 Alembic 数据迁移，核对目标环境迁移头和已有权限定义，新增最多一条权限记录。不得自动授予角色，也不得覆盖冲突定义。

| 目录项 | 预期值 |
|---|---|
| permission_key | `action:data-center:approval-workspace:view-all` |
| name | 查看全部审批单 |
| module_key / group_key | `data_center` |
| page_key | `data_center_approval_workspace` |
| permission_type / action_key | `action` / `view_all` |
| risk_level / sort_order | `high` / `10` |

验收时分别使用普通申请人、指定审批人、共同审批人和全量只读账号。检查本人申请跨状态可见，其他人处理完的共同待办退出队列，全量只读无额外操作权，授权范围外的数据不计入列表。「我的提交」即使对超管也仅显示本人。角色管理仅给普通运营勾选工作台页面入口，保留原有来源账号范围。

回滚时先停用新增授权并核对审计，再回退对应应用版本。若旧版本数据范围更宽，先收回新增页面入口。权限目录仅在确认本次新建且无绑定时回退，保留历史审批和操作记录。
