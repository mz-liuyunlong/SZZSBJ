# 货件管理接口数据源决策
READY_FOR_PRP。沿用现有分层与字段标准，复用本系统 WFS 作业票和领星历史去重口径。创建、箱唛、取消归 ops_wfs_creation_operations 和 ops_wfs_creation_tickets，运输归当前映射的领星货件、发货单及物流 ODS。按 source_account_ref、store_id、shipment_id 匹配当前发布 mart_wfs_shipment_board 的到仓、可售、签收、上架及在途。缺发布、缺映射不猜测，不覆盖本地实时状态。产品视角继续读 mart_wfs_product_board。无新增采集、双写或旧库。
仓码以实际返回为准，预览沿用 destination_rules.py 的布尔分拣证据，实际仓型只认已核实映射或同一实际货件的明确分拣证据。缺证据显示待核实。仅服务端校验原查看权限和账号、店铺后读取。回退取消关联投影，原来源不变。
