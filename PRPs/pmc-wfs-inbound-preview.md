# PMC WFS 预览分仓

负责人已确认，按原方案接入真实预览。基线 ae6772de。需求见 pmc-wfs-inbound-preview-initial.md。

## 1. Goal
在创建前取得 Walmart 预计目的仓，比较普通货件和 ITS。只预览。

## 2. Why
本地核对分箱只能确定本次发送的箱位，无法计算 Walmart 的库存分配及转运费。

## 3. Scope
限 PMC WFS 预览接口、弹窗、测试与文档。依赖已批准的按单拆箱和本店发货地址切片，使用临时副本联调，不改主目录。无新增表、权限或全局网关策略。

## 4. Navigation / Page
PMC → WFS → 待创建货件 → 创建 WFS 货件 → 预览分仓。保留已确认布局。预览结果中不提供提交动作。

## 5. Permissions
页面查看和 preview 或 create，加账号与店铺范围。服务端复核唯一映射、委托、网关授权和 POST 审计、保护与幂等。仅允许 wfs_inbound_preview。缺权限或保护条件时拒绝。测试单禁止外发。

## 6. Data Source
[数据源决策](../docs/data-sources/decisions/pmc-wfs-inbound-preview-decision.md) 已达到 READY_FOR_PRP。仓库和本店地址确定输入。官方试算确定目的仓和费用。本地不合成远端结果。

## 7. API Contract
POST /api/pmc/wfs/pending-packing/inbound-preview。严格请求复用逐单箱数、版本、分票参数，附来源账号、计划票序号、address_id、return_address、预计到仓时间和请求幂等键。重新核对箱位、地址和归属。仅对指定票构造临时 inboundOrderId，按公共网关 header 和 payload 契约调用 /v3/fulfillment/inbound-preview。禁止调用创建、取唛、取消和领星接口。
统一 envelope、request_id、response_model 和 OpenAPI。返回票号、普通与 ITS 方案、可用状态、仓代码及地址、SKU/GTIN、分配件数、预计费用和币种。按 SKU 核对件数守恒。缺方案明确提示，未知类型不误归类。403 越权，409 版本或地址变化，422 非法参数，429 限流，502/503 上游异常或未授权网关。错误不携带原始报文。

## 8. UI Requirements
复用 Ant Design。在既有弹窗按确认稿加入预览分仓按钮。单票直接预览，多票按计划票切换。两种方案同屏展示，标明预计结果。只在手动点击后请求，防重复点击和过期响应。切店、改箱数、分票、地址或日期后清空结果。展示两位小数，件数为整数。预览不触发正式确认，不改变原有本地测试。

## 9. SOP / API Docs
同步页面帮助、接口登记、数据中心 API 文档、字段说明与交接，明确预览会向 Walmart 发送本票数据，最终分仓可能变化。

## 10. Implementation Plan
独立分支 codex/wfs-preview-1226。先验证网关契约和授权，再实现独立接口与弹窗，最后隔离联调。正式建单链路不作调用目标。

## 11. Validation Gates
模拟公共网关验证只有预览操作，普通多仓、ITS、单一方案、缺费率、异常件数、无权限、测试单、旧版本、迟到响应、重复点击和多票。pytest、Vitest、Playwright、Ruff、tsc、ESLint。断言零建单、零占箱及零创建任务。

## 12. Forbidden Actions
禁止真实创建、取消、生成 SP、修改生产配置、降级网关审批、测试数据外发。开发验证不连接真实店铺。

## 13. Rollback Plan
撤回预览按钮和业务接口，保留网关审计、原分箱和既有正式业务数据。

## 14. Acceptance Checklist
- [ ] 普通和 ITS 均按实际返回呈现，缺失明确说明。
- [ ] 预览操作只允许调用预览接口，无真实货件和占箱。
- [ ] 页面保持原布局，权限、异常与失效测试通过。
