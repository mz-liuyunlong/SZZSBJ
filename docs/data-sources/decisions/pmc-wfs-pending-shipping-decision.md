# 待创建货件发货状态数据源
方案 A 修正（2026-12-23）：列表和看板沿用同一 SP 单头与商品行。已作废单不参与有效关联；有发货依据时以 actual_delivery_at 为准，缺失回退 delivery_at。最早有效发货时间决定主单，同时间按单号排序。保留平台状态独立判断在途。无新来源、同步、权限或历史回写。
接口总体状态：READY_FOR_PRP。负责人选定 A，沿用货件看板 §14 的单独切片。

- NEW_SYSTEM_OWNED：创建操作、票、结果、箱唛仍由 creation_service / worker 维护，以成功票的 shipment_id 为入口。保持现有操作审计及占箱规则。
- REBUILD_SYNC：复用 #452 的 ods_lingxing_wfs_shipments、ods_lingxing_shipping_list_items、ods_lingxing_shipping_lists、ods_lingxing_shipping_list_logistics。契约 LX-C95DBD64F2A9 / LX-C99E2D00C76D，领星 SP 明细 cargo_code 对应 Walmart 货件号。按授权来源账号、已映射店铺和货件号批查，再按发货单主键取物流。只展示结构化字段。
- 以各行 last_seen_at 表示最近采集时间，missing_since 非空的记录不能证明已发货。同步滞后时保留创建事实并标明待核实。无旧库、实时请求或双写。回退代码即可。
