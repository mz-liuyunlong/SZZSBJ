# 0148 权限清单及操作说明

适用基线 e54415d8。设置 → 角色管理，先选页面，再按实际工作选择动作、填写数据范围。授权后用同一会话重新请求，撤权后再次验证。系统标记的有效超管可执行所有业务动作。名称为 admin 的普通账号仍按实际授权。未登录返回 401，缺权限返回 403。授权不能消除原业务状态、版本冲突、技术故障或外部平台约束。

## 已确认的 D1–D5

以下分析保留初版评审背景，后续决定以[中台补权发布步骤](rollout-521.md)为准。SCF 的普通店铺授权对有效超管豁免，渠道、来源和店铺身份继续校验。中台六项由发布步骤执行。其余角色与运行状态保持。

## 存量角色影响

0148 只登记权限，不复制角色绑定。下面列的是潜在受影响者。没有读取生产角色或生产用户，不能根据旧快照断定实际名单。

|对象与测试|原授权|本次需要复核的操作与范围|
|---|---|---|
|财务、自定义 PMC 角色 T13–16|创建包含预览和恢复，查看可下载或打印|保留创建和预览。批量须额外勾选 batch。失败重试、回查、补取、下载、打印按需单独选。沿用店铺、来源和箱子校验。|
|关键词及运营 T17–20|宽泛管理、产品读取或规则写入，部分操作仅超管|在关键词推广下按需选操作，原有独立规则组的提交、复核、发布键保留。授权他人任务管理还需查看他人任务和具体取消或重试权限。保留数据来源与预算。|
|新品、仓库、采集 T21–24|审核、专用管理或通用任务权限|首采单选，独立于审核。历史案件全量导入须全店全来源。SCF 专用读、执行分开，继续限制来源。远程任务沿用原有新建、恢复权限。|
|财务及混岗 T09–12|账户维护和汇率主要由超管负责|全量账户管理须同角色具备全部资金账户。汇率查看、同步状态和同步分开，同步者可看结果。仅超管可维护角色财务店铺，限定已登记的沃尔玛店铺编号。旧客户端省略时保留原限制。|
|广告、销售 T21–24|SEM、评价加速器原本未开放普通角色配置|活动、账单、评价各自授权。下载还需对应导出键。同一角色须具备该页、全部来源及全部店铺。局部范围不能访问全量报表。|
|设置和独立站 T21–28|技能库和独立站规则原为超管|查看、编辑、技能发布或绑定、查看刊登记录分别勾选。密钥、系统身份、任务运行配置不在此范围。|

## 接口对照

沿用现有路径与返回格式。表内动作键须同时具有所属页面查看权。关键词规则动作使用关键词推广页面，兼容已有规则分组。动态键按请求逐项判断。所有新增目录键均可由超管在角色管理委派，默认不分配。原存量字段权限不变。

|方法和路径|鉴权键或处理|
|---|---|
|POST `/api/v1/keyword-planning/ai-tasks`|页面 + job-create|
|GET `/api/v1/keyword-planning/ai-tasks`|页面（跨人再查 jobs-view-others）|
|GET `/api/v1/keyword-planning/ai-tasks/{job_id}`|页面（跨人再查 jobs-view-others）|
|POST `/api/v1/keyword-planning/ai-tasks/{job_id}/cancel`|page:ai-center:keyword-launch:view + action:ai-center:keyword-launch:job-cancel（跨人另需 jobs-view-others 和 jobs-manage-others）|
|POST `/api/v1/keyword-planning/ai-tasks/{job_id}/retry`|page:ai-center:keyword-launch:view + action:ai-center:keyword-launch:job-retry（跨人另需 jobs-view-others 和 jobs-manage-others）|
|GET `/api/v1/keyword-planning/ai-tasks/{job_id}/results`|页面（跨人再查 jobs-view-others）|
|GET `/api/v1/keyword-planning/ai-tasks/{job_id}/four-sheet-workbook`|页面（跨人再查 jobs-view-others）|
|POST `/api/v1/keyword-planning/ai-tasks/{job_id}/v1-workbook`|页面（跨人再查 jobs-view-others）|
|POST `/api/ai-runtime/listing/draft`|page:ai-center:keyword-launch:view + action:ai-center:keyword-launch:listing-draft|
|GET `/api/ai-runtime/skill-library`|page:settings:business-config:view + action:settings:business-config:skills-view|
|GET `/api/ai-runtime/skill-library/published`|page:settings:business-config:view + action:settings:business-config:skills-view|
|GET `/api/ai-runtime/skill-library/bindings`|page:settings:business-config:view + action:settings:business-config:skills-view|
|PUT `/api/ai-runtime/skill-library/bindings/{connector_id}`|page:settings:business-config:view + action:settings:business-config:skills-publish|
|POST `/api/ai-runtime/skill-library`|page:settings:business-config:view + action:settings:business-config:skills-edit|
|POST `/api/ai-runtime/skill-library/import`|page:settings:business-config:view + action:settings:business-config:skills-edit|
|GET `/api/ai-runtime/skill-library/{skill_id}/versions`|page:settings:business-config:view + action:settings:business-config:skills-view|
|POST `/api/ai-runtime/skill-library/{skill_id}/drafts`|page:settings:business-config:view + action:settings:business-config:skills-edit|
|POST `/api/ai-runtime/skill-library/{skill_id}/versions/{revision_id}/publish`|page:settings:business-config:view + action:settings:business-config:skills-publish|
|DELETE `/api/ai-runtime/skill-library/{skill_id}`|page:settings:business-config:view + action:settings:business-config:skills-edit|
|POST `/api/ai-runtime/skill-library/{skill_id}/versions/{revision_id}/documents`|page:settings:business-config:view + action:settings:business-config:skills-edit|
|POST `/api/keyword-planning/products/confirm`|research|
|POST `/api/keyword-planning/amazon/research`|research|
|GET `/api/finance/cashflow/fx-rates`|page:finance:fx-rates:view|
|GET `/api/finance/cashflow/fx-rates/sync`|page:finance:fx-rates:view + （sync-status 或 sync）|
|POST `/api/finance/cashflow/fx-rates/sync`|page:finance:fx-rates:view + action:finance:fx-rates:sync|
|GET `/api/finance/cashflow/accounts/admin`|page:finance:cash-account-admin:view|
|POST `/api/finance/cashflow/accounts`|page:finance:cash-account-admin:view + action:finance:cash-account-admin:accounts-create|
|PATCH `/api/finance/cashflow/accounts/{account_key}`|page:finance:cash-account-admin:view + action:finance:cash-account-admin:accounts-edit|
|POST `/api/v1/keyword-planning/imports/xlsx`|page:ai-center:keyword-launch:view + action:ai-center:keyword-launch:upload|
|POST `/api/v1/keyword-planning/analyses`|page:ai-center:keyword-launch:view + action:ai-center:keyword-launch:analyze|
|GET `/api/v1/keyword-planning/runs/{run_id}/internal-workbook`|page:ai-center:keyword-launch:view|
|GET `/api/v1/keyword-planning/rulesets`|page:ai-center:keyword-launch:view|
|GET `/api/v1/keyword-planning/rulesets/{rule_set_id}/versions`|page:ai-center:keyword-launch:view|
|POST `/api/v1/keyword-planning/rulesets`|page:ai-center:keyword-launch:view + action:ai-center:keyword-launch:ruleset-create|
|POST `/api/v1/keyword-planning/rulesets/{rule_set_id}/drafts`|page:ai-center:keyword-launch:view + action:ai-center:keyword-launch:draft-create|
|PATCH `/api/v1/keyword-planning/rules/{version_id}/draft`|page:ai-center:keyword-launch:view + action:ai-center:keyword-launch:draft-edit|
|POST `/api/v1/keyword-planning/rules/{version_id}/retire`|page:ai-center:keyword-launch:view + action:ai-center:keyword-launch:retire|
|GET `/api/v1/keyword-planning/rules/{version_id}/decisions`|page:ai-center:keyword-launch:view|
|POST `/api/v1/keyword-planning/rules/{version_id}/decisions/{decision_key}/submit`|page:ai-center:keyword-launch:view + action:ai-center:keyword-rules:submit|
|POST `/api/v1/keyword-planning/rules/{version_id}/decisions/{decision_key}/review`|page:ai-center:keyword-launch:view + action:ai-center:keyword-rules:review|
|POST `/api/v1/keyword-planning/rules/{version_id}/publish`|page:ai-center:keyword-launch:view + action:ai-center:keyword-rules:publish|
|GET `/api/v1/keyword-planning/library`|page:ai-center:keyword-launch:view|
|GET `/api/v1/keyword-planning/products/{product_id}/library`|page:ai-center:keyword-launch:view|
|PATCH `/api/v1/keyword-planning/products/{product_id}/library/{term_id}/translation`|page:ai-center:keyword-launch:view + action:ai-center:keyword-launch:translate|
|POST `/api/v1/keyword-planning/products/{product_id}/library/manual`|page:ai-center:keyword-launch:view + action:ai-center:keyword-launch:add-words|
|GET `/api/v1/keyword-planning/products/{product_id}/source-state`|page:ai-center:keyword-launch:view|
|POST `/api/v1/keyword-planning/sources/walmart/confirm`|page:ai-center:keyword-launch:view + action:ai-center:keyword-launch:confirm-walmart|
|POST `/api/v1/keyword-planning/sources/amazon/asin`|page:ai-center:keyword-launch:view + action:ai-center:keyword-launch:import-asin|
|GET `/api/new-products/sku-progress/list`|首采选项检查 first-purchase|
|POST `/api/new-products/sku-progress/purchase`|first-purchase|
|GET `/api/pmc/wfs/pending-packing/rows`|page:pmc:wfs-pending-packing:view|
|GET `/api/pmc/wfs/pending-packing/options`|page:pmc:wfs-pending-packing:view|
|GET `/api/pmc/wfs/pending-packing/creation-defaults`|preview 或 create|
|POST `/api/pmc/wfs/pending-packing/allocation-preview`|preview 或 create|
|POST `/api/pmc/wfs/pending-packing/creation-operations`|create，多票另需 batch|
|GET `/api/pmc/wfs/pending-packing/creation-operations`|page:pmc:wfs-pending-packing:view|
|GET `/api/pmc/wfs/pending-packing/creation-operations/{ident}`|page:pmc:wfs-pending-packing:view|
|POST `/api/pmc/wfs/pending-packing/creation-operations/{ident}/actions`|按动作 retry / reconcile / labels|
|GET `/api/pmc/wfs/pending-packing/creation-operations/{ident}/labels/{shipment_id}`|download|
|POST `/api/pmc/wfs/pending-packing/creation-operations/{ident}/labels/{shipment_id}/print`|print|
|GET `/api/sales/review-accelerator/items`|page:sales:review-accelerator:view|
|GET `/api/sales/review-accelerator/summary`|page:sales:review-accelerator:view|
|GET `/api/sales/review-accelerator/options`|page:sales:review-accelerator:view|
|GET `/api/sales/review-accelerator/items/export`|评价查看 + action:sales:review-accelerator:export|
|GET `/api/ads/sem/billing`|page:ads:sem-billing:view|
|GET `/api/ads/sem/campaigns`|page:ads:sem-campaigns:view|
|GET `/api/ads/sem/freshness`|SEM 活动或账单|
|GET `/api/ads/sem/stores`|SEM 活动或账单|
|GET `/api/ads/sem/campaigns/export`|活动查看 + action:ads:sem-campaigns:export|
|GET `/api/ads/sem/billing/export`|账单查看 + action:ads:sem-billing:export|
|POST `/api/integrations/walmart-scf/read`|page:data-center:task-center:view + action:data-center:task-center:scf-execute|
|GET `/api/integrations/walmart-scf/wfs-inventory`|page:data-center:task-center:view + action:data-center:task-center:scf-read|
|POST `/api/warehouse/wfs-fee-cases/sync-legacy-preview`|page:warehouse:wfs-fee-alert:view + action:warehouse:wfs-fee-alert:legacy-preview|
|POST `/api/warehouse/wfs-fee-cases/sync-legacy-execute`|page:warehouse:wfs-fee-alert:view + action:warehouse:wfs-fee-alert:legacy-execute|
|GET `/api/woocommerce/products/rules`|rules-view|
|PUT `/api/woocommerce/products/rules`|page:products:woocommerce-product-management:view + action:products:woocommerce-product-management:rules-edit|
|GET `/api/woocommerce/products/publish-records`|page:products:woocommerce-product-management:view + action:products:woocommerce-product-management:publish-records|

## 环境与回退

- KEYWORD_V11_WRITE_ENABLED 和 SZZSBJ_SKU_PROGRESS_PURCHASE_ENABLED 不再作为人的授权。仅给确有需要者配置操作，不能将旧的审核或管理权限一键映射为采购、调研、计费、外发或批量权限。
- WFS_CREATION_MODE、WFS_CASE_SYNC_AUTHORIZED、生产出站许可、凭据、预算、采集白名单、调度、私有文件目录、采购认证及分库只读限制保留。通道未启用时，即使是超管也不会向平台创建真实货件。
- 通知新旧分发、Woo 自动发布、清仓、WFS 与结算报表、新品及 AI 后台任务、Listing 与领星及采购看板沿用既有运行配置。无接收人、任务、线路或身份切换。固定预览身份不授予新动作。禁止用它模拟超管。
- 本次不运行 #511 补权、审核纠正或回滚历史的脚本。回退前检查新键引用和人工修改，先撤本批新增授权，再用 Alembic 回到 20261225_0147_restore_actions。保留已有关键词规则键及业务记录。旧发布工具的目标版本检查不放宽。
