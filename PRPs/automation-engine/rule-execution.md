# 规则表达式与执行机制设计（AUTO-PRP-04）
> Status: Draft / Owner Approval Required / Implementation: NOT AUTHORIZED
> Baseline: e67984b600c71723b44ff2dc1039aa1a969cdd36 (main, PR #377); 2026-12-01。
> 本文件只用于方案验收，不是实现、迁移、外发或部署许可。五份文件须作为同一设计包审查，冲突时以 AGENTS.md 和已批准的数据契约为准。

关联 [总 PRP](../automation-engine.md)、[DB](database-design.md)、[数据源协议](../../docs/data-sources/decisions/automation-engine-data-source-decision.md)、[验收](onboarding-acceptance.md)。
## 1. RuleSpec v1：WHEN / IF / THEN / FOLLOW UP
规则配置为 versioned typed AST，不执行任意代码；前端根据 catalog 动态生成字段/操作符/值选择器。保存编译、类型推导、权限/依赖检查，发布锁定依赖版本和 scope。支持简单/高级模式；高级支持递归 AND/OR/NOT、分支、函数、聚合。AST 节点 kind=literal/field/metric/compare/logic/function/aggregate/relation；类型和 grain/单位检查；禁止 eval、exec、任意 SQL、正则灾难回溯、脚本/网络调用。后端为唯一计算真源，前端表达式预览非执行依据。建议深度≤8、节点≤100、分支≤16、动作≤16、窗口≤365天、relation hop≤2、list≤100；管理员在安全上限内配置，不得无限递归/跨源笛卡尔积。
~~~json
{
  "schema_version":1,
  "root_source":{"key":"pmc.purchase","version":1},
  "scope":{"mode":"dynamic","filter":{"kind":"logic","op":"AND","args":[]},"max_grant_ref":"approved-scope"},
  "triggers":[{"key":"daily","type":"schedule","cron":"0 9 * * *","timezone":"Asia/Taipei"},{"key":"changed","type":"data_published","event_key":"purchase.updated"}],
  "detection_grain":["scope_key","object_key"],
  "condition":{"kind":"logic","op":"AND","args":[
    {"kind":"compare","op":"lt","left":{"kind":"field","id":"received_qty"},"right":{"kind":"field","id":"purchase_qty"}},
    {"kind":"compare","op":"gt","left":{"kind":"function","name":"elapsed_days","args":[{"kind":"field","id":"expected_arrival_at"},{"kind":"function","name":"as_of","args":[]}]},"right":{"kind":"literal","type":"integer","value":3}}
  ]},
  "branch_mode":"first_match",
  "branches":[{"key":"overdue","priority":10,"when":{"kind":"literal","type":"boolean","value":true},"actions":[{"key":"owner_message","type":"notify","recipient":{"kind":"dynamic_role","key":"purchase_owner","missing":"block"},"channels":["feishu"],"channel_policy":"all","template":{"key":"purchase_overdue","version":1},"group_by":["recipient"],"delivery":{"mode":"daily","local_time":"09:30","timezone":"Asia/Taipei"}}]}],
  "episode":{"mode":"on_enter","initial":"baseline_silent","debounce":{"samples":1},"repeat":{"interval_hours":24,"action_keys":["owner_message"]},"escalation":[],"recovery":true}
}
~~~
示例说明：假定字段均已登记；本例为无升级动作的合法结构示例；若启用升级，须定义并引用同版存在的 supervisor_message，完整带升级/恢复示例见 §7。空 AND 仅 scope 允许表示已授权全集，不允许空触发条件无意全量命中；必须显式 true 并审批。触发样例 event 与字段为拟定，不代表已实现。时间统一采用来源时区/配置时区，项目默认展示 Asia/Taipei，Walmart 业务日 America/Los_Angeles；不要混用自然日和滚动24h。

## 2. 类型、计算与三态
| 类型 | 运算 |
|---|---|
| integer/decimal/percent/money | eq/ne/gt/gte/lt/lte/between，四则，round；百分比统一明确比例与展示单位；money 同币种或已批准换算 |
| string/enum/id | eq/ne/in/not_in/contains/starts_with；ID string 精确，不自动大小写转换 |
| bool | eq/ne/not；未知不可当 false |
| date/timestamp/duration | before/after/between/elapsed_days/elapsed_hours/date_add/as_of；timezone 必填 |
| collection | count/distinct_count/sum/avg/min/max/exists/all；必须声明 grain/window/去重键/空集策略 |
所有类型支持 is_null/is_not_null（仅对可用且语义允许的实际 null；缺字段或过期不同）。字段间比较、条件 IF/COALESCE（只对批准 null）、连续 N 天、滚动窗口、环比、阈值穿越需函数注册，纯确定性、类型签名、版本、资源预算；新函数作为通用扩展需独立评审。分母为0、非法单位、非有限数、历史缺口、未授权值、不可用源返回 UNKNOWN + reason；不造0。用户自定义指标需明确 grain、聚合、单位、时区、公式版本和来源；不得覆盖正式财务/库存公式。百分比统一存 ratio 或 percentage_point 由字段契约声明，禁止隐式混合。
三态表：AND 若任意 F 则 F，否则有 U 则 U，否则 T；OR 若任意 T 则 T，否则有 U 则 U，否则 F；NOT U=U；数据质量另记 VALID/MISSING/STALE/INVALID；依赖 scope/授权不完整时整体 BLOCKED，不因短路泄露或判正常。若一个分支命中但依赖新鲜度不满足，禁止发送该分支，除非这是明确获批的数据质量规则。UNKNOWN 不触发普通告警或恢复、不累计有效连续样本；迟到/重复样本不增加计数。数据恢复后重新评估，使用明确有效时间窗口。
状态变化需前值+当前已提交 revision；无前值建立基线，不能推断变化。历史窗口闭开 [start,end)，聚合先按粒度去重；环比前期为0时 UNKNOWN 或已批准特殊策略。跨源仅使用已注册关系，1:N 需显式 EXISTS/ALL/aggregate，未匹配 UNKNOWN；源数据时间不一致时按 max skew 合同判过期。

## 3. Trigger / schedule
| 类型 | 语义 |
|---|---|
| record_created / field_changed / state_changed | 可靠事件 + revision，明确变化字段与前后值 |
| data_published / task_completed / registered_external_event | 权威提交后触发，事件按 source+type 路由 |
| schedule | IANA timezone + cron/interval，DST 重复时 slot ID 唯一，跳过不存在本地时间或显式 next-valid 策略 |
| deadline / sustained / stale | 统一调度器按数据/时间窗口计算；不是独立每规则 task |
| manual_preview | dry-run only；真实发送使用单独 test-send 授权 |
触发与发送时间分离。触发器多选，事件+定时可能重复命中但 episode/occurrence 幂等；纯数据变更型触发可按对象/规则版本/有效 source revision 去重；时间、窗口、持续、过期类不得仅按数据 revision 去重，必须包含时间 slot/as_of 与依赖版本。详细键见 §8。规则变更 epoch 增加，旧事件仅按批准的重放策略执行；首次启用默认静默建立基线，未来状态变化触发；时间类持续异常可按明确提醒策略，存量首次发送需显式 preview + confirm。错过 schedule 采用 bounded catch-up（建议最多最近1 slot；历史回放需人工批准），deadline 不依赖数据更新。
dispatcher 领取未 fanout 事件和到期 trigger_state，按依赖索引生成 run；支持 cursor/lease/fencing；worker 按源/范围/时间合并受授权查询，分块持久化；失败重试、不 advance cursor，定期 reconcile stale leases、未完成事件、已批准的 change cursor。不得用 MAX(sequence) 忽略乱序提交。数据源无可重放历史时禁止假装能恢复瞬时事件，配置时提示。DB 事件/状态为真源；Redis 丢失仍可恢复。网络不在业务事务内。

## 4. Episode / branch / actions
- NORMAL→ACTIVE：fresh T 且 debounce 满足，episode_no++；on_enter 默认仅一次。BASELINE_SILENT 已满足建立 active baseline 但不发初次消息，后续提醒按配置。
- ACTIVE + T：同 episode；按实际 elapsed_time 或已批准 slot repeat；新 branch 优先级变化可按配置发一次；first_match 依 priority/order，all_match 需显式选择且独立 action key，重复接收人默认按同 payload 合并。
- ACTIVE + F：fresh definite false 或显式恢复条件 T 才 RECOVERED；恢复动作只发一次且仅对已批准对象。若恢复条件与主条件矛盾（同时 T）配置校验/运行标记冲突，不擅自恢复。UNKNOWN 保留 episode 与最后确定状态，抑制恢复/提醒，数据质量另报；删除/不再有权限不等于恢复。
- ACK 独立 actor/time，经当前权限校验；可停止提醒（可配置）但不修改异常事实；升级/恢复仍依策略。权限撤销不发送给历史接收人；组内部分失败独立处理。
- 一次性 event 通知无长期 episode 时使用 producer_event_id + event type/branch + object identity 作为 occurrence；持续异常用 rule stable ID + scope/object + episode_no + action_key + semantic slot。实例保存 version 与 epoch；动作幂等 key = hash(rule ID/version/epoch, occurrence/group window, branch/action, recipient identity, channel/app, scope)，同一逻辑动作重试不换 key。多渠道 all 各自 task；preferred 由员工当前授权偏好；fallback 仅明确未发送的失败才切换，UNCERTAIN 不自动跨渠道补发。检测 grain、汇总 grain、收件人 grain 分开；group_by 仅允许批准维度，组窗口闭合后冻结成员与证据，使用唯一 group key，超时/超长分片 deterministic，去重；变更成员/owner 重新校验而非盲追加。

## 5. Delivery policy
立即 / fixed local time / daily / weekly / aggregate window / delay；quiet hours 跨午夜，按配置时区推迟（过期按 expiry 丢弃并记日志）；cooldown 按 rule+object/recipient+channel；重复/升级/恢复独立开关；消息上限按全局/渠道/app/规则/员工/群/window 原子计数，默认建议每规则100/day、同对象60min 冷却，实际审批后配置。超额进入 bounded defer 或 BLOCKED，不能无限堆积。模板用允许变量（field IDs/metric IDs/approved links、count、group items），渲染 AST 无脚本，转义文本/卡片、长度及条数限制，隐去无权限字段或阻断。点击查看业务链接只做导航，服务端再次认证/权限；交互确认 callback 签名/重放/本人鉴权另立 PRP。
Adapter interface：capabilities(), validate_target(ref), render(approved_payload), send(task, idempotency_key), classify_result(response), reconcile(provider_ref) 若支持。飞书复用 IAM FeishuService/Directory，应用 scope 下身份；钉钉、站内独立实现，未验证禁用，不假设同一模板或 API 限额。secret_ref 由配置系统解析，adapter 不回传秘密。对每个任务独立重试：明确 429/暂时网络/5xx（仅在可判定未受理或 provider 幂等保证时重试），尊重 Retry-After，指数退避+抖动、最大次数建议3、最大时限；明确拒绝/无权限/身份无效 BLOCKED 或 FAILED，修复后人工授权补发；超时或崩溃无法确定是否受理 UNCERTAIN，先 reconcile/人工核验，不盲重发。区分 API_ACCEPTED、SENT、DELIVERED/READ（仅真实渠道证据）、ACKNOWLEDGED，绝不把 accepted 当已读。全局/渠道/规则 switch 默认禁用外发，发送前再读 epoch 和授权；in-flight 不能撤回，必须审计。网络 at-least-once 不保证 exactly-once；DB 唯一约束+provider idempotency/unknown 管理减少重复。

## 6. 规则发布与故障控制
DRAFT/SHADOW_PREVIEW/ENABLED/PAUSED/CONFIG_ERROR/ARCHIVED；preview real read 不生成 events/instances/actions；允许记录独立 preview run/脱敏样本。发布需要同版本、同依赖、同 scope 近期 preview（建议24h，变化后作废），影响范围/预估发送量/缺人/权限/渠道验证，CAS + 审计 + 显式授权；active draft 编辑不影响 live。恢复历史版本生成新版本并重新验证，不回写历史。schema/权限/渠道变化触发 CONFIG_ERROR 或暂停受影响动作；允许先 dry-run 不外发。任务隔离，错误码/对象/字段/运行阶段可追溯；全局 health：event backlog age、due lag、run duration、UNKNOWN率、失败/uncertain、retry depth、quota blocks；监控报警走独立受控通道，不允许同故障递归自触发。每个 run 记录 version、scope hash、as_of、读取水位、命中/过滤原因及耗时。保留限量 evidence 而非整张表。

## 7. RuleSpec v1 完整合同（T01.02 固化机器 schema，以下为规范）
所有对象 additionalProperties=false，除显式扩展参数按已注册 config_schema；版本固定 schema_version=1；ID 非空稳定小写编码，引用必须 resolve 到已批准版本；JSON 数值使用 Decimal 字符串用于 money/decimal/percent，整数禁止 bool。未知字段/运算符/插件/循环、权限或单位不匹配在保存时报可定位 JSON pointer 的错误，未批准引用仅允许 candidate 草稿，不允许发布。下表 R=required，O=optional；默认值服务端 canonicalize 后签 hash。上限沿 §1。
| 对象 | 字段与约束 |
|---|---|
| RuleSpec | R schema_version, root_source, scope, triggers[1..N], detection_grain[1..N], condition, branches[1..16]; O name（UI 元数据归 rules）, branch_mode=first_match, episode={mode:on_enter,initial:baseline_silent,debounce:{samples:1},recovery:false}, recovery_condition, extension_refs=[] |
| SourceRef/MetricRef/TemplateRef | R key:string, version:positive integer；模板与指标的版本不得隐式 latest |
| Scope | R mode=dynamic/fixed, max_grant_ref, filter:BoolExpr; O fixed_ids（fixed 时必填且非空）, excluded_ids=[], organization/tag filters（使用获批字段）；权限是 grant 与实时 scope 交集 |
| Trigger | R key,type；schedule 必填 cron 或 interval_seconds（二选一）+ timezone；data_published/task_completed/record_created/state_changed/field_changed/registered_external_event 必填 source ref（缺省根源）+ event_key，field_changed/state_changed 另需 field_ids 与 from/to 可选；deadline/sustained/stale 必填 check_interval_seconds,time basis/field 或 freshness ref；manual_preview 不参与正式 scheduler |
| Expr literal | R kind=literal,type,value；type=boolean/integer/decimal/percent/money/string/enum/id/date/timestamp/duration/list/null；money/percent 必填 unit/currency 按契约；list 元素同类型；null 仅批准 nullable |
| Expr field | R kind=field,id；O relation_path=[]（registered relation keys），source_ref 默认为根源；不可任意 table.column |
| Expr metric | R kind=metric,key,version；O relation_path=[]；引用需 grain/单位兼容 |
| Expr compare | R kind=compare,op,left；二元比较 right 必填，between 用 bounds[2]，in/not_in 用 list，is_null/is_not_null 禁止 right；返回 BoolExpr |
| Expr logic | R kind=logic,op=AND/OR/NOT,args；AND/OR 至少1项（scope 空 AND 特例），NOT 恰1项 |
| Expr function | R kind=function,name,args；O version 默认已锁定函数版本；函数签名来自 registry，校验参数、单位、返回类型和资源 |
| Expr aggregate | R kind=aggregate,op,input,grain,distinct_keys；涉及历史必填 window={basis,timezone,start/end或rolling,unit}；O filter,relation_path=[],empty_policy=unknown；计数空集0只在来源完整且契约批准，sum/avg 等显式处理 |
| Expr relation | R kind=relation,relation_key,quantifier=exists/all/single,expr；1:N/N:M 不允许 single；ALL 对空集合按批准 empty_policy，默认 UNKNOWN；限制 hop/fan-out |
| Branch | R key,priority:int,when:BoolExpr,actions[1..16]；key 唯一，priority 相同按明确顺序；无命中不执行；all_match 默认 false |
| Action | R key,type,recipient,channels[1..N],template,delivery；O channel_policy=all,group_by=[],parameters={}；第一期 type=notify；动作 key 全规则唯一，任何未来 type 必须有批准 adapter/config_schema |
| Recipient | discriminated union：employee_ids（固定内部ID集合）、dynamic_role（source+role key）、department_ids、role_ids、supervisor_of（基础 resolver）、group_refs（channel/app/group），均 R kind+对应 refs，O missing=block,multiple=all（必须授权）；组合可用 kind=union,items，去重/权限见§10 |
| Delivery | R mode=immediate/daily/weekly/fixed/aggregate/delay；模式要求 timezone+local_time/weekday/at 或 window_minutes/delay_seconds；O quiet_hours,cooldown_seconds=3600,daily_limit=100,max_attempts=3,expires_after_seconds,overflow=defer；实际限值受 settings/渠道上限 |
| Episode | R mode=on_enter/once_per_event；O initial=baseline_silent,debounce={samples:1} 或 duration_seconds,repeat={interval_hours,action_keys},escalation=[{after_hours,action_key}],recovery=false,recovery_action_keys=[],ack_stops_repeat=false；引用必须存在且模式匹配；显式 recovery_condition BoolExpr |
| Group | group_by 只允许已批准 detection/recipient/group dimensions；window key/close/late policy、part limits 由 delivery 与渠道能力确定；按 scope + recipient + channel + group dimension canonical key |
触发器、函数、动作、模板组件 schema 随 catalog 动态加载；前端根据 discriminant/type/operator 渲染控件，服务端再次校验；不得使用业务专属枚举。所有引用锁定、schema migration 及 canonical serialization（键排序、明确数字/时间格式、数组顺序仅在有语义时保留）由 T01.02 提供 golden fixtures。规则/指标依赖环拒绝，禁止未授权动态 URL 或任意脚本。

### 完整可通过合同验证的合成 fixture（结构验收，不宣称已经实现或可在真实 PMC 发布）
前置合成 catalog：source test.purchase@1，field quantity/received integer item、due_at timestamp；event purchase.updated@1 已可靠登记；role purchase_owner、supervisor_of 可解析；template overdue@1、recovered@1 与 feishu@1 为隔离批准 fixture；scope fixture-scope 获批。以下结构引用齐全，实际机器 schema 验收由 T01.02/A25 执行：
~~~json
{
  "schema_version": 1,
  "root_source": {"key":"test.purchase","version":1},
  "scope":{"mode":"dynamic","max_grant_ref":"fixture-scope","filter":{"kind":"literal","type":"boolean","value":true}},
  "triggers":[
    {"key":"daily","type":"schedule","cron":"0 9 * * *","timezone":"Asia/Taipei"},
    {"key":"changed","type":"data_published","event_key":"purchase.updated"}
  ],
  "detection_grain":["scope_key","object_key"],
  "condition":{"kind":"logic","op":"AND","args":[
    {"kind":"compare","op":"lt","left":{"kind":"field","id":"received"},"right":{"kind":"field","id":"quantity"}},
    {"kind":"compare","op":"gt","left":{"kind":"function","name":"elapsed_days","args":[{"kind":"field","id":"due_at"},{"kind":"function","name":"as_of","args":[]}]},"right":{"kind":"literal","type":"integer","value":3}}
  ]},
  "branch_mode":"first_match",
  "branches":[{"key":"overdue","priority":10,"when":{"kind":"literal","type":"boolean","value":true},"actions":[
    {"key":"owner_message","type":"notify","recipient":{"kind":"dynamic_role","key":"purchase_owner","missing":"block"},"channels":["feishu"],"template":{"key":"overdue","version":1},"delivery":{"mode":"immediate"}},
    {"key":"supervisor_message","type":"notify","recipient":{"kind":"supervisor_of","base":{"kind":"dynamic_role","key":"purchase_owner"}},"channels":["feishu"],"template":{"key":"overdue","version":1},"delivery":{"mode":"immediate"},"parameters":{"phase":"escalation"}},
    {"key":"recovery_message","type":"notify","recipient":{"kind":"dynamic_role","key":"purchase_owner"},"channels":["feishu"],"template":{"key":"recovered","version":1},"delivery":{"mode":"immediate"},"parameters":{"phase":"recovery"}}
  ]}],
  "episode":{"mode":"on_enter","initial":"baseline_silent","debounce":{"samples":1},"repeat":{"interval_hours":24,"action_keys":["owner_message"]},"escalation":[{"after_hours":72,"action_key":"supervisor_message"}],"recovery":true,"recovery_action_keys":["recovery_message"]}
}
~~~
Action parameters.phase=enter（默认）/escalation/recovery/repeat；非 enter 动作仅由相应 episode 策略触发，不在普通 branch 首次命中时执行；validator 检查 escalation/recovery/repeat 引用 phase 合法（repeat 可复用 enter 动作）。本 fixture recovery 使用 fresh definite false；显式 recovery_condition 可覆盖默认（配置后必须为 T 才恢复，主条件同时 T 视为冲突）。非法 fixtures：未定义 action key、类型错/混币、循环指标、任意 SQL、未知字段、越权 scope、无时间区、group 跨授权、时间规则无 scheduler、scope 变更未重验、channel 未验收；全部拒绝发布。

## 8. 四种独立去重键与跨源影响
| 层 | 唯一身份及语义 |
|---|---|
| 事件 | producer_key+producer_event_id+payload_hash 校验；事件 ID 重复相同 hash 幂等，不同 hash 隔离 |
| 数据评估 | rule_version+epoch+root scope/object+dependency revision vector+event/changed-field identity；仅纯数据依赖可跳过相同版本 |
| 时间评估 | rule_version+epoch+trigger_key+timezone slot/as_of window+root scope/object；source_revision 不变仍按新 slot 执行；历史窗口/连续天数与过期状态变化同理 |
| 动作 | stable rule+version/epoch+episode/occurrence+branch/action+recipient+channel/app+scope+group window/part；同逻辑 attempt 重试保持 key |
调度 run key 按 DB §2；跨触发重复产生同 episode/occurrence 时仅动作层去重，不省略应有时间判断。例采购单 V100 第1/2/3天未逾期，第4天超过阈值仍产生新 eval slot，首次异常一次；同一日 data_published+schedule 同时运行不得多发。时间函数固定 run as_of；deadline 依 approved calendar/timezone，连续条件按独立有效观察日/slot，不按 worker retry 次数；未知观察不计连续（是否断开连续由明确定义，默认断开，保留 active episode）。
反向依赖见 AUTO-PRP-03 §9；compiler 生成 root→dependent sources/functions/metrics/relationships/time/recipient/template closure，事件按 reverse locator 获得 root keys，旧/new group 均计算；合并批次、授权过滤、边界截断并记录 completeness。无反向映射先 bounded rescan 或配置异常，不能无声遗漏。

## 9. 状态、版本与运行边界补充
明确转移表：无记录→BASELINE（初次观测）；BASELINE/NORMAL + T→ACTIVE（按 initial policy 决定是否 enter）；F→NORMAL；ACTIVE+U→UNKNOWN(active retained)；UNKNOWN+T→ACTIVE（同 episode）；UNKNOWN+F→RECOVERED（仅上次 definite active）；RECOVERED+T→ACTIVE（新 episode）；任何非 active + U 不构造新 episode。ACK/取消/离职/对象删除不等于恢复；tombstone 根据 source contract 标 closed/unavailable 并审计，默认不发恢复。debounce N 样本或时长，重复 revision/slot 不累加；恢复须新鲜可信。显式恢复策略优先按前节定义。状态及历史/动作原子写。
版本切换：纯文案/模板或接收人/策略变更默认保留已有 episode，取消旧 epoch 未发送动作，新的 version 不重发 enter；新负责人交接通知仅显式配置。条件/粒度/关系变更需 preview + 选择重新静默基线（默认）或经批准迁移 episode，保留历史，不重置成未告警而补发；scope 扩展仅新对象静默基线，范围移除标 unavailable。重放/补发为高危单独操作，不自动重发已成功任务；同 key 改 payload 拒绝。首次启用静默不禁止未来按已配置提醒发送；若想完全等恢复后新异常，需独立 policy。
失败分类：编译/权限/能力错误 CONFIG_ERROR/BLOCKED 不重试；查询暂时失败 RETRY_WAIT（cursor 不推进）；不完整数据 UNKNOWN；worker 崩溃 lease/fence 回收；发送未知 UNCERTAIN 按证据处理。preview 按 run_kind 独立、无事件/实例/动作；运行完整性、授权与 version fingerprints 校验见 DB §8。全局/渠道/规则三个开关必须独立持久化，运行开关与外发开关分开，停止外发不一定停止只读检测；每个 channel 独立健康/限流，系统告警不递归。

## 10. 接收人解析、汇总与可扩展动作
固定员工（内部 ID）、商品/Listing/店铺/业务负责人、当前审批人、主管、部门、角色、群聊均为 registered resolver kind；返回 {employee_refs/group_refs, scope, resolver_version, evidence, completeness, rejected_reasons}。动态角色由源提供，部门/角色/主管由 IAM 查询；不得按名称猜、不能硬编码“PMC/运营”角色。缺失默认 BLOCKED，允许配置受授权的备用对象（不扩大范围）；多值默认对每人权限交集，去重按内部 employee ID+app channel，群按 channel+app+group；员工的当前映射/离职/权限、群成员授权及字段白名单每次发送重核。偏好只在已批准渠道中选择；quiet hours 取规则与员工限制中更严格者，不能因 fallback 把敏感内容发送到未授权渠道。负责人变更保留历史收件人，新动作按现时关系；同一逻辑任务已发不自动重发给新负责人，交接另配置。
模板组件 text/markdown（渠道支持才用）、card、key_value、table、summary、approved deep link；输入 schema、字段白名单、渲染逃逸、分片、可访问性和渠道能力必须登记；不支持时显式配置已批准替代样式或阻断。发送 action descriptor 与渠道 adapter 分离，通用 action executor 仅调用已授权 adapter，不执行任意业务写入。future task/approval 写动作需独立安全 PRP，不能仅注册名字就启用。
聚合/分组状态和配额事务参见 DB §7–8。延迟、每日、每周、quiet、窗口与 expiry 都用确定性 slot，迟到成员按显式 next-window/skip（记原因）处理。每次发送/重试重新授权和检查窗口、渠道开关，payload 不得在已成功后变更；权限撤销导致裁剪时保留旧动作取消审计并用确定性 replacement key，禁止已发部分重复。
