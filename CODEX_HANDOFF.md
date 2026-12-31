# WFS 结算报表跨日申请修复

基线 7c8bb85f。walmartWfsFeeReports 保持原账期，按 UTC 日结束时间延后结算申请，按平台与本地较晚时间预留 61 分钟间隔，运行摘要显示等待与待核实数量。未决结算单回查无匹配后按小时复查。无迁移、权限或利润口径变化。验证覆盖 UTC 跨日、400 与 429 保留原引用及匹配复用。回退时保留原任务和网关台账，参见 [运行手册](docs/runbooks/finance-wfs-fee-report-sync.md)。

# WM-SSH · PMC 待创建货件 V3 · 2026-12-26

基线 d93349f0。后端 codex/pmc-wfs-v3-resume，前端 wm-ssh-02-20261225。仅交付 PMC 创建、原号回查与取唛。保留分票、箱位、角色、来源和店铺范围，补唛沿用 actions，绝不调用创建。数据中心采集与财务另行实施。无数据库变更。见 [PRP](PRPs/pmc-wfs-creation-v3.md) 和 [API](docs/api/pmc-wfs-pending-creation-api.md)。

## 交付与复核

- 交接包 WM-SSH-Codex-20261226-1135。候选 01.sha256 摘要前缀 b416909e，兼容回退 01-history.sha256 为 f70b463b，前端 02.sha256 为 431d4026。前后端运行文件保留冻结内容。后端另补业务提交失败和并发回查回归，调整租约测试时钟，更新协议测试传入写前检查。交接摘要仅标识原制品，不能替代最终 Git 差异。
- 247 上独立 PostgreSQL、Redis、Celery 与 FastAPI。进程仅可使用回环网络，合成账号、票箱、签名、模拟平台和故障注入。调度由测试驱动原 scheduler_tick 到期执行。浏览器在本机运行，通过测试转接访问 247 接口。打印验证到文件和审计计数，未连接打印机。
- 按负责人指定的方案 A 验收。主机检查和网络发送之间仍可能迟发，已在途请求不可撤销。未决票禁止释放和重发。真实平台幂等、生产配置、云端与实单均未经本轮验证。不得据此启用真实写入。

## 247 验收记录

本地证据包 WM-SSH-Codex-20261226-247-acceptance。下列索引对应同名日志，含复验前失败记录。B03 浏览器专用服务在首次确认后关闭，随后页面刷新触发转接错误。双击请求计数、HTTP 结果、同键重放与业务落库另行核验。C04 两次读取合法，按原号成功事件和箱位核对防重。

|用例|通过依据|证据|
|---|---|---|
|A01|超管登录、预览、批量确认、重试、回查、补唛、下载及打印|create follow prove04 double|
|A02|逐权撤销返回 403。预览允许 preview 或 create，撤销两者后拒绝|matrix access create|
|A03|同来源异店及异来源访问详情、回查、文件和打印被拒，业务快照不变|access|
|A04|有效双票预览，无 batch 拒绝确认，超管同载荷通过|create|
|A05|只读、仅下载、仅打印三组页面按钮和接口权限一致|browser access|
|B01|单票单箱一次受理，箱唛 READY|verify06|
|B02|双票独立建单和回查，各自保留原号|create off compare|
|B03|浏览器双击只发一次确认，同键重放返回原操作，变载荷拒绝|double bweb access|
|B04|独立事务内部同步争箱，200 和 409 各一次，胜者独占|b04 verify06|
|B05|同批成功票不重发，确证未发票才允许重试|follow|
|B06|预取后强制退出，继任者收回同一任务，未二次受理|killreserved workers verify06|
|B07|模拟受理后业务事务提交前中断，重启后重试被拒，原号查回，成功事件一次|launch2 workers recover07|
|C01|模拟受理后丢响应，保箱不重发|create workers access|
|C02|十次空查保留原号和箱位|off workers|
|C03|第十一次回查命中原号，不影响原 PDF|off compare|
|C04|到期定时回查与人工触发重叠，两次合法读取，一次成功事件和一次 FC 更新|c04check finish04 prove04|
|C05|同票跨页两货件正确聚合，混入异单时拒绝整组并保箱|prove04 checktwo|
|D01|下载与打印文件摘要一致，打印计数增加|access browser|
|D02|分别验证两货件文件和同货件两页箱序|prove04 checktwo|
|D03|错货件、损坏、缺页、超限或服务故障拒绝，修复后重新取件|plus checktwo|
|D04|READY 再补取被拒，模拟建单数未增加|plus prove04|
|D05|停写后仍可下载和打印已存 PDF|off browser|
|G01|建单失联、查询和补唛故障均无业务 SSH|workers checktwo plus|
|G02|消费者无 SSH 客户端，业务链可运行|workers|
|G03|无店铺 SSH 密钥挂载，合成签验、仅回环网络|fixture workers compose.yaml|
|G04|停写时拒绝确认、补唛，原号 GET 可用|pause off|
|G05|方案 A，新旧进程交错时兼容版拒写，隔离在途任务并只读回收，保箱原号恢复|gate checkstale quarantine renew qend drain5 stalefinal|
|G06|同库同卷候选版、兼容只读版、候选版，双向切换比对通过|before back oldend newagain final compare|

## 回滚边界

停止确认、重试、取唛、调度和派发，核实旧进程退出和外呼隔离。逐条核对已预取、未确认消息及租约，只读回收。保留原库、原队列数据及 PDF，切到兼容制品，独立限制仅允许指定原号的 V3 GET。比对票箱、确认内容、台账、审计和文件摘要后重升。任一差异未解释时保持停写。禁止回滚数据库、恢复业务 SSH 或自动取消平台单。前端可独立回退，服务端写入开关仍须关闭。

# 运营日志查看权限修复

独立分支 `codex/oplog-superadmin` 基于 `4bf00e03`。按[运营日志手册](docs/runbooks/operation-logs-phase1.md)复验分页、负责人多选和“查看全部”。用户无需重新绑定。普通 admin 角色保留原绑定管理入口，不能凭角色名跨负责人查看日志。无数据库迁移或补权。回退时一起恢复原版前后端，权限表与业务日志无需回写。

247 在单独 Compose 项目中使用合成数据和 PostgreSQL 14。按 `backend/tests/modules/operation_logs/test_postgresql_integration.py` 的 CI 条件验证实际 SQL，运行运营日志目录 pytest，应用、回滚、重上分别通过 44、41、44 项。对照版本号、人工日志、系统事件、负责人映射、角色成员和授权行数均一致。前端模块 Vitest 30 项通过，Playwright 使用模拟 API 验证跨页负责人选项和请求。未做生产数据量压测或生产登录。

# 权限专项 0148

基于 e54415d8，统一交付一个评审分支。D1–D5 已确认，参见[中台补权发布步骤](docs/delivery/permissions-only/rollout-521.md)。见[授权对照与回退](docs/delivery/permissions-only/access.md)和[验收记录](docs/delivery/permissions-only/acceptance.md)。0148 只登记目录。上线流程须另行执行中台六项差量脚本，尚未在生产运行。普通用户原有宽权限不再包含部分高风险操作，发布前由负责人按实际名单核定。超管跳过人员限制，未开启真实线路。线上数据、配置和服务未操作。

# #511 功能恢复交接

基线 74c05c58，按[已确认的专项方案](PRPs/restore-511.md)恢复日记账五项、WFS 三项和通知能力。普通角色通过页面、动作与范围授权，超管无需额外角色绑定。业务状态与版本约束仍生效。0147 登记 22 个动作，沿用 WFS 三项撤销键，保持原绑定，不自动授予用户。未改历史流水或线上配置。

- [验收与回退记录](docs/delivery/restore-511/acceptance.md)列出 40 组场景及测试边界。[文件对照](docs/delivery/restore-511/files.tsv)覆盖 #511 的 215 个文件。
- [配置及回退手册](docs/delivery/restore-511/access.md)列明各动作。上线前应复核 WFS 既有三项授权和接收渠道。降级前收回本批新增且未被后续修改的授权，保留合法业务事件和发送记录。
- 当前只提交评审。不要在生产执行演练、自动补权或历史纠正。旧库结构差异按负责人要求保留，未将全库检查标成通过。

---

# ci-p0-1224 前端 CI 并行

基线 d0f41b9d。三个工作流均仅手动运行。合并后在 Actions 分别选择 CI、Listing evaluation PostgreSQL、WooCommerce auto-publish PostgreSQL，点击 Run workflow 并选择分支。主 CI 在 main 检查最新提交的 old-system 差异，其他分支与 origin/main 的共同祖先比较。PR 和推送不自动运行。

用 scripts/ci-preflight.sh 的 frontend-static、frontend-unit、frontend-e2e 分别复验，frontend 仍跑全套。CI 两个 worker，默认 E2E 仅使用 Chromium。新增浏览器项目时需同步更新安装列表。原 frontend-if-present 汇总三组结果。实测与验证见 PR #518。无生产变更，回退本 PR 即可恢复自动触发和串行。

# fin-its-1224 预留金核验与 ITS调拨费展示

基线 aa83a4af，见 PRPs/fin-its-1224.md。预留金只在同店同期核对应付，正负方向或证据异常保留 payable。使用原始账单净额算利润，保留缺成本、缺汇率等校验。复用费用字典、筛选、审核、回款提示和 Excel 原文列。无新增权限、接口、表或迁移。回退应用版本，已算结果不自动重写。未部署、未重算。

测试含扣留、返还、跨期、重复、缺证、差一分、利润不变、ITS 表头与 Excel 分列。完整预检结果见 PR。部署后按授权重算相关未锁定期，先检查同店账期账户明细完整性。

# FIN-EXPORT-1231 结算利润导出和个人模板

按筛选和已应用列导出全页，使用正式利润商品列表和已有导出权限，个人模板沿用 user_table_views。见 [PRP](PRPs/fin-export-1231.md)、[接口与权限](docs/api/finance-settlement-profit.md) 和 [验收与回退](docs/runbooks/finance-settlement-profit-store-month.md)。已验证本地隔离库 103 行双币种导出、账号隔离、浏览器下载和刷新。无迁移，不动历史利润。未部署。

# fin-period-list-1223 结算利润商品列表和账期

基于 39667739。重算弹窗展示中文店铺全名、账单月、单期或全部账期及数量。单期只写目标期，用其他期保存的结果汇总整月，缺历史快照或跨期归属改变时需明确选全部账期。整月重算同时保存各期商品明细，按店铺与账期筛选。入库运输费、退货中心弃置费仅核账。页面只保留筛选与商品表，审核和对平接口保留。无新迁移，无生产操作。发布后须按授权重算未结账月份。回滚先恢复原版本，若需恢复已重算的金额需另行核对并按原口径重算，锁定月份不可覆盖。

临时 PostgreSQL 合成数据验证同商品跨期、按期汇率、历史快照缺失、费用冲回和月结保护。结算模块 498 通过，专用迁移集群 11 跳过。Windows 测试进程仅为无关网关模块导入提供空 fcntl 模块，不测试文件锁。前端 28 项、浏览器 3 项、TypeScript、ESLint 和 Ruff 通过。

# fin-sem-gap-1223 结算利润 SEM 零花费提示

基于 bfb151bd，沿用 PRPs/fin-wpa-1222.md。汇总读取复用整店账期快照，每期均有日报证据、金额对平且无待核行时，仅从返回的零花费商品移除 sem 缺数标记。保留其他缺口、历史快照及所有金额。页面继续检查仅归店广告和待核扣款。无需迁移或重算，回退此提交即可恢复旧展示。

验证通过。pytest 覆盖广告、物流、归期及月报计算共 78 例，Vitest 结算利润页 16 例，Ruff 与 ESLint 通过。未部署、未写生产、未执行数据库集成测试。上线后检查已对平店铺的零花费、分页筛选和待核账期的提示。

# 商品广告按沃尔玛扣款行归期

fin-wpa-1222 基于 f9ee10bd。计算版本 2026-12-22.ads.3。详见 PRPs/fin-wpa-1222.md 和财务店铺月报手册。多日计费区间左开右闭，单日按当天，逐笔精确对平。日报未匹配费用在原期对平表按渠道列示。跨月扣款需按授权复核相邻未冻结月份，旧快照不会自动重算。账单分页不全、日期或金额缺证时不能据此认定平台未收款。

- Windows 隔离库合成测试及页面模拟验证。结算模块回归 470 通过、11 跳过，后续归期相关 90 通过。迁移及全模块收集仅在测试进程临时提供空 fcntl 模块，未模拟文件锁。前端单测 14 通过，浏览器 2 通过。严格类型检查与基线相同的 55 个既有诊断。
- 不改店铺实扣、SEM、权限、表结构或同步。不部署、不回填。回退应用版本，未冻结月份需另行授权重算。

# 四项广告修复与店铺实扣统一交接

fin-ad-fix-1222 基于 232f970c，整合 #494 与 #495 的改动及归期和零值修复。以此 PR 为整体验收对象。无需另行合并旧草稿。之前分线记录仅供追溯。

- 审阅重点为共享日归截止期和单天倒置发票的商品口径，详见 PRPs/fin-ad-fix-1222.md。每期核对中的仅归店费用是广告分析总额的子集，不能再扣一次。
- 保留原始证据和冻结月份。未上线或重算生产。上线后按授权复核相邻月份再处理未冻结快照，旧快照不自动改变。回退应用版本即可恢复原计算入口。
- 验证覆盖同店两期、跨月重复、SEM 发票、渠道零值、自动归店后利润不变、商品筛选、权限与浏览器页面。

# 角色权限第一阶段 · 本地联调交接

## #511 历史初审纠正 C01–C05

已集成 main d0f41b9d。[迁移复验与新增模块权限清单](docs/delivery/rbac-phase1/main-permissions.md) 中 M1–M8 待确认，自动补权未扩围。

[操作与 247 验收](docs/delivery/rbac-phase1/correction.md)。0139 先纠正，重做预测，再升级 0145 和独立补权。无后续变化才允许反向补偿。原 380 笔只核对。合成库完成撤销、复审和浏览器两条审核路径。未接触生产，生产清单、窗口和执行另批。

## #511 上线自动补权专项

S01–S08 已按批准方案实现。先阅读[执行和回退手册](docs/delivery/rbac-phase1/grants.md)及[247 验收](docs/delivery/rbac-phase1/grants-acceptance.md)。工具仅在受控窗口内手动执行，不随迁移或服务启动执行。日记账 HTTP 请求编号及录错提示已修复。真实授权、上线和合并尚未执行，原有 Alembic 全局历史差异披露继续有效。下文为早期交接记录。

2026-12-24 · 基线 `5218145c` · 本地分片已实现，待验收。本文与下方历史交接分开阅读。

## 工作树与集成

原评审工作树 `1ac4/SZZSBJ` 保留批准稿、数据源决策、BL01 合成差异和回归清单。各实现目录均位于同级 `rbac1/<分片>`，分支前缀 `codex/rbac1-`。`bl02` 集成分支包含复核后的最终修正，各分片保留为实现快照。独立工作树基于同一基线，涉及共享文件和迁移时，须按依赖顺序集成后验证。

|分片|改动与核对重点|
|---|---|
|[A01](docs/delivery/rbac-phase1/a01-CODEX_HANDOFF.md)、[A02](docs/delivery/rbac-phase1/a02-CODEX_HANDOFF.md)|Listing 查询、导出、归档、恢复、跟进分开。两片需合并同一页面和请求策略|
|[A03](docs/delivery/rbac-phase1/a03-CODEX_HANDOFF.md)|清货申请、本人撤销、重算、销量核对、完成分开|
|[A04](docs/delivery/rbac-phase1/a04-CODEX_HANDOFF.md)、[A05](docs/delivery/rbac-phase1/a05-CODEX_HANDOFF.md)|采集授权与任务中心分开。异常单独处理。保留业务停用限制|
|[A06](docs/delivery/rbac-phase1/a06-CODEX_HANDOFF.md)|业务配置读取单独授权，真实测试、审计和敏感明细保持受限|
|[A07](docs/delivery/rbac-phase1/a07-CODEX_HANDOFF.md)|角色名称与授权差异校验。省略列表保持原值，空数组清空，显式 null 拒绝|
|[J01-S](docs/delivery/rbac-phase1/j01-s-CODEX_HANDOFF.md)、[J01-R](docs/delivery/rbac-phase1/j01-r-CODEX_HANDOFF.md)、[J01-H](docs/delivery/rbac-phase1/j01-h-CODEX_HANDOFF.md)|资金范围、审核证据、高危拒绝先行|
|[J01-G](docs/delivery/rbac-phase1/j01-g-CODEX_HANDOFF.md)、[J01-U](docs/delivery/rbac-phase1/j01-u-CODEX_HANDOFF.md)|先合入服务端，再开放页面动作。见[接口和操作说明](docs/api/finance-cashflow-import.md)|

## 验收证据

见[验收记录](docs/delivery/rbac-phase1/acceptance.md)。本地验证包含隔离 PostgreSQL、四个浏览器会话、分片集成、账户月结并发与带授权回退保护。分片文档中的待验收状态为集成前快照。

## 评审边界

- 负责人确认由 BL02 汇总提交单个 PR。已有业务分片不再分别提 PR。基于 main e26b7bbb 联调，保留原任务中心的多店补拉逻辑。
- [最终验收记录](docs/delivery/rbac-phase1/acceptance.md)补充本节早期测试。按账户和业务月自动锁定，范围外人工配对号隐藏，手工录入使用日记账范围内的账户。
- 不变更线上授权。切换前按 D4 确认已有动作持有人及实际资金范围，未配置资金范围将拒绝读取。
- D3 所列高危动作暂停，审批与补偿流程未开放。保守计入历史经办人。全局 Alembic 检查仍包含基线差异，已按负责人决定比较独立空库的结构。

## 回退

停止相应写入，保存脱敏授权差异和审计记录，先回退前端，再按依赖逆序回退后端。已分配新权限或资金范围的数据库应先核对分配与拒绝项，迁移保护触发时停止。不得删除历史流水、审计记录、拒绝项来强行降级。

---

# 店铺结算利润按沃尔玛实际扣款汇总 · 2026-12-22

fin-store-total-1222，基于 232f970c。按已确认 PRP 使用分期实扣口径，商品日报、店铺实扣并列核差。已知仓储和广告先计入，入仓及公司项剔除。沿用既有权限和月结冻结规则。未新增表、任务或迁移。

- 验收覆盖分期换汇、缺成本、账单与订单完整性、广告和仓储去重、商品筛选与多店缺期、重算及冻结。隔离 PostgreSQL 结算利润模块 449 通过，11 项专用迁移测试未启用。前端 26 项及浏览器 2 项通过。
- 部署后须按原授权流程重算未冻结月份，旧快照不显示实扣利润。只在本地测试，未部署或写生产。分摊、广告发票及账外付款另行核验。
- 回退应用版本即可恢复原界面。步骤见 docs/runbooks/finance-settlement-profit-store-month.md，接口见 docs/api/finance-settlement-profit.md。

---

# 结算利润页滚动修复 · 2026-12-22

任务 profit-scroll，分支 codex/profit-scroll，基线 67f8c497。沿用结算利润 V3 PRP 和现有页面 SOP。

- 原因：财务卡片可用高度不足时，商品表格被挤压，超出卡片的对平明细被裁切。
- 修改：仅结算利润页的卡片内容支持纵向滚动，商品表格保留独立滚动和分页。店铺费用及对平表随页面滚动。未改共用组件、权限、接口、账务计算或生产数据。
- 验证：在 1280×600 复现原页面无法滚至最后一期。修复后 Playwright 模拟 148 行、两期待指定和广告提示，在 1280×600、1280×900 验证商品表横向滚动、滚至末行、页面下滚查看费用及对平状态、回到顶部。
- 风险和回滚：依赖现有 Ant Design 卡片层级及 :has 选择器。后续调整页面结构时重跑 frontend/e2e/settlement-profit-scroll.spec.ts。回退本次提交即可恢复原布局。未部署。

---

# ADS-STORE-1222 · 站内广告归店 · 2026-12-22

分支 codex/ads-store-1222，基线 232f970c。[决策](docs/data-sources/decisions/integration-sync-ad-store-decision.md) · [补充 PRP](PRPs/ads-store-1222.md) · [SOP](docs/runbooks/ads-store-1222.md)。

- read_ads 按已发布日事实读金额，只对空店号正额查当次发布页观测。按来源键去重，同日同广告主已归店正额可跨渠道佐证。无唯一证据时待核。
- 仅归店费用在分期广告核差中按渠道汇总，detail.ad_store_only_usd 是 ad_spend_by_type 的子集。商品金额、实扣及利润计算不叠加。未改共享事实、同步、权限、表或已存结果。
- Python 3.13，WSL 临时 PostgreSQL 迁移到 0131。原分支广告与结算相关测试 93 项通过，临时叠加 #494 的相同测试集 101 项通过。合成五日 317 条 SP 佐证 8 条 SV，两次读取均为 7.6300 USD，其他店为零。另模拟 22.5 万行，其中 3180 条零金额空店号，未阻断核验。
- 没有生产验证、历史回填或月结操作。重算读取依赖当前来源页和有效维表，未齐保留待核。回退该 PR 即可恢复旧读取，已存结果按原有审批和冻结规则处理。

---

# 财务 WFS 申请时间边界修复 · 2026-12-22

codex/wfs-list-window，基线 947e030e。沿用 #488 与 #489 的数据源、权限及审批边界。仅调整财务 WFS 公共网关列表查询。无新接口、表、迁移、权限、依赖或账务算法变更。

平台拒绝比接收时间早 30 天以上的起点。即使使用 UTC 秒级时间，减足 30 天也会因传输和截断越界。两类列表仅传 reportType 已通过正式网关只读验证。实际报表起止日、同范围复用和未决保护保持不变。找不到匹配且有下一页或总数不符时停止创建。兼容线路不变。

## 与 #498 联合验证

#491 合入 main 的 bfb151bd，保留 #498 原有超时、重申和前端进度逻辑。新增模拟公共网关回归，覆盖仓储满一小时后原申请迟到变为 READY 的情况。完整列表只创建一次替代申请并换用新幂等键。总数与本页不符时禁止重申，保留原提交次数。

WSL Python 3.13，隔离 PostgreSQL 跑 WFS 全模块含迁移 201 项通过。Node 24 下 WFS 及进度组件 21 项通过，补拉 Playwright 1 项通过，前端构建通过。联合验证未接生产、未调用真实沃尔玛接口。

## 原分支本地验证

WSL Python 3.13 隔离环境执行 bash scripts/ci-preflight.sh all 通过，后端 6559 通过、936 跳过。另跑模拟网关与本地 PostgreSQL 的 WFS 回归，195 通过，2 项迁移在独立库通过。覆盖两类 400 重试后复用、无重复申请及列表总数异常。没有前端变更。

## 验收和回滚

现场复核时，两类列表均已正常返回，结算已复用并入库。仓储请求已被平台接受，尚未验证 API 下载和入库。网页导出只用于本地核对。此补丁不缩短平台生成时间。

合并并确认部署后，核对两类原任务、文件行数和网关回执。确认授权范围后恢复每五分钟排期，观察两类列表、自动排期及重复申请情况。历史补拉成功不能替代自动排期验收。不要重算利润。异常时暂停任务，保留幂等记录及已入库明细，经审批回退版本。详见 [运行手册](docs/runbooks/finance-wfs-fee-report-sync.md)。

---

# 财务 WFS 列表与任务状态修复 · 2026-12-22

codex/wfs-request-status，未部署。

## 修复范围

财务 walmartWfsFeeReports 的列表查询在公共网关返回 400。生产审计摘要与旧版仅含日期的查询匹配，平台错误正文未保存，实际恢复待生产验收。

- 依 [Walmart 列表契约](https://developer.walmart.com/us-marketplace/reference/getrequestsstatus) 将公共线路的申请时间窗口改成 UTC 秒级时间戳。保留原报表期间、30 天复用范围、分页保护和申请去重。未改 SSH 兼容分支。
- 定向补拉从原运行事件关联报表，自动调度记录本轮实际领取的任务。任务中心概览、日志列表及详情按来源账号和当前店铺权限展示进度和错误码。调度完成显示「已调度」，不再把步骤投递数当作入库行数。
- 数据源及权限沿用 #488、#489。复用现有模型和 API，增加可空 wfs_reports。无新表、迁移、权限、依赖、财务算法或生产配置变更。未改 old-system。依项目后台任务与后端模块规则核对任务编排与审计。

## 验证

基线 0da082c3，WSL Ubuntu 22.04、Python 3.13、Node 24，隔离 PostgreSQL，模拟供应商。
- bash scripts/ci-preflight.sh all 通过，后端 6559 通过、930 按环境跳过。另跑 PostgreSQL WFS 与看板回归 193 通过，跳过的 2 项在迁移专用库通过。覆盖 UTC 时间、400 后复用、无重复 POST、历史关联、权限撤销。
- 单独执行 bash scripts/ci-preflight.sh frontend 通过。ESLint、构建、Vitest 918 项通过，Playwright 43 通过、7 跳过。另跑新增进度显示 9 项通过。补拉 E2E 验证一份 HTTP 400 待重试、一份排队的同一运行。

## 上线验收和回滚

本 PR 不自动修改生产排期。合并、确认部署后，先校验 CN2501 既有两份 11 月任务和可运行店铺，核对未决台账，按批准范围将该任务从 00:30 调整为每 5 分钟，在原任务上推进。注意 01:00 后会排当日日常范围。确认列表、请求号、文件、导入状态及 SKU 明细。未验证前不能宣称线上 400 已消失。不触发利润重算。
如异常，先暂停并保留在途申请、文件和审计，核对后按票恢复原 cron 和版本，不重发未决申请。

[运行手册](docs/runbooks/finance-wfs-fee-report-sync.md) · [接口](docs/api/integration-sync-task-api.md) · [CI](https://github.com/mz-liuyunlong/SZZSBJ/actions?query=branch%3Acodex%2Fwfs-request-status)

# 结算利润按平台扣费归期 · 2026-12-22

## Done

fin-sp-period-1222，分支 codex/fin-sp-period-1222，基线 67f8c497。站内按平台账期，缺日期用原期，跨月不唯一保留待核。SEM 唯一匹配扣款、成功单日发票和日报。仓储缺当期权重不借前期。入仓从 WFS 结算原行按实际同类扣款日和账单键核差，不重复计成本。

## Files changed

store_month 下的 fee_periods、calc、compute、calc_inputs，两个 test_fee_periods 文件，PRP、接口文档、手册、登记、交接。.planning 仅本地保留。

## Commands run

git status、git worktree add、uv sync --frozen --offline --group dev、ruff、mypy、alembic upgrade head、pytest、git diff --check。Windows 缺 fcntl，完整回归使用 WSL 和 Python 3.13。

## Tests run

本机临时 PostgreSQL 合成数据。结算利润 441 项通过，另 11 项迁移测试已在独立临时库全部通过。Ruff 通过。mypy 严格检查店铺月目录有 47 条错误，与基线去除行号后逐条相同。

## Context / docs checked

PRPs/fin-sp-period-1222.md、finance-settlement-profit-v3.md、fin-sp-ads-1221.md、项目权限及工作区规则。旧工作区只读核对过单店账单日期，新版未在真实数据上重算。

## Risk check

仅临时库执行既有迁移，均已停库。未改生产、权限、环境、历史代码或迁移文件，未调用平台、未用外部 Skill、已另获提交、推送与创建 PR 授权，未合并或部署。

## Acceptance checklist

已验证跨月冲突、发票匹配和异常拒绝、重复扣款、仓储缺明细、两份入仓报告不叠加、重跑幂等、月结锁定。未做线上验收。

## Next step

评审后另行授权上线及单店核验。平台窗口和原窗口边界不同，需核对相邻期、未发布日报、异常发票与缺失的仓储明细。回退只撤本切片。

---

# 财务 Walmart 公共网关统一修复 · 2026-12-22

基线 0e7b0fd5，分支 codex/finance-walmart-gateway，按负责人要求合并为一个 PR。见 [PRP](PRPs/finance-walmart-gateway-migration.md)。本地整合完成，未提交、未发布。

- [SEM](docs/runbooks/walmart-sem-sync.md) 扣费和报表共用受保护线路，同店未决申请顺延。线上 EVENT_INVALID 仍需核实。
- [WFS](docs/runbooks/finance-wfs-fee-report-sync.md) 费用和评价报名按店选择线路，迁移店无需 SSH。0131 保存申请引用，回查核实后再释放台账。待按票核对 CN2501 的 11 月 SKU 明细。
- [打款对账](docs/api/finance-payout-recon.md) 两个已审核 GET 走公共网关，保留既有审核和账期规则。

共存模式下三个开关分别控制放量，空值维持原路。严格模式全走公共网关。异常先停对应任务，核对在途请求和审计后按票回退。有引用不得降级 0131 或改走 SSH 重发。

合并后逐文件核对 28 个前后端文件和联合测试副本一致。前次 pytest 517 通过，另跑迁移 3 通过、台账 36 通过（含 10 个专用用例）。Vitest 94 通过，Playwright 1 通过，构建通过。整合分支重新执行 Ruff 和 git diff --check。WSL Ubuntu 22.04、Python 3.13、Node 24 执行 bash scripts/ci-preflight.sh all 通过（后端 6559 通过，930 跳过）。前端单独执行，lint、Vitest 918 项、构建通过。补齐本机 Chromium 共享库搜索路径后 Playwright 43 通过、7 跳过。另一次强制全仓共用测试库的运行有 17 失败、42 错误，涉及环境配置、现金流、通知专用库、Listing 字段及 LPDS 版本检查。配置及现金流分开复测通过，其他专用场景未在本地逐个复跑。没有生产变更或真实 Walmart 调用。

# 财务 WFS 定向补拉交接 · 2026-12-22

## Done

负责人已确认 [PRP](PRPs/finance-wfs-report-backfill.md) 与[数据源决策](docs/data-sources/decisions/finance-wfs-report-backfill-decision.md)的本地实现。基线 bc2f3371，工作区 4f54，分支 codex/finance-wfs-scoped-backfill。任务中心财务 WFS 入口支持按店、结算期间、仓储月预览后补拉。两类报表的闭区间分别保存在工作项中。实际报表 job ID 按工作项顺序记入运行事件，出站、轮询、下载及导入沿用原 Worker。

## Files changed

- 后端入口为 integration_sync/router.py、service.py。范围与数据权检查在 wfs_fees/report_sync/backfill.py。执行器按 job ID 领步骤，重试读取原快照，定时任务保持既有排期。
- 前端入口为 SyncTaskPage 与 WfsReportBackfillModal。批量操作中遇到 WFS 要求单独选范围。任务中心帮助、数据中心 API 文档、[运行手册](docs/runbooks/finance-wfs-fee-report-sync.md)和[接口契约](docs/api/integration-sync-task-api.md)已更新。无新依赖或数据库迁移。

## Commands run

在 WSL 用 Python 3.13.18、SQLAlchemy 2.0.52 和一次性 PostgreSQL 16.2 集群执行 alembic upgrade head、pytest、ruff check 和 ruff format --check。前端执行 npm ci、npm run build、数据中心 Vitest 及 WFS Playwright。工作区差异经 git diff --check 核对。

## Tests run

- 后端覆盖财务 WFS 全模块、严格网关模式、任务中心手动 / 重试与调度。该组 198 项通过。历史迁移文件在独立的专用测试库另跑，2 项通过。合计 200 项。
- 前端数据中心 23 个文件、94 项测试通过。Playwright 从任务中心进入帮助和弹窗，先选仓储、再加半月结算，断言旧预览失效，两行范围分别确认，最终只提交 CN2501。TypeScript 及 Vite 构建通过。
- PostgreSQL 并发测试在两个真实连接上分别模拟两次手动排期、手动与自动同时排期；同一结算范围均只有一份 active 任务。测试库使用合成 IAM 用户、来源账号与两家店铺，模拟 Worker 验证撤权零出站、恢复后重试原期间、同店其他类型与另一店保持排队。

## Context / docs checked

已核对 WF-1/2 审批、V3 网关与子服务器 transport、任务中心权限路由、日期与数据库分层规范。分别参照 [PostgreSQL 行锁](https://www.postgresql.org/docs/current/explicit-locking.html)及 [Ant Design 日期控件](https://ant.design/components/date-picker/)，并用项目安装的 Ant Design 5.29.3 完成浏览器验证。未使用 Context7 或外部 Skill。

## Risk check

本次数据库及应用调用均为本机隔离测试。未改 old-system、真实 .env 或线上配置。复用 task-center execute、source_account 与 store 授权，无新增授权项。旧版 Worker 不认识定向待办的权限绑定，回滚前须暂停、清点在途工作并按票处置。代码和数据接口登记只在本地工作区。

## Acceptance checklist

- 无可运行店按白名单、子服务器、映射或严格模式给出失败原因，合法空闲和已导入可分别观察。自动在上海 01:00 后排期，手动不受这个时间限制。
- CN2501 单店试点使用模拟报表。上线验收需由负责人核对实际部署模式、子服务器别名、远端脚本与指纹、操作授权，且 API 与两组 Worker 保持同版。按批准票核对定时为每五分钟。
- 生产 CN2501 11 月 SKU 明细、USD 2,281.44 仓储费对账仍待验证。申请、部署、历史回填、费用分摊与利润重算均无本次执行记录。

## Next step

本地改动可供评审。真实环境试点按运行手册第 4 节单独审批。

---

# TC-SYNC-3 · 任务中心受控并发交接

## Done

后端工程师在独立工作区 sync-capacity-1221、分支 `codex/sync-capacity-1221` 完成本地实现，基线 `e4cd9a6c`。专用队列容量默认 1，最多 3。已在 247 做隔离验证，未修改常驻服务。负责人追加授权提交、推送和创建 PR，未授权合并或上线。

## Files changed

- `backend/app/modules/integration_sync/` 下的 execution_registry.py、repository.py、tasks.py、execution.py。统一调度容量与互斥分组，在事务内预约后投递，认领时校验有效预约。
- 同步隔离单测、PostgreSQL 生命周期测试、广告空日报测试。[PRP](PRPs/TC-SYNC-3-1221.md)、[运行手册](docs/runbooks/task-center-sync-capacity.md)、任务及数据接口登记。

## Commands run

- Git 基线检查、创建独立工作区、`uv sync --python 3.13 --frozen --offline`、Ruff check/format、Git 差异检查、mypy 变更前后对比。
- 本机 WSL 运行 `python -m pytest -q tests/test_task_center_execution_isolation_20261208.py tests/modules/integration_sync`。Windows 原生用例收集受已有 Linux fcntl 依赖限制。
- 247 仅使用临时内部网络、独立 PostgreSQL 14、Redis 7.4 及 Python 3.13 容器，运行现有 Alembic 迁移、专项 pytest 和 Celery prefork 模拟任务。临时容器、网络及测试目录已清理。

## Tests run

- 本机 690 通过，76 跳过。专用环境用例另在 247 验证，未覆盖全部跳过项。7 个 Python 文件 Ruff 通过。4 个业务文件 mypy 在基线及修改后均报相同 19 个问题，忽略行号后的诊断相同。
- 247 分批通过 11 项生命周期和 11 项广告测试。首次并发用例重复插入模拟事件序号，修正测试数据后重跑通过。SB 与 SV 在同一日均返回空明细时可发布 SP，缺报告时仍等待。
- 隔离实测 5 个模拟任务，3 个进程同时执行，另 2 个等待，采购组互斥。移除容量配置并用 1 个进程再跑，第一批仅执行 1 项。两轮均全部成功、每项一次，最终 0 把执行锁。

## Context / docs checked

复核项目规则、后端模块设计技能、专用队列隔离 PRP、数据库分层及标准化、任务中心与广告取数实现、Celery 5.6 及 SQLAlchemy 2.0 官方文档。实际测试 Celery 5.6.3。旧有手册仅在启用新容量时按本次运行手册补充。

## Risk check

未修改 old-system、.env、密钥、生产配置、权限、业务口径或迁移文件。未连接生产业务库、触发线上任务或调用外部业务 API。未启用真实同步。仅使用项目内后端设计技能。现有服务限流、供应商延迟、真实业务吞吐和长任务锁续期问题仍需上线前单独评估。

## Acceptance checklist

- [x] 统一预约容量，独立组并发、同组排队、过期恢复、重复消息保护和默认单路。
- [x] 财务重算与控制队列路由不变，空日报与缺日报区分。
- [ ] 远端完整 CI 以 PR 最新提交为准。长期环境启用及真实接口运行评估未执行。

## Next step

负责人按授权流程评审变更。经单独批准后，按运行手册统一容量和专用 worker 并发参数。若需回退，先排空再降到 1。

---

# Walmart SP、SB、SV 任务中心本地交接（2026-12-21）

任务 walmart-ads-daily-sync，主执行角色后端工程师，工作树 3904/SZZSBJ，分支 codex/walmart-ads-daily-sync，基线 c2a95dfc。负责人已确认独立任务方案并授权提交草稿 PR。生产切换另行安排。

- [PRP](PRPs/walmart-ads-daily-sync.md) · [数据源决策](docs/data-sources/decisions/walmart-ads-daily-sync-decision.md) · [登记、补数及回滚](docs/runbooks/walmart-ads-daily-sync.md)
- 代码位于 integration_sync、data_pages、广告扩展采集、任务中心及 scripts。迁移 0127 允许历史类型为空。旧总同步脚本跳过广告事实，三条任务分别在既有权限和共享锁下执行。新任务默认停用。三类同日覆盖齐全才替换事实，未齐时保留原快照，确认空报表可参与发布。各类型最新采集时间可能不同。
- 隔离 PostgreSQL 升级、降级和再升级通过。Python 3.13 下 pytest 定向覆盖 data_pages、test_productinfo_formal_workflow、test_ad_daily_postgresql、test_sku_ad_foundation_runtime，190 通过。真实任务登记、权限范围、补数、执行、重试及回滚走隔离库，领星响应、心跳、衍生扩展和 MART 刷新使用替身。Windows 未提供 fcntl，测试进程为无关扫描模块提供空导入占位。WSL 原生复测 189 通过，隔离库测试跳过 1 项。
- 扩大回归覆盖 integration_sync 及两个新品广告测试，693 通过、69 跳过、10 失败。对基线的两个失败文件独立复测，得到同样的 10 项失败，涉及 Listing 测试临时表缺 product_tags_json、LPDS 权限和版本校验。严格 mypy 全依赖仍报错，限定新逻辑、解析器及两个脚本的检查通过。改动 Python 文件 Ruff 检查和格式通过。
- Node 24.24.0 下数据中心 Vitest 93 通过，最终相关文件复测 23 通过。Playwright ad-report-tasks.spec.ts 1 通过，覆盖三条独立任务、禁用 SV、SB 单独提交及洛杉矶夏令时。ESLint、tsc -b、git diff --check 通过。以上是开发阶段的验证记录。
- 2026-12-21 从本机使用现有领星配置，通过项目客户端只读抽查 2026-12-19（洛杉矶业务日）的 SB、SV。访问令牌请求返回本地错误 `DATA_PAGES_TOKEN_TRANSPORT_ERROR`。对配置的 HTTPS 域名用默认代理和直连分别探测，均连接超时。未取得访问令牌或读取广告报表。真实接口权限、字段、金额和回填范围待核，不能将未取回解释为零投放。财务读取和已结账历史保护属下一独立工作树。
- 本地已启动独立 Celery Beat、Worker、Redis 和已迁移的隔离 PostgreSQL。压缩为五秒的扫描间隔下，同时到期的三条配置分别创建了 `schedule` 运行，共享执行锁逐个放行。仅在 Worker 的领星客户端边界注入测试报文。SP、SB、SV 均成功，各写一行，三类覆盖均有发布时间。测试报文未包含完整的新品广告扩展标识，不作为下游财务验收。新增 PostgreSQL 回归通过任务中心配置服务保存 cron、单独停用 SV，验证提前和重复扫描均不创建额外运行。含该项的定向 pytest 复跑 191 项全部通过。

- 按项目默认 60 秒扫描间隔再跑一次，仅保留 integration-sync-scheduler 的 Beat 排期。北京时间 14:40、14:41、14:42 连续三次扫描逐个派发。隔离库中 SP、SB、SV 三条运行均为 `schedule / succeeded`，各写一行，三条配置的下次执行时间都已向后推进。发布后的测试金额分别为 1.2500、2.5000、3.7500 USD，均来自合成报文。本次未部署或写入生产，生产 SB、SV 新定时未启用。
- 2026-12-21 经负责人授权在生产同步 Worker 所在服务器只读复核。现有真实调用、取令牌和 Data Pages 授权开关均已开启。使用生产客户端配置和项目签名方法，广告主清单 HTTP 200、业务码 0，返回 10 个广告主。选清单首个，对洛杉矶业务日 2026-12-19 分别只取一页、每页最多 3 行。SB 与 SV 专用报表均为 HTTP 200、业务码 0。SB 样本 0 行，其他广告主和日期未抽查。SV 样本 3 行，广告主、广告类型、活动 ID、商品 ID 及花费字段均通过样本核验；响应总数字段读为 0，不能据此认定无记录。生产任务配置只登记 SP，最近一次定时成功时间为北京时间 2026-12-21 08:54:52，任务记录写入 6386 行。此次抽查未执行生产同步、回填、配置修改或部署。

---

# 通知指标目录 P1 最终本地交接（2026-12-18，T14 轮）

**T14 最终状态：Codex 复审 T13 后新发现 F-09（Blocker）/ F-10（High）/ F-11（Medium）→ t1 修复 → t2 verifier 独立联合验收 → t3 reviewer 独立复审 verdict=pass（findings=[]）→ F-09～F-11 全部 CLOSED。最终结论 pass。** 上一轮 t12 的 F-01～F-08 仍 CLOSED。复核后 **CAP-01～04 4/4 PASS、P1-01～14 14/14 PASS**。本地交付，未提交/未创建PR/未合并/未部署（负责人执行 Git 发布）。P1 专用工作树，branch `codex/notification-metrics-p1`，base `f04cf538fe59ee2283a718ce36c8ae7c6fabf3b5`；精确路径见 `PRPs/notification-metrics-catalog.md`。`git status` 47 项（15 tracked modified + 32 untracked），`git diff --check` exit 0。

已实现唯一采购逾期指标只读目录、metric_alert 草稿/版本恢复/三态合成模拟、现有通知规则页面、0124 隔离迁移与维护 CLI；投递恒为 0，不启用、不外发。1560 分钟候选未批准；真实刷新/覆盖延迟/as_of 补扫留 P2。迁移用 stamp 0122→0124→0122→0124（全链被基线 0036 阻塞），V2 仅专门夹具；ci-preflight all exit2 未称 PASS。t12 轮新增：冲突解除 CLI `resolve-conflict --resolution keep-existing|restore-original [--confirm-restore-original]`（`conflict_kept_existing`/`conflict_restored_original`）、新错误码 `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`（F-02 fail-closed）、CLI 数据库目标校验（F-03）、0124 downgrade 共享 advisory lock（F-08）；复验含 12 probe PASS、25 CHECK_PASS 真实本地前后端联调（非 mocked）。

T14 轮新增：**F-09（Blocker）** 新建 metric 草稿身份统一（DB 行 id == 公开 rule id == `event_key` 的 `nr2_` 后缀；`router.py:198-201,238` INSERT `"id": new_id`），隔离快照身份独立比较 `record.original_id ↔ original_row.id` 与 `record.event_key ↔ original_row.event_key`（`quarantine.py:344-382`，删除 derived event_key 推导），**历史双 UUID 合法记录仍可恢复**；**F-10（High）** `keep-existing` 锁内 `FOR UPDATE` 重查现有模板行，缺失 → 新错误码 `NOTIFICATION_RULE_QUARANTINE_CONFLICT_EXISTING_NOT_FOUND`，全量预校验后写（批量原子）；**F-11（Medium）** `restore` / `resolve-conflict` 锁后重读维护状态（`_require_maintenance_active`，`quarantine.py:157-166`），`maintenance_on=false` → 新错误码 `NOTIFICATION_RULE_MAINTENANCE_NOT_ACTIVE`，缺控制行 → `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`，`begin-maintenance` false→true 合法，unresolved>0 阻断 `end-maintenance`，CLI exit 1。复验（T14）：全量 120 passed（改前 106 + 新增 14）、14 新回归 14 passed、19 finding 回归、3 t7 F-01、ruff 4 项、独立 probe 12 PASS、真实 FastAPI TestClient + 隔离 PG roundtrip **89 CHECK_PASS**（两轮连续隔离恢复，逐字段一致）、F-09/F-10/F-11 矩阵 **71 CHECK_PASS**、前端 Vitest 21 / tsc / lint / build / Playwright 6（mocked）；t3 reviewer 独立复跑 120 passed / 14 passed / ruff 0 / 自写探针 74 CHECK_PASS，verdict=pass。T14 **未重跑**浏览器级真实本地联调（T12 的 25 CHECK_PASS 为历史证据；前端 E2E 为 mock）。

详细：[通知指标目录 P1 最终本地交接](docs/delivery/notification-metrics-catalog-handoff.md)；API：[通知指标目录与草稿 API](docs/api/notification-metrics-catalog.md)；SOP：[通知规则采购逾期指标 SOP](docs/sop/notification-metrics-catalog.md)；最终验收报告：[最终验收报告（含矩阵）](docs/delivery/notification-metrics-catalog-acceptance-matrix.md)；T14 修复报告：`D:/projects/SZZSBJ-notification-p1-tools/T14-CODEX-FINDINGS-FIX-REPORT.md`；T15 最终验收：`D:/projects/SZZSBJ-notification-p1-tools/T15-FINAL-ACCEPTANCE-REPORT.md`；T14 verifier/reviewer：`T14-VERIFIER-REPORT.md`、`T14-REVIEW-REPORT.md`。历史（t12 轮，已全部 CLOSED）：F-01～F-08 修复报告：`D:/projects/SZZSBJ-notification-p1-tools/T12-CODEX-FINDINGS-FIX-REPORT.md`；T13 最终验收：`D:/projects/SZZSBJ-notification-p1-tools/T13-FINAL-ACCEPTANCE-REPORT.md`。
以下为历史交接：

# 当前任务交接：打包单审批（2026-10-28）

后续字段纠错：负责人已授权修复 quantity_receive 语义。当前打包审批已到取采购明细 ODS payload_json.quantity_entry，未到取 quantity_receive；缺失保留未知，不按差值补值。此次只修改到货投影／纯函数、合成用例和文档，未运行测试、未操作数据库、未修改表结构。工作区其他审批编辑、0062迁移等改动不属于此次修复，保留不动。

负责人确认在当前 develop 修改 WFS 准入、计划比例数量预填、采购到货计数及分批筛选；代码已修改。随后要求“暂时不要测试”，现仅补齐文档；不继续测试，不标 ready。

详细记录：[打包审批交接](docs/delivery/pmc-packing-approval-allocation-arrival-handoff-20261028.md)；接口：[当前字段契约](docs/api/pmc-domestic-packing-approval-allocation-arrival-api.md)。没有新物理表／字段／迁移，没有真实数据库操作、外部采集、分支创建、Git提交推送或部署。

暂停前 scoped 后端 46 passed / 19 skipped、前端审批目录 13 passed。新增 E2E 首轮失败在 Select 点击定位，已修正但未重跑；原结构场景2项通过。真实数据联调未执行。不要把旧交接中的全量测试、生产采集或授权套用到本轮。

# 打包审批草稿 CI 修复（2026-10-28）

负责人授权继续 develop，同步测试文档、修复失败项、提交推送并重跑全量 CI；不新建分支、不合并 main、不部署或迁移生产。基准 b190a61，工作区开始时干净。

本轮只修三个文件的格式、保存按钮测试和历史 0054 表清单测试；新增隔离 PostgreSQL 的 0062 升级/草稿事务验收及前端保存不审批的浏览器契约。迁移文件、业务规则和 approve 入口保持原实现。详见 `docs/delivery/pmc-packing-approval-allocation-arrival-handoff-20261028.md` 本轮章节，远端最终结果以修复提交对应的 Actions 为准。

已执行：代码修复 e010518 的 CI 40642011374 全部 10 项通过；后端 1802 passed / 121 skipped，前端 308 passed，Playwright 28 passed / 7 skipped，独立 PostgreSQL 16 专项 59 passed / 0 skipped。文档收尾只补实际证据，不更改代码或迁移。生产升级、部署和 PR 合并均未执行。

# Develop CI 修复交接（2026-10-27）

本轮基准 aa7637b，负责人授权复用 develop、提交和推送、创建 develop → main 草稿 PR。禁止合并、部署或生产数据库操作。

修复内容：局部 Ruff 格式和导入排序、React 组件模块导出及 hooks 依赖、文档占位名称；develop push 加入现有 CI。采购备注和国内仓草稿号的表结构检查复用 Session 事务连接，避免单连接池中意外回滚。历史 Gate 3 测试合并已有 0055 加列结果再对照当前 ORM；不修改历史迁移语义或 revision ID。

本地已运行：前端 lint、TypeScript/Vite 构建通过，Vitest 68 文件 / 304 tests passed；后端 Ruff lint/format 通过，采购覆盖、迁移对照和备注回归 15 passed，规则检查通过。首次 Windows 全量后端为 1769 passed / 13 failed / 118 skipped：4 项真实问题已修复，9 项涉及 POSIX 文件权限，保留断言等待 Linux CI。远端结果须以本轮提交对应的实际 Actions 记录为准，不能将本地结果替代远端验收。

以下为历史交接：

# 国内仓入库批次看板 M1 交接

日期：2026-10-20。目标分支：dev（用户明确要求，不创建新分支/worktree）。基准46894605564da0ab0823dc0abe31ea12b32f4641。

范围：新增入库单口径的四个GET；保留原收货/batches。W1/W3采集及CSV、独立库存流水ODS、入库mart、成功发布版本、发布CLI、文档和模拟测试。真实外部调用、真实库迁移/同步、页面切换未执行。

原目录已有三个未提交前端改动：docs/frontend/domestic-warehouse-page.md、frontend/public/help/domestic-warehouse.html、frontend/src/pages/pmc/domestic-warehouse/DomesticWarehousePage.tsx；本任务不修改它们。

治理：用户最新指令覆盖“必须新worktree”的本任务要求；不修改Git分支、不暂存/commit/push，不改.env、密钥、旧系统、生产配置或其他业务表。API文档目录仅补元数据，不修改页面业务。

待运行：按明确账号、仓库、窗口和安全配置进行领星CSV抽样及全量采集；经过文件验收后，另行安排数据库迁移/同步/发布和页面切换。

验证结果及运行限制见同次交付报告；代码通过模拟测试不代表已取得领星真实数据或线上接口已有数据。


离线验证（2026-10-20）：SZZSBJ目录188 passed、3 skipped（隔离PostgreSQL未配置）、1 warning；本次后端文件Ruff通过；前端TypeScript检查通过。仅做PostgreSQL DDL编译、SQLite内存与模拟来源测试，未执行真实PostgreSQL迁移或并发锁验证。安装时核验原三个前端文件哈希一致。没有commit/push。


2026-10-20后续：负责人已授权前端接入和CSV预览，且明确生产库建表/导入、dev继续开发。此前“不改三个前端文件”和“本轮不写库/不切换页面”的边界由新授权覆盖，但保留既有去除对账页签与打包结构；WFS实施计划等其他任务文件不碰。前端8项Vitest、4项批次E2E与2项打包回归通过；后端含仓库范围修复192 passed/3 skipped。生产目标已连接核实，惠州ID16168；独立角色/测试库已演练0047→0049成功。生产备份生成中，建表/导入尚未执行。精确计划见PRPs/pmc-domestic-inbound-production-execution.md，执行后须更新记录。


## 实际执行完成记录（2026-10-20，Asia/Shanghai）

最新负责人指令将首次流水从90天改成近30天，最终范围2026-09-21至2026-10-21（结束不含）；源时区由负责人明确确认为Asia/Shanghai。此处取代之前90天/时区未知的执行描述。

- 生产备份11:33完成，custom dump 3,194,306,808字节，SHA256 bf912d9f29ad14ed5eeea677658a371aa92837cf02412ed30c62fc0d6410bcbc，pg_restore目录校验通过。仅schema-only恢复已演练，不声称全量业务数据恢复已演练。
- 独立schema-only库使用专用角色演练0047→0049通过；演练库和专用角色随后已清理，无业务数据、无连接时才删除，没有强制断开连接，生产库和生产凭据未改。
- 11:49生产Alembic 0046→0047→0048→0049完成；三张新表创建成功，原收货DWD行数和角色授权数量不变。生产原来表存在但版本停0046，0047接管而非重建。
- 首次实际导入因公共gov_parse_jobs仅允许DWD而失败，保留failed run ad6e597e-0ac8-4285-b8ff-9de66c54b565及RAW；该批ODS页回滚，没有发布。修复国内仓ODS审计为run/work-item+完整DataLineage（parse_job_id=null），不改公共表约束、不冒充DWD；该修复有离线边界测试。
- 12:07批次快照run aafbbf09-e245-4056-a83a-232dd1d87dff成功1528行；流水run 3d7f1c80-183a-44da-a334-7758c764e02b成功1264行；共11个成功来源页，均限定惠州16168。接口/配置结束已关闭，无周期任务。
- 时区确认后使用上述同源ODS/RAW重新发布，未再次请求领星。当前publication 305a362a-dddb-4b84-98f2-bad1cd6d757c；1441展示行，1362个入库单，757个SKU，已知父级入库量24787件，批次余额4392件；1200组父IB×SKU历史入库量未知，日期缺失0。
- 源批次1528行中：2202采购入库1441、1601共49、1901共38，后两类不属于本看板采购入库范围。实际流水日期2026-09-21至2026-10-19，窗口外0；源码重建与当前mart全部payload一致，批次组成余额合计4392。
- 三张新表实际总行数：库存流水ODS1264、publication2、mart2882。后两者保留首次时区未知版本及确认时区版本；每账号/仓库当前版本只有1个，因此API总行数1441，不是2882。
- 同源CSV：warehouse_statements1264、batch_details1528、inbound_board_preview1441，清单complete=true；下载后用真实前端解析器核对SHA256/范围/计数/去重统计与数据库一致，日期及天数已可解析。业务文件不提交Git。
- 验证：后端194 passed、3 skipped（本地未配置隔离PG测试库），Ruff通过；前端Vitest8 passed、Playwright6 passed（含原打包页），TypeScript/ESLint通过；另外独立真实PG迁移演练通过。合成UI回归与真实业务源核对分别记录。
- 服务未部署/重启，代码未暂存/提交/push。当前本地8010是未开启reload的旧进程，新接口探测仍404；负责人已选择在原启动终端重启后端，实际生效与登录态HTTP200需复查。旧/batches仍读空收货表，不作为新看板入口。

## 2026-10-20 入库批次下拉衔接验收

用户本轮明确要求店铺/负责人/状态调用接口，随后确认截图六状态，并明确“没有，按交接文档补做后端数据方案”。店铺/当前负责人增量已实现；状态数据建设仍是候选方案，未建表/同步，不得宣称六种业务状态筛选已经可用。沿用 dev，不建新分支、不提交推送，保留既有打包和刷新UI调整。

- API：GET /api/pmc/domestic/inbound-batches/filter-options；warehouse_id重复<=50；stores/owners真实稳定ID和UID，options覆盖当前版本所有行，不受当前页影响。旧收货filter-options保持原契约。
- list/summary：owner_uid重复<=50，按当前产品负责人，account+SKU唯一active身份；EXISTS，不复制数量。共享filter_sources.py保留原收货逻辑。meta追加DIM/DWD依赖，不冒充来源同时快照。
- 前端：feature API/hook/类型、DomesticToolbar复用ReportFacetSelect；搜索、多选确认/清除、应用回第一页，loading、独立error/retry；缓存含用户和仓库；打包页不加载选项，切回批次后才加载。六状态从接口返回disabled/reason，下拉可展开查看，不能提交伪业务状态筛选。
- 文档：数据源决策、PRP、API、数据中心目录、registry、SOP/help、前端说明已更新。状态方案 PRPs/pmc-domestic-business-status.md 逐表写明候选变更/影响；旧版SP接口被项目标DO_NOT_USE、出库关联/FIFO边界、分母/历史覆盖需确认；不从零库存或OWS默认箱规猜状态。

实际验证：国内仓pytest **38 passed, 3 skipped, 1 warning**（无独立PG配置的3项迁移演练测试跳过，本轮未接真实PG）；Vitest两文件 **9 passed**；Edge Playwright批次+打包 **6 passed**，最终状态展开可见增补用例 **1 passed**；tsc --noEmit、scoped ESLint、Ruff和git diff --check通过。用例覆盖账号隔离、仓库、旧发布、第一页外选项、同名UID、身份歧义、店铺名冲突、列表统计交集、路由权限/422和失败重试。测试全合成，不依赖生产/真实领星。

本地匿名探测：localhost:5173/api/pmc/domestic/inbound-batches/filter-options 与列表均 **401**，没有此前404；这仅说明匿名访问的鉴权结果，不证明登录态真实数据验证完成。尚需在用户已登录页面核对真实选项/筛选。未重启任何用户后端或生产服务。

安全边界：本轮无DB连接/写入、无schema/migration变更、无.env/密钥变更、无领星真实调用、无权限模型变化、无旧系统修改、无提交/推送/部署。只读参考旧业务文档，未复制旧架构。项目内 backend-module-designer/react-component-architect 辅助；未用外部部署Skill。

命令：backend .venv/Scripts/python.exe -m pytest tests/modules/pmc_domestic -q --disable-warnings -p no:cacheprovider（basetemp在任务artifact目录）；frontend vitest run domesticWarehouseApi.test.ts domesticInboundPreview.test.ts；tsc --noEmit -p tsconfig.app.json；scoped ESLint/Ruff；PLAYWRIGHT_CHANNEL=msedge playwright test e2e/domestic-warehouse.spec.ts e2e/domestic-packing-structure.spec.ts。官方核对 SQLAlchemy2 Select.exists/group_by/having（docs.sqlalchemy.org/en/20/core/selectable.html）及 AntD Select（ant.design/components/select/）；沿用已安装API，无依赖升级。

下一步：用户登录态核对新选项与list/summary；状态数据方案确认后，先解决SP契约禁用和归属/分母，再独立实施数据基础，不能未经批准执行候选新表或真实同步。

## 2026-10-20 本地数据库重新采集与发布（最新环境指令）

负责人明确“当前项目连接的是本地数据库……重新拉取一遍30日，存到本地数据库，不要再动生产数据库”，补充“完善下表数据，我需要批次看板接口能查询到数据”，并授权本次任务全部执行不再询问。此指令覆盖之前的生产目标讨论；旧生产执行记录仅为审计，不可复用为新生产操作授权。

### 实际范围与安全边界

只使用 backend/.env 中本地 APP_ENV=local、127.0.0.1:55432/szzsbj_dev；URL驱动/host/port/db/query与连接后的数据库身份均核对，指纹9caf2d76b6ec467c，0049已存在，不新增迁移。项目仍dev，保留其他并发改动，未提交推送。没有修改.env/原有密钥/权限/用户/会话，没有部署或重启服务。

本地没有领星App凭据，文件采集在已有服务器凭据所在环境单独执行：仅加载LINGXING白名单变量，不加载生产DATABASE_URL；阻止PostgreSQL驱动import，网络DNS仅准openapi.lingxing.com:443。仅W1/W3，仓库惠州16168，2026-09-21（含）至2026-10-21（不含），源时区Asia/Shanghai，W1当前全量含零库存。读取服务器凭据不等于连接生产库；本轮**没有连接或修改生产数据库**，没有修改生产配置/服务。新采集不是复制上午生产库或复用旧CSV。

11页成功源响应，manifest/CSV/source_pages/压缩包逐项SHA256验证后下载至本地。源捕获时间2026-10-20 17:43（北京时间）。压缩包SHA256 348093ffa493eb8e3221260b7b9fe021b772c8468dd0028453e4eaa98709cd4a；业务原始文件和本地备份均归档在Codex artifact目录，不进Git。

### 表写入与结果

| 表 | 本次数据 | 说明 |
|---|---:|---|
| ods_lingxing_domestic_warehouse_statements | 1296 | 近30天流水 |
| ods_lingxing_domestic_batches | 1541 | 当前完整批次快照（必要输入，不只有三张表） |
| gov_domestic_board_publications | 1 | 当前发布2a185fd5-f4b5-47d2-a93d-3c2e78446f08 |
| mart_domestic_inbound_batch_board | 1454 | 当前版本全部展示行 |

前置本地custom-format备份473351字节，SHA256 bde7cfe48d2fd95a86885939acc60b226a52f8334106b02018cd90f38ba984f9，pg_restore --list核验通过。没有恢复/覆盖现有表。

复用国内仓handler的file-backed replay注入、Parser、RAW blob/ref、run/work-item和DataLineage导入，不把APP_ENV伪装为production，不降低现有production-only网络同步门禁。必要的五组本地接口/同步配置/保留策略由既有bootstrap登记，默认关闭；仅导入期间受控启用两项并最终关闭，没有定时任务。两条成功本地run：W1 6a814612-9198-4c70-987d-c588b60450b1；W3 34c8ac16-aa9e-4a3d-9362-f70d27c1d388。原收货DWD与/batches不改，不填虚构收货明细。

核对：1454展示行、1375入库单、758 SKU，批次余额5420件、已知父级入库量26365件，1200组父级历史入库量未知，到仓日期缺失0；当前版本1个。入库日期北京时间已处理。所有当前MART源字段与新捕获重建一致；首个严格比较发现4行inbound_events数组顺序不同（数据库读取同时间戳记录顺序不保证），独立校验按证据项排序后全部字段一致；没有重复导入或另建发布掩盖差异。首次核验诊断保留于artifact，最终completed以独立核验为依据。

### API 验证及未完成的登录前提

真实本地DB、只读事务的TestClient路由联调，使用明确标注的synthetic principal/scope依赖注入：列表HTTP200、total1454、首屏50；summary/options/detail/trace均HTTP200，店铺筛选与统计交集一致。店铺选项9个；负责人0个，因为本地尚无产品负责人主数据，不在本任务新增同步。

运行中8011和Vite5173的匿名请求均401。**本地app_users=0、app_sessions=0**，真实浏览器登录态尚不能验证，不能把上述TestClient200宣称为运行服务已登录HTTP200。本任务未创建管理员、伪造运行服务Token或放宽认证；登录初始化需要独立处理。业务数据已具备，新接口查询路径：`/api/pmc/domestic/inbound-batches?page=1&page_size=50&sort=inbound_date_desc`；旧`/batches`仍为收货明细，不返回本次入库MART。

### 执行与交接

实际运行：local-only preflight、独立Lingxing file capture、scp下载及hash验证、pg_dump本地备份/目录核验、两项file-backed RAW→ODS导入和MART发布、独立全字段/summary/trace核对、真实本地DB路由联调。应用代码未修改，无需重复已有38/9/6合成回归；本次验证不是生产测试，也不声称已做浏览器登录验收。来源/入库/版本血缘保留。源文件和备份路径见本地artifact的local-import-evidence.json及capture-safety.json。

下一步仅需本地登录初始化后核对运行服务；负责人主数据和六状态数据源仍按各自范围推进，不应因本次导入自动上线定时、扩大历史窗口或再次访问生产库。

## 2026-10-20 本地用户导入完成（取代“本地用户为0”的旧状态）

负责人明确授权把生产用户数据导入本地以恢复登录，并确认目标为szzsbj_dev而非szzsbj_test。本轮只读连接生产：default_transaction_read_only=on、REPEATABLE READ、transaction_read_only=on；核对原生产身份指纹1029699bdbcf02fc。生产未写入、未改配置、未重启。仅七表IAM快照经已验证SSH在进程内存传输，用户资料/密码哈希未写源dump、日志、聊天或Git；未复制生产会话、重置令牌、生产审计。

本地目标127.0.0.1:55432/szzsbj_dev/public，导入前用户与会话均0；先完整custom-format本地备份并核验pg_restore目录，备份1354412字节、SHA256 c118d59d67c564af730106302d9f0e5ed83740ee1196a56fbde0109fbd7fbc51。单事务导入、保留用户ID及全部原字段、原密码哈希、启停/超级管理员标记；角色ID冲突则拒绝；角色授权和范围按源精确替换而非并集合并，不扩大已有生产授权；用户序列校准。源数据和导入后哈希/用户字段/授权逐项内存比对一致，不输出值。

结果：app_users29（启用28、超级管理员1）；app_roles6；app_user_roles29；app_role_permissions112；app_role_data_scopes5；app_user_data_scopes0；app_permissions本地160，源159，保留本地额外1条权限定义但不自动授权。会话未迁移，导入后0，用户需重新登录，原生产用户名/密码校验数据保留。国内仓MART仍1454，不改其它业务数据；.env、认证逻辑、数据库结构均未改；仍dev、未提交推送。

Navicat只读核对脚本：docs/delivery/local-iam-import-verification.sql，5条查询已在本地只读事务实际执行通过，检查目标、11张表计数、用户角色、启用/管理员数量、当前发布1454。脚本不查询密码哈希/Token；app_sessions在正常登录后自然增长不应固定为0。没有使用未知生产明文密码做实际登录验证，不声称已验证某个真人的原密码登录200。

详细安全证据存Codex artifact local-iam-import-20261020/import-evidence.json，仅计数/范围/校验结论，无密码哈希或用户资料。后续只在本地正常重新登录；不要因为本轮读取授权继续写生产或迁移生产会话。


## 2026-10-20 采购看板本地数据已导入

负责人授权全量采购看板依赖复制到local 127.0.0.1:55432/szzsbj_dev/public。源生产只读，未重新采集领星；采购来源最新观察时间10-17 18:00:43，不能把10-20本地重算时间视为采集时间。27张非空来源表及完整FK父记录、每条相关记录最新血缘已导入，人工覆盖源为0。核心结果：DWD计划1119/采购单784/明细867，DWS看板867/周期652/重算后待处理711；店铺9、Listing3223、SKU当前资料1435、产品1301。接口只读真实本地DB合成鉴权联调200：看板867、待采购计划196、负责人17；店铺/负责人筛选和带收货详情通过，匿名401，真人浏览器登录态未代替验证。原国内仓1454/用户29保留，所有本地同步/定时/外呼关闭。没有改schema/env/认证/生产或部署。执行与逐表清单：PRPs/pmc-purchase-local-data-execution.md；Navicat：docs/delivery/local-purchase-import-verification.sql，7查询已实跑。仍dev、未提交推送。


## 2026-10-20 国内仓打包单审批本地M1

来源决策READY_FOR_PRP及负责人本轮授权；四表OPS发号/订单/分配+EVT事件，0050接本地0049，保留已有迁移及业务资料。候选来自当前入库MART×符合条件Listing；builder v2把既有ODS良品/锁定证明规范化到MART payload，本地重新发布保留旧版，当前1454行。GET不查ODS、不调用外部。8个API见pmc-domestic-packing-approval-api.md；POST独立动作权限，可信账号隔离、幂等/并发库存/统一北京日发号/不可变事件。前端真实列表、审批弹窗、筛选/重试/分页及历史审计已接通。所有写入仅本地验证is_test=true，生产写保护；原采购与IAM保留，未自动授权角色。AD/manual/OWS/装箱/六态为后续切片。验证与逐表记录：docs/delivery/pmc-domestic-packing-approval-verification.md。继续dev，未新建分支/提交/推送/部署。

最终本地验证：待审44（阻断6），3通过/1驳回、3分配/4事件；当前入库1454、历史总2908。57后端通过/3跳过、6前端单测、真实本地E2E1项及UI契约2项均通过；临时验证服务已停。详细交付与逐表影响见docs/delivery/pmc-domestic-packing-approval-verification.md。

## 国内仓打包审批M2：最终手工流程（2026-10-21）

2026-10-21，当前dev，本地127.0.0.1:55432/szzsbj_dev。最终范围是手工添加打包单与审批前同SKU商品身份修改；系统打包单管理已按负责人要求删除。没有生产访问、提交、推送或部署。

流程：先选择当前批次看板的入库单×SKU，再选择同账号同SKU的有效Listing目标店铺/ItemID；GTIN/MSKU跟随Listing，不能自由修改SKU。填写数量、报关、收货仓备注和原因后，仅保存待审批申请，不发PK、不分配库存。通过审批时重新核对当前来源和Listing指纹、库存上限，并在单事务中发PK、分配原来源库存和写不可变审计；驳回需要原因。多个手工申请共用原入库库存池，可分批审批但不可超量。

跨店铺以当前批次看板入库单为依据，保存原始和目标快照，不要求不存在的领星审批/转移单，不修改领星库存归属。缺少报关信息默认不报关并标记default；人工选择标记manual。未知到货数量保持未知。全部审批仍受local-only/is_test保护，不创建领星OWS或调用WFS。

手工新增需独立packing-manual-create动作权限；页面只读权限不能提交。既有approve/reject动作和来源账号隔离继续生效，不自动授予角色或用户权限。

本轮本地历史：0051已执行，保留其迁移历史；0052接0051，已在全库备份并检查pg_restore目录后仅应用本地。0052确认OWS关联表为空后删除，停用3条系统管理动作定义；新增ops_domestic_packing_manual_requests，保存来源复合外键、来源/目标快照、数量、报关、备注、原因、操作者、请求JSON/哈希、账号幂等键和UTC提交时间。原发号/审批/分配/事件四表沿用；orders的原快照与最终身份字段用于审批，0051剩余兼容字段不代表存在系统管理功能。

负责人最新要求：后续本地开发不再自动新增或执行迁移编号。本次不增加0053，不回退现有0051/0052。未来结构调整记录SQL及影响；上线前必须单独整理最终生产迁移方案，从生产实际版本验证，不把本地迁移历史直接当作发布批准。当前代码依赖新表/字段，不能只部署代码。现有local-only审批保护也不代表生产写入已开放。

前缀 /api/pmc/domestic/packing-approval，复用标准success/data/error/meta/request_id响应。

|方法/路径|用途/参数|权限与校验|
|---|---|---|
|GET /manual/sources|入库单×SKU来源，keyword/page/page_size及既有PackingQuery筛选|页面读+来源账号；当前发布惠州仓；余额含本地分配扣减|
|GET /manual/{board_id}/options|source_account_ref，返回来源指纹与同SKUListing身份及listing_version|页面读+来源账号；不跨账号|
|POST /manual|source_account_ref、warehouse_id=16168、board_id、source_version、target_store_id、target_item_id、listing_version、qty、customs、rwh、reason、idempotency_key|manual-create+local guard；同SKU/当前有效Listing/可用量/原因；响应id和pending|
|GET /pending/{candidate_id}/edit-options|source_account_ref，读取候选与目标身份|适用于自动候选或手工申请|
|GET /pending、/pending/summary|沿用现有列表及统计，追加origin=manual待审行|手工来源变化时阻断，成功审批后退出待审|
|POST /pending/{candidate_id}/approve、/reject|沿用既有命令，approve扩展目标店铺/ItemID、listing_version、edit_reason|独立approve/reject；单事务幂等、并发库存、审计|

其余历史及事件接口保持。/packs及/orders/{id}/link、/void、/test-flag已删除。来源、Listing、库存或状态变化返回冲突而非假成功。完整原接口契约见pmc-domestic-packing-approval-api.md；具体模型以packing_schemas.py为准。

验收证据：docs/delivery/pmc-domestic-packing-approval-m2-verification.md。

## 2026-10-21 报关与操作列最终调整

下拉仅有“报关”和“不报关”，列表、手工添加、审批弹窗一致，没有可选“默认规则”。初次显示服务端自动结果，未修改时内部命令仍为default，并非前端第三个选项；用户选择后命令declare/skip，结果标记manual，随审批保存，列表暂存不直接写库。

优先产品purchase_remark（当前DWD产品快照所指原始成功响应，按商品ID精确匹配）。字段存在但为空视为无明确备注，默认false；字段不可用时回退同账号同SKU当前DWD所指ODS采购计划/采购明细item_purchase_remark/remark/plan_remark。否定词优先。采购兜底最新明确不报关优先，否则任一历史当前单据明确报关则报关，否则默认false。单据只读取DWD当前版本所指ODS，不能累加同一单据历史旧版本；拆分采购行去重。

既有MART payload新增customs_proof：value(bool)、source(default/product_remark/purchase_remark)、rule(domestic.customs.v1)、field、remark(最多500字)、ref(来源RAW引用或ODS记录UUID)、observed_at。Candidate映射customs_default、customs_default_src与customs_proof，来源证据进入candidate_version；default命令由后端取当前自动结果，人工选择记manual。订单现有customs_value/customs_src及JSON快照/不可变事件保存审批结果，不覆盖历史。旧无证据快照兼容默认false，不追写历史审批。

数据整理在既有发布流程完成，正常业务GET不访问RAW/ODS、不调用领星；CSV不带该新增数据库备注证据，不能声称CSV和本次备注富化字段相同。未改库存、商品身份和到仓日期。

本地备份后重建当前1454行发布版本，其中155行产品采购备注判定报关，1299行默认不报关；旧发布版本保留，MART历史总4362。迁移仍0052，无新表/字段/约束、无0053，历史4审批/3分配/4事件和用户29保留。

操作列“修改”普通按钮、“审批通过”蓝色主按钮、“驳回”普通按钮，统一间距和最小280px列宽（兼容已有窄列设置），权限/业务阻断逻辑不变。当前仅进行本地本模块验证，不进行全局测试；全局回归待用户后续功能全部完成后统一安排。

最终本地结果：60项本模块后端检查通过（含原入库发布兼容；现有Pydantic测试1个弃用提示），3项Playwright页面验收通过；相关前端ESLint通过，双选项实现阶段TS检查通过。本轮不是全局测试。一次与临时回滚E2E事务并行的后端运行出现2项发号锁等待超时；停止临时事务后单独重跑60项全部通过，未修改业务锁逻辑。

只读本地真实数据库、合成鉴权路由核对：pending HTTP200/44行（4 product_remark报关、40 default不报关）；inbound HTTP200/1454行。最终4审批/3分配/4事件、0手工申请/0合成MART、用户29。GOV3发布版本/MART历史4362，旧版保留；数据库版本仍0052。临时8012与4173验证服务已停止。普通用户实际登录态和全局回归不由合成鉴权验收替代，待后续功能全部开发完统一测试。没有提交推送、生产连接或生产修改。


## 2026-10-22 国内仓 0054 迁移安全补充验收（dev）

负责人本轮明确授权直接在 dev 修复剩余问题、不新建分支、不新增 0055，并确认旧版没有 extra 建表逻辑的 0054 从未执行。开始工作区干净，base c76208c。未提交、推送、合并或连接生产数据库。

补齐 ODS/0053/0054 的完整结构接管校验（列类型/长度/非空/默认值、PK/UQ、FK schema/动作/验证状态、CHECK、有序有效索引），ODS 部分缺表拒绝接管；0053 五表冻结建表参数 AST 对照不变。0054 保留双父依赖与 extra 建表，并拒绝危险删表降级。测试仅创建随机专用库且只销毁本进程拥有的库；CI 扩充 ODS/安全/静态链测试并拒绝跳过。

最终真实 PostgreSQL 14.24 验收：56 passed、0 failed/errors/skipped，170.39s。24 项链/业务 + 14 项 ODS + 13 项静态链/迁移环境 + 5 项库保护。空库和带合成 ODS/DWD/当前发布/MART 的真实 0049 均到 0054；旧表逐行快照不变、20 表存在且 ORM 可查、实际库存/额外分配/仓库列表通过、0052 非空 OWS 历史阻断、漂移与同事务 DDL 回滚通过。所有一次性测试数据库已销毁，独立测试实例已停止。全后端 Ruff lint/format 532 文件通过，app.main 导入通过；新 helper 定向 mypy（follow-imports=skip）通过，不代表全项目 mypy。

全部 62 个完整 revision：一根、一 head（20261022_0054_merge_walmart_identity_and_domestic_packing），无重复、缺失父节点、孤立或循环；国内仓 0047–0049 文件 Blob 与开始 HEAD 一致，未改历史 ID/版本表。完整文件清单、依赖链、20 表正式来源、命令、风险和生产申请前置项见 docs/delivery/domestic-chain-0054-validation.md。

待负责人审核后自行决定提交/推送与 PR #242；本轮未发布修改，不能声称 GitHub PostgreSQL 16 已验证。生产实时版本/结构及 staging 已执行 0047–0049 Blob 尚未核实。若有非空 OWS 历史保持原版本，先审查业务归档/迁移方案，禁止清空/stamp 绕过。0054 仍是建议目标，不执行任何生产迁移或部署。

## 2026-10-27 PR #260 Listing 监控 RAW 投影与预览修复

负责人批准在现有 PR #260 分支中完成 Listing 计算修复与监控 RAW 消费。实现保持一个统一 RAW 事件模型：`raw_walmart_monitor_events` 经过不可变 L3 观察表 `std_walmart_monitor_listing_observations`，再投影为 L9 当前态 `mart_walmart_monitor_listing_current`。Listing 查询仅按 `source_account_ref + store_id + item_id` 覆盖标题、划线价、在售价、类目、购物车状态、Walmart 卖家、是否被跟卖、评分、评论数和品牌；监控值为空时回退原 Listing 值，显式 `false` 和 `0` 不会被当作空值。监控来源、图片、错误码、RAW 事件标识与原始类目不进入页面响应。

一个页面结果对应多个稳定目标身份时会在同一事务内逐目标投影。最终失败事件保留 L3 证据，但不会覆盖最后一次成功的 L9 当前态。受控历史回放脚本默认回滚，生产提交还需要显式开关与确认令牌；本任务未执行数据库迁移、RAW 回放、同步、外部 API、部署或生产访问。

PR #260 原有预览同时修复：批处理固定使用同一规则版本、UUID keyset 分页、所有排除生命周期清除等级候选、监控日观察作为生命周期证据，以及 Celery 调度 advisory lock 在物理连接上跨提交保持。财务证据完整性仍会阻止正式等级发布；本切片不启用正式发布或生产调度。

验证：定向后端 `53 passed`；合入最新 main 后完整后端 `1825 passed, 127 skipped`；完整前端单 worker `61 files / 292 tests`、lint 和 build 通过（lint 保留 main 既有 1 条 Hook warning）；Ruff `659 files` format/lint、应用导入、回放 CLI help、Alembic 单 head `20261028_0066_walmart_monitor_listing_projection`、离线迁移检查、rule-pack 与 PR 净差异检查通过。集中 mypy 仍被仓库既有 repository/service 类型债务阻断，新增监控投影文件没有直接报告的新错误。所有验证使用合成数据，没有输出或提交商品标识、账号、Token 或 RAW payload。

## 通知规则中心 V2 · 本地候选
- 入口为设置 → 业务配置 → 通知规则。复用现有导航与 PageShell。旧版草稿和采购计划试点继续单独管理。
- 见 PRPs/notification-studio.md、docs/api/notification-studio.md、docs/data-sources/decisions/notification-studio.md 与 frontend/public/help/notification-studio.html。
- 0125 合并两个历史迁移分支。隔离库从 stamp 0122 升级到 head，空库回退至 0122 后重升。没有验证全历史链。经用户授权，本地仅在新 schema szzsbj_notice_local 中用 Alembic Operations 依次执行 0123、0124、0125 的 upgrade，不写 public 的版本记录。开发进程 PGOPTIONS 需要 -c search_path=szzsbj_notice_local,public。不要在 public 空版本表上直接升级或 stamp。
- 后端通知与 Alembic 132 通过，Ruff 32 文件通过。前端 5 个文件 30 项通过，Playwright mock 7 项通过，另有浏览器 → 真通知 API → 隔离 PostgreSQL 的上线暂停回读验证（合成身份、目录，替代外发开关，未调飞书）。定向 lint 与构建通过，存在旧组件弃用和大包警告。
- 本地未启动外发和 worker。业务查询仅核对字段。采购、任务用合成种子验证投递逻辑。未验证真实飞书回执、生产权限配置、真实数据刷新覆盖或超大数据量。仅本地候选，尚未提交、发布。

### 2026-12-19 编辑器增量
- 页面选择限于 8 个已接入数据源，合计 56 个字段选项。库存预警来源为 Listing 当前快照。消息字段和正文变量按页面校验。机器人复用集成配置，目录可独立读取。外发关闭。
- 后端通知及迁移测试 134 通过，追加机器人加密与目录场景后定向复跑 test_studio.py 8 通过。前端 Vitest 29 通过，Playwright 7 通过，另用真实通知 API 与隔离 PG 跑通浏览器测试，目录和机器人在浏览器中为模拟接口。连接创建、加密和停用单独使用隔离 PG 验证，未对外发送。
- 保存校验会定位缺失字段，Listing/库存预警按授权账号与可见快照的交集给出唯一建议。三类通知对象可同时多选。Playwright + 隔离 PG 验证六目标草稿保存与回读，目录及连接选项为模拟，未实际投递。

### 监控范围更新（取代此前账号建议）
新规则默认绑定保存时的授权来源集合，原单来源规则不扩张。页面可选店铺、负责人或 SKU，具体以 scopes 为准。指定范围无匹配时不会退化为全部。高级设置中默认 1440 分钟。定向 pytest 8 通过，Playwright 模拟与隔离 PostgreSQL 联调均通过，合成目录，未外发。当前本地 5189 转发到 8015。

### 2026-12-19 单次试发补充
此前未外发的记录对应开发测试阶段。应用户要求，使用本地草稿及示例值，在一次性进程中调用通知投递逻辑，向一个群机器人、两名个人各试发一次。三次均获接口成功响应，用户确认看到群和个人消息。没有验证定时自动投递。规则仍为草稿，常驻服务外发关闭，未部署。
## 2026-12-21 通知中心试发与自动发送
- 本次只更新通知中心。API 的 trial_enabled 和 auto_enabled 对应两个不同操作，outbound 兼容旧页面。管理权限沿用原有超级管理员校验。
- 新建或修改规则时可直接从页面选择对象，无需在服务器维护名单。校验规则见 docs/api/notification-studio.md。应用目录读取失败会阻止相关消息，发送记录保留原因。试发只写带标记的发送记录，不创建规则版本。
- 生产发布前请确认既有运行中规则、积压的消息及 API 与 Worker 的开关一致。生产未配置总开关时，本版本允许手动试发和运行中规则的自动投递。如需仅试发，将 NOTICE_STUDIO_AUTO_ENABLED 设为 false。显式 BUSINESS_NOTIFICATIONS_OUTBOUND_ENABLED=false 可紧急停发。非生产未设置总开关时默认不投递。
- 回滚先关闭总开关，检查未完成的投递，保留历史记录，再回退页面、API 和 Worker 版本。无新迁移。本次只做本地隔离测试，不含真实外发或发布。

## ads-billing-1223 · CN2501 单店隔离试点

- 基线 cc52262f，e6da，codex/ads-billing-cn2501，主执行角色后端工程师。任务登记见 docs/tasks/TASK_REGISTRY.md。未提交、推送或上线。
- 负责人批准产品与单店接口 PRP。后续指示暂停紫鸟实测，除非重新明确授权不得连接或启动。已有尝试在等待登录时取消，未写入真实账单。不要结束用户已有的紫鸟进程。
- [API 与操作手册](docs/api/ads-billing-cn2501.md) 说明边界。Alembic 0133、任务目录与调度、领取和租约、队列发布、页面与门禁已在分支开发。Windows 的 agent.py 用 Python 3.13，外部已有适配器使用其独立环境。Windows 端单次执行和显式监听为两个模式，默认不常驻。整包中断恢复使用当前 Windows 用户的 DPAPI，未实测。外部 workspace、现有批量脚本与密钥均未改。
- 本机隔离 PostgreSQL、Redis、Linux 容器和一笔模拟账单已验证手动派发、重复领取、跨店拒绝、回执重放、新增及未变化、核对失败保留旧数据、页面明细。测试映射 pilot:CN2501 不可用于正式业务。12 个 pytest、Playwright、TypeScript、ESLint、Ruff、模块 mypy 通过。尚未证明真实登录、采集、断线恢复和定时运行；未执行完整 CI。
- 下一步仅在解除暂停之后核验专机空闲和账号授权，再做单店实采。测试库内含合成行，实采前务必使用全新隔离库。禁止把模拟行作为真实历史。

### 2026-12-23 · CN2501 Windows 已下载文件
已按用户确认仅本机读 CN2501 现成导出，未运行紫鸟。独立库 ads_cn2501_files（0133）与模拟库分离。手动派发三次均 published，首批 56 张、2,664 行，后两次写入 0。任务锁与暂存正文已清空，定时与配置关闭。页面验证首张明细 81 行。Windows 入口与限制见 docs/api/ads-billing-cn2501.md。247 仍为模拟数据。外部脚本无变化。多店待确认交易金额与抵扣后净额差异、空抵扣值及非 PAID 状态。

### ADS 账单八店扩展 · 2026-12-23
已确认本机两日观察与八店查询、正式环境受控导入。0134 合并现有 PMC 迁移，0135 注册查看权限。真实八店导出已在隔离库核对，测试跨店拒绝、重复入库、金额差异及计划任务离线预演。设备接口仍只供本机单店。正式映射、生产导入与核对等待负责人合并部署。操作及回退见 docs/api/ads-billing-cn2501.md。禁止使用临时店铺 ID 写正式库。

## ADS 八店美元账单校正（2026-12-23）

负责人确认现有八个 Walmart 广告账户的账单均为 USD。按店铺编码与广告主 ID 绑定校验美元批次及明细。领星店铺币种仅为主数据属性，不作为广告账单币种或换汇依据。保留正式店铺唯一匹配、金额核对和来源权限。部署后复核版本与迁移，逐店预览再提交。回退代码即可恢复原校验，已导入数据按批次另行核对。

## ADS-RECON-1223 广告对账一期

从 e26b7bbb 单独开发。见 [PRP](PRPs/ads-billing-reconciliation.md) 与 [接口契约](docs/api/ads-billing-reconciliation.md)。广告 SEM → ADS账单，具备广告和结算利润查看权限后按来源与店铺授权交集查询。账期按完整周期比较，扣款候选在交易日前后各 31 天检索，遇到同额冲突、缺页或信用卡支付需另行查证。差异页选择原因，点击行展开证据。无自动核销或利润改动，无新迁移。回退本提交即可。

本地 Python 3.13、Node 24 验证。ADS 与结算广告相关 pytest 75 项、Vitest 7 项、Playwright 2 项通过。变更范围 Ruff、定向 mypy（静默跟随依赖）、前端 ESLint 和 TypeScript 通过。隔离 PostgreSQL 迁移至 0135，事务内合成账单验证抵扣、扣款周期、缺页、日报缺失与失效流水，随后回滚。未连接生产，未触发采集。由负责人合并。

## 2026-12-24 Walmart 对账报表分页

- 详见 PRPs/walmart-recon-pagination.md。现有同步按字节翻页，原始数据逐页保存，历史补页只更新证据。接口、权限、表结构不变。
- 隔离 PostgreSQL 账单和报表契约 165 项通过，Ruff、同步代码 mypy 和页面 ESLint 通过。单店单期只读核对完成。生产旧通道拒绝请求，正式定时任务须在发布时复核公共网关路由。
- 合并不触发历史写入。回退应用版本不会自动还原已写入的数据，补历史前须对目标期留存备份。

## WFS 账期核对、原行平账、审批与利润准入（2026-12-24）

负责人确认开发，审批与利润准入保持关闭，首个适用账期上线前另定。基线 5218145c。按依赖顺序审查 codex/wfs-period-review-prp、wfs-period-read、wfs-period-ui、wfs-amount-edits、wfs-amount-ui、wfs-period-approval、wfs-review-ui、wfs-profit-gate（均为 codex/ 分支）。本地联调，未发 PR 或发布。

- [方案](PRPs/finance-wfs-period-review.md)、[数据源](docs/data-sources/decisions/finance-wfs-period-review.md)、[操作说明](docs/sop/finance-wfs-fees.md)、[WFS 接口](docs/api/finance-wfs-fees.md)、[利润接口](docs/api/finance-settlement-profit.md)。
- 上线前核对 0136–0138 迁移和店铺授权。原有金额读取也要求 field:finance:wfs-fees:amount，未获授权可能返回 403。编辑、初审、终审分别授权，不自动分配。不得先行填入生效规则。未启用时利润沿用原额。
- 启用后有效初审允许重算，撤审或来源变化后汇总隐藏失效快照。仓库无正式月结写入口，现提供 approved_periods(closing=True) 校验。接入时在同一事务内校验终审、归属及已发布快照，再落月结锁。
- 本机隔离 PostgreSQL 合成数据。三模块 pytest 868 通过、13 跳过，补充快照验证后店月回归 130 通过、5 跳过，统计有重叠。另跑 WFS 迁移测试 2 项及无业务历史的 0138 → 0135 → 0138，规则表仍为空。Windows 使用仅供导入的 fcntl 占位，未验证 Linux 网关锁。Ruff 通过，店月已有 mypy 问题与基线一致，需在 Linux 完整 CI 再核验。Node 24 下 Vitest 53 项、Playwright 模拟接口 3 项、TypeScript 和 Vite 构建通过。
- 回退先暂停写入及受影响月份发布，保留审批事件、编辑版本和有效金额读取。存在业务历史时勿直接降表。正式启用前补齐完整 CI、权限实测、真实月结接入和首期确认。

## 247 独立预览 · WFS 审核入口

8188 前端补丁沿用 579c0ced 后端。店铺和账期选项展示已有 store_name，对账状态收至下拉，分类明细从详情进入。按审核动作权限显示单行和批量菜单，超管沿用通配权限。无生效规则时可展开查看操作与禁用原因，不创建审核记录、不启用自动审批或利润准入。已跑 TypeScript、ESLint、Vite 和 3 项 Playwright 模拟接口测试。仅更新预览静态文件，保留旧入口供回退。

### 8188 审核菜单调整

批量和行内下拉只展示已授权的六项动作，退回标红。选定操作后在确认框检查账期、阶段、金额等条件，任一期不合格均禁止本批提交。无选中行时禁用批量入口。沿用原权限和启用范围，不变更审核、利润配置。回退可恢复 7e7a4310 静态入口。

### 8188 账期范围和报表拉取说明

账期筛选使用已有 period_start_date / period_end_date。单期隐藏重复全选行，多期沿用订单审核的按日展开，店铺范围不一致时逐行展示。页面拉取由 walmartWfsFeeReports 排期，当前筛选不传入。只读核验 8188 任务关闭，未调用拉取接口。仅发布静态资源，回退可切回 3f156412 入口。

## WFS · 247 独立副本闭环及同步整合

分支 codex/wfs-247-loop 已纳入 origin/main aa83a4af（#510、#513）。冲突在 ReportSync.tsx，保留定向自动跟进、取消识别和实际仓储区间。前端指定补拉复用任务中心，仓储与结算范围分开预填。自动初审单独要求 SZZSBJ_WFS_AUTO_FIRST_ENABLED=1 和适用审批规则。当前均关闭，利润准入关闭。

仅在 247 的 wfs8188_preview 补入三店同一账单日的 576 条有效 WFS 原行、150 条缺少的对账侧费用、8 条文件元数据和 3 条已完成结算窗口。未复制客户资料、原件、在途任务或生产会话。样本不是完整生产镜像，不能用该副本发布财务结果。原测试站与生产未写入。

镜像 87e91e2b 在独立容器内用测试身份、单连接外层事务与保存点验证。HK2615 容差内自动初审、人工审批及同人终审拒绝。CN2603 超差拒绝，已有行预览平账后自动初审，编辑人不能终审。上述两店缺全量账单，店月保持 bill_lines。CN2501 缺入库专报时拒绝，通过仅在测试事务内使用的模拟入库 CSV 和 6 行只读生产成本补充，验证初审后店月利润与生产两期合计一致、待分摊阻断终审、公司承担、人工重审、终审、月结准入和撤审后停止展示。未写正式月结，仓库仍无正式月结写入方。所有模拟数据、平账和审核已回滚。测试未发出 Walmart 请求。副本禁止外联、定时和真实补拉，外部服务验收仍需另行安排。

后端 pytest 377 通过、2 跳过。Vitest 68 通过。TypeScript、ESLint、构建通过。5 项 Playwright 本机及 8188 静态资源模拟接口通过。回退可用副本原 dc-579c0ced 与 index-9c10ee71.html，保留样本和历史。未改生产权限、迁移或主线。

## WFS 金额确认与人工审核（54a7240e）

替代 87e91e2b 的自动初审。旧开关无效，系统只能确认整期金额。完整来源且差额绝对值小于 0.015 USD 时自动确认。超差用 adjust 逐期确认并填写原因，不改原金额。确认与审批分列，财务 review1、review2 分人审核。无规则时仅展示核对结果。首个生效账期未定，利润准入关闭。无迁移、无新授权。回退前保持规则和旧自动初审开关关闭，保留历史事件。

本地 PostgreSQL 224 通过、2 跳过，前端单测 56 通过、Playwright 模拟接口 6 通过。247 独立测试副本事务核验 HK2615 自动确认、CN2603 差异确认及两者禁止跳审、初审前阻止利润准入、终审分离与撤审。CN2501 缺入库专报时拦截，模拟补报及临时补充成本后复验人工初审、店月利润、终审及撤销。规则、审批及临时补充均回滚。无正式月结操作。

247 独立副本 8188 后续按负责人指示开放全部测试账期人工确认、初审和终审，利润准入仍关闭。两期真实数据通过接口事务验证并回滚测试动作。生产首期未定，迁移不插入生效规则。整合 main 26f7233f，保留结算补齐及 ADS 登记。

## WFS 入库运输跨期修复（PR #517）

按已确认 PRP 的入库专报与结算汇总不重复要求，入库按货件及专报区间核对结算原额，唯一账期且精确守恒才替换，未匹配保留未归期。跨期时同步分摊子行，复核编辑冲突，重算两侧分类和确认状态。仓储维持原规则。已核实的历史记录保留。无新表、权限、外部任务或新生效规则。

脱敏货件样本在隔离事务重放两轮，确认匹配、同额异货件恢复和缺结算待核。专项覆盖导入顺序、重传、撤回、锁定、金额差异、多期及分摊。PostgreSQL 回归 488 通过，2 个国内仓用例跳过。上线不自动改写历史。须单独获批后在指定未月结账期按店加锁，重放相应报表或补齐账单，并复查新旧账期及历史审批状态。回退时停用受影响导入，保留原报表和人工版本，禁止按整期覆盖入库汇总。

## ADS 对账查询与抵扣组合核对 · 2026-12-24

- 沿用 ADS-RECON-1223 的数据源和权限。按已选页的日期与来源 ID 读取观察数据，保留冲突和多页校验。新增 0139 来源页并发索引，基线 0138。隔离 PostgreSQL 14 升降级通过，多页八店查询 11 月和 12 月中位数分别为 2.825 秒和 2.061 秒。生产未建索引。应用回退可保留索引，迁移回退及中断处置见 PRPs/ads-billing-reconciliation.md 末节。
- 同店同报表同日且平台交易周期一致的原扣款和广告返还，须双源唯一，再与账单抵扣及含税应付核对。原金额、正向返还与净额分列。仅作只读候选，不自动审核、核销或更改利润。
- 隔离库后端 139 项、广告前端 22 项、Playwright 2 项通过。上线前核对原扣款净额计算，冲突时检查未关联流水。既有日报任务的定向补数独立验收，不随此 PR 部署。

## ADS 八店每日派发 P0 · 2026-12-28

分支 codex/ads-daily-queue 从 6d5ff2bb 独立开发。已获准本机隔离联调，未获准提交发布或启用。见 [PRP](PRPs/ads-daily-queue.md)、[数据源决策](docs/data-sources/decisions/ads-daily-queue.md)、[启用与回退](docs/runbooks/ads-daily-queue.md) 和 [接口](docs/api/ads-billing-cn2501.md)。

- 使用现有任务中心按店创建运行。设备通道默认关闭，启用后定时由任务中心掌握。后端 daily.py 处理回传与幂等发布，progress.py 仅装配授权来源记录。Windows listener.py 复用现有现场适配器，采集成功仍须等待数据库回执。无新增迁移或公网设备接口。
- 隔离 PostgreSQL 和 Redis 以合成数据验收。backend 下 ADS_LOCAL_LAB=1 配合测试专用数据库 ads_daily_test、本机回环 Redis 56592 和队列开关，运行 pytest --noconftest -q tests/test_ads_daily.py tests/test_ads_billing.py，20 通过。包含模拟调度和设备、消息重放、无变化、超时、跨店拒绝、乱序补片和错误隔离。Windows unittest 7 通过。DPAPI 和 Redis 领取已实测，安装程序仅在模拟目录 -WhatIf。未安装常驻监听，未运行紫鸟。
- 前端数据中心 Vitest 106 通过，Playwright ads-daily.spec.ts 1 通过。tsc、定向 ESLint、Ruff 和五文件 mypy 通过。额外检查 celery_app.py 与 integration_sync/service.py 有 6 条既有类型错误，基线对照一致。
- 未做真实跨机 TLS、设备 ACL、Windows 登录后重启、生产用户、真实采集与次日 06:00 验收。需独立审批提交 PR、生产配置和部署启用，先单店再八店。无本机数据库常驻要求。
