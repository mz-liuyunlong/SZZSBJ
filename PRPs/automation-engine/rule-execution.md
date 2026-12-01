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
  "episode":{"mode":"on_enter","initial":"baseline_silent","debounce":{"samples":1},"repeat":{"interval_hours":24},"escalation":[{"after_hours":72,"action_key":"supervisor_message"}],"recovery":true}
}
~~~
示例说明：假定字段均已登记；此示例的 supervisor_message 需在同版 actions 中定义后才可发布（validator 拒绝未解析引用）。空 AND 仅 scope 允许表示已授权全集，不允许空触发条件无意全量命中；必须显式 true 并审批。触发样例 event 与字段为拟定，不代表已实现。时间统一采用来源时区/配置时区，项目默认展示 Asia/Taipei，Walmart 业务日 America/Los_Angeles；不要混用自然日和滚动24h。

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
触发与发送时间分离。触发器多选，事件+定时可能重复命中但 episode/occurrence 幂等；同一业务对象同一版本同一有效 revision 避免重复判断。规则变更 epoch 增加，旧事件仅按批准的重放策略执行；首次启用默认静默建立基线，未来状态变化触发；时间类持续异常可按明确提醒策略，存量首次发送需显式 preview + confirm。错过 schedule 采用 bounded catch-up（建议最多最近1 slot；历史回放需人工批准），deadline 不依赖数据更新。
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
