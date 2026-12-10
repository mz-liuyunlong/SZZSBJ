# WooCommerce 自动刊登数据源决策
- 业务：自动创建缺失的全局 Item ID，规则由负责人明确确认，价差默认 USD 2。
- Listing mart：现有新系统同步投影（REBUILD_SYNC）；源价 m.sale_price_amount、币种 m.sale_price_currency_code。监控成功观测只补图片与五点，不以失败观测覆盖。
- WooCommerce：外部权威存在性及刊登结果（REBUILD_SYNC），在后台任务读取完整目录、创建后读回；页面仅查新系统记录。
- 刊登设置、声明和结果：NEW_SYSTEM_OWNED，版本化配置、状态持久化，沿用现有 RAW/DIM/映射。
- 旧页面/旧 API/旧表/人工写库：不使用旧系统；现有新系统同步入口和映射为唯一读取链路。禁止未知结果重发。
- 未连接生产数据库、未调用真实平台；上线前仍需验收。
