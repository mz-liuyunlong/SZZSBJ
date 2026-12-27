# WFS 预览分仓数据源决策

接口总体状态：READY_FOR_PRP。依据本次负责人指定的 Walmart 公共网关和两种预览方案。仅允许准备实施方案。

|前置调查项|证据与结论|
|---|---|
|旧页面|CreationDialog 的测试创建和核对分箱均为本地分票。沿用原弹窗，不读旧系统。|
|旧 API|POST /allocation-preview 只返回分票箱位和哈希，无法提供目的仓。|
|旧接口文件位置|backend/app/modules/pmc_wfs/pending_router.py、creation_service.py、allocation.py。|
|读取表|ops_domestic_packing_orders、ops_domestic_packing_box_sets、ops_domestic_packing_box_lines、ops_wfs_box_holds。地址依赖已批准地址切片的 evt_wfs_address_added 和 fact_wfs_address_usage。|
|表写入方|国内仓维护箱规，正式创建流程维护占箱，地址由人工新增和已验证归档提供。预览不写上述表。|
|cron / 脚本 / 外部 API|仅用户点击触发。公共 V3 的 wfs_inbound_preview 已登记于 integrations/walmart/wfs_write_catalog.py，按 POST 保护，使用原有限流和审计。无定时任务。|
|人工写库入口|不适用。没有人工维护的目的仓或费用。|
|外部平台重新获取可能性|可再次请求，结果随 Walmart 仓容等变化，不能保证重现。|
|少量配置数据可行性|不适用。不能用历史仓、固定费率或本地推算替代。|
|短期策略|一次仅预览一个用户指定的计划票，按同一响应比较两方案。多票逐票点选，不自动批量调用。|
|长期策略|仍使用公共网关。正式路由和费用须以正式建单为准，预览不写历史业务表。|

## 字段归属
- NEW_SYSTEM_OWNED。仓库和 PMC 订单版本、箱规、逐单数量、所选地址、日期及本次票号。服务端重算并核对分票，版本不符即失效。历史地址沿用 shipping-address 决策的 REBUILD_SYNC 只读投影。
- Walmart 即时试算仅为单次交易响应，不是同步数据集。按官方 [Fetch inbound preview](https://developer.walmart.com/us-marketplace/docs/fetch-inbound-preview) 读取 previews 的 selfMirroring 和 inbound，按 shipNode、shipToAddress.fcName 和 shipmentItems 聚合。件数取 itemQty，缺失不猜测箱数。费用只取明确币种的 totalNetTransferCharge 或逐项 netTransferCharge，不重复累加，不跨币种相加。缺失不补零。
- ARCHIVE_ONLY。网关既有审计与幂等台账只供追溯，不能作为预览的默认来源。不记录明文地址、凭证和原始响应。撤回时停用入口，保留审计。
