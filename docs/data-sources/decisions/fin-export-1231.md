# 结算利润 Excel 导出数据源决策

基线 68afac16。只读复用 store_month.service.summary 现有月度和账期商品结果及展示层。导出范围与当前查询一致，服务端校验来源、财务店铺范围与列白名单。禁用外部拉取、重算、浏览器临时快照及其他数据源兜底。复用现有金额、排序、缺数和汇率规则。负责人已确认。账号模板沿用 user_table_views 的 principal_ref、page_key、view_key 和 applied_column_keys_json。仅当前用户可操作自己的配置。
