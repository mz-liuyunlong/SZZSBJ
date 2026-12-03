# 新品表现人工备注数据源决策

- 2026-12-03；负责人已确认聊天中的方案并要求执行；本地实现候选，尚未批准部署/真实库迁移。
- 目标：GET /api/new-products/listings；PUT /api/new-products/performance/remark。
- 分类：NEW_SYSTEM_OWNED；唯一权威为 manual_new_product_performance_remarks 人工版本记录（L10）。接口总体状态 READY_FOR_PRP。
- 旧页面、旧 API、旧表、旧写入方、历史同步、外部 API、迁入均不适用：新功能不承接旧备注，不读取旧系统，不回填历史。
- Listing 身份来自原新品表现只读源，原 scope 和小批量测品标签不变；账号、店铺、Item ID 三元组唯一标识，禁止按 SKU 跨店匹配。
- 短期和长期均为当前业务写库；只读经营库、RAW、MART、评分和采购表不写入；同步不会更新该表。
- 字段字典：performance_remark.remark 为人工文本，首尾去空白，最多500字符，空字符串代表无备注；version 非负整数，0 代表从未修改；updated_at 为 UTC 时间，未写入时 null。金额、单位、币种、外部枚举不适用。
- 修改时写新版本并保留 before_remark、actor_id、request_id、created_at；非高风险人工附注，无额外审批，不覆盖来源字段；清空不删除历史。
- 既有新品表现页面权限、账户数据范围及精确商品身份验证；无新角色或权限项。
- 查询限当前页200条，一次批量查询；短事务并发锁+expected_version 防覆盖。迁移仅建表，存在数据禁止降级删除；未授权连接真实数据库。
- 关联 PRP：PRPs/new-product-performance-remark.md。
