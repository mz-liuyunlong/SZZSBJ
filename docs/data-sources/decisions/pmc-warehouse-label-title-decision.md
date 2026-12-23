# 仓库产品标签英文标题数据源决策

2026-12-23，负责人确认第一张样张和匹配失败阻断方案。接口总体状态：READY_FOR_PRP。无 NEED_OWNER_DECISION。

适用仓库打包列表、详情、GET product-label.pdf 和 POST print-logs 的 product_label 分支。

| 前置调查 | 结论 |
|---|---|
| 旧页面、旧 API、旧接口文件 | 参见同目录 pmc-packing-gtin-label-decision.md 的 openLbl、静态 labels/make_label.py 调查。无旧接口依赖，以本次样张为准。 |
| 读取表、表写入方 | NEW_SYSTEM_OWNED 的 ops_domestic_packing_orders 由审批写入，快照决定 SKU、GTIN、店铺、ItemID、MSKU。REBUILD_SYNC 的 dim_walmart_listings.title 由现有 integration_sync/data_pages_real_sync.py 维护，仅提供英文标题。 |
| cron、脚本、外部 API、人工写库 | 沿用已有 Listing 同步，无新任务或手工维护。出标签不调用外部平台。打开次数沿用原权限、审计和追加日志。 |
| 外部重新获取、少量配置 | 快照 product_name 是中文，无法取代英文标题。无需实时获取，禁止配置映射或用旧系统回填。 |
| 短期及长期策略 | 按可见订单来源账号、店铺和 ItemID 唯一查找，逐一核对 local_sku、MSKU 和补零 GTIN。只用最新已同步标题，重印时标题可能变化。缺失、错配或无法排印则阻止并提示核对。列表批量查询，回退本次代码即可。 |

只读抽查时 107 张已审批单均匹配唯一标题。此次不变更审批数据、表结构和条码身份。
