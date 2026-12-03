# 新品表现人工备注 API

- GET /api/new-products/listings：已有分页响应 items[].performance_remark，包含 remark:string（空字符串表示无备注），version:int（0表示无历史），updated_at:UTC datetime|null。仅新品表现页面权限可读取新字段；其他已有接口响应不变。
- PUT /api/new-products/performance/remark：请求 source_account_ref、store_id、item_id、remark（0–500字符，允许空字符串）、expected_version（>=0）。返回标准 SuccessEnvelope，data 为上述对象。既有页面权限及数据 scope；精确 Listing 与测品标签校验。
- 409 NP_REMARK_VERSION_CONFLICT：刷新后重试，不自动覆盖他人内容；403 无权访问；404 商品不在当前新品范围；422 输入错误。
- 每次实际变更追加新版本，包括清空。相同内容同版本返回原值。actor_id、request_id、before_remark、created_at 保留。无外部调用，无评分变化。
