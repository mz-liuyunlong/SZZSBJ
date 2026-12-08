# 新品表现人工备注 API

- GET /api/new-products/listings：已有分页响应 items[].performance_remark，包含 remark:string（空字符串表示无备注），version:int（0表示无历史），updated_at:UTC datetime|null。仅新品表现页面权限可读取新字段；其他已有接口响应不变。
- PUT /api/new-products/performance/remark：请求 source_account_ref、store_id、item_id、remark（0–500字符，允许空字符串）、expected_version（>=0）。返回标准 SuccessEnvelope，data 为上述对象。既有页面权限及数据 scope；精确 Listing 与测品标签校验。
- 409 NP_REMARK_VERSION_CONFLICT：刷新后重试，不自动覆盖他人内容；403 无权访问；404 商品不在当前新品范围；422 输入错误。
- 每次实际变更追加新版本，包括清空。相同内容同版本返回原值。actor_id、request_id、before_remark、created_at 保留。无外部调用，无评分变化。

## 打品跟踪共享商品备注

- 打品详情操作列前增加备注列，复用新品表现的气泡组件。备注是同一账号、店铺、Item ID 的共享商品备注，并非打品复盘说明；不同 Listing 不共享。
- GET `/api/new-products/tracking/listings`：仅打品跟踪页面权限可读取 `items[].performance_remark`，同一现有字段契约，仅按当前页批量查询。
- PUT `/api/new-products/performance/remark?scope=tracking`：仍使用原始请求、响应、并发版本和审计。`scope` 默认为 `performance`，按相应页面权限和数据范围授权；跟踪范围另校验显式历史登记或采购/判定证据。未登记 Listing 拒绝保存；归档不删除备注。
- 保存成功以服务端回执更新两个页面的精确身份缓存，不额外触发 GET，不改变统计、归档、评分、采购和复盘说明，不增加表或迁移。
- 本次不改变导出列定义。需在隔离测试环境完成真实接口和权限验收后上线。
