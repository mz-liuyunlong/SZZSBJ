# Walmart V3 公共执行层解耦 — #453 架构锁定整改

状态：2026-12-15 项目负责人确认九条整改要求。本文取代此前与之冲突的
架构及扩大范围说明。仅 #453 Draft 分支；不合并、不部署、不改生产。

## 1. 锁定架构

唯一最终线路：主项目服务器 → SCF → 现有 VPC → 现有 NAT → 现有 EIP →
Walmart API。保留 VPC/NAT/EIP/SSM，不擅自改变网络、凭证及店铺权限。
主项目管理业务/API契约、调用、审计、持久幂等及恢复；SCF 独立验签、
集中策略准入、读取既有 SSM 并在 SCF 内取用 Token 和请求 Walmart。
禁止借网络身份规避平台权限。禁止新增子服务器 V3、SSH 转发、子服
加密凭证、第二套公共执行层、自动旧路回退或未经批准的业务改造。

## 2. 本 PR 保留与整改

- 复用现有 V3 typed contracts、独立 Redis 控制及共享 replay、签名、
  限流、审计、kill switch、持久 write ledger/outbox、分页恢复。
  共享策略按店铺和完整契约摘要授权，不允许调用方自授。
- 独立 owner 工具：版本化发布、原子 CAS batch、delta、撤销、独立
  审阅摘要及发布回执。受支持 API 只改主项目 registry 与集中策略，
  不需逐店更新 SCF 代码或逐接口环境变量。
- 保留 method/path/risk/media 边界。新非 GET 按保守写入处理；
  已审核的 read-semantic POST 保留固定 route/risk；非 GET 独立精确
  审批。未知/异步写入须权威回查，不以 HTTP ack 宣告成功。
  新风险、媒体或安全协议仍需另行审核。
- shared V3 唯一允许现有 SCF direct-vpc-protected 传输。代理、旧
  read-only 模式及其他线路拒绝；不改真实网络配置。保留 270s SCF、
  12s SSM、token/provider/ZIP 有界超时。旧 broker 120s 只适用于
  尚未迁移的现有业务。
- 保留 SEM 十分钟专属租约、心跳、事务 fence、审批未发送类型、
  跨 key 待回查保护、WFS 持久 SUBMIT_UNKNOWN/匹配回执防重复保护。
  既有 SEM/recon/scoped read V3 候选适配器保留，不能视为生产已迁移。
- 精确撤销新增 child grant/worker/transport、独立 child gateway、
  remote V3 重写及相关制品、CI、测试。恢复 PMC/WFS/remote 原有
  执行入口，仅保留未来 strict 关闭门禁及独立安全修复。无 reset、
  force push 或回退 main，不新增迁移。

## 3. 34 个原提交范围审计

检查 76c685bb 相对 main ed0b1be4 的文件变化、各提交变更文件、
54d77fc4 前后差异及关键混合代码。以下为范围审计决定，
不替代独立安全终审。

| SHA | 决定 | 依据 |
| --- | --- | --- |
| f0afab63 | 保留 | shared 策略与独立 Redis 准入 |
| 33bdee3e | 保留 | 版本化发布、非 GET 审批、SEM 防重复 |
| 04011f96 | 保留 | 独立审批与发布校验 |
| c56f98d6 | 保留 | 格式修正 |
| 917358ea | 保留并锁定出口 | batch、兼容修订、SCF 既有 VPC |
| 0527dd36 | 保留 | 公共 gateway/persistence、禁止回退 |
| a3858d54 | 保留 | delta、CAS、发布回执 |
| 391fc893 | 保留 | CI 格式 |
| 74c12eb1 | 保留 | main 合并 |
| 17104668 | 保留候选 | recon 公共适配，后续实际验收 |
| 48495e65 | 保留候选 | scoped read 适配、响应容量 |
| 68c661f7 | 保留 | 临时显式 coexist，避免提前停旧业务 |
| f4c65765 | 保留 | main 合并 |
| 2a9cfdea | 保留 | SCF 超时、未核实写入 |
| f069f4aa | 保留 | 旧缓存、旧别名拒绝 |
| 210f18f4 | 保留 | typed read POST 精确授权 |
| de85fbaa | 保留 | SEM/report 契约字段 |
| cf5c3be7 | 保留 | 持久写入/恢复围栏 |
| 437e7184 | 保留候选 | SEM 公共适配及报表回执 |
| e514334f | 保留 | 格式修正 |
| 41af7680 | 保留 | token/provider/ZIP 超时 |
| 039d07af | 保留 | 超时回归 |
| 23ff8fd1 | 保留 | SEM 心跳 |
| 67d5a9e2 | 保留 | main 合并 |
| 2c6fc4da | 保留 | SEM 续租及事务 fence |
| 8633e57b | 保留有效部分 | 目标限制/旧 broker 超时/WFS 未知提交 |
| dddfd089 | 保留关闭门禁 | 仅未来 strict 阻断旧入口 |
| 78ac9a91 | 保留关闭门禁 | strict 下不派发旧任务，保留历史恢复 |
| 54d77fc4 | 保留 | 证实未发送的审批拒绝、SEM 待回查 |
| 46d9eaca | 撤销偏离 | 删除 child grant，保留 persistence 格式修正 |
| 785009f8 | 撤销偏离 | 删除 child 包/入口/别名，保留旧拒绝码测试 |
| 012a447f | 撤销偏离 | 恢复 PMC/WFS 适配，保留前序防重复 |
| 8321a9d3 | 撤销偏离 | 删除 remote V3 重写、恢复旧调度保护 |
| 76c685bb | 撤销 child 部分 | 移除 child 专属路由/测试，保留有效公共修复 |

## 4. 旧业务迁移清单（不在本 PR 扩展实现）

| 业务 | 现状 / 旧入口 | 后续迁移验收 |
| --- | --- | --- |
| PMC WFS 建货件 | pmc_wfs gateway / walmart_gateway / store-server | 创建、回查、箱唛、箱子占用/未知结果 |
| 财务 WFS 费用 | wfs_fees report_sync store_route / steps | 列表、创建、状态、ZIP、评价加速器 |
| 远程采集 | walmart remote_pipeline / remote_dispatch / walmart_remote | 库存、货件、商品、库存流水；分页/GTIN/JSONL/CSV/恢复 |
| SEM | sem_ads sync / integration_sync handler | V3 候选已存在；旧 generic 过渡路径，独立验收 |
| Recon 财务回款 | walmart_bills recon_payout_sync | V3 候选已存在；旧 generic 路径，独立验收 |
| Scoped inventory/通用读 | walmart_scf service/unified/paging/tasks | V3 候选已存在；旧 stable read 路径，独立验收 |
| 其他旧入口 | generic/read/write factories、旧 SCF 版本/Token broker、手工脚本 | 完整生产调用者、任务、脚本、IAM 清点，未验收即阻断 |

以上为审阅代码的已知入口，不代表已完成生产所有调用者清点。
后续逐业务单独批准，统一复用 SCF 公共 gateway，保留历史账本和产物恢复。

## 5. 过渡与最终关闭

legacy 仅保留未迁移现有业务；protected-shared-coexist 为默认过渡模式，
公共新调用只选择 protected-shared SCF alias，不因异常切换旧路。
已存在的候选适配器需独立验收，不用全局 strict 强迫其他业务停跑。
全部旧业务迁移验收后经负责人批准启用 protected-shared 最终模式，
关闭旧版本、别名、权限、Token broker、旧任务入口；不自动回退。
应用层拒绝不替代云端真实权限验收。

### 2026-12-16 默认启用 V3

- 新公共入口默认使用 `SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE=protected-shared-coexist`
  和 `SZZSBJ_WALMART_SCF_PROTOCOL=3`。保留单独的旧业务入口，不自动把未迁移业务切换或停用。
  显式 legacy 配置仍生效。部署前核对并移除主项目过期的 legacy / V1 覆盖值。
- 新执行器默认 `SZZSBJ_WALMART_CLOUD_SECURITY_MODE=protected-contracts` 和
  `SZZSBJ_WALMART_CLOUD_CONTRACT_POLICY_SOURCE=shared`。仅更新受保护别名，
  旧别名保留已验收版本。独立旧运行环境须明确声明兼容模式。
- 预先验证签名公钥、共享重放库、集中策略、店铺身份、固定出口、审批目录、请求预算及分页恢复库。
  不自动授予 live、写权限或网络审批。配置缺失拒绝新请求，禁止失败后改走旧通道。

## 6. 验收标准

1. 精确 HEAD 对齐 main，无本 PR 新增 child 执行文件/制品/别名/密钥；
   保留现有 VPC/NAT/EIP/SSM、旧历史恢复，不动生产。
2. shared 非 direct-vpc-protected、冲突 proxy、缺独立批准时拒绝；
   strict 旧协议、旧 SCF alias/Token broker、缓存旧 client/worker 及
   legacy 新任务均拒绝，过渡不自动 fallback。
3. 新受支持 GET、非 GET/兼容修订，无需逐 SCF 更新；撤销、陈旧 CAS、
   跨店、签名重放、精确审批、独立 ACL、预算/审计回归。
4. Python 3.10 SCF 制品、固定 HTTPS、JSON/PDF/ZIP 限额（含 ZIP 中央目录
   条目数预检、实际条目计数校验与递归扫描）、超时隔离、持久 ledger、
   SEM 续租、WFS 未知提交回归。
5. 重新运行完整 CI，必须 exact-HEAD 全绿并独立安全复审。
   76c685bb 旧偏离版本的 CI 全绿不作本次验收。完整本地 checkout
   不可用，未运行本地 preflight，不能虚报；以真实 CI 验证为依据。
6. 更新 PR、PRP、任务登记及集成规范。保持 Draft 至完整审核。
7. 后续上线验收逐店实际 alias/hash、现有 VPC/NAT/EIP、SSM、
   CAM/Redis 隔离、跨实例 replay、真实 API 兼容与权限。所有旧业务
   迁移完成后才关闭旧通道。

任何超范围的新业务、网络、凭证或架构变更必须先更新 PRP，说明影响
和验收标准，经负责人批准，否则停止。

## 7. 2026-12-16 交接与验收补充

298 行交叉表覆盖 205 条 API、46 条 Reports、28 条 Feeds 和 19 条 Webhook。
Webhook 只记录待另案接收的入站事件，不在本 PR 开发接收端；建议频率不生成任务。

- API 状态为 37 个主项目 GET 已登记、71 个已有路径候选、92 个待核实、5 个排除。
  Report 和 Feed 的待核实项仍按 CSV 标出字段、权限、配额或版本原因。
  登记不代表店铺授权或生产可用。
- API 行 7 的 `GET /v3/items/count` 已按官方 `status` 枚举登记。
  它与既有 taxonomy 使用同一个主项目配额组 `items_taxonomy`，200 次/分钟；
  逐店权限仍由独立策略控制。该额度以 Walmart 官方限流表为准。
- 25/50 MiB 双向传输、上传内容复核、拒绝重放/跨店/缺块/篡改、
  下载请求编号冲突与 URL 凭证校验已有离线回归。
- 主项目已增加 61 个按完整 key/method/path 精确匹配的已核实操作配额档案；
  非 wire 签名调用的白名单限流头可经 SCF 安全回传并用于配额观察。
  未匹配档案的其它契约/变体不猜额度，也不声称已被这些默认档案覆盖；
  仍按官方限流来源、逐店授权和真实 seller/app 配额另行验收。
- [覆盖与验收说明](../docs/runbooks/walmart-public-catalog-coverage.md)
  列明目前边界。PR 保持 Draft；无合并、部署或生产操作。

本次独立复核确认配额头回传路径和 item_get 精确路径匹配；ZIP 中央目录
预检已按复核发现补强，等待对最新 HEAD 的复核与 CI 结果。整项 PR 的最终
独立安全终审、逐店真实云验收和后续旧业务迁移仍是独立门槛。
