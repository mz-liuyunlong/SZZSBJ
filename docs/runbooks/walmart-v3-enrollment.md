# Walmart V3 新店接入与验收

范围为美国站 Marketplace。默认不启动接入程序。仅既有映射和自动审批名单时继续服务已授权店铺，未获批准的已映射店铺不出站。新店由独立管理员通过腾讯云 SSM 明确授权。仅开 SCF 或开启领星同步均不足以授权。自动接入不改员工权限、任务开关、历史订单、广告设备身份或待核验写入。

## 首次部署准备

1. 在隔离环境备份规则、摘要、已登记版本、ACL 和控制表。确认现有已审批集合和映射彼此对应，逐店对比网关、审批端与 SCF 契约，检查审批版本和独立限流。为历史报表保留 submission_ref、request_id、分页游标和审计。先验证 SEM 报表申请、回查和下载。旧请求状态不明时只读核查，禁止补发。
2. 使用受审 ZIP，核对 Redis CA、共享签名公钥、正式编号版本、protected-shared 别名、固定 VPC 出口、共享控制和防重放。主服务只允许 Invoke 指定别名。现有店铺保留原防重放命名空间，不在切换时改前缀。新店用独立前缀。旧执行器仍支持其他协议时，必须在单独批准的窗口更新才能保证云端也拒绝旧请求。
3. Redis 须支持哈希字段过期并使用独立 ACL 文件。已有内嵌 user 的实例须先离线准备等价 ACL 文件，在副本验证权限和重启持久性。维护窗口内排空调用，备份配置后切换到 aclfile，核实 TLS、AOF、控制表、原有账号和逐店隔离。切换失败恢复原配置，禁止清库。文件暂存实例单独使用另一份持久化的 aclfile。两套实例必须有不同 run_id，启用 TLS、独立管理账号和可信 CA。审批发布器必须支持扩店后的完整名单。首次只为受审独立发布器在 EVAL 键范围加入限流前缀，并通过单独选择器允许该前缀的 HGET 和 PTTL，禁止写限流键。在隔离环境用新增店铺确认下一版发布预览、登记和复验均成功。站外硬编码名单或数量的发布器必须替换或适配。
4. 管理员创建受保护目录，所有上级目录归 root 且业务用户不可写。初始 active.json 含 source_account_ref（现有全部店铺的受审领星来源账号，必须与 ENROLL_SOURCE 一致，启用前逐店核对）、mapping（领星数字 ID 到店号，允许已映射未审批项）、active（已批准店号数组）、rules（已固定摘要的 schema 2 原始 JSON）、advertisers（新店已复核广告 ID 映射，可为空）。禁止存入密码、令牌、私钥。使用只读目录挂载，不能仅挂载文件，原子更名需要对读取方可见。各业务容器、独立审批程序、发布程序统一设置 <项目前缀>_WALMART_ACTIVE_SNAPSHOT，发布站点配置 active_snapshot 指向宿主机对应文件，保留 stores 原始基线。审批进程启用 --follow-deployment。同步更新独立审批代码和发布工具，校验原始 OWNER_RULES 和 PINNED_DIGEST。发布、接入使用同一个 OWNER_RULES 文件锁，部署期间暂停接入定时器。
5. 独立接入程序运行受审代码，严禁在业务容器内运行管理端。专用服务配置 OWNER_RULES、上述快照路径、<项目前缀>_WALMART_FILE_STAGE_APPROVED=1，以及以下 <项目前缀>_WALMART_ENROLL_ 前缀的变量。程序拥有 Docker 执行和 ACL 管理能力，按主机管理员保护，禁止传给业务进程或加载业务可写代码。当前设计不能抵御宿主机 root 失陷。

| 后缀 | 配置 |
| --- | --- |
| DATABASE_URL、SOURCE | 仅允许读取 dim_lingxing_stores 必需列的连接及来源账号 |
| REDIS_URL | 专用非 default 的 rediss 连接，仅管理进程可用，信任固定 CA。须能核验 ACL、创建用户、保存 ACL、读取 aclfile 和按权限操作控制、审计、限流键 |
| FILES_REDIS_URL | 独立文件 Redis 管理连接。与控制连接均为非 default 的 rediss，允许 INFO server、CONFIG GET aclfile、ACL USERS / GETUSER / SETUSER / DELUSER / DRYRUN / SAVE。文件管理角色不需要文件数据读写权限。ACL 管理能力等同高权限，必须专用并隔离 |
| FILES_MAIN_USER、FILES_OWNER_USER | 文件实例内既有的业务端、审批端不同账号名，来自受保护的主机配置，禁止从店铺授权传入 |
| ROLE、ARN | 独立临时身份，只可 GetSecretValue 读取 walmart-enrollment- 和 walmart-retry- 两个前缀。禁止卖家密钥访问和写入授权 |
| RELEASE、KID | 建议 RELEASE=follow-deployment，自动读取运行中 API 后端镜像的完整提交标签，须与 Redis 登记及审核清单一致。也可显式固定完整 SHA。KID 为已批准签名公钥 ID |

6. 文件实例首次初始化时，保留原店执行器账号和密码。业务端及审批端各使用一个专用账号，有密码且启用，根权限仅限可选 PING，不设根键或频道权限。按原店逐店设置精确选择器。业务端为 `(+set ~walmart:file-stage:v1:<店号>:upload:*)` 和 `(+get ~walmart:file-stage:v1:<店号>:download:*)`，审批端仅 `(+get ~walmart:file-stage:v1:<店号>:upload:*)`。首次上线在副本验证，若旧账号权限结构不同，先建立等效专用账号并完成验收。禁止在线重置既有用户。管理连接只交给独立接入程序，业务端和审批端继续各自使用原数据连接。

7. 在独立受保护的 backend 安装目录使用虚拟环境运行 python -B -m scripts.run_walmart_enrollment。仓库 infra/deploy/walmart 下提供 systemd 服务及定时器模板。模板读取 /etc/walmart-enrollment/owner.env，独立受审安装目录为 /opt/walmart-enrollment/backend，快照保存在 /var/lib/walmart-enrollment/active.json。每轮完成后等待 5 分钟，每次重新加载已审配置。仅在就绪后启用。监控非零退出、NOT_READY 和残留 pending。未启用本服务时不会自动新增店铺。

## 一次性建立卖家身份基线

本流程仅支持美国站卖家自有的直接应用。独立审核人登录目标店铺的 Walmart 开发者后台，核对卖家主体、店号、领星 ID 和专属应用归属。仅对该应用的 Client ID 去除首尾空白，以 UTF-8 无换行计算 SHA256，使用小写十六进制。不能从待验证的 SSM 密钥记录或库存响应反推期望值。禁止共享应用、委托应用和无法核实归属的账号。授权记录写权限须与卖家凭据配置权限隔离。

首次启用前，在受信 active.json 的 seller_clients 对象中登记全部已批准店号及各自的 Client ID 摘要。缺失或重复会停止扩店，既有业务继续使用原审批。仅登记基线不会为原店改写 Redis 或更新云函数。

## 每家新店的云端操作

1. 核对数据库已同步、来源账号正确、平台为 walmart、名称格式为店号加短横线和名称。店号为 CN 或 HK 加四位数字。ID 和店号必须唯一。CN2502 与其他候选遵守同一规则。
2. 配置独立卖家密钥、函数角色和专属 SCF，函数名为 <项目小写前缀>-walmart-小写店号-executor。绑定本店、公钥、共享保护模式、文件暂存权限、固定出口、TLS CA。使用独立随机 Redis 密码，用户名为 wmt-小写店号-gate 和 wmt-小写店号-replay，新店设置 <项目前缀>_WALMART_STORE_REPLAY=1。核实 Invoke 权限、正式版本和别名。SCF 不得获得管理凭据。

   新店使用包含接入核验的正式 SCF 版本。按同一环境变量前缀设置 `LIVE_MODE=owner-approved-read-write` 和 `MAX_RISK=write`，仅限已独立批准读写的店铺。只读店铺保持原权限，不参与全量激活。存量店铺正常同步无需执行新店探测。

   主服务和新店执行器须启用 `FILE_STAGE_APPROVED=1`，分别配置 `FILE_STAGE_REDIS_URL`，使用独立于控制面的 TLS Redis 和受信 CA。新店执行器使用 wmt-小写店号-files 和第三个独立随机密码。仅在 `walmart:file-stage:v1:<店号>:` 下，业务端写 upload、读 download，执行器读 upload、写 download，审批端仅读 upload。禁止将文件凭据传给策略发布器。接入程序自动创建本店文件账号并追加两端缺少的精确选择器，核实双向权限和禁止方向后持久化。无需逐店登录主机。

   通过签名库存 GET 验证卖家绑定和版本，并用同一请求 ID 完成暂存上传、执行器校验、下载和主服务回读。标记 900 秒自动过期。配置缺失、权限不足或内容不符时不激活，修正后重新核验。该检查不执行平台写入，不能替代平台写权限及真实大文件的专项验收。

3. 独立审核人使用与登记版本相同的 reviewed_registry，审核全量操作后用 build_policy_manifest 生成本店初始清单，revision 为 1，previous_sha256 为空字符串，operation_keys 为该注册表全部键，release 为已登记 SHA。用 contracts.sha256_hex 计算规范摘要。不能批准全部操作的店铺保持未接入。
4. 在独立授权命名空间配置 walmart-enrollment-大写店号 的 v1 版本。以下仅说明字段，示例无效。seller_client_sha256 由独立审核人按上述流程取得。gate、replay、files 是三个不同随机密码的 SHA256 小写十六进制摘要。expires 为未来 24 小时内的 Unix 秒，限制新增授权使用时间。version 为正式函数版本数字字符串。advertiser 仅在另行核对后添加。

```json
{
  "source_account_ref":"primary","generation":1,
  "store_id":"123456","store":"HK2701",
  "seller_client_sha256":"独立核实的卖家专属客户端摘要",
  "function":"<项目小写前缀>-walmart-hk2701-executor","alias":"protected-shared",
  "version":"2","expires":0,"gate":"替换摘要","replay":"替换摘要","files":"替换摘要",
  "rule":{"kid":"替换公钥编号","mode":"all-authorized-v3","manifest_sha256":"替换清单摘要"}
}
```

5. 等待定时器执行。先校验身份和权限，再暂时仅授予库存查询。通过正式网关验证函数版本、真实库存结构和独立限流证据后，对比原策略并原子更新 Redis，随后发布活动名单。失败不替换旧名单，临时授权最多保留 120 秒。已创建的隔离 ACL 和限流标记保留供重试。接入成功后下次构造网关及下一轮符合条件的同步任务使用新名单。不自动开启已关闭任务。

### 仅在云端复核清单

独立审核人在隔离的云端工作区使用已登记提交的 backend 和对应虚拟环境。以下离线命令只生成待审清单和摘要。STORE 为目标店号，RELEASE 为经过核对的完整部署提交号。核对每项权限后再由独立审核人在腾讯云写入授权。禁止向该工作区提供主机 Redis 管理连接。

```bash
python -B - <<'PYTHON'
import os
from app.integrations.walmart.file_stage import APPROVED_ENV
os.environ[APPROVED_ENV] = "1"
from app.integrations.walmart.unified_api import reviewed_registry
from app.integrations.walmart.owner_approval import build_policy_manifest
from app.integrations.walmart.contracts import canonical_json, sha256_hex
reg = reviewed_registry()
manifest = build_policy_manifest(reg, store=os.environ["STORE"], release=os.environ["RELEASE"],
    revision=1, previous_sha256="", operation_keys=list(reg.keys()))
print(canonical_json(manifest), sha256_hex(manifest))
PYTHON
```

### 失败与自动重试

通过独立服务日志按店号检查 CONTROL_ACL、FILES_ACL、INVENTORY_AND_FILES_PROBE、ACTIVATE 和 ACTIVE。NOT_READY 将在下一轮重新读取云端授权。不得把完整授权、凭据或连接串写入日志。两套 Redis 分步持久化，不提供跨实例原子事务。中断保留已准备的精确权限，未通过探测不加入活跃名单。重试必须复用原密码和身份，冲突不会覆盖。已提交但名单尚未发布时，下轮先验证审批和本店文件账号凭据指纹、权限再恢复。存在 pending 时禁止新的策略发布。授权过期需在云端复核后续签。既有身份冲突、主机故障或管理员权限异常按安全事件处理。

## 身份校验与轮换

云函数从控制表读取 seller-client:店号，在使用实际 SSM 凭据请求令牌前校验 Client ID。新店验证还要求共享重放存储、正式版本、匹配本次请求号的凭据证明、令牌交换和库存请求成功。库存可为空，但单独的库存响应不能证明身份。激活提交再次核对绑定。新店之后的普通调用同样核对，密钥换错时拒绝。若同一 Client ID 的 Secret 更新，仍须通过平台认证。

### 未激活新店在腾讯云更正

初次部署时只给两套 Redis 的独立接入管理角色增加 ACL DELUSER，用于撤销本程序登记的未激活店旧连接。不要给业务进程和执行器增加管理权限。只允许独立复核人写 walmart-retry- 前缀，其权限与卖家凭据、初始授权写入者分离。服务只读。首次发布前验证来源一致、权限分离、定时器与双实例持久化。

1. 普通配置错误仅修正云端配置并刷新授权有效期、函数版本，保持 generation 和四项摘要不变，等待自动重试。初次登记代号默认为 1。领星同 ID 不同来源不互相接管，受审来源须开启同步。
2. 首次授权中卖家或三项密码摘要确实录错时，保留上一份授权，在腾讯云核对卖家、更新函数和授权，generation 加一。独立复核人核对旧记录、店号、领星来源与 ID 后生成以下完整 JSON，写入 walmart-retry-大写店号 的 v1。有效期不超过一小时。以下 old、new 分别为上次登记和本次完整授权对象，使用受审版本的 contracts.sha256_hex 按排序、紧凑 UTF-8 JSON 计算。

```python
import time
from app.integrations.walmart.contracts import sha256_hex

ticket = {k: new[k] for k in ("source_account_ref", "store_id", "store", "generation")}
fields = ("seller_client_sha256", "gate", "replay", "files")
ticket.update(previous=sha256_hex({k: old[k] for k in fields}),
              target=sha256_hex(new), expires=int(time.time()) + 1800)
```

3. 等下一轮重新验证库存、文件、独立审批和同步。不清理限流、审计或重放历史。若保存中断，保持同一目标重试，过期重新签发对应授权。检查审计 enrollment_correction_intent 和 enrollment_correction_reserved。拒绝接管未知账号、权限漂移或已经激活的店铺。

已激活店铺不走更正流程。若 Client ID 确实变更或基线填错，先停该店并排空，独立复核卖家和新凭据、核对重复绑定，按审批同步更新控制表、授权和快照，重新验证后再恢复。严禁清空身份字段绕过核验。既有店铺若要启用持续核对，须逐店完成同样的授权登记、执行器升级和验收。

## 验收与回滚

逐店复验库存、账单日期、库存健康文件、SEM 账单，核对审计和限流。抽查 HK2614 预览，禁止真实建单。验证调度、消费和账本无重复。云函数 Invoke 缺少实际版本证据、策略变化、审批不可用均停止接入。只在隔离环境演练中断恢复和 ACL 权限后再批准上线。

发布中断时保持原文件及同目录 pending，监控并重跑接入程序，按 Redis 实际登记内容恢复。两边均不匹配时暂停，人工核对。接入只追加，不自动撤销。紧急停用先撤销该店云端调用权限，停止接入定时器，排空在途任务。逐项核对并成套恢复上次核准的代码、签名规则、活动名单和策略登记。保留防重放、已消费审批、写入台账与审计。禁止只回退快照、删除历史计数或恢复旧通道。

### 新店接入前的核验与告警

- 先升级独立审批服务，以活动快照和 `--follow-deployment` 启动。仅接入中的单店、单个库存权限可使用临时策略。独立审批进程核验签名、授权清单和仅查询一条库存的请求。执行器须消费同一签名事件的审批，限流记录和相应的审批证据都更新后方可激活。普通同步 GET 不新增审批。
- 新店执行器启用 `STORE_REPLAY=1`。控制和防重放使用同一 TLS 地址，文件使用独立 TLS 地址。三条 rediss 连接显式指定端口、密码和本店 wmt-小写店号-gate、-replay、-files 账号，数据库为 0，禁止查询参数以及本地重放目录。已有执行器无需为本次探测开启新开关。
- 接入授权查询明确返回 `ResourceNotFound` 时记录 `WAITING_FOR_AUTHORIZATION`，不激活、不报本轮失败。其他错误仍记录 `NOT_READY` 并返回失败。按店核对授权名称、版本、访问权限和服务连接。不得以关闭证书验证或跳过审批方式重试。

### 独立审批进程读取文件的验收

接入服务使用的 `FILES_OWNER_USER` 必须与独立审批进程自己的 `FILE_STAGE_REDIS_URL` 用户名一致。保持只读 upload 权限，不能借用主服务或执行器账号。先更新独立审批程序及其文件读取模块，再启用新店接入。旧版审批程序会拒绝新版接入回执，请勿放宽权限。

接入时主服务先写入与店号、签名请求号绑定的短期标记。独立审批进程验签后通过自己的 TLS 连接读取并核对标记，成功后才签发此次请求的审批。执行器再次核对同一标记，主服务回读下载结果。审批端配置缺失、连错实例、账号不符、无读取权限或标记不匹配时，不调用 SCF，不激活新店。检查审批进程实际加载的文件配置和对应店铺的读取权限，修正后等下一轮重试。普通同步不执行此探测。
