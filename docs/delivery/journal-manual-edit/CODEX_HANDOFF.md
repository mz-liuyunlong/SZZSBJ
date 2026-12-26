# 日记账手工流水编辑交接

基线 37714196，分支 codex/journal-manual-edit。仅手工编辑，类别字典、导入及权限配置保持不变。见 [接口说明](../../api/finance-cashflow-accounts.md) 和 [PRP](../../../PRPs/journal-manual-edit.md)。

复用 JournalBoard、ManualEntry、已有查询缓存及账户月锁。后端核验虚拟文件、唯一归属和创建事件。手工录入权限覆盖账户范围内他人创建的记录，摘要备注及分类沿用各自动作授权。保存时全量计算现有配对和清单剔除，实际大账本耗时未压测。回退先撤前端入口，再撤 PATCH 路由及列表标识，保留已写入流水及事件。业务数据更正需按权限追加更正。

本机合成数据验证通过。资金流水 pytest 508 项，Vitest 79 项，Playwright 4 项，tsc -b、相关 ESLint、Ruff、OpenAPI 及双会话并发冲突检查通过。Windows 环境使用临时 fcntl 导入占位，调用文件锁会抛异常，仅供加载无关的 Walmart 模块。未验证 Linux 文件锁、外部服务或生产数据。未发 PR、未运行全仓 CI、未部署。
