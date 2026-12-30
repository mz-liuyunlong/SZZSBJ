# Walmart V3 审批模式

新店按[自动接入流程](walmart-v3-enrollment.md)执行。下列八店与接口数量为历史基线，实际验收按当前已审核名单逐店核对。

## 随后端登记版本同步全量接口策略

先按[部署规则](../DEPLOYMENT_RULES.md)分级。纯静态发布不推进后端登记版本，不运行策略预览、同步或八店回读。后续后端发布以实际运行的后端和审批登记 SHA 为基准，不能使用最近的前端 SHA。

此选项适用于下文已启用 schema 2 的店铺。首次接入后，每次后端登记版本切换由独立发布步骤从同版 `reviewed_registry()` 构建完整清单。新增和变更的操作按新契约放行，删除的操作同步撤销。已选店铺均采用完整清单，包括写操作。评审接口代码时应同时审核权限、来源、限流和传输方式。员工和定时任务仍需通过主项目授权。

### 已接入的八店生产环境：后端登记版本切换

逐店核对独立复核并固定摘要的八店规则。首次登记时每店 119 项、共 952 项，后续以已审核的目标注册清单为准。系统策略同步不代表平台授予全部 API 权限。仅合并 main 不会触发发布。

#### 选择入口与恢复安装

每次发布只选一套入口。优先保留现网已验收的两个命令，完整路径见[发布脚本](../../scripts/walmart_policy_stage.py)开头。由可信发布配置提供阶段命令的绝对路径 `POLICY_STAGE` 和独立复验命令的绝对路径 `POLICY_CHECK`。先备份入口、发布基准目录 `baseline/`、登记历史 `history/` 和独立审批端程序、依赖及服务配置。严禁删除历史、重置基准或因入口缺失跳过同步。

新主机或入口丢失时，可在独立发布账号所在的 Linux 主机上安装仓库版。它复用后端发布命令，适用于已有登记记录的环境。首次接入走下节归档流程。以下安装步骤从已审核的仓库根目录执行，不覆盖旧入口。安装前核对 Python 3.11+、Git、systemd 和脚本内六个服务名。脚本只检查服务状态，不代替停服、迁移、更新审批端或恢复服务。

```bash
/usr/bin/python3 -B scripts/test_walmart_policy_stage.py || exit 1
POLICY_STAGE=/usr/local/sbin/walmart-policy-stage
if [ -e "$POLICY_STAGE" ] || [ -L "$POLICY_STAGE" ]; then exit 1; fi
sudo install -o root -g root -m 0755 scripts/walmart_policy_stage.py "$POLICY_STAGE" || exit 1
cmp scripts/walmart_policy_stage.py "$POLICY_STAGE" || exit 1
POLICY_CHECK="$POLICY_STAGE"
```

由受信发布系统为仓库版单独设置下列变量。只在独立发布进程中注入凭据，禁止向业务服务、审批端、云函数或 CI 传递。每个阶段都需重新加载同一份受保护的发布配置，禁止通过命令行传密钥。

- `RELEASE_ROOT` 为发布根目录，目标检出位于 `$RELEASE_ROOT/$NEW/source`，含完整 Git 历史和按锁文件安装的 `backend/.venv/bin/python`。执行前确认目录及依赖可信、不可被业务账号改写，且发布账号能读取并执行 Git 检查。
- `OWNER_BACKEND` 指向独立审批服务实际使用的后端目录，含 `scripts/run_walmart_auto_approval.py` 和 `app/integrations/walmart/`。只授予必要的代码读取权限。脚本逐个比较入口和该目录下的 Python 文件，依赖版本及实际启动路径另行核实。
- `OWNER_RULES` 为发布账号私有的 schema 2 规则副本绝对路径，`PINNED_DIGEST` 为首次复核的固定摘要。按下文前缀仅注入 `POLICY_PUBLISHER_REDIS_URL` 和 `CONTRACT_PUBLIC_KEYS`。恢复时先使用只读预览对照原登记记录，不得直接执行写入。
- 由发布系统独占整个发布窗口，记录并保护分阶段回执。仓库版不重建主机的历史目录。保留原归档和审计流，切换工具前核对同一版本的预览结果。

#### 文件暂存与发布器检查

本节环境变量沿用下文统一前缀，仅列出 `WALMART_` 之后的部分。八店使用大文件暂存。发布器生成签名契约时，必须与目标审批端及业务端采用同一种传输方式。接口总数相同也可能存在授权差异。

1. 停服前检查主服务和审批端各自的持久配置，确认 `FILE_STAGE_APPROVED=1`、各自的文件暂存地址已配置、独立文件服务可用。检查 systemd 临时覆盖项和启动包装脚本。只记录开关、版本和检查结果。
2. 现网独立发布器的子进程环境必须使用完整变量名设置 `FILE_STAGE_APPROVED=1`。备份并检查发布器源码中构造子进程环境的位置，升级或重装后复查。仅在外层 shell 设置变量无法传入重建的环境。仓库版自行注入开关，不从调用方继承。两个入口均禁止传入 `FILE_STAGE_REDIS_URL`，不得加载业务端或审批端的整份环境。
3. 仓库版通过目标解释器离线计算 EXPECTED_REGISTRY，逐次核对预览、同步和复验回执。使用现网入口时，在目标 backend 目录用下面的命令计算预期值，与发布回执中的 registry 逐项核对。核对审批端同版代码及其实际解释器的结果。发现不一致立即停止，禁止继续切换。
```bash
env -i PATH=/usr/bin:/bin .venv/bin/python -EBs - <<'PY'
import os
from app.integrations.walmart.file_stage import APPROVED_ENV
os.environ[APPROVED_ENV] = "1"
from app.integrations.walmart.unified_api import reviewed_registry
print(reviewed_registry().version())
PY
```

4. 预览报 INVALID_PUBLISHER_FILE_STAGE 或 FILE_STAGE_REQUIRED 时，修正发布器的子进程环境再预览。直接调用底层发布 CLI 也必须明确选择传输模式，八店要求开启。非八店环境可明确指定 0 或 1。
5. 已登记同一提交但授权不一致时，保留登记历史，用审核通过的新提交前向发布。临时关闭暂存恢复网站的场景，在新策略同步成功、服务仍停止时仅移除本次应急覆盖并执行 `systemctl daemon-reload`。确认审批端实际加载文件暂存配置且跟随部署，再启动业务服务。核对各进程实际开关及八店授权，涉及文件暂存变更时验证大文件回读后再恢复调度。

#### 1. 构建后预览

锁定经过审核的 main 完整提交号 `NEW`，核对目标工作树干净、上次登记提交是其祖先。浅克隆缺失历史时先补齐。所有片段仅限获授权的发布窗口。

```bash
: "${NEW:?需要完整提交号}" "${POLICY_STAGE:?缺少阶段命令}" "${POLICY_CHECK:?缺少复验命令}"
"$POLICY_STAGE" preview "$NEW" || exit 1
```

核对 TARGET、STORES=8、OPERATIONS、CHANGED_STORES 和 OWNER_DIFFERENCES。对比上次登记版本与目标注册表，逐项复核新增、修改、删除的接口，特别检查写权限和限流。店铺变化数不能代替接口清单。出现 OWNER_UPDATE_REQUIRED 时暂停，备份后在停服窗口更新审批端，重新预览至 OWNER_DIFFERENCES=0 且 RELEASE_POLICY_PREFLIGHT=PASS。

#### 2. 在切换窗口同步

停派新任务、暂停新请求，等在途任务和审批队列清空。确认后端、Worker、Beat、同步服务、同步控制服务和独立审批服务均已停止，Redis 保持运行。必要迁移通过后，在启动新版前执行。

```bash
"$POLICY_STAGE" apply "$NEW" || exit 1
```

核对下文三种同步回执和最终 RELEASE_POLICY_STAGE=SUCCESS。仓库版会重新预览、检查停服、同步，再读取一次策略。若写入后超时、结果不明或复验失败，保持暂停，按「中断和恢复」用原提交号核查。已发布策略时不得直接切回不兼容的旧代码或降低策略版本。

#### 3. 启动和验收

先以 `--follow-deployment` 启动同版独立审批服务，确认进程稳定、无重启循环，再启动业务服务。恢复定时派发前只读复验。现网使用独立命令，仓库版使用同一入口的 verify。

```bash
if [ "$POLICY_CHECK" = "$POLICY_STAGE" ]; then
    "$POLICY_STAGE" verify "$NEW" || exit 1
else
    "$POLICY_CHECK" preview || exit 1
fi
systemctl is-active --quiet wmt-owner-459-cn2601.service || exit 1
systemctl show wmt-owner-459-cn2601.service -p ActiveState -p MainPID -p NRestarts || exit 1
```

复验须满足 TARGET 等于 NEW、STATUS=UNCHANGED、STORES=8、CHANGED_STORES=0。现网命令还须核对 PREVIOUS 等于 NEW。仓库版依据后端对登记版本和整批策略摘要的比对结果验收，只有完全一致才返回 UNCHANGED。以上为本地策略核对。每次后端切换检查审计积压。

**外部回验按变更触发。** 普通后端及数据库发布不逐店调用 Walmart，也不在恢复后补跑。仅当发布计划 `gateway_review=true`，或人工评审确认涉及网关、授权策略、店铺密钥、审批端或文件传输变更时，逐店验证库存、结算报表日期、库存健康文件下载及回读，记录 24 次结果。现场变更未被代码分级覆盖时走人工专项流程。新增接口单独验收，未授权不得做真实写入。固定出口 IP 分店记录实测时间及证据，未实测项明确标为待验收。

### 一次性接入

1. 在可信的正式发布流程中配置以下步骤。只接受已审核的主分支版本，由发布系统提供完整 40 位提交号。使用干净、不可变、保留上次发布历史的 Git 检出，安装锁定的后端依赖。在 backend 目录运行。禁止在 PR、开发机或主服务进程中使用发布身份。脚本检查版本和祖先关系，主分支来源及审核状态由受信发布系统保证。
2. 复核全量店铺名单、密钥编号及现有逐店策略摘要。固定原始规则和经独立核对的 `PINNED_DIGEST`，后续发布不重算此基准。两个独立账号各自保存同一份规则副本，目录 0700、文件 0600。环境变量按下文统一前缀，分别配置验签公钥 `CONTRACT_PUBLIC_KEYS`。
3. 发布步骤单独注入 `POLICY_PUBLISHER_REDIS_URL`，使用 TLS 和专用具名账号。仅在控制表和审计流上允许 EVAL、PTTL，控制表允许 HGET、HSET，审计流允许 XADD。HSET 可修改整个控制表，必须隔离此凭据，禁止交给审批进程、主服务、SCF 或 CI。审批端继续使用 `AUTO_OWNER_REDIS_URL`，启动时需对两键执行 EVAL、PTTL 并读取控制表，禁止 HSET 控制表。两个地址不得混用。

4. 首次预览和发布均须额外传入 `--bootstrap-manifests "$REVIEWED_ARCHIVE"`。这是原发布归档，格式为 `{"schema":1,"manifests":[...]}`，同版归档可带顶层 `release`。每店提供原有完整 manifest（含旧契约、版本、上一摘要和发布提交），单独存放于发布身份所有的 0700 目录，文件 0600。依据固定规则中的逐店摘要验证原件，从原件重算权限并逐项对比线上快照。严禁以当前 Redis 数据或待发版本的接口反推原件。缺少原件时先找回原发布归档或独立复核原版本，无法核实则停止。
5. 首次发布建立记录后，无须继续传入归档，后续按整批快照校验。已有旧版试运行记录的环境须先独立复核历史基准。出现 `POLICY_SCOPES_MISMATCH` 时检查权限范围，`POLICY_REVISION_MISMATCH` 检查版本，`MANIFEST_DIGEST_MISMATCH` 检查原件及固定摘要。任一失败均按提示检查对应店铺，禁止强制覆盖。

### 每次部署由发布系统执行

首次接入需在下方命令和预览命令中加上第 4 步的归档参数。先用 `--preview-deployment` 替代下方的 `--sync-deployment` 预览并核对范围。暂停相关新任务，等在途请求完成，停止旧审批进程，再由独立发布步骤运行以下命令。

```bash
python -B -m scripts.run_walmart_auto_approval \
  --rules "$OWNER_RULES" --reviewed-digest "$PINNED_DIGEST" \
  --sync-deployment --release "$DEPLOY_COMMIT"
```

确认返回成功。PUBLISHED 表示已更新策略，CHECKPOINTED 表示只更新部署记录，UNCHANGED 表示同一版本已同步。然后用独立审批身份启动同版服务，替换原来固定逐店摘要的启动方式。

```bash
python -B -m scripts.run_walmart_auto_approval \
  --rules "$OWNER_RULES" --reviewed-digest "$PINNED_DIGEST" \
  --follow-deployment
```

审批进程在启动时校验整批记录和本地清单。每次发版需按上述顺序重新启动。确认审批服务正常、网关同版、只读验收及审计符合预期后恢复任务。未接入上述步骤的环境维持原行为。新店、密钥轮换、变更店铺集合、新传输能力或平台权限仍需单独审核配置。此流程不修改云函数版本、路由和总开关。

### 中断和恢复

- 任一店停用、密钥撤销、策略漂移、登记项无效、历史缺失或版本回退时，中止整批发布，排查原因。注册表须含 1 至 256 项，同一控制表使用一组固定店铺。不得根据实时状态自动改写基准或删除部署记录。
- 提交前重新比较全部旧策略和部署记录，先记录 `contract_policy_sync_intent`，再以一次 HSET 更新策略和部署记录。意向日志单独出现不能证明成功。响应丢失时保持任务暂停，按原提交号重跑并核对记录。
- 若策略已发布但新服务启动失败，保持暂停，修复后按原版本重启。需要恢复旧接口时，提交经审核的还原变更，沿正式发布流程前向发布。保留历史审计，不强制降低策略版本。

## 报表申请失败与防重复

受保护通道的 `report_request_create` 仅在收到与本次请求关联的 HTTP 400、单一结构化错误 `MISSING_REQUEST_PARAM` 且没有受理回执或相反证据时，自动结为 `provider_error`。台账保留原错误码，调用审计的 error_code 保存 `MISSING_REQUEST_PARAM:<SCF 请求编号>`，不保存错误正文。可用同一幂等键关联尝试记录和结果记录。其他报表可继续申请，网关不会自动重发。超时、网络中断、混合错误、缺少关联编号和其他未确认结果仍保持 `unknown`，按原流程回查。已成功受理的报表仍需保存并回查回执。历史台账不批量修改。

## 已授权业务的全量模式

主项目负责员工权限、定时任务操作范围和店铺校验。独立端信任指定签名密钥代表主项目作出的授权决定，逐笔验证签名、店铺、函数、契约、策略摘要和有效期。签名密钥仅能交给完成授权校验的受信程序，禁止业务端直接构造签名事件。此模式扩大了签名密钥的授权范围。密钥泄漏或主程序被攻破可能导致真实写操作，发生异常时立即停用对应密钥或总开关。

1. 检查每店已发布策略覆盖目标契约，执行端支持相应风险上限、共享防重放与一次性批准单。核实大文件暂存服务在主项目、审批端与执行端均可用。保留原规则和摘要以便回滚。
2. 独立端按下方流程部署同版代码，使用 schema 2 的规则文件，逐店填入已独立核实的策略摘要和签名密钥编号。原 schema 1 的授权范围不变。两种模式不要混用同一队列的消费者。

```json
{"schema":2,"stores":{"CN2601":{"mode":"all-authorized-v3","kid":"example-key","manifest_sha256":"<已发布的策略摘要>"}}}
```

3. 用下文的 --check 核对摘要，独立审批端按新摘要启动。主服保留 AUTO_APPROVAL_STORES 明确的店铺集合和原投递地址，按下文统一前缀设置 GATEWAY_AUTHORIZATION=all-authorized-v3 并逐个重启网关使用方。未选中的店铺按原路径执行。GET 沿用原路径。非 GET 使用签名事件逐笔授权，禁止失败后退回其他通道。监控 auto_authorized_approval_intent、拒绝率和队列积压。
4. 普通查询每次自动生成标识。报表创建和写操作在缺少幂等键时采用店铺、操作和请求内容摘要。相同请求成功或结果未知后将被拦截。两个内容相同但业务上独立的任务必须传入不同的稳定 idempotency_key，同一任务重试复用原键。禁止用新的随机键绕过未决状态。保留已有调用方显式传入的引用和幂等键。
5. 验收时核对未授权及跨店拒绝、查询成功、重复写入拦截和审计。真实写操作须使用经过授权的业务任务。主服仅记录允许的云端错误码与请求编号，未知状态保持通用拒绝。回滚时先停止新任务，恢复旧规则和摘要、撤销主服新增环境变量并恢复原版服务。保留台账和 Redis 控制数据。

下文说明 schema 1 的只读限制及两种模式共用的基础设施。全量模式仍受传输大小、暂存服务、供应商权限和限流约束。

## Walmart V3 只读 POST 自动审批

## 开启前

功能按店启用。主服务向队列投递已签名请求。独立审批进程重新验签并按店铺、密钥编号、发起人、操作和策略版本逐笔核对。SCF 仍要检查总开关、策略、签名、重放、限流和一次性批准单。主服务只有回执也无法通过云端验证。

- 先核实目标店的 `protected-shared` 已指向支持共享策略的固定版本，店铺策略和签名公钥已分别审核。共存模式下仍走其他通道的任务不会自动迁移。此变更不调整任何别名、调度或总开关。
- 复用现有 Redis 和控制键。自动审批要求 Redis 7.4 或更高版本支持哈希字段过期，使用 TLS、主机名校验及独立的具名账号。先验证控制表、上次放行时间、审计流和消费表均存在且无整键过期时间。不得为开通功能清空或重建现网数据。
- 下列环境变量均列出项目统一前缀及 `WALMART_` 之后的部分。地址由密钥管理注入，禁止出现在命令、日志和仓库中。

| 位置 | 配置及权限 |
|---|---|
| 主服务 | 保留 `OWNER_APPROVAL_DIR`。独立的 `APPROVAL_RELAY_REDIS_URL` 账号仅可对 `{walmart-read-approval}:request:*` SET、对同前缀的 queue 执行 LPUSH 和 LTRIM、对 reply:* GET。用 ACL selectors 分开授权。不得访问控制表或执行 Lua。 |
| 独立审批端 | 仅配置 `CONTRACT_PUBLIC_KEYS` 和 `AUTO_OWNER_REDIS_URL`，隔离主服和云函数身份。对上述队列 RPOP、请求 GET、回执 SET。允许执行现有授权脚本所需的 EVAL、TIME、四个控制键的 PTTL、控制表 HGET / HEXISTS / HSETNX / HPEXPIREAT、消费表 HEXISTS、审计流 XADD。此身份能改控制表字段，必须按策略管理员权限保护，不得放到主服务。 |
| 云函数 | 继续使用已有受限账号。验证消费表 HEXISTS、HSETNX 和 PTTL 可用，云端无控制表写权限。无需把审批程序打进函数包。 |

## 独立审批端

使用与主项目同版的受审代码和后端依赖。在独立主机上用专用账号创建 0700 目录及该账号所有的 0600 普通文件。下面只演示结构，店铺策略摘要和密钥编号均需替换。不要从待审批请求直接生成许可清单。

```json
{
  "schema": 1,
  "stores": {
    "CN2601": {
      "manifest_sha256": "<已发布的店铺策略的64位小写十六进制摘要>",
      "kid": "example-key",
      "actors": {
        "system:walmart-sem-sync": ["sem_billing_history", "report_request_create"]
      },
      "sem_max_days": 1
    }
  }
}
```

1. 在 backend 目录用后端虚拟环境运行 `python -m scripts.run_walmart_auto_approval --rules /private/approval/rules.json --check`。核实内容与输出的规则摘要，单独留存审批依据。此摘要用于启动审批进程，区别于规则内的店铺策略摘要。
2. 用进程管理器启动 `python -m scripts.run_walmart_auto_approval --rules /private/approval/rules.json --reviewed-digest <已核准的规则摘要>`。监控进程退出及 approved、denied、expired 计数。禁止自动把即时计算的摘要当成已审核值。
3. 主服务设置 `AUTO_APPROVAL_STORES` 为已批准的店铺代码，多个用英文逗号分隔，不含空格。同时设置投递地址。按发布流程逐一重启使用网关的服务，核对队列与健康状态。只填一项、未知店铺或旧模式会导致网关初始化失败。

## 范围和验收

- 仅允许签名模块 `READ_SEMANTIC_NON_GET_KEYS` 内的只读 POST。上例只核准 SEM 同步的两项操作。评价加速器如需放行，应另行登记真实发起人和操作。GET 维持原流程，写操作、文件传输和未选店铺沿用原审批路径。请求仍须携带业务引用和原有幂等信息。
- 报表申请会在平台创建任务。仅限 SEM 同步申请 SEM_PERFORMANCE v1，按洛杉矶日期计算天数，含首尾，不能含未来日期。只允许单个 Date 范围，最多 366 天。无报表权限可填 0。
- 签名请求最大 64 KiB。请求、回执各保留 15 秒，队列保留最近 256 个摘要。主服最多等待 10 秒。超时、规则不符、版本变化均拒绝，不回退到其他通道。Redis 持久化和备份仍可能包含短期请求，应按敏感业务数据管理。
- 先验证错误发起人、重放及撤销后均被拒绝。经授权再以目标店核对账单、评价加速器分页和一次单日报表申请、查状态、下载。对照主服审计、云端放行和消费记录。结果未知时先查平台列表及写入账本，禁止直接重发。

## 停用

紧急撤销时先使用现有云端停用机制或发布新店铺策略，使已签发的批准单失效。仅停审批进程不能撤销已签发的批准单。移除主服务两项新增配置，滚动恢复原审批路径并验证，停止审批进程，撤销专用账号。保留审计和已消费记录。更新策略后必须重新复核规则并重启审批进程。
