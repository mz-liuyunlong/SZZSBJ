# 财务 · 结算账单

GET /api/finance/settlement-bills 按登录用户的 primary 来源账号、finance_store 与 page:finance:settlement-bills:view 权限返回授权账期列表 items 和 can_download。无数据范围返回空。按账单日倒序，客户端在授权范围内按月、店、差异与原件状态筛选、分页。使用统一 JSON 响应。金额为币种原值字符串，展示两位小数。空金额保持为空。同店同日重复不参与比较。领星金额为有效明细合计，官方金额来自已核实打款额或同币种原件汇总。差额仅在双方都有值时计算。账户级费用仅在明细完整时显示，不返回原始买家信息。

POST /api/finance/settlement-bills/download 使用 JSON 请求，例如 {"items":[{"store":"101","day":"2026-12-15"}]}。须另有 action:finance:settlement-bills:download 和 field:finance:settlement-bills:original。按账号店铺重新授权，拒绝重复或缺件，原始文件摘要复验通过并成功记录审计后返回 application/octet-stream 附件 Walmart-Settlement.zip。内含店铺/账单日.csv 或 .zip。每批 1 到 100 期，合计最多 96 MB。401 未登录，403 无权，409 BILL_UNAVAILABLE 或 BILL_FILE_CHANGED，413 BILL_BATCH_SIZE，422 BILL_DUPLICATE 或参数无效。仅管理员可授权。禁止将买家数据转发无关人员。
GET 账单列表增加 has_scope 与 schedules。无授权范围时隐藏计划。环境 environment 和 lingxing、walmart 分别取当前服务配置、领星 primary 任务及当前应用注册的 Beat 排期。state 取 enabled、disabled、missing、invalid、overdue，frequency 为本地频率或标明 UTC 的复杂 Cron，next_at 为带时区时间或为空。逾期时按当前规则推算，不能作为执行成功证明。仅刷新读取，不触发同步或跨环境查询。

GET 新增 official_count（官方交易行数，不含汇总）、official_types（按交易类型汇总）、official_net_gap（官方应付减官方交易合计）。缺失时不补零。历史交易来自已核验的原件或官方 JSON，后者仅供核对，available 仅表示有符合条件的官方原始文件。未匹配的官方账期也受现有账号、店铺数据权限约束。POST 下载单批最多 100 期，客户端对更大选择分组。无权访问时不返回归档内容。
