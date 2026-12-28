# 结算账单与原件下载
依据已确认的设计及 docs/data-sources/decisions/finance-settlement-bills-decision.md（READY_FOR_PRP）。复用财务菜单、PageShell、ProTable 和帮助。按店铺多选、月份、差异和文件状态筛选，展开费用。仅限 primary 账号与 finance_store 授权。GET /api/finance/settlement-bills 读取受控汇总，POST /download 接收选中店期，校验页面、动作、敏感字段与店铺权限，按店铺/日期打包官方文件并审计。不改账或审核，不下载不存在的原件。合成测试文件完整性、权限、筛选及批量下载，247 保留外部隔离，验收后交接。回退原镜像与前端链接，保留审计。
