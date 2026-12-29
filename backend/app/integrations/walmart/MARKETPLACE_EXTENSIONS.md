# 美国站新增操作核对与发布

[逐项核对表](../../../tests/marketplace_extensions_review.csv)列出 88 个 API 和报表操作、21 个新 Feed。方法、路径和请求字段按对应美国站参考页核对，限额另查[官方限流表](https://developer.walmart.com/us-marketplace/docs/rate-limiting)。多个操作可以共用同一路径。表中的额外参数不重复列出网关生成的令牌、市场、服务名和请求跟踪号。请求体列只列无条件必填的顶层字段，条件校验以契约和测试为准。保守值和店铺实际可用额度可能不同。

## 参考资料中的差异

- 美国站的 [WFS 订单](https://developer.walmart.com/us-marketplace/docs/get-all-orders)使用 `GET /v3/orders`，指定 `shipNodeType=WFSFulfilled`。新入口为 `orders_wfs_list`，与普通订单共用限额。原始清单保留历史路径供追溯。
- WFS 的单接口参考与汇总限额表在部分版本和方法上存在差异。采用接口页的路径、方法和版本头。建议发货量支持 GTIN 或 SKU 列表，参考页在 GTIN 选项下标为必填。联调分别验证这两种请求。
- [生成标签](https://developer.walmart.com/us-marketplace/docs/generate-label)接收 PDF。[下载标签](https://developer.walmart.com/us-marketplace/docs/download-label)收到 202 时等待后再查，不存空文件。
- 两种激励报名按 Feed 表较低的日限额处理。通用商品上传和限额表确认了部分 Feed 名称，未提供全部专属样例。上传前按业务项目和品类版本验证文件内容，尤其是 OMNI_MAINTENANCE、MP_ITEM_PRICE_UPDATE、MP_WFS_MAINTENANCE。文件类操作离线检查上传封装、类型和大小。
- 报表创建新增入口共用本地每分钟一次的上限。调用方还需按报表类型控制申请频率、保存申请编号和回查，不能把查询类 POST 当作已授权写入。

## 已有接口的兼容性调整

原有 119 项与新增 109 项合计 228 项，按请求方法和路径去重后为 196 组。原操作名保留。自定义调用方升级前请检查以下变化。

- WFS 货件查询使用 `fromCreateDate` 和 `toCreateDate`，传 UTC 时间，如 `2026-10-01T00:00:00.000Z`。库存流水使用 `startDate` 和 `endDate`，传年月日。采集和货件回查已同步调整。创建入库单须提供退货地址，询价须传版本头，预计发货日按月/日/年填写。
- SEM 活动创建、更新使用 `metadata` 和 `itemsOperations`，业绩查询支持筛选、排序和分页。账单同步继续使用 `page`。选品、评价加速、商品质量、激励、商品查询和报表等参数样例见[回归测试](../../../tests/integrations/walmart/test_us_registry_catalog.py)。
- 配送设置查询改用 `/v3/settings/shippingprofile`，与配送资料查询共享额度。库存多节点查询的两个名称也共享额度。商品规格查询按[接口专页](https://developer.walmart.com/us-marketplace/reference/getspec)每店每分钟 3 次执行。商品搜索的 SPEC 模式还受每日 1000 次限制。
- 以下为本地保护值，仍需根据店铺实际响应调整。单笔退货与列表共享每分钟 50 次，对账日期和 JSON 明细与旧文件共享每分钟 100 次，商品质量计数和 WFS 数量更新各每分钟 1 次。常规报表申请共享每分钟 1 次，SEM_PERFORMANCE、WFS_STORAGE_FEE、SETTLEMENT 三类已有任务分别按每分钟 1 次控制。
- 单品改价仍不支持按 offer 覆盖促销，单品改库存不开放可售日期，通知状态更新不允许更换回调地址或凭据。更新请求格式不会自动授予写权限。

## 限流、写入校验与文件传输

- 商品搜索 SPEC 每次同时扣减店铺的分钟和每日额度。沃尔玛只返回一个剩余数时，无法判断属于哪个周期。SPEC 响应不据此覆盖两份余额。遇到 429 或剩余数为 0，只暂停该店的 SPEC 搜索。优先遵守重试或补充时间，缺失时等待 60 秒。并发到达的旧响应不能缩短已有等待时间。
- 发货、取消、订单退款、退货退款和多仓库存更新按明细校验。重复行号、重复仓号、请求体与路径的订单号冲突会被拒绝。发货使用毫秒时间戳，订单退款按美元负金额传递，多仓库存允许清零。调用方仍须回查订单状态、可退金额和实际库存。请求样例见[写入测试](../../../tests/test_walmart_marketplace_extensions.py)。
- 本次新增的 17 个批量上传和 11 个文件返回操作支持两种模式。未配置文件暂存时，小文件使用签名请求直接传输。上传请求体最多 2,800,000 字节，每个 multipart 文件预留 1,024 字节，下载原文件最多 3 MiB。较低的单接口上限、完整事件大小限制、授权和审计仍然有效。超限不截断，写入后遇到响应超限先回查，不盲目重试。
- 大文件需要独立、经批准的 TLS Redis 暂存服务，不能复用审批或限流服务。主项目、策略发布端、独立审批端和 SCF 执行端都要启用 `SZZSBJ_WALMART_FILE_STAGE_APPROVED=1`，分别按角色配置 `SZZSBJ_WALMART_FILE_STAGE_REDIS_URL`，执行端还要按店铺隔离。凭据只通过受控环境注入。启用或填写了暂存地址后，缺项、无权限或服务异常均停止传输，不自动切回小文件模式。原有专用暂存接口保持原要求。
- 传输模式和体积上限参与签名。切换模式前核对各进程配置，刷新缓存并按下节同步审批策略。验收要覆盖小文件、超限拒绝、授权和大文件往返，使用合成数据先演练。

## 重复调用与升级检查

- 主网关按请求方法、实际路径、参数和请求体识别同一请求，并按店铺和操作区分自动生成的业务编号。签名与审计继续使用完整契约。切换文件暂存、调整限额或更新其他接口都不会让相同的未决写入再次发出。独立业务动作由调用方传入不同的稳定编号，同一笔重试始终沿用原编号。
- 在委托模式下，原有 11 个和新增 9 个查询类 POST 默认每次获得独立编号。新增查询仍需原写权限、审批、签名和限流。只有审核过的操作名、方法和路径匹配且回执校验通过，才按查询返回结果。4 个申请报表的入口共用同店未决保护，首次申请须保存回执并回查结案。
- 切换前暂停旧版批量上传并排空在途请求，避免新旧进程同时提交。旧自动编号包含当时的整个注册表版本，无法仅从摘要还原请求。旧记录尚未结案时，同店同类型 Feed 的新自动提交会等待回查。已结案的历史上传请依据原业务记录判断，禁止将旧任务直接重放。
- 发货操作支持可选的 `processMode=PARTIAL_UPDATE` 更新物流信息，未传时保持原请求。详见[美国站发货说明](https://developer.walmart.com/us-marketplace/docs/ship-an-order)。

## 发布与验收

1. 先构建、测试并发布配套的 SCF 执行包。旧执行包不能识别新增的签名字段。仅在已签名的契约指定时，执行端才使用该店已有凭据生成 Basic 请求头。业务方不能自行上传凭据。
2. 需要以下操作时，在主项目、策略发布进程和独立审批端设置相同的私有环境变量 `SZZSBJ_WALMART_MARKETPLACE_IDENTITIES`。内容是按店铺代码索引的 JSON 对象，每家店的值为下表所列字符串字段的集合。禁止把原值写进仓库和日志。SCF 无需设置此变量，签名契约只包含按店计算的摘要。
3. 如使用限制环境变量的发布工具，先确认它能在受控环境读取该配置。重启相关进程以刷新缓存，按现有流程预览、核对并同步审批策略。确认没有意外撤销原有操作，使用只读请求做验证。未配置某店所需字段时拒绝该店对应操作，其他入口不受缺项影响。
4. 上线前验证标签文件、跨店拒绝、分页和实际限流响应。写操作沿用逐店授权、幂等和回查流程。离线验证不证明店铺权限、真实文件内容或写入结果。

| 操作 | 私有配置字段 | 调用参数 |
| --- | --- | --- |
| tax_forms、tax_form_download | wm_partner_id、wm.tenant_id | WM_PARTNER_ID、WM.TENANT_ID |
| mcs_channel_get | loggedinuser、partnerId | loggedInUser、partnerId |
| mcs_channel_update | loggedinuser | loggedInUser |
| wfs_unpublished | wm_audit.origin_source | wm_audit.origin_source |

## protected-shared 按店铺与接口限流的发布顺序

主服和云端均按店铺与[美国站接口额度](https://developer.walmart.com/us-marketplace/docs/rate-limiting)分组扣减。分页及重试逐次计数，同一路由的别名及官方共用额度的接口仍在同组。SCF 仅执行已签名且已获该店策略批准的规则。原总预算和最小间隔仅用于旧通道，保留原配置以备回滚。

1. 在维护窗口暂停新任务，等待在途调用及待审批写请求处理完毕。保留旧版主服、审批服务、SCF 别名指向及各店策略清单。保持紧急停用、写权限和店铺映射不变。
2. 在仓库根目录用审批侧管理连接预览。下例中 `redis_owner` 代表已配置 TLS 和认证的 redis-cli 命令，`stores` 是经核对的完整店铺代码数组。核对店数、待创建清单及 Redis 持久化后才执行第二条命令。首次准备以外若已有店缺少状态，应先停下排查，不应重建以清除限流。

```bash
keys=('{walmart-cloud-safety}:control')
for store in "${stores[@]}"; do keys+=("{walmart-cloud-safety}:rates:v1:$store"); done
redis_owner --eval backend/scripts/prepare_walmart_store_rates.lua "${keys[@]}"
# 确认预览后执行，再次预览应为 would_create=0
redis_owner --eval backend/scripts/prepare_walmart_store_rates.lua "${keys[@]}" , apply
```

3. 为每个执行身份仅增加所服务店铺的额度键权限。Redis 7 根规则需允许 EVAL 声明 `~{walmart-cloud-safety}:rates:v1:<STORE>`，独立选择器为 `(+hget +hset +pttl ~{walmart-cloud-safety}:rates:v1:<STORE>)`。替换占位符，沿用原有独立选择器，不给控制键写权限。用 ACL DRYRUN 核对正反例并持久化。脚本只初始化无过期时间的店铺标记，不修改 ACL 或已有额度。
4. 各店执行器发布同一版本的已测 SCF 包，仍使用 protected-shared。审批端与主服切到同一提交，按原流程预览并核准各店合约差异、同步策略，再次预览应无变化。旧策略不能匹配新增的限流字段。所有调用进程升级完成前保持暂停。

### 发布前检查

第 4 步预览前，发布身份也须能读取这批店铺的额度状态。为每个已核准店铺单独声明 EVAL 键范围和只读选择器 `(+hget +pttl ~{walmart-cloud-safety}:rates:v1:<STORE>)`。确认发布身份不能 HSET 额度键，执行身份不能改控制表。审批进程的权限不变。配置变更须由管理员审核。预览、正式提交均检查完整店铺集合，缺键、店铺标记不符、有过期时间或无读取权限时停止。提交时再次检查，防止预览后状态变化。

### 恢复调度前验收

1. 暂停批处理，保持执行器、审批进程、主服及 Redis 时钟同步。确认策略再次预览为 UNCHANGED。发布身份在独立的 backend 工作目录记录验收起点，使用与策略发布相同的受控环境。
2. 在 15 分钟内从同版主服对每家获批店铺发起已授权的只读 POST，例如 sem_billing_history。核对每店实际业务响应、审计与目标 SCF 别名。禁止以写入、创建报表或增加授权代替验证。期间保持其他审批任务暂停，以免覆盖本次记录。未获准的店铺保持暂停并单独核查。
3. 使用发布身份完成下面的只读检查。只接受目标提交、完整策略、对应店铺和当前策略下新产生的已消耗审批记录。记录证明通过了云端限流和审批，不能证明 Walmart 返回了成功结果。

```bash
# 在发起上述验收请求前执行一次
SINCE_MS=$(date +%s%3N)
# 完成全部店铺的只读请求后，在同一终端执行
python -B -m scripts.run_walmart_auto_approval \
  --rules "$OWNER_RULES" --reviewed-digest "$PINNED_DIGEST" \
  --verify-rate-rollout "$SINCE_MS" --release "$DEPLOY_COMMIT" || exit 1
```

4. 仅在 RATE_ADMISSION_VERIFIED、店数与审批范围一致、业务响应正常、旧全局计数未被此次调用更新时恢复任务。该命令不自动启动任何服务。缺少证据、超时或某店失败时保持暂停，核对策略版本、SCF 包、Redis ACL 和调用记录，重新开始整批验收。

### 前向回退

- 新策略尚未发布时，先核对部署标记及各店策略是否仍为旧版本。确认未变后恢复同版旧组件并只读验证。若发布结果不明确，保持暂停并核实实时标记。
- 新策略已经发布时，暂停并排空调用。在包含线上发布提交的最新主线上另建回退分支，通过受审的 Revert 提交只撤销本次限流改动，保留后续其他业务变更。用 `git merge-base --is-ancestor "$PUBLISHED_COMMIT" "$REVERT_COMMIT"` 核实前后关系，失败即停止。禁止直接切回祖先 SHA、删除部署标记或用旧工具解析含 rate_rules 的新离线归档。
- 将回退提交作为一次新发布，保持同一批店铺、密钥、授权和文件暂存配置。以实时部署标记及现行策略为基准，使用回退版本的常规 --preview-deployment、--sync-deployment、再预览流程。逐店核对恢复目标范围和修订号递增，禁止重新 bootstrap。已执行完整回退的版本使用旧版验收流程，无需新版额度回执。
- 确认已恢复匹配的执行器、主服、审批服务和任务进程，审批启动校验及各店只读调用通过，再恢复调度。保留新旧计数、策略归档、审批及审计记录。任何一步失败，停止恢复并继续排查。
