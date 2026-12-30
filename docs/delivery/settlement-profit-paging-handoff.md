# FIN-SP-PAGE-1230 结算利润查询优化交接

[已确认方案](../../PRPs/finance-settlement-profit-paging.md) · [接口](../api/finance-settlement-profit.md) · [来源](../data-sources/decisions/finance-settlement-profit-paging.md)

月与期都在 store_month/service.py 原筛选、拆费、隐藏零行路径上增加 paging.py 展示投影。原计算、原合计、单期完整性检查、权限、重算和持久化未改。BoardTable 的 virtual 为可选开关，仅结算利润开启。保留当前页快照和加载失败重试。按需明细独立校验商品行版本。

## 验证

- 本地 pytest 61 项通过，覆盖 test_profit_paging、test_store_month_router_permissions、test_store_month_compute。Windows 缺少 fcntl，测试进程仅为无关的 Walmart 模块提供同名空模块，未模拟锁操作，未修改运行时代码。无数据库连接或生产样本。合成数据覆盖两币种、月与期、末页、缺失、排序、原金额和合计对照、过期明细、权限拒绝。
- Vitest 38 项通过。Ruff、ESLint 和 tsc --noEmit 通过。Playwright 使用独立本地端口和模拟接口，6 项通过。600/900 像素高窗口输入 TEST-99 耗时 44/54 ms，无查询。滚动至第 100 行并等待可见为 125/461 ms，含自动化等待，非逐帧指标。
- 用 test_profit_paging.row 生成 10001 行，分别执行 page 的旧模式 6 批与新模式首批 100 行，序列化 SummaryData 并 gzip 级别 4。明细传输量 409930 → 8009 字节，耗时 10.91 → 2.30 秒，含测试数据深拷贝，合计相同。未包含快速快照、数据库查询、费用数据源读取和网络，不能外推生产耗时。

## 边界与回退

按筛选结果生成全局合计仍需扫描所有命中行。显式排序会在服务端暂存匹配行。每次点击费用要重新读取并验证版本，未跨请求缓存财务数据。文字排序使用数字分段和大小写折叠，中文顺序可能与浏览器拼音排序不同。账期核对区继续按原权限加载独立数据，不改变核对口径。

先后端再前端，回退先前端再后端。不需要迁移、历史重算或数据回滚。未合并、未部署。
