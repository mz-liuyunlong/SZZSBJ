# SZZSBJ Walmart SCF 只读调用接入（密钥隔离）

## Current protected-contract integration standard (PR #404, candidate)

This section supersedes conflicting historical instructions below. It is a development
contract, not approval to activate any new production path. The existing routes and
legacy configuration remain unchanged. Use only platform-authorized account scopes,
operations and rate limits. No raw generic proxy is approved for protected writes.

### Entry point and reviewed operations

Use `build_production_gateway(session_factory)` from
`app.modules.walmart_scf.persistence` and `WalmartGateway.call` for registered
operations. Legacy defaults remain unchanged. Protected contracts require separate
cloud-owner activation and positive operation allowlists. In protected mode, all
non-GET calls require a durable business key and independent exact-event approval.
The production gateway now supports an opt-in manual owner handoff described below;
no approval-service resource or credentials are provisioned by this code.

| Capability | Public contract | Release condition |
| --- | --- | --- |
| GET | reviewed operation + actor/store scope | cloud-owned positive allowlist |
| POST/PUT/PATCH/DELETE | reviewed built-in operation | exact independent approval, persistent ledger, audit, and explicit risk policy |
| Read-semantic POST | reviewed exception only | exact independent approval and ledger; no blind retry |
| JSON | bounded structured response; 204 has no data | reviewed method/path |
| PDF | bounded PDF response | reviewed response kind |
| ZIP | reviewed report download; same HTTPS origin; no token forwarded | protected transport + cloud authorization; no redirect or new route |

Run the offline inventory from `backend`: `uv run python -c 'import json; from app.integrations.walmart.unified_api import public_contract_coverage; print(json.dumps(public_contract_coverage(), indent=2))'`.
Historical operations without reviewed contracts remain blocked; method support is not
an assertion that every official endpoint or every account permission is implemented.
For each missing operation: verify current official method, path, parameter/body schema,
response kind, write semantics, permission, retry/finality rules and quotas; add a reviewed
built-in contract and tests on both sides; obtain cloud-owner approval. Merging code alone
does not enable it. Do not use a generic URL or caller-provided host to fill gaps.

### Read failure and complete delivery

`gw.pages(..., retry_attempts=3)` opts into at most three attempts per eligible GET page (single-use inventory cursors are excluded),
with 2/4 second delays for explicit transient gateway/network failure or HTTP
500/502/503/504. Every attempt uses the existing authorization and quota controls.
HTTP 429, policy/signature/permission refusals, invalid payload and unknown errors
are not blindly retried. Use the provider cooldown and task scheduler for later runs.
`PageContract.identity_path` optionally detects duplicates using a contract-defined
unique item key; use `strict_snapshot=True` to require declared totals to remain stable across pages. Never commit a
partial scan as complete. The in-memory scan resumes the current failed page;
a process restart reruns the full scan. Durable cursor resumption is permitted only
when the provider supplies a verified stable cursor/snapshot and the owning business
persists rows and checkpoint atomically. An offset alone is not a stable snapshot.
Even equal totals cannot prove snapshot consistency for a changing collection.

### Non-GET recovery

Use one stable business idempotency key per intended operation, the same payload
and store, and a new independently approved signed envelope for any authorized retry.
In the opt-in owner approval path, non-GET read-semantic operations also require
an approval reference and ledger entry; non-2xx results remain unknown until
reconciled. A 2xx/202 response confirms acceptance, not necessarily final business
completion. Follow feed/report/status polling rules for asynchronous operations.
Never generate a fresh business key to bypass an unknown result or retry a timeout
blindly. The owner must first verify the authoritative final provider outcome.

`DbWriteLedger.pending_attempt(key)` reads immutable attempt identity; a trusted
reconciliation worker can use `resolve_checked(attempt, outcome="ok"|"failed", evidence_ref=...)`
after authoritative read-back and proof that no delayed execution is possible. A
stale or changed attempt is rejected under the existing database row lock. The
helper never sends a write. An `attempting` entry is not automatically resolved:
quiesce/review the original worker and remote execution before any manual resolution.
A missing record in an eventually consistent API is not proof of non-execution.
`evidence_ref` identifies the independently retained evidence; a string alone is not proof.

### Error handling and ownership

| Result | Required handling |
| --- | --- |
| Permission/signature/cloud approval denied | stop; review authorization; no automatic retry |
| `WALMART_PAGE_RATE_LIMITED` | respect provider cooldown and reschedule |
| `WALMART_PAGE_TOTAL_CHANGED`, `WALMART_PAGE_DUPLICATE_IDENTITY` | discard incomplete scan; revalidate snapshot |
| `WALMART_PAGE_REQUEST_FAILED` | retry only per read policy, otherwise rerun complete scan |
| `WALMART_WRITE_PENDING_REVIEW` | authoritative read-back, no resubmission |
| `WALMART_RECONCILE_ATTEMPT_CHANGED` | reload evidence and attempt; no state mutation |
| `WALMART_WRITE_ALREADY_DONE` | reuse existing accepted result; no duplicate write |

The common layer owns transport, contracts, permission, audit, rate-limit admission,
read retries, write ledger and safe reconciliation primitives. Business owners own
operation-specific authorization, business key, data persistence, finality/read-back
rules, scheduling, actual activation and verification. Cloud owner controls approvals,
IAM/ACL, replay, revocation, audit retention and emergency stop. Real account/endpoint
coverage, large-file handling beyond synchronous size limits and cloud acceptance are
separate release gates. No live endpoint or production system is exercised by offline tests.

---

## Historical integration notes (not current activation instructions)

> 状态：代码审查用；**不代表已经部署**。本 PR 不修改腾讯云函数、SSM、生产数据库或 Walmart 凭据。

## 业务代码只调用一个入口

```python
from app.integrations.walmart.scf_read_factory import make_walmart_read_api

api = make_walmart_read_api(
    allowed_stores=frozenset({"HK2613"}),  # 必须由服务端鉴权确定
    approved_read_keys=frozenset({"wfs_inventory"}),
    function_by_store={
        "HK2613": "szzsbj-walmart-hk2613-executor",
    },
    cvm_role="SZZSBJ-CVM-SCF-Invoker",
    target_role_arn=("qcs::cam::uin/100013426561:roleName/SZZSBJ-CrossAccount-SCF-Invoker"),
    function_qualifier="stable",
)
result = api.call("HK2613", "wfs_inventory", params={"limit": 1})
# result.status_code / result.data
```

- 把 `api` 在后端集成层创建并注入 Service/Celery；不要在前端或 FastAPI Route 里处理 Tencent 签名或 Walmart Token。
- 上例只展示 **已审核** 的 `wfs_inventory`。其它 operation 需要在两端分别有契约和明确批准。
- 避免每次请求重新构造 API：建议每个进程复用 `CachedScfAssumeRoleIdentity` 实例，保留内存中的 STS 缓存；多个 Celery 进程分别缓存。
- `allowed_stores` 只能来自可信服务端鉴权，不能直接来自用户上传的店铺数组。
- **不要将示例映射直接覆盖 `server_probe.py` 的单店测试变量**：该脚本要求测试作用域恰好一家店。

## 从服务器到 Walmart 的链路

```text
SZZSBJ Service / Celery
  -> WalmartReadAPI.call(store_code, operation, params)
  -> Tencent CVM instance role（无 Walmart 凭据）
  -> STS AssumeRole -> 账号 B 短期 Tencent 身份
  -> Tencent SCF Invoke（应用指定目标；不代表 CAM 函数级授权）
  -> 账号 B SCF 验证绑定店铺 + API 契约 + 只读策略
  -> 账号 B SCF 读取本店 SSM -> 获取 Walmart Access Token
  -> SCF 发出 Walmart HTTPS GET -> 返回获授权业务数据
```

主服务器不得获取 Walmart Client ID、Client Secret、Access Token 或账号 B 的 SSM GetSecretValue 权限；仅持有腾讯云 *短期* 调用身份。SCF 的运行角色、密钥范围、出网和请求日志必须独立审计。把 Walmart 数据返回服务器不等于把 Walmart Token 返回服务器。

## 9 家店铺 SCF 映射

```json
{
  "HK2612": "szzsbj-walmart-hk2612-executor",
  "HK2613": "szzsbj-walmart-hk2613-executor",
  "HK2614": "szzsbj-walmart-hk2614-executor",
  "HK2615": "szzsbj-walmart-hk2615-executor",
  "CN2501": "szzsbj-walmart-cn2501-executor",
  "CN2502": "szzsbj-walmart-cn2502-executor",
  "CN2601": "szzsbj-walmart-cn2601-executor",
  "CN2602": "szzsbj-walmart-cn2602-executor",
  "CN2603": "szzsbj-walmart-cn2603-executor"
}
```

此为 **目标路由映射**，不应替代任何生产配置。当前仓库 `planner.py` 的 CN2502 出口注释过时，需独立核对实际部署。

## SCF 收到的事件

```json
{
  "version": 1,
  "operation": "marketplace_call",
  "store_code": "HK2613",
  "api_key": "wfs_inventory",
  "method": "GET",
  "path": "/v3/wfs/inventory",
  "query": {"limit": 1},
  "body": null,
  "approval_ref": null
}
```

请求只包含店铺、已批准 API、路径和动态参数，绝不包含 Walmart 凭据或 Token。

成功时 SCF 返回：

```json
{
  "success": true,
  "status_code": 200,
  "store_code": "HK2613",
  "api_key": "wfs_inventory",
  "data": {}
}
```

`data` 为获授权业务响应，此处省略实际字段和业务记录。失败返回稳定的 `status` 错误码，不返回认证头与原始异常。

## 已验证 / 未完成的边界

- 2026-10-28 人工测试：CVM 身份成功、STS AssumeRole 成功、九店 SCF `$LATEST` Health 成功、九店 `wfs_inventory` HTTP 200。
- 当前仓库 `TencentScfInvoker` 默认 `stable`，且禁止把 `$LATEST` 作为正式别名；**该 PR 不发布云函数、不创建别名**。
- 本 PR 仅新增进程内短期 STS 提供者和业务 API 构造入口。尚未接入真实业务路由/定时同步，未验证生产数据入库、订单/退款/广告等 API。
- 账号 B 云端已验证的出口行为与仓库 `scf_runtime.py` 私有代理实现不完全一致；上线前应读取实际部署版本和环境配置核对，**不能直接覆盖已运行的 SCF**。
- 未来要移除九家逐店维护接口白名单，必须设计安全的集中策略分发；不能把 192 项历史 API 目录当作全部批准。

## 审查与验收

1. 离线测试：`pytest -q tests/integrations/walmart/test_tenc_sts_identity.py tests/integrations/walmart/test_scf_read_factory.py`
2. 运行 `ruff format --check .`、`ruff check .`、`pytest`、`python -c "import app.main"`，以 GitHub CI 为准。
3. 核对实际生效的最小权限及继承策略。Invoke 为操作级授权（负责人转交腾讯云答复），不得视为函数级隔离；还须验证主服务器无 SSM 读权限、无 SCF 修改权限及无旧 Token Broker 越权能力。未通过不得启用候选通道。
4. 验收拒绝跨店调用、未批准操作、服务端用户无权店铺；确认日志中无 Token 和认证头。
5. **先完成正式平台授权及隔离环境安全验收，再取得单独生产变更审批。** 本 PR 不启用任何新通道；历史 Health 成功不构成权限隔离或生产验收证据。
6. 业务同步、分页、RAW/审计、DQ、幂等和 Celery 任务作为后续独立验收，不在本 PR 启用。

## WFS 写操作（2026-10-31 新增，默认关闭）

PMC「WFS 货件创建」需要 6 个写调用，契约在 `wfs_write_catalog.py`（全部 `mutating=True`，按 9–10 月真实执行过的请求体写 `request_schema`）：

| key | 调用 | 备注 |
|---|---|---|
| `wfs_inbound_shipment_create` | POST /v3/fulfillment/inbound-shipments | 幂等键 = inboundOrderId（业务侧建前 GET 查重） |
| `wfs_shipment_label` | POST /v3/fulfillment/shipment-label | 返回 PDF（`response_kind="pdf"`） |
| `wfs_inbound_preview` | POST /v3/fulfillment/inbound-preview | 查询型，但仍按写审批 |
| `wfs_inbound_shipment_cancel` | DELETE /v3/fulfillment/inbound-shipments/{inboundOrderId} | 临时 5xx/520 由业务侧重试 ≤3 |
| `wfs_shipment_quantities` | PUT /v3/fulfillment/shipment-quantities | |
| `wfs_shipment_tracking` | POST /v3/fulfillment/shipment-tracking | 追加语义 |

入口：`scf_write_factory.make_walmart_write_api(..., approved_write_keys=...)` → `WalmartWriteAPI.call(store, key, approval_ref=<业务操作 UUID>, body=...)`。读 API 仍然不能发写；写 key 不能通过 `approved_keys`（读审批）启用；OpenAPI 快照不能启用写。

链路差异（桥协议 v2，只有写工厂使用）：
- 事件多一个 `accept`（`json` / `pdf`）。
- Walmart 返回 4xx/5xx 时云函数**不再报 `WALMART_PROVIDER_ERROR`**，而是 `success=true, status_code=4xx, provider_error=<Walmart 错误体（去敏）>`，`WalmartResult.provider_error` 给业务侧展示原因。
- 箱唛 PDF 以 base64 回传（≤5MB），桥解码并校验 `%PDF` 头，`WalmartResult.pdf` 是字节。
- 协议 v1（现有只读路径）行为不变。

云函数部署要求（由云端负责人发布到 `stable`）：
- `SZZSBJ_WALMART_LIVE_MODE=owner-approved-read-write`（原值 `owner-approved-read-only` 继续只读）。
- `SZZSBJ_WALMART_APPROVED_WRITE_KEYS=wfs_inbound_shipment_create,wfs_shipment_label,...`（只能是上表的 key）。
- 读 key 仍走 `SZZSBJ_WALMART_APPROVED_READ_KEYS`；WFS 看板需要加 `inbound_shipments,inbound_shipment_items`（2026-10-31 实测当前只批了 `wfs_inventory`，调 `inbound_shipments` 返回 `WALMART_OPERATION_NOT_APPROVED`）。
- 写模式下传输超时 90 秒、透传 Walmart 错误体；策略 `StoreWritePolicy` 要求写事件带 `approval_ref`。

## 协议 v3：签名契约（2026-10-31，回应云函数所有者的架构要求；按其 10-31 六项补充修订）

目标：新增一个 Walmart 接口不再需要修改八个云函数的 `APPROVED_READ_KEYS` / `APPROVED_WRITE_KEYS` 并重新发布。设计全文见 `features/pmc-handover/chapters/76_walmart_unified_gateway_design.md`。

**适用范围**：本协议和云函数传输层固定 `https://marketplace.walmartapis.com` + `/v3/...`，覆盖的是 Walmart **Marketplace** 接口（含 WFS），不等于所有 Walmart 服务的 API。要支持其他官方域名或协议版本，需要独立审核并升级云函数。

### 签名覆盖什么（`contract_signing.signing_payload`）

协议版本 `v`、`kid`、目标店铺 `store_code`、目标云函数 `function_name`、`operation_key`、HTTP `method`、实际 `path`、`params_sha256`（路径+查询参数值）、`body_sha256`、`contract_sha256`、`response_kind`（json/pdf）、`risk`（read/write）、调用人 `actor_kind` / `actor_uid`、`request_id`、`issued_at`、`expires_at`、`approval_ref`。Ed25519，签名放在事件 `auth` 里（`kid / request_id / issued_at / expires_at / sig`）。调用人身份改一个字、approval_ref 改一个字，签名即失效。

规范化 JSON（两端同一函数 `contracts.canonical_json`）：UTF-8、键排序、分隔符 `,` `:` 无空格、非 ASCII 原样、拒绝 NaN/Infinity、数字按 Python `json` 规则（整数精确，浮点 `repr`）。两端跑同一模块，同一请求算出同一摘要。

### 有效期、重放、轮换

- 服务器默认签 120 秒有效（`ttl_seconds`，上限 300）；云函数拒绝 `expires_at` 已过、`issued_at` 超前 > 60 秒、TTL 不在 1–300 秒的签名。
- `request_id`（uuid4）每次调用新生成；云函数在验签通过后对 `(kid, request_id)` 做**原子首次领取**（`ReplayStore.claim`），领不到 → `WALMART_SIGNATURE_REPLAYED`。三种实现：`MemoryReplayStore`（本实例内存，只够读）、`FileReplayStore`（所有实例共同挂载的 CFS 目录，`open(O_CREAT|O_EXCL)` 原子建标记文件，`SZZSBJ_WALMART_REPLAY_DIR`）、`RedisReplayStore`（`SET NX PX`，`SZZSBJ_WALMART_REPLAY_REDIS_URL`）。**写操作只在共享存储（File/Redis）下执行**，否则 `WALMART_REPLAY_STORE_REQUIRED`——跨实例重放由云端自己挡住，不把主服务器账本当替代；账本和 Walmart `inboundOrderId` 唯一性是另外两层。
- 轮换：云函数 `SZZSBJ_WALMART_CONTRACT_PUBLIC_KEYS` 可同时放最多 4 把 `{"kid": 公钥}`；先加新公钥 → 服务器切新 `kid` 与私钥 → 观察无 `WALMART_SIGNATURE_KEY_UNKNOWN` 后删旧公钥。

### 契约来源

- 事件里的 `actor`（`{"kind": "user|system", "uid"}`）在签名之内，云函数验签时同时校验形状。
- `ContractSigner` 构造时绑定一个注册中心（生产 = `unified_api.reviewed_registry()`），**只签该注册中心里的契约**（按契约摘要比对）；业务代码临时拼的 method/path/schema、或 `prepare()` 之后被改过的契约，一律 `WALMART_CONTRACT_NOT_REGISTERED`。
- 云函数用事件里的契约 `operation_from_contract()` 重建 Operation（形状校验：方法集合、`/v3` 路径正则、字段结构、禁止 authorization/cookie 等受限参数名）再跑一遍 `prepare()`；调用方自报的 method/path/accept 只用来比对。
- 传输层（`https_transport`）仍固定域名、HTTPS、`/v3` 路径、不跟随重定向、不接受任何调用方请求头、请求 ≤ 2MB、响应 ≤ 5MB。v3 事件没有 headers 字段，多余字段整体拒绝。

### 风险等级（云函数自己判断）

`risk_for(method, key)`：GET = read；POST/PUT/PATCH/DELETE = write，除非方法是 POST 且 key 在云端代码常量 `READ_SEMANTIC_NON_GET_KEYS`（名单与各契约见下方「2026-11-24 第二批」；第一批时只有评价加速器一个、请求体钉死 `{}`，第二批扩到 11 个、请求体按契约 schema 限定键）。WFS inbound-preview 是 POST，仍按写处理。同一轮（2026-11-24）把财务回款对账用的两个 GET `recon_report_dates` / `recon_report_json`（`recon_catalog.py`，family `recon`，11-03 已只读跑通）登记进仓库；登记 GET 操作不需要改云函数，只需在线上读键清单放行。

**2026-11-24 第二批（负责人 13:46 / 14:00 书面授权「探测通过的全部开放」）**：
- `READ_SEMANTIC_NON_GET_KEYS` 扩成 12 个只读 POST（growth 4、报表下单 1、Listing 质量明细 1、商品建档规格 1、SEM 查询 5），每个的契约都把请求体钉成「只允许文档里的筛选 / 分页键」的对象；直连传输层对名单内 key 转发契约校验过的对象（重新序列化，不转发原始字节），其他方法 / 非对象体 / 写契约仍拒。
- 按需报表：`report_request_create`（`POST /v3/reports/reportRequests`，报表类型白名单 = 10-11 探测通过的 24 个枚举，请求体只许 `dataStartTime` / `dataEndTime`）→ `report_request_status_get` → `report_download`（新响应类型 `zip`：云函数拿到 `downloadURL` 后只在同一主机、https、`/v3/` 下取 ZIP，不跟跳转、上限 3.5MB、必须 `PK` 魔数，base64 回传；服务端 `scf_bridge` 解回 `zip_bytes`）。
- 新登记的只读家族：`payment`（付款对账单 / 绩效）、`insights`（Listing 质量 / 未发布 / Pro Seller）、`sem`（3 GET + 5 POST 查询）、`misc`（备货周期、分类树、运费账户 / 承运方式 / 模板 / 发货节点、SWW 包裹类型与发货日、webhook 元数据、WFS 入库运费报价、商品建档规格 POST 查询）；growth 加 3 个 POST 查询。
- 写：`sem_catalog.py` 登记 4 个 SEM 活动写操作（10-11 实测过），权限 `action:walmart:sem:campaigns:write`，与 WFS 写同一道闸（读写 live mode、`MAX_RISK=write`、写 key 清单、`approval_ref`、共享防重放存储）；服务端入口 `scf_write_factory.make_walmart_write_api` 按 `ALL_WRITE_KEYS = WFS ∪ SEM` 校验。
- **旧版协议只读（刘云龙 #358 审核，2026-11-24）**：v1 / v2 事件只允许 GET；POST / PUT / PATCH / DELETE（含 WFS / SEM 写、只读 POST）在云函数里于准备契约、取 token、发请求之前一律 `WALMART_LEGACY_READ_ONLY`。写与只读 POST 只走 v3 签名契约。注：gateway 用哪个协议看线上环境变量 `SZZSBJ_WALMART_SCF_PROTOCOL`，**默认 `1`（旧版），只能 GET**；只读 POST 与写需要线上设为 `3`，并配好签名密钥（`SZZSBJ_WALMART_CONTRACT_SIGNING_KEY_ID` / `SZZSBJ_WALMART_CONTRACT_SIGNING_KEY_FILE`）。上线时放行任何 POST key 之前，先确认这两项。`scf_write_factory`（`bridge_version=2`）目前无业务调用，因此不可用不影响线上。
- **云端钉死非 GET 契约（审核 #358 P1-1）**：所有非 GET 调用（只读 POST 与写）由云函数用包内 `cloud_contracts.builtin_non_get_registry()` 的契约执行，服务器签来的契约在方法、路径模板、字段、请求体开关 / schema / 类型、mutating、响应类型上任一不同即 `WALMART_CONTRACT_MISMATCH`，在取 token 之前拒绝。GET 仍是「服务端登记即可、不改云函数」。
- 上限：报表 ZIP 3.5MB、PDF 4MB（base64 后都在云函数 5.5MB 结果上限内）。
- 包清单（`build_walmart_scf_direct_bundle.py`）加 `_catalog_base.py` 与各新目录；未探测通过的 90 个能力（写 58、只读待探 32）不登记。云函数不信契约里的 `mutating` 字段单独判读；服务器声明的 `risk` 与云端计算不一致 → `WALMART_RISK_MISMATCH`。每店唯一开关 `SZZSBJ_WALMART_MAX_RISK=read|write`（`write` 还需 `LIVE_MODE=owner-approved-read-write`）；write 还要求 `approval_ref`。

### 与 v1/v2 的关系

- v1/v2 事件走原有代码路径和原有环境变量白名单（`APPROVED_READ_KEYS` / `APPROVED_WRITE_KEYS`），**不会因为注册中心全量启用而多出任何操作**（测试 `test_legacy_v1_keeps_its_own_allowlist_and_v3_is_off_without_keys`）。
- 云函数未配置公钥时 v3 事件直接 `WALMART_PROTOCOL_NOT_ENABLED`。
- 主服务器 `SZZSBJ_WALMART_SCF_PROTOCOL=1|3` 切换；回滚 = 改回 1（八店只读仍走 v1 白名单）。

### 云函数首次升级与回滚

1. 隔离环境（非 stable 的新版本号或独立测试函数）验证 v1 健康、v1 只读、v3 只读。
2. 灰度：仅 HK2613 发布新版本 + 配 `SZZSBJ_WALMART_CONTRACT_PUBLIC_KEYS`、`SZZSBJ_WALMART_MAX_RISK=read`、（可选）`SZZSBJ_WALMART_FUNCTION_NAME`；写入阶段再加 CFS 挂载 + `SZZSBJ_WALMART_REPLAY_DIR`（或 Redis）；切 `stable`；服务器 PROTOCOL=3 下跑库存、发货单、分页、4xx/5xx 错误处理；确认无异常。
3. 其余七店同样步骤。
4. 回滚：`stable` 别名指回旧版本号（环境变量多出的两项无害），服务器 PROTOCOL 改回 1。
5. 生产写入：代码验收 + 业务权限 + 幂等账本 + 审计通过后，才把某店 `MAX_RISK` 改 `write`；开发期间不做真实写。

仍需升级云函数的情况：协议版本、json/pdf 之外的响应类型、Walmart 域名或 `/v3` 基路径变化、运行时安全更新。密钥轮换和风险上限只改环境变量。**加接口、改契约、加业务模块不需要。**

测试：`tests/integrations/walmart/test_protocol_v3.py`（契约往返与形状校验、签名覆盖项逐一篡改含 actor、过期/超前/TTL、同实例与**跨实例**重放、Redis 实现、密钥轮换、未注册契约拒签、v3 读写执行、无共享存储拒写、风险上限与 POST 读语义、跨店/跨函数、v1 白名单不变、桥接端到端、PDF、provider_error、运行时门禁）；`tests/integrations/walmart/test_gateway.py`（授权矩阵、无账本拒写、审计失败拒写 + outbox 重放、账本稳定码、写结果分类 5xx/429→unknown 并阻止重发、账本状态机、`FileOutbox` 跨进程重放、`from_env` 要求持久 outbox）；`tests/modules/walmart_scf/test_persistence.py`（SQLite 生命周期、数据库里的状态机与 key 复用拒绝、进程重启、文件 outbox 重放进审计表、插入竞争、**迁移 0069 的显式 DDL 与 ORM 元数据逐项一致 + downgrade 有数据拒删**；设置 `SZZSBJ_PG_TEST_URL`（CI 用 `WALMART_LEDGER_PG_TESTS=1` + `TEST_DATABASE_URL`）时在 PostgreSQL 上跑 8 线程 `begin`/`finish`/`resolve` FOR UPDATE 与唯一约束并发，以及同一迁移比对）。PostgreSQL 部分**在 GitHub CI 必跑**：job `walmart-gateway-ledger-postgresql`（postgres:14 服务，`alembic upgrade head` 后运行该文件，junit 里出现 skipped 或三条 PG 用例缺席即失败）。

## 统一网关 `gateway.WalmartGateway`（2026-10-31）

业务模块只用这一个入口，不再各自包一层读/写客户端：

```python
from app.integrations.walmart.gateway import Actor, WalmartGateway

from app.modules.walmart_scf.persistence import build_production_gateway

gw = build_production_gateway(
    session_factory
)  # 读 SZZSBJ_WALMART_SCF_*；PROTOCOL=3 时加载签名私钥；
# 自带数据库审计 + 持久化账本 + 文件 outbox（裸 from_env() 会以 WALMART_LEDGER_REQUIRED 拒绝）
actor = Actor.from_principal(
    principal, store_codes=verified_store_codes
)  # 用户：RBAC 权限 + 店铺范围
worker = Actor.system(
    "pmc-wfs-creation", operations={"inbound_shipments", "wfs_inbound_shipment_create"}
)

res = gw.call(
    "HK2614", "inbound_shipments", actor=actor, params={"fromCreatedDate": a, "toCreatedDate": b}
)
rows = gw.pages(
    "HK2614", actor=actor, contract=PageContract(...), params={"shipmentId": sid}, page_size=50
)
many = gw.call_many(["HK2614", "HK2613"], "wfs_inventory", actor=actor, params={"limit": 50})
res = gw.call(
    "HK2614",
    "wfs_inbound_shipment_create",
    actor=worker,
    body=payload,
    approval_ref=f"wfs-ticket:{tid}",
)
```

授权在服务器侧 `authorize()`：操作必须在注册中心；店铺必须在服务器映射且在 actor 的店铺范围内；actor 必须有该操作的 `permission`（`action:walmart:<family>:read` / `action:walmart:wfs:shipments:write` / `action:walmart:wfs:shipments:cancel`，`*` 表示全部）；system actor 只能用自己代码里列出的 operations；写操作必须带 `approval_ref`（审计引用，不是权限）。失败抛 `GatewayError(code)`；Walmart 4xx/5xx 作为结果返回（`WalmartResult.provider_error` 给出去敏错误体），传输/云函数异常抛 `WALMART_GATEWAY_UNAVAILABLE` 等稳定码，业务侧按 UNKNOWN 处理、不得重发。**写操作的结果分类**（`gateway.write_outcome`）：2xx → ok；其它 4xx → provider_error（Walmart 明确拒绝，可用同一请求体重试）；**5xx / 408 / 429 → unknown**（请求可能已在 Walmart 生效，账本保持打开，必须回查后 `resolve`，期间同 key 再发 → `WALMART_WRITE_PENDING_REVIEW`）。

RBAC 落点：权限 key 由注册中心定义（`Operation.permission`），不是调用方传的；`Actor.from_principal` 只接受服务端登录身份（`Principal`）和服务端解析出的店铺范围（来源账号 + 店铺数据范围 → 店铺代码映射），普通用户无法自己传 permission、store_code 或 approval_ref 来获得权限——这三样都在服务端生成或校验。Celery / worker 用 `Actor.system(uid, operations=...)`，允许的操作写死在该任务代码里。

写操作幂等（`WriteLedger`，**持久化**）：`call()` 对写操作要求 `idempotency_key`（业务身份，如 `wfs-create:<inboundOrderId>`）。调用前 `begin` = 原子领取（PostgreSQL `SELECT … FOR UPDATE` + 唯一约束，并发只有一个赢家，输家得 `WALMART_WRITE_PENDING_REVIEW`），然后持久化一条 `attempt` 审计——**两者都成功，请求才会离开服务器**；调用后 `finish`（ok / provider_error / unknown / failed；finish 本身失败时审计行照写、key 保持 attempting、调用方得 `WALMART_LEDGER_UNAVAILABLE` 等稳定码）。上一次 attempting 或 unknown 的 key → `WALMART_WRITE_PENDING_REVIEW`，必须先回查（读 Walmart）再 `resolve`；已 ok 的 key → `WALMART_WRITE_ALREADY_DONE`；同 key 不同请求体 → `WALMART_WRITE_PAYLOAD_CHANGED`；同 key 换店铺或换操作 → `WALMART_LEDGER_KEY_REUSED`。**状态机**（`ledger_transition_check`，内存与数据库实现共用）：`finish` 只能从 attempting 出发且目标必须是上述四种之一，`resolve` 只能作用于打开的 key（attempting / unknown）且目标只能是 ok / failed / provider_error，**ok 是终态**，任何路径都不能把 ok 改回可重试状态；已关闭的 failed / provider_error 只能由 `begin` 重新领取（违反 → `WALMART_LEDGER_TRANSITION_INVALID` / `WALMART_LEDGER_RESOLUTION_INVALID`）；`begin`/`finish`/`resolve` 在 PostgreSQL 上都对该行 `FOR UPDATE`，八个对账进程同时关闭同一 key 只有一个成功。进程重启后状态只在数据库里，新进程看到的就是真实状态（`open_keys()` 给对账任务）。实现：`app/modules/walmart_scf/persistence.py` 的 `DbWriteLedger`（表 `integration_walmart_write_ledger`，迁移 `20261031_0069_walmart_gateway_ledger`）。网关**默认不带账本**（`RefusingLedger`：任何写 → `WALMART_LEDGER_REQUIRED`，读不受影响）；`from_env()` 拒绝不传持久化账本/审计，也拒绝 `InMemoryWriteLedger`（它只能在测试里显式构造）。生产只用 `persistence.build_production_gateway(session_factory)`。

审计（**数据库，可靠**）：每次调用（含被拒绝的）产生一条 `CallRecord`（店、操作、风险、actor、approval_ref、幂等 key、契约与请求摘要、状态码、结果、耗时；不含参数/请求体/响应体），由 `DbAuditSink` 写入 `integration_walmart_calls`（同一迁移）。sink 失败不再静默降级：记录进 **outbox**（`AuditOutbox`）并写日志；**写操作在 outbox 非空或 attempt 行写不进去时直接拒绝**（`WALMART_AUDIT_UNAVAILABLE`，并把刚领取的账本项 finish 为 failed）；下一次调用先重放 outbox。读操作照常返回结果，其证据在 outbox + 日志里等待重放。outbox 是**持久化的**：生产用 `FileOutbox`（目录 `SZZSBJ_WALMART_AUDIT_OUTBOX_DIR`，默认 `/var/lib/szzsbj/walmart-audit-outbox`，每条记录一个 JSON 文件，先写临时文件再 rename，sink 接收后才删除），网关构造时先 drain，所以上一个进程没来得及落库的审计结果在重启后进入 `integration_walmart_calls`；`MemoryOutbox` 只给测试，`from_env()` 不传 outbox 或传 `MemoryOutbox` → `WALMART_AUDIT_OUTBOX_REQUIRED`，目录建不出来 → 同码拒绝启动。多进程共用一个目录是安全的：`drain` 先把 `<name>.json` 原子改名为 `<name>.claimed` 认领，认领失败即另一进程已拿走、跳过；sink 成功才删文件，失败改回 `.json`；进程崩溃留下的 `.claimed` 超过 300 秒自动回收重试；`append` 写临时文件并 fsync 后再 rename。

**运维说明（outbox 目录里出现无法解析的文件）**：`drain` 遇到读不出或不是 `CallRecord` 形状的文件会原地保留并返回失败，此后**所有写操作都会被 `WALMART_AUDIT_UNAVAILABLE` 拒绝**（读照常），日志里有 `walmart audit outbox: unreadable record <文件名>`。处理：把该文件移出目录（例如移到同级 `quarantine/`），按文件内容人工补录一条 `integration_walmart_calls`（字段与 JSON 同名），然后下一次调用会自动继续 drain；不要直接删文件——它是唯一的证据。

主服务器环境变量：

| 变量 | 说明 |
|---|---|
| `SZZSBJ_WALMART_SCF_PROTOCOL` | `1`（默认，沿用 APPROVED_*_KEYS 白名单）或 `3`（签名契约；云函数升级后再切） |
| `SZZSBJ_WALMART_SCF_STORE_ID_MAP` / `_CVM_ROLE` / `_TARGET_ROLE_ARN` | 已有，不变 |
| `SZZSBJ_WALMART_CONTRACT_SIGNING_KEY_FILE` | 私钥 PEM（默认 `/etc/szzsbj/walmart-contract-signing.pem`，root:szzsbj 640，不进仓库） |
| `SZZSBJ_WALMART_CONTRACT_SIGNING_KEY_ID` | kid，与云函数 `SZZSBJ_WALMART_CONTRACT_PUBLIC_KEYS` 里的键一致 |

云函数环境变量（v3 新增）：`SZZSBJ_WALMART_CONTRACT_PUBLIC_KEYS`（必需）、`SZZSBJ_WALMART_MAX_RISK=read|write`（默认 read）、`SZZSBJ_WALMART_REPLAY_DIR`（CFS 挂载目录）或 `SZZSBJ_WALMART_REPLAY_REDIS_URL`（二选一；**没有则该函数只能读**）、可选 `SZZSBJ_WALMART_FUNCTION_NAME`（默认取 Tencent 的 `SCF_FUNCTIONNAME`）。

生成密钥（部署 AI，在主服务器上执行一次，私钥不离开服务器）：`python -c "from app.integrations.walmart.contract_signing import ContractSigner as S; from app.integrations.walmart.unified_api import reviewed_registry as R; s=S.generate(kid='szzsbj-2026-10', registry=R()); open('/etc/szzsbj/walmart-contract-signing.pem','wb').write(s.private_pem()); print(s.public_key_b64())"`，然后 `chmod 640` + `chown root:szzsbj`，输出的公钥交给云函数所有者。

新增一个 Walmart 接口的步骤：在对应 catalog 加 `Operation`（方法、路径、字段 schema、`mutating`、`response_kind`）→ `reviewed_registry()` 自动带上权限 → 写契约测试（参数校验、v3 事件往返）→ 业务模块通过 `gw.call` 使用 → 合并即生效，云函数不变。

## 2026-11-25 V3.1 通用代理（事件协议 v4）

负责人已授权本次实现：九家 SCF/SSM 保持隔离，SZZSBJ 可信后端代码自由定义
Walmart Marketplace 请求。**不新增运行时业务接口目录、读写风险上限、审批引用、
审计成功或业务幂等账本等通用调用前置条件。** v1/v2/v3 及原有业务权限逻辑保持不变；
新通用调用走 v4，不自动改造任何既有采购、广告、报表或其他业务模块。

### 内部 Python 入口

    from app.integrations.walmart.generic_client import call_walmart

    result = call_walmart(
        store_code, "POST", "/v3/example",
        query={"limit": 10}, body={"exampleField": "example"},
    )
    # result.status_code / result.data / result.provider_error / result.request_id
    # response_kind="pdf" -> result.pdf
    # response_kind="zip" -> result.zip_bytes / result.report_request_id

上例路径和字段仅为接口形状示例，并非真实 Walmart API；由业务代码提供官方定义。
支持 GET/POST/PUT/PATCH/DELETE、JSON 请求、JSON（含空响应）/PDF/报表 ZIP 响应、
官方 HTTP 状态及脱敏错误。ZIP 使用同一官方 HTTPS 主机的预签名下载链接，不转发
Walmart token；不跟随重定向。通用调用不自动重试结果不明确的请求，不自动执行真实写入。
不得将内部函数直接暴露为浏览器可指定任意 method/path/body 的 route。

失败时 `GatewayRejected` 的错误码（其中与云函数有关的两种）：云函数调用本身失败（网络、Tencent API）→ `WALMART_GATEWAY_UNAVAILABLE`；
云函数返回 `success=false` → `WALMART_GATEWAY_REJECTED:<云函数状态码>`（只透传形如 `WALMART_[A-Z0-9_]{1,64}`
的纯错误码，如 `WALMART_RESPONSE_TOO_LARGE`、`WALMART_TOKEN_REJECTED`；状态不是这种形状时只有
`WALMART_GATEWAY_REJECTED`，不带任何云端文本）。JSON 响应上限 1MB（`MAX_RESPONSE_BYTES`），超过即
`WALMART_RESPONSE_TOO_LARGE`，业务侧按分页缩小每页数量，不要求云端放宽。分页只解决 JSON 超限：PDF（4MB）、
错误响应体（64KB）、ZIP 下载超限同样报 `WALMART_RESPONSE_TOO_LARGE` 但不靠分页解决；整包超 5.5MB 报
`WALMART_PROVIDER_RESPONSE_TOO_LARGE`。其他失败码：店铺无路由 `WALMART_STORE_GATEWAY_UNAVAILABLE`、签名前契约
校验失败（原样透传 `ContractError` 的码）、`WALMART_GATEWAY_SCOPE_MISMATCH`、`WALMART_PROVIDER_NOT_SUCCESSFUL`。

### 配置与兼容

复用原有 SZZSBJ 店铺映射、CVM/STS 调用身份、Ed25519 签名私钥及 kid；SCF 继续使用
本店 SSM、公钥、绑定店铺/function、现有 live mode 及批准的网络出站设置。
v4 不读取业务 approved keys、max risk、approval ref 或业务账本。
保留基础签名、有效期和防重放；如未配置共享 Redis/CFS，防重放仅在单 SCF
实例内有效，不能声称跨实例防重放。真实写入前必须认识这一风险，既有业务自身防重复
逻辑不删除。不要让通用通道接收不可信前端请求。

固定目标 https://marketplace.walmartapis.com/v3/，禁止调用者提供外部 URL、
任意认证头、token 端点、编码路径逃逸；敏感响应和凭据不得返回。
这是现有 JSON 请求传输能力的通用化，不覆盖其他域名、API 版本、multipart、
XML、任意文件上传、未经实现的响应类型。ClientContext 上限 64 KiB；JSON 响应
1 MiB，PDF 4 MiB，ZIP 3.5 MiB，SCF 封装不超过 5.5 MiB；v4 主服务器接收层
适配 SCF 返回的 JSON 包装大小，旧通道的默认限制不变。

### 验证与升级

- 先运行后端全量 preflight、v4 专项 pytest、旧 v1/v2/v3 回归和真实 ZIP
  的 Python 3.10 离线 smoke。所有请求均为 mock，禁止真实 Walmart 调用。
- 记录 CN2601 当前 stable 版本；核对签名、公钥、角色、SSM、店铺绑定、网络、
  函数超时及共享重放状态，不读取或输出密钥值。
- 使用同一 CI 产出的 ZIP 发布独立版本。可通过构造测试版本 qualifier 做只读灰度，
  再按授权切 stable；不能把主系统指向尚未支持 v4 的版本。验证旧查询和通用查询。
- CN2601 验收后分别升级其余八个函数。不得自动复制店铺绑定或密钥配置。
- 回滚：将各 stable 别名恢复到记录的旧版本，停止新通用调用；主系统按原版本回退。
  未合并、未部署前，不宣称真实云端验证通过。

本次新增内部协议，不新增公网 API、页面、数据库、迁移、业务定时任务或真实写入。


## 2026-12-14 授权执行网关安全增量（#404，未上线）

候选云端安全门禁：显式选择 `SZZSBJ_WALMART_GENERIC_POLICY=restricted-read` 时，
只接收签名 v4 的 GET JSON 请求、禁止请求体、限制精确路径及允许的 query key、
拒绝其他协议及 read-write live mode，并要求共享 replay store。
`SZZSBJ_WALMART_GENERIC_APPROVED_READ_PATHS` 是云端所有者审核后的 JSON 对象
（精确相对路径映射到允许的 query key 数组），不得由调用方动态修改。
空/非法策略拒绝执行。不配置 policy 时仍为历史 legacy 行为，不能视为安全迁移完成。
这只是防御性只读候选限制，不是业务字段级授权、写审批或完整生产网关。
没有改变网络路径、默认开关、密钥角色、业务适配或报表传输。
仅离线验收；真实店铺授权、CAM 权限负向测试、共享重放设施及发布均另行确认。

### #404 公共接口交付边界（2026-12-14）

本专项只负责公共授权执行层、安全、通用响应、标准部署及接入文档，并保留既有调用兼容性回归。
WFS 财务、PMC、Listing、SEM、库存、订单及账单等具体业务迁移由各自业务负责人独立实施，
不是本 PR 的交付任务。不得在本 PR 自动切换业务路由、启用任务或退役旧线路。
公共能力与正式业务授权分别验收。生产环境的部署及测试由负责人执行，AI 提供流程与验收代码。

### 公共层安全验收证据（仅离线与审核）

| 验收项 | 必须保留的证据 | 不合格时 |
|---|---|---|
| 制品来源 | 最新 PR SHA、同 SHA 的 CI、ZIP SHA256、源码 manifest 核查结果 | 不批准发布 |
| 主服务器最小权限 | 实际身份、角色信任链、继承策略和资源范围的脱敏审查；仅批准调用权限 | 不批准接入 |
| 密钥保护 | 禁止主服务器读取 SSM、修改 SCF/角色或提权；独立测试资源的策略负向验证 | 拒绝接入 |
| 执行角色 | 自有凭证授权范围的脱敏审核；禁止读取其他租户的凭证 | 拒绝接入 |
| 凭证返回 | 离线 mock 响应、异常和日志检查；不提交或输出真实密钥 | 拒绝发布 |
| 执行授权 | 未授权操作、无效签名、重放、跨租户和异常请求被拒绝的测试结果 | 拒绝发布 |
| 平台合规 | 正式账户、应用、接口授权和适用网络接入政策的独立批准记录 | 不执行真实调用 |

网络连通性不替代平台授权或安全验收。此清单不提供生产开通命令，也不允许通过切换网络身份规避账号审查。

受限只读策略配置还会拒绝重复路径/查询键、空白或控制字符、认证凭证类查询键及超过 64 KiB 的配置。配置错误不得通过放宽授权策略解决；该限制仍不是完整字段级授权或正式业务接入许可。

受限只读执行器的上游非 2xx 响应仅保留 HTTP 状态和固定 `provider_error.code=WALMART_PROVIDER_ERROR`，不返回任意上游诊断正文；已有敏感键拒绝仍生效。历史兼容模式不变。429 不应通过切换身份或线路重试；本变更不提供限流、重试或路由能力。

### Aggregate request admission ceiling (candidate, disabled by default)

The reviewed WalmartGateway can enforce a single shared request ceiling across all
operations and stores. Each page consumes one admission; denied writes do not open
a ledger entry. No automatic retry, fallback, alternate identity or route is added.
This is a conservative fixed-window gateway admission limit, not a guarantee of
provider API quota compliance; token exchanges and callers outside this gateway
are not counted. A boundary burst is possible.

Configuration is all-or-none: SZZSBJ_WALMART_REQUEST_BUDGET_LIMIT,
SZZSBJ_WALMART_REQUEST_BUDGET_WINDOW_MS and SZZSBJ_WALMART_REQUEST_BUDGET_REDIS_URL.
Absent configuration preserves existing behavior; partial or invalid configuration
fails closed. The offline audit script checks syntax only, without connecting to
Redis or printing credentials. The shared record must be provisioned and reviewed
by an authorized administrator; the gateway never creates or resets missing state.
A missing, expired, inconsistent or unavailable record denies admission. All
workers must share the same approved state; failover, restore and concurrency
behavior require separate verification before activation.

Stable failures: WALMART_BUDGET_CONFIG_INVALID, WALMART_BUDGET_EXHAUSTED,
WALMART_BUDGET_UNAVAILABLE. Callers must stop on denial, not retry through another
identity or transport. Pagination returns no partial result. Existing write
approval, ledger, audit and authorization requirements remain unchanged.

The candidate is not approved for production activation. Before release, verify
platform policy and approved aggregate quota, actual permissions, shared Redis
durability and atomicity, current main compatibility and complete tests. No
production configuration changes or business migration are included.

### Independent cloud admission guard (defensive candidate, not activated)

The candidate protected-read mode adds an independently administered cloud-side
stop decision, one shared conservative admission interval, and an admission audit
record before the transport. It accepts only the existing restricted-read policy;
all writes and legacy protocols are denied. It grants no new operation or network
route. No valid caller signature can bypass that read policy. A halted mode denies
all protocols. Legacy compatibility is not protected mode.

The control state and its TLS Redis access must be administered independently of
the main host. Missing, expired, invalid or unavailable state and audit failures
deny admission. The fixed global state must not be reset by requests, split by
identity, or writable from the main host. Audit records describe admissions, not
provider success, rejected requests, or a complete tamper-proof audit trail.
An interval limits admissions, not simultaneous in-flight calls or every provider
HTTP request. Stop decisions do not cancel a call already admitted.

Before activation, verify independent administration, shared-state atomicity,
durability and restore behavior, audit retention and permissions, credential
revocation, the absence of accessible legacy executors and token-return paths,
and the provider's approved access scope. Token Broker changes are deferred;
its actual absence or isolation remains a release blocker. The independent
write-approval workflow is not implemented; protected mode therefore denies
all writes. No production change or live provider test is authorized by this
candidate.


The protected-read gate requires cloud-owner-maintained positive authorization
for the already verified signing key ID. Missing or revoked IDs deny each new
admission independently of the main host's signature. The control decision,
admission interval and append are evaluated in one Redis script. The audit
includes a digest of the key ID, not key material. Never reuse a revoked ID.
Remove retired public keys from verification configuration and confirm every
reachable version honors revocation. This does not revoke Tencent temporary
credentials, issued Walmart tokens or already admitted calls.

A dedicated isolated Redis 7 CI service exercises the packaged admission script
with 64 competing requests, policy modification denial, live key revocation,
stop decisions, and missing state/audit denial. This is not a production TLS,
IAM, disaster recovery or tamper-proof audit acceptance.


### Independent exact approval for existing signed contracts (candidate only)

The optional protected-contracts security mode narrows the existing v3 signed
contract executor. It rejects v1/v2/v4, requires shared replay, built-in pinned
contract shape, cloud-owned explicit operation allowlists and the existing live
mode and risk ceiling. No new operation, route, or access is granted. The
protected-read mode remains read-only. Generic writes are not accepted in the
protected modes.

A mutating request additionally needs an independent, exact signed-event
approval with a short expiry, bound to all event fields and consumed once in
the shared cloud state before transport. An approval reference supplied by the
main host is not sufficient. A changed body, store, request ID, signature or
expiry is a different approval. The owner must review the actual request outside
the main host. The cloud runtime cannot grant approvals or reset their consumed
state. A failed or ambiguous provider result does not restore the approval.

The consumed-approval state must be provisioned independently, durable and
non-expiring; an outage or missing state denies the write. The owner must
validate restore, retention, operator separation and least-privilege ACLs before
activation. Existing legacy runtime configurations are not hardened simply by
merging code, and must not remain reachable as bypasses. These candidate
protections are not authorization for production execution or new provider access.


## Public foundation phase 2 (candidate; not activated)

- Official read contract `inventory_by_sku_nodes` and `inventories_list` limit 1..50.
- New protected-only, explicitly allowlisted contracts: `inventory_update_single`,
  `price_update_single`, `item_retire`, `webhook_subscription_status_update`.
  The latter accepts status only: no URL, headers or authentication changes.
  Its raw response is not returned because it may contain subscription authentication
  settings. All new write errors return HTTP status and a fixed code, not diagnostics.
  Price accepts the documented REDUCED/CLEARANCE USD subset only; inventory accepts
  quantity only and requires matching query/body SKU. No broad feed or promotion API.
  These require distinct business permission, durable write ledger, and independent
  exact signed-event approval; v1/v2 and legacy signed executors must reject them.
  No new role grants, real platform calls, or enabled operations are included.
- A 2xx acknowledges the upstream request, not necessarily the final published state.
  Before replaying a failed write, check the current state and newer business intents.
  Retirement may take time; do not assume an unchanged listing means no request arrived.
- Walmart documents ordered single-use cursors for `/v3/inventories`; a timed-out or
  failed page aborts the scan. Never retry an old cursor or run a parallel scan in the
  same session. See https://developer.walmart.com/us-marketplace/reference/getmultinodeinventoryforallskuandallshipnodes .
- `WalmartGateway.pages(..., journal=FileScanJournal(private_dir), run_id=job_id)`
  optionally uses a dedicated existing owner-only (0700) directory on a local filesystem
  with durable rename/fsync and flock. The trusted scheduler supplies the stable job ID;
  never use user-selected paths or IDs. Only scope hash, attempt, counts and scan state
  are persisted. Restart uses a NEW scan from page 1; prior rows and cursors are never
  reused. `scan_complete` does NOT mean the downstream business transaction committed.
  Scheduler must serialize sessions, respect cooldown and publish the full result
  idempotently. This is safe restart, not cross-host or immutable-snapshot resume.
  Do not deploy on storage whose flock/fsync semantics have not been verified.
- Coverage reports exact method/path matches, candidate equivalents (manual verification
  needed, not an approval), unmatched paths, and entries outside the public v3 contract
  separately. Token exchange stays internal. No URL or operation is auto-enabled.


## Final common foundation handover (candidate; overrides historical notes)

### Independent owner approval (manual handoff implementation)

- No new production grant or network route is created. The main gateway can use an
  injected `OwnerApproval` or an explicitly configured private existing absolute
  directory via `SZZSBJ_WALMART_OWNER_APPROVAL_DIR`, never both. Protocol 3 is required.
  The directory must be owner-only 0700, non-symlink; requests and receipts are 0600.
- The gateway signs the exact request, publishes a bounded temporary
  `<sha256>.request.json`, and waits at most 90 seconds and until five seconds before
  signature expiry. This is sensitive business data: use only a separately approved
  secure transfer and review channel; never send to chat, ticket logs, or public storage.
  The request is cleaned up on normal exit. A hard crash may leave files; the owner
  must apply private retention and cleanup, never replay an expired envelope.
- On an independently controlled owner host, review the full immutable event, including
  store/function, operation, actor, exact parameters and body, business approval reference,
  digest and expiry against the independently authorized business intent. Merely receiving
  a request is NOT approval. `backend/scripts/approve_walmart_event.py` requires explicit
  `--apply`, `--reviewed-digest`, `--store`, `--function`, `--operation`, and `--event`.
  It verifies the signed envelope and pinned built-in contract using the owner's public-key
  configuration and a separate memory replay store, then atomically grants ONLY that digest
  in existing cloud control Redis. Its owner Redis identity must be independently managed;
  never give it to the main host or runtime executor. It will not provision missing control
  state, override a halted/revoked key or refresh an existing/consumed grant.
- Transfer only the returned JSON receipt through the approved channel and atomically place
  it as `<sha256>.receipt.json` in the gateway's private directory. The receipt itself
  grants nothing: the cloud still verifies the signature, cloud allowlist and exact owner
  state, consumes the grant once and enforces quota. A forged receipt cannot make a request
  authorized. If the review cannot finish inside the signed TTL, stop; no automatic retry.
- This is a functioning explicit review handoff, not an unattended approval service or
  a deployed integration. Any future automated reviewer must enforce a genuinely independent
  authorization policy. Do not approve arbitrary signed events from the main host. Actual
  owner identity, transfer channel, Redis TLS/ACL, public keys, timing, durable consumed
  state, CAM and legacy access need separate cloud acceptance before enabling this option.

### Durable multi-worker recovery

- Local `FileScanJournal` now excludes different job IDs in the same store/operation
  session. Its guarantee is local only. For multiple hosts use `RedisScanJournal`
  and the same dedicated, durable, TLS Redis state on every participating worker.
  `SZZSBJ_WALMART_SCAN_REDIS_URL` opt-in makes it the gateway's default for `pages` and
  requires a trusted stable `run_id`; the caller cannot override this configured journal.
  No fallback when the Redis state is unavailable. Do not share the cloud-owner control
  identity or reuse unrelated app queues. No existing production key is reset or created.
- Owner pre-provisions the dedicated non-expiring hash identified by `SCAN_STATE_KEY`
  with `version=1`. Each run binds the store, actor, operation contract, parameters,
  pagination rules and bounds. The independent session lock binds store + operation,
  not the caller-selected run ID. All acquisitions/progress/completion/recovery are atomic.
  No rows, cursor, request body or token are stored. Lock remains after crash/uncertain
  failure; no lease expiry/automatic takeover. If Redis is lost or rolled back, halt the
  worker group; never recreate state to clear unknown operations.
- A supervisor reads `interrupted_attempt` and may call `release_after_quiescence` with
  the exact attempt token and independent evidence reference ONLY after checking every
  old worker and provider request has stopped and required cooldown has elapsed. The CAS
  refuses a stale attempt. The next run scans from page 1. This does not fence provider
  requests or guarantee snapshot consistency, and it does not atomically commit downstream
  business data. Business owners must publish idempotently and reconcile finality separately.
  Immutable snapshot resume requires a provider-supported stable checkpoint and owner data
  persistence; one-use inventory cursors must never be replayed. Direct legacy calls outside
  the shared gateway are not serialized by the journal and must not overlap protected scans.

### New API registration template (no extra business endpoints in this increment)

1. Verify the current official documentation, schema, permission, media type, quotas,
   finality and retry behavior; use the existing matching catalog family.
2. Add an `Operation` with unique key, fixed method and path, strict fields and body schema,
   response kind, explicit mutation semantics, and source. Existing `cloud_contracts.py`
   now holds the single family registration map for main and cloud. Add a new family there
   only if truly needed. Add new writes in the protected-only catalog and explicitly map
   their business permission in `WRITE_PERMISSIONS`. Never add them to legacy families.
   A read-semantic POST is an explicit, separately reviewed risk exception, not a generic
   read approval. New packaged modules require the existing ZIP source manifest update.
3. Add contract, default-deny, permission, cross-store, schema tamper, replay, and provider
   response/recovery tests. Registry parity tests check main/cloud/legacy shapes and risks.
   Do not add a generic URL, unrestricted body, alternate route, or automatic approval.
4. Business code calls `gw.call(store, key, actor=verified_actor, params=..., body=...,
   approval_ref=business_ticket, idempotency_key=stable_business_key)` for non-GET.
   For read pagination use the reviewed `PageContract`, stable job ID, bounded limit and
   the configured journal. Use a fresh business job only after explicit authorization and
   never to evade a pending write or shared scan lock.
5. Obtain independent cloud allowlist and platform permission; compile/test the packaged
   artifact, verify effective IAM/ACL and test on approved isolated resources before enabling.

### Error handling additions

| Error | Action |
| --- | --- |
| WALMART_APPROVAL_CONFIG_INVALID / WALMART_CLOUD_APPROVAL_DENIED | stop; verify independent review/config; do not fabricate approval |
| WALMART_SCAN_BUSY | do not start a parallel session; inspect owning run |
| WALMART_SCAN_JOURNAL_UNAVAILABLE | halt/reschedule only after state and durability verified; no local fallback |
| WALMART_SCAN_SCOPE_CHANGED / WALMART_SCAN_ATTEMPT_CHANGED | reject stale or changed task; recheck evidence |
| WALMART_SCAN_JOURNAL_OVERRIDE_FORBIDDEN | use the configured shared journal |
| WALMART_WRITE_PENDING_REVIEW | reconcile authoritative outcome; never blindly repeat |

A protected write that raises a typed gateway/contract exception after the durable ledger
opens remains unknown rather than being classified as a safe denial. Earlier business
compatibility is preserved by default-off configuration. The registry before/after snapshots,
full local tests, real isolated Redis CI and packaged smoke are separate evidence; they do
not prove actual Tencent permissions or production readiness. All historical deployment and
legacy activation examples above are non-authoritative for this protected configuration.

## V3 shared cloud contract policy — phase 1 candidate (2026-12-15)

This opt-in candidate does not activate production or change network routes. Keep
V3, existing SSM, VPC/NAT/EIP, signing, shared replay, quotas, kill switch and audit.
The direct-read-only transport remains read-only according to its existing rules.

The new `SZZSBJ_WALMART_CLOUD_CONTRACT_POLICY_SOURCE` setting defaults to
`packaged` (unchanged). `shared` is valid only with `protected-contracts`, V3,
shared replay and existing independent cloud control. Conflicting legacy read/write
allowlists and contract snapshot settings fail closed. No fallback to legacy or V4.
Do not alter stable configuration until separate acceptance is completed.

In `shared` mode the independent cloud owner authorizes a store-scoped digest of a
reviewed contract in the existing control state. `shared_contract_scope` excludes only
the aggregate registry version; changing method, path, fields, schema, permission or
source changes the digest. Normal parameter values and unrelated API additions do not.
Admission checks that scope atomically with signer allowlist, kill switch, quota, exact
non-GET approval consumption and audit. The runtime must not mutate control state.
Missing, revoked or inaccessible policy denies transport. No business caller can grant
its own policy. This change does not grant provider access or alter account scopes.

New authorized GET contracts can be registered in the project and centrally approved
without editing each function's environment or uploading a new function package.
Existing non-GET still must match packaged contracts and carry exact independent
approval; new non-GET definitions remain blocked in phase 1. Do not substitute a raw
proxy or weaken the non-GET gate. Phase 2 requires separate security review of the
independent policy delivery/approval service and write semantics. This candidate does
not yet automate publication of policy approvals or migrate business callers.

Acceptance: mock end-to-end V3, cross-store, replay, revoked/changed contract and
non-GET approvals; isolated Redis ACL, admission and audit tests; existing V1/V2/V3/V4
and ZIP regression; full preflight/CI; separate cloud IAM/ACL and fixed-egress proof.
Rollback by preserving previous artifact/alias and its matching configuration; do not
change existing aliases or authorize provider calls as part of this code review.

## V3 shared cloud contract policy — phase 2 candidate (2026-12-15)

This section supersedes phase 1's direct per-scope Redis fields. The `shared`
source is still opt-in; no production activation is part of this PR. The SCF
now reads one independently published, complete versioned policy per store.
The policy is atomically checked with the signer, quotas, halt, replay,
exact-event approval and admission audit. Raw scope fields grant nothing.
The versioned release replaces the previous set; omission revokes a contract.
A prior exact non-GET grant is not valid under a different policy version.

Owner-side release workflow (no Tencent SCF console or deployment required):

- Independently obtain and review the clean, CI-approved project commit.
- Generate a private plan with `backend/scripts/manage_walmart_contract_policy.py
  plan` from that checkout: specify the store, revision, previous manifest SHA256,
  and explicit repeated `--operation` keys (or `--empty` to revoke all).
- Review the complete contract definitions, provider-approved scope and plan
  digest. Transfer the plan only through the approved independent owner channel.
- Run the same command's `apply` subcommand on the independent owner host with
  `--manifest` and the separately reviewed `--reviewed-digest`. Its existing TLS
  Redis connection must use the owner identity, never the main/SCF runtime identity.
  The script checks the trusted checkout, exact registry, digest and CAS revision.
  The previous SHA and next revision prevent stale publication. The admission audit
  binds the active policy hash and revision. Keep the plan and receipt for review.

For non-GET exact approval use the existing independent owner tool with
`--shared-policy`; no automatic approval or owner credentials on the main host.
New reviewed non-GET operations not known to the SCF package can use the shared
policy without republishing SCF only under an already approved write transport,
write risk ceiling, strict supported JSON contract and independent exact approval.
Unknown POSTs are conservatively writes, not new read-semantic exceptions.
Existing packaged contracts and read-semantic POST pins remain authoritative;
aliases of packaged non-GET routes cannot bypass them. The validated direct
read-only route remains read-only; new write authorization does not change it.
For new dynamic writes, only a bounded acknowledgement crosses the boundary;
the gateway ledger remains unknown until authoritative read-back. Existing
body/response media limits and special operations remain unchanged.

Owner-side tooling is excluded from the SCF artifact. Cloud acceptance must
verify publisher/runtime ACL separation, shared Redis persistence and replay,
active policy revocation, fixed egress, store binding and old-route isolation.
No policy publication, live write, migration, or production deployment was done
by this code change. Rollback of policy is a new reviewed version containing the
previous approved set, never a stale revision replay. Retain previous SCF artifact
and matching configuration for code rollback.

## V3 shared contract policy — final code candidate (2026-12-15)

The following supersedes the phase 2 limitations for compatible contract
revisions and publication. It does not activate any cloud resource.

- `plan-batch --selection` accepts a private owner-reviewed JSON array of
  explicit store selections (up to 200). Each entry contains store, revision,
  previous_sha256 and operation_keys. `apply-batch` requires the exact reviewed
  release digest, a clean trusted project checkout and independent owner identity.
  One atomic compare-and-replace publishes the full batch; one stale store blocks
  all stores. No wildcard, self-approval, or per-function deployment.
- Existing non-GET contract schema/parameter revisions can be published without
  an SCF code update in shared mode, provided the existing method, route, risk
  and supported JSON media remain unchanged. Existing reviewed POST-read routes
  retain their fixed route/risk and must have a strict JSON object schema.
  Unknown non-GET operations are writes. Route aliases, changed risk/identity and
  unsupported media remain denied. Each revised scope and exact non-GET event
  must be independently reviewed; the owner tool validates its trusted registry.
- Optional protected direct VPC egress is a new, explicit owner-approved route
  candidate. It is separate from the existing direct-public-readonly mode, which
  remains read-only. The new route is only available for signed V3 with shared
  protected policy, an independently approved network configuration and explicit
  owner approval. It binds one store, fixed Walmart HTTPS origin, no redirects or
  env proxies, and never falls back. Existing live/risk ceilings still apply.
  Actual fixed EIP, no fallback, CAM/SSM/Redis boundaries and write permission must
  be verified independently before enabling this route. Do not treat an
  environment flag or a health response as that proof.

Business changes within the approved protocol and route require only a project
release and the independently controlled policy publication workflow. Platform
permissions, risk-class changes, new media or security/network upgrades still
require separate authorization. Neither a merge nor a policy plan grants access.
The initial SCF artifact and config migration, owner provisioning, single-store
gray release and live acceptance are outside this code change.

## Project release workflow and canonical gateway (final candidate)

The owner-side publisher supports an archived-policy delta workflow. Keep the
initial successfully published `plan-batch` artifact as the baseline; do not use
an unapproved or unsuccessfully applied plan as an active baseline.

- `plan-next --baseline <private-baseline.json>` compares the current clean,
  reviewed project checkout to the previous per-store contract scopes. Optional
  `--selection <private-selection.json>` is an explicit JSON array of
  `{"store": "...", "operation_keys": [...]}` replacements for existing stores.
  Unselected stores retain their previous approved keys. New operations are never
  implicitly approved, and newly provisioned stores need an initial publication.
- Review the exact proposed release digest and the added/removed/changed keys.
  A plan contains no credentials and has no effect on Redis or SCF. A removed
  registry key must be explicitly removed from its store selection before release.
- On the independent owner host, run `apply-next` with the same baseline, reviewed
  plan and independently recorded digest. The publisher reconstructs the entire
  plan, atomically CAS-publishes only changed stores and returns the next complete
  baseline with its digest. Archive the returned baseline only on success. A
  no-change plan makes no Redis call; it compares the archived policy, not live state.
- Perform this as an explicit release gate before enabling new business callers.
  No policy writer credential belongs in normal project CI or the business host.
  A changed policy is never self-approved by a project merge.

New modules use `app.modules.walmart_scf.persistence.build_production_gateway`
and `WalmartGateway.call/pages/call_many`, with a verified actor, store scope,
operation key, and existing approval/idempotency requirements. No new generic
method/path proxy is exposed. The opt-in main-host protected mode selects the
independent `protected-shared` function alias, requires V3 signing, owner
approval, request budget, scan journal and durable persistence. Its supported
legacy factories and generic entrypoint reject rather than downgrade in strict
cutover mode. Default legacy mode remains unchanged. Existing lanes need not
be migrated to activate the new gateway in the coexistence mode below. Old
alias isolation, actual CAM/SSM/Redis ACLs and fixed-EIP verification remain
mandatory before production activation.

## Required activation without forced business migration (owner scope clarification)

The new public execution framework must be usable permanently after acceptance.
It is not necessary to implement every Walmart API in advance or migrate
existing SEM, PMC, WFS fee-report or remote collection routes in this PR.

- `legacy`: unchanged prior composition during installation/rollback.
- `protected-shared-coexist`: the public production gateway always selects
  the protected-shared SCF alias, signed V3, shared policy and the same
  independent approval/budget/scan/audit prerequisites as strict mode.
  Existing finance, legacy inventory facade, SEM and dedicated store-server
  routes remain unchanged. This is the initial activation mode, not a claim
  that every legacy lane has been retired or isolated.
- `protected-shared`: strict future cutover; legacy factories reject and the
  migrated finance and inventory adapters select the protected gateway.
  Enable only after separate caller and route acceptance. Store-server
  routes have independent switches; do not silently reroute them.

After cloud acceptance set `SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE=protected-shared-coexist`
and `SZZSBJ_WALMART_SCF_PROTOCOL=3` once in persistent main-host configuration.
New business integrations use build_production_gateway, reviewed contracts
and independently published policy, never the legacy generic client. Failure
of a protected request does not trigger legacy fallback. The existing legacy
lane remains a residual security surface; verify actual IAM, signer isolation
and fixed EIP. Retire old permissions separately after accepted migration.

Verify each enabled store's policy, alias, replay, ACLs, fixed egress and
main-host foundation. Non-GET exact-event approvals remain independent; no
new writes or owner grants are enabled by this PR. Code merge is not activation.


## Strict production cutover review (owner requirement, supersedes coexistence as a target)

Production acceptance targets `protected-shared` only, with no fallback to legacy
SCF executor aliases or generic proxies. Legacy mode is a manual emergency rollback
artifact, not an approved parallel production route. Do not enable strict mode until
every live business route has an accepted migration and verified security boundary.
The PMC and WFS fee store-server routes have a separate owner-approved physical
route; do not silently switch their egress or claim they already implement V3.

The Walmart-specific Tencent client rejects unrecognized SCF function targets and
cross-store token broker events in strict mode. Token broker read timeout is 120s,
separate from the protected executor's 270s and SSM's 12s. Verify actual cold-start,
function execution bounds and egress independently before release. WFS fee task
soft limits are submit 540s, poll 300s, download 420s and review 600s; each hard
limit adds 30s. Review remains a bounded multi-page task, not a guarantee that
every provider page can finish within that budget.

WFS fee report creation persists SUBMIT_UNKNOWN before sending the request. Only
a trustworthy matching report receipt, or a definitive pre-dispatch refusal,
can remove uncertainty. If a read-back list does not contain a matching receipt,
the job remains pending; the hour-based rate window alone must not authorize a
new submission. Review pending jobs with the owner and the provider's official
request history; never clear the marker just because the list is empty.


### Strict activation blockers (do not activate this candidate)

The legacy token broker and the unsigned PMC/WFS/remote workers are not V3
execution endpoints. The strict client refuses raw bearer-token issuance and
the old execution entrypoints refuse new work before token/SSH. PMC exposes a
disabled reason; WFS report steps pause without dispatch. Current installation
and manually approved rollback modes retain the original store-server routes;
no route is switched automatically. Existing recovery of already-produced
artifacts is not a new Walmart request and must not be deleted.

The next code candidate must integrate independent V3 contract/approval/replay
admission into the approved per-store execution route, without switching egress.
Do not enable strict mode merely to stop the legacy workers: this would stop
their business tasks. Run the read-only cutover audit
(`cd backend && uv run --no-sync python -m scripts.audit_walmart_strict_cutover`)
from the exact reviewed release and each actual service environment. It always
reports the known unmigrated lanes until their implementations are replaced.
No successful audit substitutes for independent cloud/SSH/IAM/egress acceptance.


## V3 child candidate: final release checklist

The PMC creation, WFS finance report and remote collection business ports
have candidate strict-mode wiring. They are not approved for production
merely because the build succeeds. Keep Draft until exact-head CI and
independent review pass. In particular:

- Keep the existing business store allowlists. The old PMC/WFS host map is
  still used as a store-membership configuration in these factories; its
  aliases are not invoked in strict mode. The independently installed
  child V3 alias map selects the actual SSH destinations.
- Match each existing physical store server to its restricted child account.
  Require immutable package/hash, independent key provisioning, restricted
  execution, durable replay storage, independent policy and fixed egress.
- Inventory and recover any legacy remote-only archives before disabling the
  old shell accounts. New V3 collection recovery never calls Walmart.
- Verify every approved store and business family, including real response
  shapes, provider pagination, report receipts and ambiguous write recovery.
- Strict activation requires a separate owner decision; a typo, missing
  configuration, revoked store approval or unavailable route must not
  silently fall back.

No production config, credentials, migration or networking changes are
performed by this candidate. The offline cutover audit deliberately remains
not-ready until live acceptance is completed.
