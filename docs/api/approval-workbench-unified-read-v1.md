# Unified approval workbench read API V1 (local candidate)

`GET /api/approvals/workbench/read` uses `ApprovalQuery` (`tab`, `view`, `approval_type`, `risk_level`, `keyword`, `page`, `page_size`, existing max 200). Page permission: `page:data-center:approval-workspace:view`; existing source account scope and per-business visibility; product cost uses the canonical `page:products:product-management:view` permission, existing product scope and purchase-cost field permission (including the existing legacy cost grant). The owner display preserves a valid recorded name and otherwise uses the already-authorized exact Listing identity with a matching SKU, then the authorized catalog fallback. No cost permission is granted by approval access. No provider calls.

Envelope: `success`, `data`, `error`, `meta`, `request_id`.
`data.items` contains the visible ApprovalItem rows, optional clearance details and optional `purchase_read` for current-page new-product purchases. The client displays `data.business_counts` and `meta.total` from the server without adding demonstration rows. `purchase_read` includes `application_id`, `version`, `source_account_ref`, `store_id`, `item_id`, the existing Listing DTO or null, `evaluation_operating_daily` or null, and `unit_purchase_cost_cny` as a numeric string or null. Evidence and application-month FX remain in `purchase_details`. IDs are strings. Refresh on a 409 before acting.

## 工作台可见范围（本地候选）

页面默认请求 `tab=my_submissions`，未传 `tab` 的 API 保留 `pending` 默认值。所有查询先限定来源账号，再按登录用户判定。传 `view=all` 不授予权限。`business_counts.all` 统计当前页签和搜索条件下的全部授权业务，`meta.total` 进一步应用业务分类。清货和历史 WFS 沿用业务来源去重。`/api/approvals/summary` 统计正式审批和对应 WFS 案件，工作台合并分类的总数以 `/api/approvals/workbench/read` 为准。

| tab | 默认可见范围 | 授予 `action:data-center:approval-workspace:view-all` 后 |
|---|---|---|
| my_submissions | 本人发起，跨状态 | 仍仅本人 |
| pending | 本人获指派的 ARR-05 或按业务权限分发的共同待办 | 授权范围内全部待办 |
| approved | 本人通过的记录，含本人通过的中间步骤 | 授权范围内已通过的单据 |
| rejected | 本人驳回的记录 | 授权范围内已驳回的单据 |

工作台详情按申请人、当前审批资格、处理历史或全量查看权限校验。业务中心自身已有的访问范围单独判定。无权访问时按原接口返回 403 或 404。`can_review` 由当前业务资格和单据状态计算。单条、批量审批在写入时另行校验，保留原有超管例外。ARR-05 指定审批人由有效 IAM 账号核验，驳回通知人无额外授权。卡片填写仍按登录身份和目标归属校验。

SOP: enter workbench or refresh; wait for the page result; click any new-product purchase row; the existing drawer consumes transferred data immediately, with no detail API in the verified cache path. Other business details retain existing endpoints. Approve/reject still use original authorized decision workflow; store options still queried when opening approve confirmation, not at detail open. On save reload the page; never reuse an old decision version. Compare screenshots, scores, profit, costs, totals and Network with pre-change behavior before approval. Candidate only; no production rollout.

<!-- NP_REVIEW_TABLE_FIELDS_20261203 -->
新品测评复核列表本地候选：`review_details` 为可空字段，仅对当前页已授权复核记录返回。以正式审批快照账号、店铺、Item ID 精确匹配 `mart_listing_management_current`，按同账号 SKU 读取 `dwd_lingxing_sku_product_info_current` 负责人；缺失或不唯一不猜测。申请来源为人工提交复核。仅补充展示字段，不读成本、不改快照、审批动作、数据范围或分页统计；沿用经营只读源及账号范围。新增批量查询而非逐行接口。真实数据、权限及性能验收、完整 CI 待执行。

<!-- NP_REVIEW_WORKBENCH_PRELOAD_V1 -->
Evaluation review current-page preload (local candidate): `review_details.preloaded` contains the same authorized review detail fields (snapshot, evidence, events, version) and a read model shaped like `PurchasePageRead`, with `unit_purchase_cost_cny=null`. Current Listing and operating data reuse the existing page-bounded purchase batch readers and read-only source scope; they are not the immutable review snapshot. Only exact account/store/Item ID and authorized review application/version/status/applicant are joined. Normal valid-cache drawer opens make no detail GET; missing/invalid cache keeps the old guarded fetch path. Direct review actions keep their fresh read and existing versioned review endpoint. No new endpoint, database write, external provider call or scoring change. List latency and full project tests pending local acceptance.

## 待审与补充材料

系统超管的待审视图包含未分配审核人的历史 WFS 待审记录。待补充记录允许系统超管代提交，仍检查当前版本和业务状态，并记录实际操作人。普通用户保留原动作和申请人限制。详见[权限交接](../delivery/permissions-only/business-super-admin.md)。
