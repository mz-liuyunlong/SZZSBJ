# Walmart 官方 API 统一授权执行网关与凭证隔离 — PRP

- 日期：2026-12-14；PR #404，沿用原分支。
- 基线：main a6cc75f4；旧 2026-12-08 PRP 保留在 Git 历史。新方向仅为经过平台授权的托管执行和最小权限，不以改变网络身份规避平台账号关联、限制、封禁或审查。
- 负责人批准代码专项；真实 API、账号授权、云端资源、部署、合并、生产数据和历史回填不在本次授权范围内。
- 主执行角色：Backend Engineer（AI）；负责人执行服务器、腾讯云的部署与测试，审批并合并 PR。AI 负责公共层代码、CI、流程、脚本、审计与证据，不代为操作生产。各业务负责人独立负责各自模块接入。

## 1. 目标和不可违反的安全约束

主服务器只提交已授权、签名的业务操作，凭证由云端受保护执行角色在内部使用；业务结果返回原有业务链路。主服务器不能读取长期凭据或 Walmart Access Token；主服务器持有的云端 STS 调用身份、应用签名私钥属于另外的敏感权限，必须最小化、轮换且不回显。
- 主服务器 CAM：禁止 SSM 读、SCF 代码/配置/别名/角色修改及 CAM 提权。负责人转交的腾讯云答复明确 Invoke 为操作级授权，函数名称及版本参数不构成资源级隔离。必须另行验证有效权限边界、继承策略与信任链；未验证不得启用候选通道。
- SCF 角色：仅本租户自己的指定 SSM 资源与必要权限；不接收调用者传入密钥、任意主机、任意授权头；凭证不进入主服务器、日志、数据库、任务队列和错误响应。
- 云端独立核验签名、有效期、身份、操作权限、风险、参数及防重放；写入审批、业务账本与不确定结果处理不得降级。主服务器受侵时仍需限制可执行能力。
- 保留真实业务数据口径、任务中心、费用与利润规则、生命周期规则；不改无关 Redis、通知、AI 关键词任务；不改生产环境，不新增迁移。
- 平台授权及适用多账户管理规则是正式接入门禁；未核实不得开通真实调用。网络测试结果不能证明账号独立或完整租户隔离。禁止未授权备用路线。

## 2. 范围与责任边界（2026-12-14 负责人确认）

**本 PR 仅建设 Walmart 公共 API 基础设施、安全能力、通用传输、标准部署及接入文档。**

- 保留统一授权入口、云函数执行协议、凭证隔离、权限及风险门禁、签名、防重放、通用限流与错误处理、JSON/PDF/ZIP 响应、部署包与配置工具、公共层测试、兼容性回归。
- 财务 WFS、PMC、Listing、SEM、库存、订单、账单等具体业务模块的接入、迁移、启用、专属业务审批与数据验收均不在本 PR 范围；由相应业务负责人另行安排。不得为完成本 PR 修改其运行代码、数据库、业务规则、配置或调度。
- 审计现有调用依赖仅用于公共契约兼容性评估。业务回归测试仍需保留；不将业务迁移作为本 PR 完成或合并的前置条件。
- 公共接口交付须包含调用方式、权限要求、输入输出、稳定错误码、限制、兼容性及接入示例。禁止将内部通用客户端暴露为任意调用代理。
- 公共能力验收不等于批准任何业务调用。已获授权的旧线路保持不变；不自动禁用旧接口、撤销业务依赖的角色、退役 SSH 或切换生产通道。旧线路退役由相关业务负责人在接入验收后另行申请。
- 负责人负责服务器及腾讯云实际部署和测试；AI 提供命令、配置模板、离线验收代码及结果分析。不得将外部账号授权、真实权限配置或云端实测记为 AI 代码已完成。

## 3. 证据和现状

- #364 已合并：SCF 通用 v4 签名传输，SSM、Token 交换在函数中；但 `generic_executor.py` 和 `scf_runtime.py` 的历史 v4 不执行完整业务权限门禁。
- #427 已合并：WFS 费用报表在 `report_sync/store_route.py` 强制依赖子服务器路由，保留调度、白名单、文件及暂停语义。
- #424 已合并：PMC `gateway.py` 强制子服务器执行，保留审批、审计、账本和防重复。
- #439 已合并：Token Broker 交付工具，历史方案会将短期 Token 返回受信任主服务器进程；保留现有已授权旧链，不新增部署。
- #404 旧方案为 Token-only SCF/SSH；此次仅负责公共接口与安全基础设施，业务迁移移出专项。正式接入仍须确认平台授权及相应接口契约。
- 数据源决策 `docs/data-sources/decisions/walmart-official-api-foundation-decision.md` 仍有未决项。本切片不新增数据源、真实调用、业务 API、数据库字段或任务。未获授权的业务迁移阻塞。

## 4. 本次已提交的防御性代码切片

- `generic_executor.py`：在签名验证后、传输执行前调用云端授权限制。
- `scf_runtime.py`：新增显式 restricted-read 模式，精确 GET JSON 路径及 query key 限制，拒绝 body、写入和旧协议绕过，要求共享 replay；错误不回显策略。
- 保持 legacy 默认兼容，未开启新模式，不变更网络传输、业务入口或现有生产函数。legacy 不具备新安全边界；不能作为完成迁移的证据。
- `test_generic_protocol.py`：离线测试策略拒绝、允许、非法配置、旧协议及共享 replay 门禁。完整 preflight 与 CI 尚未验证。

## 5. 任务与责任清单（待实证逐项签核）

| 阶段 | 任务 | 责任人 | 状态 |
|---|---|---|---|
| P0 | 网络基础连通、单/双出口样本、严格 SNAT 阻断（负责人提供截图） | 负责人 | 基础实验完成；非生产授权证据 |
| P0 | 最新 main、历史 PR、核心源码审计 | AI | 核心审计完成；全仓调用清单待完成 |
| P0 | 实际账单、平台授权及接口权限、生产版本与 CAM 证据 | 负责人执行 / AI分析 | 待核实 |
| P0 | 有效 CAM 权限边界、SSM、SCF 修改、IAM 负向验收与执行角色范围 | 负责人提供脱敏证据，AI分析 | 实际隔离未验收；Invoke-only 不证明函数级隔离 |
| P1 | 敏感响应、短期凭证仅在受保护环境、错误与日志、独立权限、防重放 | AI | 本切片部分实现，需 CI、跨实例验证 |
| P1 | 主服务器受侵模拟、签名密钥轮换、跨租户拒绝、审计和告警 | AI | 待完成 |
| P2 | 唯一授权网关、契约映射、风险、参数、写审批、幂等、限流、错误与失败语义 | AI | 待完成 |
| P2 | 大文件安全回传、完整性、访问控制和留存；无未授权 fallback | AI | 待完成 |
| P3 | 标准部署包、manifest SHA256、版本/别名回滚、配置校验、可重复离线构建、操作 SOP | AI | 待完成 |
| P4 | 公共调用契约、接入指南、既有调用依赖清查及兼容性回归；不修改具体业务模块 | AI | 待完成 |
| P5 | 同一分支 PR、CI、完整预检、自审、交付、负责人合并 | AI / 负责人合并 | Draft；CI 未核实 |
| P6 | 云端部署与测试（版本、凭证隔离、拒绝、授权只读、并发、回滚） | 负责人执行，AI给流程/代码 | 待批准 |
| P7 | 公共层服务器部署与测试（五服务、队列、STS、权限负测、公共接口及回滚） | 负责人执行，AI给流程/代码 | 待批准 |
| P8 | 公共基础设施交付、接口接入文档、公共验收报告及成本核查；旧业务迁移和旧线路退役不在范围 | AI设计/分析，负责人操作 | 待完成 |

## 6. 验收与回滚

先离线测试：根目录 `bash scripts/ci-preflight.sh all`；后端 `uv run pytest -q tests/integrations/walmart/test_generic_protocol.py`，以及现有 Walmart 全量、WFS、PMC 回归；用 mock 验证未授权请求不读取 SSM、无敏感返回、无重复写。
本环境没有完整 checkout，未执行 preflight；不宣称 CI 通过。PR 保持 Draft。
正式验收只在负责人确认平台授权、有效 CAM 策略、共享 replay、完整调用清单及云端版本后进行；不得用真实密钥做开发测试。任何破坏性权限负测使用策略模拟或隔离测试资源，禁止对生产执行真实写入来验证拒绝。
回滚本切片可撤销代码及文档提交；没有迁移、生产配置或云资源变更。新策略不默认启用，不得通过取消安全限制或切换未经授权的路径掩盖验收失败。

### 后续安全验证增量

- 通用执行器异常状态只允许稳定 Walmart 错误码形状，其他错误返回通用失败码，不返回原始诊断文本；不能代替凭证内容检查和日志审计。
- 实际解压后的 Python 3.10 ZIP smoke 增加 restricted-read 拒绝写入及旧协议、合法模拟读取、独立 verifier 复用共享文件 claim 的重复请求拒绝。所有请求均为 mock；不代表真实 CFS 跨实例部署验证。
- 2026-12-14 上一 SHA 的 CI（49210026780）后端在 Ruff 格式阶段失败；已按原始日志修复断言格式。新提交需重新验收，禁止沿用旧测试结果。

### 部署制品完整性检查（离线）

- SCF executor ZIP smoke 在解包前核查应用源码清单、仓库源文件 SHA256、manifest、入口文件，以及重复路径、越界路径、符号链接、可疑凭证文件名和解压体积上限；不更改生产运行逻辑。
- 输出整个 ZIP 的 SHA256 供审核人关联受信任 CI 记录。仅证明制品与该次检查的源文件一致，不能代替签名、依赖供应链审计或真实权限验收。新提交的 CI 尚待核实。
- 主服务器/云端真实验收仍须由负责人执行，并先确认平台授权及有效权限。任何配置以最小权限和合规接入为目标，不用于规避平台控制。

- 制品校验复审补齐三处 package initializer 的精确内容核对，并拒绝非规范 ZIP 路径；同一离线 smoke 构造五个篡改/非法文件样本，必须在导入与解包执行前拒绝。此改动不涉及云端资源、业务调用或网络线路。最新 CI 尚未完成，不能视为验收通过。

### 云端授权配置防误用

- 受限只读策略拒绝重复 JSON 路径键、重复查询键、空白及控制字符、超过 64 KiB 的策略；复用现有通用请求校验以拒绝非法路径及认证凭证类查询键。
- 非法配置仅返回稳定错误码，不读取真实 SSM 凭证、不扩大允许范围；旧协议和默认运行配置保持不变。
- 新增六项非法配置离线回归。此项只加强现有授权限制，不提供新的调用线路或真实接入能力；最新提交待 CI 验收。

### 主服务器签名文件安全验收（只读工具）

- 新增 `backend/scripts/audit_walmart_signing_key.py`：只读取文件元数据，不打开私钥，不输出路径或内容；检查文件类型、所有者/组、权限、链接数和大小。该检查不修改任何文件或配置，也不证明 PEM 有效、父目录权限、ACL 或实际 CAM 权限已经合格。
- 使用合成文件执行专项 pytest，11/11 通过，compileall 成功；提交文件 blob 与测试文件一致。完整项目 preflight 未运行（无完整本地 checkout），最新全量 CI 仍须验收；保持 Draft。
- 现有 `test_protocol_v3.py` 已包含公钥轮换、旧 key 撤销、PEM roundtrip；复用现有测试，不另建签名协议。实际环境验收仍由负责人执行。

### 2026-12-14 公共安全切片交付状态

- 负责人确认 Walmart API 已授权；实际接口权限范围及适用多账户管理政策尚未独立核实。
- 跨账号调用角色截图与单一关联策略已核对：`scf:Invoke`、`Resource: *`、来源角色受信任、无控制台访问。仅为静态策略证据；有效权限、继承、旧 Token Broker 可达性及执行角色权限仍未验证。
- `0f38cd7b`、`27af94c3`：受限模式仅返回固定上游错误码及 HTTP 状态，并拒绝未审核的异常码；新增 mock 回归，历史兼容模式不变。
- `3c178fac`：新增离线策略快照审查脚本及测试。脚本只比较已脱敏 JSON 与已审核的静态策略形状；即使匹配也明确输出未验证有效权限、Broker 访问和启用审批，返回非零状态。不得将其用作自动启用门禁通过凭证。
- 开发阶段负责人批准将完整本地预检集中至最终验收；上述新提交的完整测试结果尚未核实，不沿用旧提交的 CI 成功记录。当前仍为 Draft。
- 通用限额参考实现未接入正式网关，不能视作生产分布式限流完成。后续如需限额保护，应基于平台认可的账号、应用及接口配额统一控制；不得通过不同 IP、出口、身份或路由拆分配额或规避平台关联审查。
- 合并前：对齐 main，完成适用的完整预检及当前 SHA 的 CI，独立审查旧模式兼容性和变更范围。部署后实际 IAM/ACL、旧 Broker、共享防重放测试必须与代码验收分开记录；在平台政策及实际权限边界明确之前，不批准新通道启用。
- 本切片不交付用于隐藏共同控制关系的多出口路由，不提供绕过平台限制的部署或切换工具。现有业务与生产配置未改变。


### Public foundation closure increment (candidate)

The owner requested completion of common CRUD contract transport, read/write
recovery and integration documentation. This increment retains the existing
approval and credential boundaries and adds opt-in same-envelope approval,
reviewed read-semantic POST approval, bounded report ZIP/204 handling, typed ZIP
result propagation, offline coverage inventory, bounded GET page retry and
checked reconciliation of the same unknown ledger attempt. It does not implement
unreviewed official endpoints, provision the independent approval adapter, migrate
business modules, or approve cloud activation. Verify actual provider operation
coverage, independent approval adapter, real cloud permissions/replay/quota,
full preflight and current SHA CI before release. No production changes or migrations.


### Public foundation phase 2 candidate

Add documented narrow inventory/price/retirement/subscription-status contracts behind
existing independent approval and cloud allowlists. Add offline catalog classification
and optional metadata-only read-scan recovery. One-use inventory cursors must not be
replayed; safe restart reads from the beginning. No production environment changes,
new access grants, or business migrations. Real sandbox/owner acceptance remains
required. Remaining unmatched contracts and immutable-snapshot resume are not complete.


### Final public-foundation candidate: remaining five tasks

Add explicit manual owner-side exact-event publication and main-side private receipt
handoff, opt-in shared durable scan session exclusion with supervisor CAS recovery,
shared catalog-family definitions and registry parity tests, conservative protected
ledger handling, and consolidated current handover instructions. No new business
endpoints, migration, service, production route or configuration is provisioned.
No automatic approval, cursor replay or lock expiry is allowed. Owner-side transfer,
real cloud IAM/ACL/Redis durability, legacy executor and Broker isolation, platform
authorization and environment acceptance remain release gates. Immutable snapshot
resume and downstream atomic publication remain business/provider-specific.
