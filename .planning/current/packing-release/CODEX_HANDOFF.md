# PMC 新单自动核销交接

- 基线 fc10e98f。仅新增审批的正式主分配，不回填旧行，不处理历史。没有连接生产或调用领星。
- 入口为国内仓同步成功回调，核销服务和仓库层位于 pmc_domestic/packing_release*.py。0171 迁移、审批初始化、核销账本、库存读取及写入保护需要一起发布，否则可能错误占用或遗漏防重。文件数包含配套登记、测试、迁移链、数据源和 SOP。
- WSL Python 3.13，隔离 PostgreSQL 14。Alembic upgrade、downgrade、upgrade 通过。开启本地打包集成测试后，国内仓、WFS 和迁移链合计 408 passed、147 skipped。导入 app.main 通过。改动文件 Ruff 通过。预检 all 卡在 6 个未改的 alert_scripts / approvals 格式问题；前端未跑。
- 下步为评审和测试环境验证真实的 SP 与 WFS 绑定字段覆盖率。若有账本，停止核销触发并保留读取兼容，不允许直接降级删账。发布、生产迁移、历史补偿均须单独授权。
