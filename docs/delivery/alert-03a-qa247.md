# ALERT-03 · 247 独立测试交付（仅离线准备）

2026-12-25。按派单，247 报表测试、两键登记、临时角色及只读对账已批。本阶段未上机、未连接数据库、未运行迁移、未配置权限或启动服务。以下操作由有 247 执行权限的接手人按已批范围完成。

## 1 候选与验证

本树 .planning/current/alert-03a/qa247/ 有 alert03-qa247.zip、manifest.json 和 iam-template.json，均为本地候选，不纳入 Git。ZIP 4026900 字节，SHA-256 a7519cd8f93cac13ff3d72a9e87b1ac3eb287749ca8bcde844afdb68028c3f8e。先对压缩包验散列，再按包内 manifest.json 逐项验散列。55 个文件含清单本身、overlay 下 10 个后端和 23 个前端源码及测试、preview 下 18 个静态文件、review 下模板和两份交接文档。无账户绑定、部署凭据或服务配置。它是源码覆盖集和静态预览，不是独立镜像或生产发布包。

- 后端 4bf00e0358c25d57eeae8caf9860d1d631d54202，前端 d93349f0e68ce75cdb114cc96e645d72ae34b84f。后者多 #522，三个共用后端文件的基线 blob 一致。仅向独立的 d93349f0 干净副本叠加 overlay，同名新增文件、基线漂移需先比对，禁止覆盖现有任务。
- 03B navigation.ts 设置 viewPermissionKeys，mockAccess.ts 用 every 同时校验报表页与订单利润页，routes.tsx 走同一守卫。已核对 index-BxBiMSob.js 内双键数组、接口路径、查看全部动作和帮助页源文件一致性。index.html SHA-256 5f318c600740e65af9b1b5cdbddcfdd57660d27e1f43aa6750be9730f0553b96，JS 9fdc839d1d18f4ba3519d975bccc3356b9014087d399d17f85c095f98b511d97。原 03B 交接记录定向 Vitest 94 项、预览 Playwright 22 项通过，本轮未重建或复跑浏览器。页面仍为 building。
- 后端本轮 Python 3.13 -B -m pytest -p no:cacheprovider -q tests/modules/alert_scripts --tb=short 76 通过，ruff check --no-cache 和 ruff format --check --no-cache 检查 app/modules/alert_scripts tests/modules/alert_scripts 共 7 文件通过。已按现有 permission_catalog_v2.py 提取两键并以 rbac_schemas.py 离线校验角色和数据范围模板，未向数据库执行任何请求。

## 2 资源核实与隔离

infra/deploy/README.md 的 247 章节记录共享 Compose 项目 szzsbj，历史入口 /opt/szzsbj/state/staging-1cfa80f037e6/compose.sh 只适用于当时版本。docs/delivery/notification-studio-four-groups-coverage-staging-deployment.md 另记 12 月 24 日 staging-notifcov4g-20261224 和静态 releases/20261224033727302936610-e49fbe4d。http://192.168.50.247/ 是历史共享站点，基础模板 infra/deploy/docker-compose.yml 的 127.0.0.1:8010 是共享 API 绑定。以上不是本任务入口，不切换 frontend/current，不复用共享项目名、端口、卷、队列或配置。原 03B 和 WM-SSH-02 同改 frontend/src/config/navigation.ts，WM-SSH-01 与本包源码无同路径改动，wm-ssh-qa247 本地工作树干净不代表远端资源空闲。

1. 接手人先只读查目标确为 247 测试机、当前版本及站点覆盖，检查 Docker 项目名、容器端口、网络和卷名、宿主监听、磁盘、安全余量和 WM-SSH 等任务预留清单。禁止输出环境、完整 inspect、连接串或认证数据。没有实时证据，不指定所谓空闲端口。任何重名、预留冲突、隔离不明即停。
2. 建议使用独立项目 alert03qa247、独立目录 /opt/szzsbj/state/alert03qa247-<包摘要前12位> 和独立的两个空闲回环端口。由管理员提供仅测试的服务身份、测试库、登录隔离及出站封锁，禁止用外部只读账号启动服务。核实库版本、授权范围、必要表和身份映射，拒绝任何生产依赖。用独立主机名或回环隧道隔离会话，避免共享域名下 Cookie 串用。
3. 按 infra/deploy/README.md 双镜像和 Compose 规范，在已核验基线上用独立标签构建，不能直接 git archive 原 HEAD 漏掉 overlay。仅隔离 API 和同源静态预览，必要依赖私有隔离，关闭 Beat、Worker、同步、通知和外部调用，不能直接启动全栈模板。preview 以独立站点根提供 /assets 和 /help，/api 和 /health 仅代理该 API。若走 publish，须在匹配干净检出用 Node 24、frontend/build.sh 重新构建验收，禁止冒用本预览为发布记录。

## 3 两键与临时角色

- 先记录实际非生产 Alembic head、两键完整前像、既有角色引用、目标用户原始非空角色集、有效权限和数据范围，使用受控审计而非写入本仓库。模板 catalog 精确列出 page:sales:performance-report:view（normal）和 action:sales:performance-report:view-all（high）。只为两键准备独立 Alembic revision，按实际 head 衔接，参考 20261225_0148_permissions_only.py:317-367，不重跑 0038 或夹带其他迁移。已存在且定义一致跳过，冲突或停用则停止。只补缺失 app_permissions，禁止复制旧角色授权，核对 app_role_permissions 无变更，GET /api/settings/rbac/catalog 两键各一次。本包未含可执行迁移。
- iam-template.json 的 temporary_roles 为三个互斥场景。self 为双页加利润和利润率，all 在此基础加查看全部，redacted 为双页加查看全部且无利润与利润率。由测试系统认定超管在正常审计流程下使用 POST /api/settings/rbac/roles 创建专用非系统角色，重名停。用 PUT /api/settings/rbac/roles/{role_key}/data-scopes 设置已核实单个 source_account 和单个 store，替换模板占位符，禁止星号。先设置到期和回收责任人，assignments 默认空。仅绑定专用非超管测试用户，确保原角色、个人覆盖或拒绝不干扰，无真实业务用户。本人需有唯一 UID、SKU 及标签一致的已存在映射。
- PUT /api/settings/users/{user_id}/roles 是全量替换，保存原非空集合后仅追加一个场景角色。每次切换先恢复并核对前像，避免两角色叠加。GET /api/auth/me 确认有效键及范围，检查 /api/settings/rbac/audit-events。若缺指定测试身份、到期或可回退前像，不执行绑定。

## 4 健康、验收与撤销

- 先验隔离 API /health 200、匿名 /api/sales/performance-report 401、静态首页及帮助页 200、资源散列相符。入口为独立站点 /#/sales/performance-report。单页面权限均无菜单且直达被拒，双页本人可访问，越权传 owner_ref 拒绝。全部模式仍受账号与店铺限制，无利润场景不得从排名、选项、趋势、环比及提示泄漏。
- 按 alert-03a-api.md，GET 不传币种，USD 或空数组，异常显示 data.warnings。选有样本的 LA 同日、周六至周五、自然月及对应前期，同账号店铺、负责人和权限下对订单利润逐项比较原始销售、利润、广告加 SEM 及利润率，差额为零。本人模式仅订单利润侧传对应负责人。缺项计数、环比不可比 null、真实零、双排名和趋势按契约核对。复查无外发、无共享服务变更，任何异常立即撤销。
- 先关闭隔离访问，恢复测试用户原角色并重验，清空本次新建且无引用角色的数据范围与权限，PATCH 需 expected_version。无受支持删除入口时保留无授权空角色并记录，不直接删库。仅在无引用、定义未漂移且有创建证据时回退本次插入两键，保留已有键和授权。再停本任务组件，仅回收本任务资源，保留审计和摘要。共享站点、WM-SSH 及其他任务保持原状。
