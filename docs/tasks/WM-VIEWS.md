# Walmart 商品与仓储费只读查询

开发验收稿，基于 312af2a。

## 数据来源与操作

产品 → Walmart产品按已授权店铺读取最新就绪 ITEM，缺报表时走 items_list 分页。促销价独立取 PROMO，按店铺、Item ID、SKU 匹配，报表不可用时显示提示。查看质量通过 insights_listing_quality_items 按 SKU 查询。公共网关的店铺与操作权限仍生效，查询不会申请报表或修改商品。

仓库 → 仓储费沿用超级管理员限制。报表按每店最近三个实际结算期读取，选择账期、店铺、商品后可导出当前筛选结果。费用为原始报表口径，正值表示扣费。财务已调整金额以财务页面为准。新导入时由现有解析器保留规格、费率和库存列到 fact_walmart_wfs_fee_lines.extra。历史缺列、同商品合并行无法证明的字段留空。财务导入、分摊和调度沿用原流程。

## API 和验收

GET /api/walmart-views/products 支持 kind=items 或 promotions。POST /api/walmart-views/products/quality 接收 SKU 列表。GET /api/walmart-views/products/specifications 只返回商品身份、账期、尺寸及重量。三者要求 page:products:walmart-products:view。GET /api/walmart-views/storage-fees 沿用超级管理员权限。所有请求按来源和店铺复核，均使用统一响应结构。商品列表、费用查询省略 store 返回可选店铺。无权返回 403，网关失败返回 502。

沿用 PageShell、ProTable、BoardTable 和现有报表筛选组件。验收应覆盖两店权限隔离、非整月账期、缺报表、无促销、质量问题及导出。撤回时回退该提交，不改财务金额，无新增迁移。
