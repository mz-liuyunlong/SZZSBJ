# Walmart 广告日报同步与补数需求

## FEATURE
为 SP、SB、SV 各走领星专用商品广告报表，能按授权范围重跑缺失日期。先交付同步；财务读取、历史重算各自独立验收。

## BUSINESS RULES
以洛杉矶业务日区分自然日，店铺、ItemID、广告类型分别归集。保留金额精度及币种。缺失、未知、失败、空报表和真实零消耗分开处理。禁止把已从混合请求取回的 SV 重复计入。

## NAVIGATION / PERMISSION / UI REQUIREMENTS
沿用数据中心任务中心、已有服务端执行权限和来源账号范围，不新增页面或授权。生产补数必须能预览、按日期限量、审计并可停。

## DATA SOURCE / API REQUIREMENTS
领星只读 POST reportAdItemSpList、reportAdItemSbList、reportAdItemSvList。现有 PostgreSQL 广告事实与广告主映射需核实。无新增面向页面的 API。

## DOCUMENTATION / TESTS
按三份官方契约和数据库分层标准审查。合成测试覆盖分流、缺页、越权、冲突、重跑、旧 SV 与新 SV 一致性、失败保留旧数据及费用对平。更新任务登记、接口登记、手册和交接。

## FORBIDDEN / ACCEPTANCE
不动旧系统、密钥或生产配置。开发验收要求可复现每个业务日各类数据的来源、结果、覆盖和总额。上线、补数及财务验收分别记录证据。
