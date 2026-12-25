# 第一期回归基线 · BL01

[已批准的实施范围与 T01–T12 用例](rbac-phase1.md#11-验证门禁) · [资金账户与经办人来源](../docs/data-sources/decisions/iam-rbac-phase1-decision.md)

基于本地基线和上一轮授权目录。共 89 行，覆盖七项错配及日记账 24 种事件。每项目标为拟实施规则，未向生产发请求。授权矩阵列出待修改路径，未穷举其他通用控制。

## BL01 授权基线 · 5218145c

当前列由本地策略函数和路由声明得出，目录对照为上轮快照。目标动作还需页面权。restricted 指不委派或先脱敏审核，internal 指仅可信内部事件。这里只验证权限映射，不代表实际操作。

|分片|方法|路径|事件或字段|当前|目标|对象检查|处置|回归|
|---|---|---|---|---|---|---|---|---|
|A01|GET|/api/listings/walmart||page:products:listing-management:view|page:products:listing-management:view|账号和导出列|保留校验|T01|
|A01|GET|/api/listings/walmart/summary||page:products:listing-management:view|page:products:listing-management:view|账号和导出列|保留校验|T01|
|A01|GET|/api/listings/walmart/export||action:products:listing-management:export|action:products:listing-management:export|账号和导出列|保留校验|T01|
|A01|POST|/api/listings/walmart/query||action:products:listing-management:archive|page:products:listing-management:view|账号和导出列|纠正|T01|
|A01|POST|/api/listings/walmart/batch-search||action:products:listing-management:archive|page:products:listing-management:view|账号和导出列|纠正|T01|
|A01|POST|/api/listings/walmart/summary/query||action:products:listing-management:archive|page:products:listing-management:view|账号和导出列|纠正|T01|
|A01|POST|/api/listings/walmart/summary/batch-search||action:products:listing-management:archive|page:products:listing-management:view|账号和导出列|纠正|T01|
|A01|POST|/api/listings/walmart/facet-options||action:products:listing-management:archive|page:products:listing-management:view|账号和导出列|纠正|T01|
|A01|POST|/api/listings/walmart/facet-options/batch||action:products:listing-management:archive|page:products:listing-management:view|账号和导出列|纠正|T01|
|A01|POST|/api/listings/walmart/export/query||action:products:listing-management:archive|action:products:listing-management:export|账号和导出列|纠正|T01|
|A01|POST|/api/listings/walmart/export/batch-search||action:products:listing-management:archive|action:products:listing-management:export|账号和导出列|纠正|T01|
|A01|POST|/api/listings/walmart/{listing_id}/archive||action:products:listing-management:archive|action:products:listing-management:archive|账号和导出列|保留校验|T01|
|A01|POST|/api/listings/walmart/{listing_id}/restore||action:products:listing-management:restore|action:products:listing-management:restore|账号和导出列|保留校验|T01|
|A01|POST|/api/listings/walmart/lifecycle/batch-set||action:products:listing-management:edit-lifecycle|action:products:listing-management:edit-lifecycle|账号和导出列|保留校验|T01|
|A02|GET|/api/listings/evaluation-followups||page:products:listing-management:view|page:products:listing-management:view|跟进所属账号|保留校验|T02|
|A02|PATCH|/api/listings/evaluation-followups/{task_id}||page:products:listing-management:view|action:products:listing-management:manage-followups|跟进所属账号|补登记|T02|
|A03|POST|/api/clearance/applications||page:products:clearance-center:view|action:products:clearance-center:request|申请、账号与本人|纠正|T03|
|A03|POST|/api/clearance/applications/{application_id}/cancel||page:products:clearance-center:view|action:products:clearance-center:cancel|申请、账号与本人|补登记|T03|
|A03|POST|/api/clearance/applications/{application_id}/reconcile||page:products:clearance-center:view|action:products:clearance-center:reconcile|申请、账号与本人|补登记|T03|
|A03|POST|/api/clearance/applications/{application_id}/complete||查看及业务归属检查|action:products:clearance-center:complete|申请、账号与本人|纠正|T03|
|A03|POST|/api/clearance/applications/{application_id}/review||action:products:clearance-center:review|action:products:clearance-center:review|申请、账号与本人|保留校验|T03|
|A03|POST|/api/clearance/recalculate||action:products:clearance-center:manage-rules|action:products:clearance-center:recalculate|申请、账号与本人|补登记|T03|
|A04|GET|/api/integrations/walmart-remote/stores||page:data-center:task-center:view|page:data-center:walmart-remote:view|店铺、账号与任务归属|纠正，维持停用|T04|
|A04|GET|/api/integrations/walmart-remote/jobs||page:data-center:task-center:view|page:data-center:walmart-remote:view|店铺、账号与任务归属|纠正，维持停用|T04|
|A04|GET|/api/integrations/walmart-remote/jobs/{job_id}||page:data-center:task-center:view|page:data-center:walmart-remote:view|店铺、账号与任务归属|纠正，维持停用|T04|
|A04|POST|/api/integrations/walmart-remote/jobs||page:data-center:task-center:view|action:data-center:walmart-remote:create|店铺、账号与任务归属|补登记，维持停用|T04|
|A04|POST|/api/integrations/walmart-remote/jobs/{job_id}/recover||page:data-center:task-center:view|action:data-center:walmart-remote:recover|店铺、账号与任务归属|补登记，维持停用|T04|
|A05|PATCH|/api/integrations/sync-anomalies/{anomaly_id}||page:data-center:task-center:view|action:data-center:task-center:handle-anomaly|异常所属账号|补登记|T05|
|A06|GET|/api/business-rules/connectors||page:settings:fee-rules:view|page:settings:business-config:view|脱敏与指标来源|纠正|T06|
|A06|GET|/api/business-rules/connectors/routes/list||page:settings:fee-rules:view|page:settings:business-config:view|脱敏与指标来源|纠正|T06|
|A06|GET|/api/business-rules/connectors/templates/list||page:settings:fee-rules:view|page:settings:business-config:view|脱敏与指标来源|纠正|T06|
|A06|GET|/api/business-rules/connectors/deliveries/list||page:settings:fee-rules:view|restricted|脱敏与指标来源|保留限制或收紧|T06|
|A06|GET|/api/business-rules/connectors/audit/list||page:settings:fee-rules:view|restricted|脱敏与指标来源|保留限制或收紧|T06|
|A06|GET|/api/business-rules/connectors/usage/ai||page:settings:fee-rules:view|restricted|脱敏与指标来源|保留限制或收紧|T06|
|A06|GET|/api/business-rules/connectors/usage/summary||page:settings:fee-rules:view|page:settings:business-config:view|脱敏与指标来源|纠正|T06|
|A06|GET|/api/business-rules/decodo||page:settings:fee-rules:view|page:settings:business-config:view|脱敏与指标来源|纠正|T06|
|A06|GET|/api/business-rules/decodo/usage||page:settings:fee-rules:view|page:settings:business-config:view|脱敏与指标来源|纠正|T06|
|A06|GET|/api/business-rules/notification-rules/mode||page:settings:fee-rules:view|page:settings:business-config:view|脱敏与指标来源|纠正|T06|
|A06|GET|/api/business-rules/notification-rules/fields||page:settings:fee-rules:view|page:settings:business-config:view|脱敏与指标来源|纠正|T06|
|A06|GET|/api/business-rules/notification-rules/pages||page:settings:fee-rules:view|page:settings:business-config:view|脱敏与指标来源|纠正|T06|
|A06|GET|/api/business-rules/notification-rules/metrics||page:settings:fee-rules:view|page:settings:business-config:view|脱敏与指标来源|纠正|T06|
|A06|GET|/api/business-rules/notification-rules/targets||*|restricted|脱敏与指标来源|保留限制或收紧|T06|
|A06|GET|/api/business-rules/notification-rules||page:settings:fee-rules:view|page:settings:business-config:view|脱敏与指标来源|纠正|T06|
|A06|GET|/api/business-rules/notification-rules/{rule_id}/versions||page:settings:fee-rules:view|page:settings:business-config:view|脱敏与指标来源|纠正|T06|
|A06|GET|/api/business-rules/notification-rules/instances||page:settings:fee-rules:view|restricted|脱敏与指标来源|保留限制或收紧|T06|
|A06|GET|/api/business-rules/notification-rules/deliveries||page:settings:fee-rules:view|restricted|脱敏与指标来源|保留限制或收紧|T06|
|A07|PATCH|/api/settings/rbac/roles/{role_key}|名称/说明|configure-permissions 或旧写权限|action:settings:role-management:edit|授权上限、版本、系统角色|纠正|T07|
|A07|PATCH|/api/settings/rbac/roles/{role_key}|权限集合|configure-permissions 或旧写权限|action:settings:role-management:configure-permissions|授权上限、版本、系统角色|纠正|T07|
|A07|PATCH|/api/settings/roles/{role_key}|名称/说明|configure-permissions 或旧写权限|action:settings:role-management:edit|授权上限、版本、系统角色|纠正|T07|
|A07|PATCH|/api/settings/roles/{role_key}|权限集合|configure-permissions 或旧写权限|action:settings:role-management:configure-permissions|授权上限、版本、系统角色|纠正|T07|
|J01|GET|/api/finance/cashflow/lines||page:finance:cash-flow:view|page:finance:cash-flow:view|资金账户与职责分离|保留校验|T08–11|
|J01|GET|/api/finance/cashflow/accounts||page:finance:cash-flow:view|page:finance:cash-flow:view|资金账户与职责分离|保留校验|T08–11|
|J01|GET|/api/finance/cashflow/categories||page:finance:cash-flow:view|page:finance:cash-flow:view|资金账户与职责分离|保留校验|T08–11|
|J01|GET|/api/finance/cashflow/approvals||page:finance:cash-flow:view|page:finance:cash-flow:view|资金账户与职责分离|保留校验|T08–11|
|J01|GET|/api/finance/cashflow/anomalies||page:finance:cash-flow:view|page:finance:cash-flow:view|资金账户与职责分离|保留校验|T08–11|
|J01|GET|/api/finance/cashflow/alert-closures||page:finance:cash-flow:view|page:finance:cash-flow:view|资金账户与职责分离|保留校验|T08–11|
|J01|GET|/api/finance/cashflow/imports||*|action:finance:cash-flow:journal-imports-view|资金账户与职责分离|补登记|T08–11|
|J01|GET|/api/finance/cashflow/imports/{import_id}||*|action:finance:cash-flow:journal-imports-view|资金账户与职责分离|补登记|T08–11|
|J01|GET|/api/finance/cashflow/approvals/sync||*|action:finance:cash-flow:journal-sync-status|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/imports||*|action:finance:cash-flow:journal-import|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/imports/{import_id}/void||*|action:finance:cash-flow:journal-void-import|资金账户与职责分离|审批前不开放|T08–11|
|J01|POST|/api/finance/cashflow/approvals/sync||*|action:finance:cash-flow:journal-sync|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/manual-lines||*|action:finance:cash-flow:journal-manual-entry|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/alert-closures||*|action:finance:cash-flow:journal-close-alert|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/alert-closures/reopen||*|action:finance:cash-flow:journal-reopen-alert|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|review1_pass|*|action:finance:cash-flow:journal-review1|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|review1_reject|*|action:finance:cash-flow:journal-reject1|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|review2_pass|*|action:finance:cash-flow:journal-review2|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|review2_reject|*|action:finance:cash-flow:journal-reject2|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|set_category|*|action:finance:cash-flow:journal-edit-category|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|attach_ref|*|action:finance:cash-flow:journal-attach|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|detach_ref|*|action:finance:cash-flow:journal-detach|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|exclude|*|action:finance:cash-flow:journal-exclude|资金账户与职责分离|审批前不开放|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|unexclude|*|action:finance:cash-flow:journal-restore|资金账户与职责分离|审批前不开放|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|review1_undo|*|action:finance:cash-flow:journal-undo1|资金账户与职责分离|审批前不开放|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|review2_undo|*|action:finance:cash-flow:journal-undo2|资金账户与职责分离|审批前不开放|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|set_text|*|action:finance:cash-flow:journal-edit-text|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|split|*|action:finance:cash-flow:journal-split|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|set_part_category|*|action:finance:cash-flow:journal-edit-category|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|set_part_text|*|action:finance:cash-flow:journal-edit-text|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|unsplit|*|action:finance:cash-flow:journal-unsplit|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|confirm_fee|*|action:finance:cash-flow:journal-confirm-fee|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/pair-events|pair|*|action:finance:cash-flow:journal-pair|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/pair-events|unpair|*|action:finance:cash-flow:journal-unpair|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|auto_reset|*|internal|资金账户与职责分离|客户端拒绝|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|attach_part_ref|*|action:finance:cash-flow:journal-attach|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|detach_part_ref|*|action:finance:cash-flow:journal-detach|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|set_cny|*|action:finance:cash-flow:journal-set-cny|资金账户与职责分离|补登记|T08–11|
|J01|POST|/api/finance/cashflow/lines/{line_uid}/events|auto_attach_ref|*|internal|资金账户与职责分离|客户端拒绝|T08–11|


## 合成授权差异

仅比较请求匹配，未包含真实人员、对象范围、审批与业务状态。变化数量按请求行统计。远程采集停用不执行。

|合成角色|应收紧|应恢复|
|---|---|---|
|只读|1|6|
|仅归档和查看|3|0|
|仅导出和查看|1|8|
|任务查看|6|0|
|费用规则查看|17|0|
|业务配置查看|0|12|


## J01-S / J01-R 事前样本

使用现有 journal.all_refs 和 apply_event 配合临时规则模型推演，仅检验已批准规则的样例，不证明接口或历史数据已通过验证。

|场景|预期放行|
|---|---|
|审批 single 范围 A|True|
|审批 single 范围 B|False|
|审批 shared 范围 A|False|
|审批 shared 范围 AB|True|
|审批 second 范围 A|False|
|审批 none 范围 AB|False|
|审批 none 范围 *|True|
|审批 single 范围 空|False|
|导入人不得初审|False|
|手工录入后异人初审|True|
|重复导入人不得初审|False|
|身份不明|False|
|缺失来源|False|
|三人终审|True|
|同人两审|False|
|经办人终审|False|
|初审撤销后无有效初审|False|
|撤初审后新初审人不得终审|False|
|终审驳回后重新初审|True|
|改分类退审后修改人不得自审|False|


## 回退基线

- 基线提交 5218145c0fd8c04fef7435a48818614020f21893，授权目录沿用上一轮脱敏比对。工作树 1ac4 未发生业务代码或数据库变更。
- A01–A07 回退界面时保留后端拒绝策略。禁止回滚到仅查看可写入的版本。远程采集维持暂停，旧权限列表不得覆盖并发修改。
- J01 关闭受影响动作，保留已入账记录与事件，不恢复已知权限缺陷。新账户范围存在任何引用时阻止结构降级。真实授权备份、变更集与审计放在受限位置，不写入仓库。
- 对照本文矩阵、合成差异与 PRP 第 11 节 验证新旧差异。上线前再经授权复核真实版本和有效范围。此文件没有包含生产账号数据，不能据此执行生产恢复。


## 开发前发现

1. 清货 reconcile 会修改销量、版本与完成状态，单独登记写入权限。Listing 跟进动作已在代码目录定义，需补齐持久化目录和路径匹配，不能重复造键。
2. 既有用户显式拒绝表的 0128 约束只允许五类范围。新增资金范围须同时覆盖数据库约束、读写 schema、范围配置界面及旧客户端保存时的保留逻辑。禁止把未指定资金范围视为全部。
3. 导入会在解析前创建批次、检查重复并保存原件。授权预检必须更早，追加文件还须核验既有批次和原上传人。多次请求不能承诺跨请求原子性。无法安全确定范围时阻止受限用户追加。
4. 现有事件使用时间戳和随机 UUID。证据顺序不明时不得靠 UUID 排序推定初审人。权限校验须先于返回幂等缓存，防止撤权后通过重放获取原响应。
5. 资金流水在计算之后筛选账户，审批候选仍从整个结果生成。范围裁剪还要覆盖候选、交易对手、异常和汇总，不能只过滤最后输出的行。
