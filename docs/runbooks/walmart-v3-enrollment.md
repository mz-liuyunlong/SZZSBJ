# Walmart V3 新店接入与验收

范围为美国站 Marketplace。默认不启动接入程序。仅既有映射和自动审批名单时继续服务已授权店铺，未获批准的已映射店铺不出站。新店由独立管理员通过腾讯云 SSM 明确授权。仅开 SCF 或开启领星同步均不足以授权。自动接入不改员工权限、任务开关、历史订单、广告设备身份或待核验写入。

## 首次部署准备

1. 在隔离环境备份规则、摘要、已登记版本、ACL 和控制表。确认现有已审批集合和映射彼此对应，逐店对比网关、审批端与 SCF 契约，检查审批版本和独立限流。为历史报表保留 submission_ref、request_id、分页游标和审计。先验证 SEM 报表申请、回查和下载。旧请求状态不明时只读核查，禁止补发。
2. 使用受审 ZIP，核对 Redis CA、共享签名公钥、正式编号版本、protected-shared 别名、固定 VPC 出口、共享控制和防重放。主服务只允许 Invoke 指定别名。现有店铺保留原防重放命名空间，不在切换时改前缀。新店用独立前缀。旧执行器仍支持其他协议时，必须在单独批准的窗口更新才能保证云端也拒绝旧请求。
3. Redis 须支持哈希字段过期并使用独立 ACL 文件。已有内嵌 user 的实例须先离线准备等价 ACL 文件，在副本验证权限和重启持久性。维护窗口内排空调用，备份配置后切换到 aclfile，核实 TLS、AOF、控制表、原有账号和逐店隔离。切换失败恢复原配置，禁止清库。文件暂存实例独立保留。审批发布器要能只读访问完整名单对应的限流键。站外固定八店的发布器必须替换或适配。
4. 管理员创建受保护目录，所有上级目录归 root 且业务用户不可写。初始 active.json 含 mapping（领星数字 ID 到店号，允许已映射未审批项）、active（已批准店号数组）、rules（已固定摘要的 schema 2 原始 JSON）、advertisers（新店已复核广告 ID 映射，可为空）。禁止存入密码、令牌、私钥。使用只读目录挂载，不能仅挂载文件，原子更名需要对读取方可见。各业务容器、独立审批程序、发布程序统一设置 <项目前缀>_WALMART_ACTIVE_SNAPSHOT，发布站点配置 active_snapshot 指向宿主机对应文件，保留 stores 原始基线。审批进程启用 --follow-deployment。同步更新独立审批代码和发布工具，校验原始 OWNER_RULES 和 PINNED_DIGEST。发布、接入使用同一个 OWNER_RULES 文件锁，部署期间暂停接入定时器。
5. 独立接入程序运行受审代码，严禁在业务容器内运行管理端。专用服务配置 OWNER_RULES、上述快照路径、<项目前缀>_WALMART_FILE_STAGE_APPROVED=1，以及以下 <项目前缀>_WALMART_ENROLL_ 前缀的变量。程序拥有 Docker 执行和 ACL 管理能力，按主机管理员保护，禁止传给业务进程或加载业务可写代码。当前设计不能抵御宿主机 root 失陷。

| 后缀 | 配置 |
| --- | --- |
| DATABASE_URL、SOURCE | 仅允许读取 dim_lingxing_stores 必需列的连接及来源账号 |
| REDIS_URL | 专用非 default 的 rediss 连接，仅管理进程可用，信任固定 CA。须能核验 ACL、创建用户、保存 ACL、读取 aclfile 和按权限操作控制、审计、限流键 |
| ROLE、ARN | 独立临时身份，只可 GetSecretValue 读取 walmart-enrollment- 前缀。禁止卖家密钥访问和写入授权 |
| RELEASE、KID | 当前已登记的完整提交及已批准签名公钥 ID。每次后端发布同步登记版本，版本不符拒绝接入 |

6. 在独立受保护的 backend 安装目录使用虚拟环境运行 python -B -m scripts.run_walmart_enrollment。仓库 infra/deploy/walmart 下提供 systemd 服务及定时器模板。模板读取 /etc/walmart-enrollment/owner.env，独立受审安装目录为 /opt/walmart-enrollment/backend，快照保存在 /var/lib/walmart-enrollment/active.json。每轮完成后等待 5 分钟，每次重新加载已审配置。仅在就绪后启用。监控非零退出、NOT_READY 和残留 pending。未启用本服务时不会自动新增店铺。

## 每家新店的云端操作

1. 核对数据库已同步、来源账号正确、平台为 walmart、名称格式为店号加短横线和名称。店号为 CN 或 HK 加四位数字。ID 和店号必须唯一。CN2502 与其他候选遵守同一规则。
2. 配置独立卖家密钥、函数角色和专属 SCF，函数名为 <项目小写前缀>-walmart-小写店号-executor。绑定本店、公钥、共享保护模式、文件暂存权限、固定出口、TLS CA。使用独立随机 Redis 密码，用户名为 wmt-小写店号-gate 和 wmt-小写店号-replay，新店设置 <项目前缀>_WALMART_STORE_REPLAY=1。核实 Invoke 权限、正式版本和别名。SCF 不得获得管理凭据。
3. 独立审核人使用与登记版本相同的 reviewed_registry，审核全量操作后用 build_policy_manifest 生成本店初始清单，revision 为 1，previous_sha256 为空字符串，operation_keys 为该注册表全部键，release 为已登记 SHA。用 contracts.sha256_hex 计算规范摘要。不能批准全部操作的店铺保持未接入。
4. 在独立授权命名空间配置 walmart-enrollment-大写店号 的 v1 版本。以下仅说明字段，示例无效。gate、replay 是两个不同随机密码的 SHA256 小写十六进制摘要。expires 为未来 24 小时内的 Unix 秒，限制新增授权使用时间。version 为正式函数版本数字字符串。advertiser 仅在另行核对后添加。

```json
{
  "store_id":"123456","store":"HK2701",
  "function":"<项目小写前缀>-walmart-hk2701-executor","alias":"protected-shared",
  "version":"2","expires":0,"gate":"替换摘要","replay":"替换摘要",
  "rule":{"kid":"替换公钥编号","mode":"all-authorized-v3","manifest_sha256":"替换清单摘要"}
}
```

5. 等待定时器执行。先校验身份和权限，再暂时仅授予库存查询。通过正式网关验证函数版本、真实库存结构和独立限流证据后，对比原策略并原子更新 Redis，随后发布活动名单。失败不替换旧名单，临时授权最多保留 120 秒。已创建的隔离 ACL 和限流标记保留供重试。接入成功后下次构造网关及下一轮符合条件的同步任务使用新名单。不自动开启已关闭任务。

## 验收与回滚

逐店复验库存、账单日期、库存健康文件、SEM 账单，核对审计和限流。抽查 HK2614 预览，禁止真实建单。验证调度、消费和账本无重复。云函数 Invoke 缺少实际版本证据、策略变化、审批不可用均停止接入。只在隔离环境演练中断恢复和 ACL 权限后再批准上线。

发布中断时保持原文件及同目录 pending，监控并重跑接入程序，按 Redis 实际登记内容恢复。两边均不匹配时暂停，人工核对。接入只追加，不自动撤销。紧急停用先撤销该店云端调用权限，停止接入定时器，排空在途任务。逐项核对并成套恢复上次核准的代码、签名规则、活动名单和策略登记。保留防重放、已消费审批、写入台账与审计。禁止只回退快照、删除历史计数或恢复旧通道。
