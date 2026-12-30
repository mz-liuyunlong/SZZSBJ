# PMC 打包与 WFS 回流数据源决策

状态 READY_FOR_PRP。目标为修改现有作业单和核对同店原入仓单，不导入新历史数据。

|数据集|判定|使用边界|
|---|---|---|
|采购到货、库存及审批|复用 pmc-packing-approval-allocation-arrival-decision.md|源账号、来源行和 SKU 匹配，沿用现有库存预留和版本控制。退回保留历史。|
|目标店铺与商品|复用 pmc-packing-gtin-label-decision.md|仅同账号授权店铺的同 SKU 商品。有效 GTIN 供仓库，未发布或缺链接不阻挡打包。正式建单重查商品资格。|
|箱规、数量差异及费用|复用 pmc-packing-warehouse-decision.md|实装量来自箱规行合计，保留审批量，沿用超装库存和少装差异处理，不修改已核定费用。|
|创建记录、平台状态和占箱|复用 pmc-wfs-creation-v3-decision.md|本地票和箱号为权属依据。领星历史仅展示。Walmart 同店同入仓单回查为取消确认来源。|
|取消入仓单|既有 Walmart V3 wfs_inbound_shipment_cancel|按 inboundOrderId 整单取消。单次审批、网关账本及操作审计。空响应、仅回执、部分取消均不释放占箱。|

不读旧系统，不依赖生产数据库。隔离验证以合成数据及模拟传输替代外部写入，不能作为生产联调通过依据。
