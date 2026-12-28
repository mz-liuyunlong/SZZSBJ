# 结算账单数据源决策
2026-12-28 负责人已确认官方原件与 247 发布。READY_FOR_PRP。旧库无关。依据 finance-walmart-recon-payout-decision、marketplace_extensions 和官方 getreconreportv1-1。
- REBUILD_SYNC。领星 statement/list 的 amount_sum 对比沃尔玛 reconFileJson 已发布的 walmart_total_payable，按 primary 账号、授权店、账单日、币种定位，同日重复标异常。缺值不替换，按 report_date 月筛选。mart_walmart_bill_periods 提供金额、刷新时间、费用分类和账号级摘要。原始 JSON 为 ARCHIVE_ONLY，禁止向页面返回或转成原件。
- REBUILD_SYNC。受控任务先查 availableReconFiles 再通过 recon_legacy_file 指定 v1 获取官方文件，仅允许已授权网关和店铺。保留原字节，按店期校验和归档。出站关闭或授权不足时显示缺件，不回落。历史无领星期的官方原件通过索引展示。
- NEW_SYSTEM_OWNED。私人媒体目录按账号店期保存已验证文件及摘要索引，任务独占写入，下载复验、分权、记录 IAM 审计，保留期沿用财务归档策略。回退按批次隔离新增文件。查询不实时拉平台。无需新表。
