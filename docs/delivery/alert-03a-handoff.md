# ALERT-03A 后端交接

2026-12-25，后端工程师。初始干净 codex/alert-03a-20261225，4bf00e0358c25d57eeae8caf9860d1d631d54202。依据本次派单的批准范围执行，不代签。见 [数据源](../data-sources/decisions/sales-performance-report-decision.md)、[PRP](../../PRPs/alert-03a.md)、[契约](alert-03a-api.md)。

## 复制清单

只读同级 alert-02-20261225/docs/delivery/alert-02-performance-report-20261225.md 的 P2 复验和以下同路径文件。仅向空缺路径复制，下表为初次复制时核对一致的 SHA-256。后续仅在 03A 树修订统计模块，见下文。

|路径|SHA-256|
|---|---|
|backend/app/modules/alert_scripts/__init__.py|09A6D303348E20DC3D95D5CECA213B6FF3530BEF9455523065AF733DDE4794C3|
|backend/app/modules/alert_scripts/performance_report.py|FB7295E071E0E3FC3D61B4DA6911F6C24F9280D3A01EFBC7358189BD1CAF26D1|
|backend/tests/modules/alert_scripts/test_performance_report.py|784D633977C47E8DB537054E194CB2257853A356F5999E481B66024070404E1F|

## 使用和排查

1. 选择 LA 单日、周六至周五或自然月。接口校验日期边界，不推断数据已结算。空日期没有趋势点，缺上期或零基数不计算涨幅。
2. 普通用户不传负责人。若 403，先查双页面权限、来源账号和 store 授权，再核实现有负责人映射。按账号只认单一已绑定 UID，SKU 别名按 daily_sales_costs 规范匹配，排除多义别名、同名不同 UID、空归属和当日标签不符。无安全映射拒绝。有部分可核实时只展示已核实行。全员动作不会扩展账号、店铺或利润字段权限。
3. 仅核对美元销售、利润、含 SEM 广告和缺项。利润全缺时可能显示零及警告，先补查订单利润来源。当前身份索引不能证明历史同名换人，变更、同名和未归属案例须独立复核。全部模式沿用 ALERT-02 店铺 ID、负责人标签分组，同标签可能合并，不能当作 UID 统计。
4. report_router.py 调用订单利润 _filtered_daily_sales_rows 一次读取两期，先用 report_scope.py 收窄，再用 ALERT-02 的 _split、_totals 处理各组，防止聚合后过滤。report_schemas.py 定义请求与响应。无写接口、发送、任务或额外历史留存。撤回路由注册、权限规则、目录定义、报表文件及文档即可回退，已单独集成的 ALERT-02 文件保留。

## 验证

在本树 backend 以 D:/projects/SZZSBJ/backend/.venv/Scripts/python.exe -B 只读运行，确认 app 导入本树。FastAPI 0.141.1、Pydantic 2.13.5、SQLAlchemy 2.0.52。核对官方 Query Parameter Models、validators 和 text 文档。

- -m pytest -p no:cacheprovider -q tests/modules/alert_scripts --tb=short --maxfail=3，61 通过（02 回归 23、新增 38）。模拟 Session，独立 FastAPI TestClient，覆盖权限及侧漏、周期、混币、缺项、角色目录模拟、请求错误和 OpenAPI。
- -m ruff check --no-cache 及 -m ruff format --check --no-cache，范围 app/modules/alert_scripts、tests/modules/alert_scripts、app/core/permission_policy_v2.py、app/modules/iam/permission_catalog_v2.py、app/main.py，均通过。
- Windows 直接导入 app.main 受已有 Walmart scan_recovery 的 fcntl 依赖阻塞。仅在单独进程用 unittest.mock.patch.dict 临时模拟 fcntl 后，app.openapi() 确认 GET 及 200/401/403/422/500。未启动服务。

## 2026-12-25 异币修复复验（历史分币版本，现行接口仅 USD）

原树、分支和基线保持不变。03A 的 performance_report.py 按原币归属统计缺项与适用金额，分组对账跳过不适用值。修订后 SHA-256 为 F696E3DFC7DC7BFFD62CD3C69A26E0220E1E3A6B07C63386988F6AF09B12CB68。report_router.py 按拆币后的实际输入判断环比可比性，销售不适用的组排最后。未改同级 02 树，集成时保留 03A 修订版。

TestClient 假数据 GET，period=day，起止均为 2024-02-29。28 日 USD 销售 25、利润 5、广告 4、SEM 2，29 日仅利润改 GBP、广告改 EUR。修前 USD 利润及含 SEM 广告均为 0，环比均 −100%，误报缺利润 1 行。修后 USD 销售 25、环比 0%，利润、利润率、广告与两项相关环比均 null。GBP 利润 5，EUR 广告 4、SEM 2、合计 6。各币仅提示币种不一致，无虚假缺项。

test_report_api.py 新增 5 例，覆盖双向混币、真实零、同币缺失、混合分组及字段隐藏，更新原广告异币断言。在 backend 使用上方 Python -B 执行 -m pytest -p no:cacheprovider -q tests/modules/alert_scripts --tb=short，66 通过（02 原测试 23、03A 43）。-m ruff check --no-cache 和 -m ruff format --check --no-cache 均检查 app/modules/alert_scripts tests/modules/alert_scripts，7 文件通过。git diff --check 及本次未跟踪文件空白检查通过。待测试专家独立复验。

## 2026-12-25 最终美元口径

按最新派单复用既有 USD，不折算、不读汇率、不改订单利润页面及 ALERT-02 内部报表。GET 参数不含币种，传 currency 或 currency_code 均返回 422。currencies 为空或仅含 USD。前端需在空结果分支前展示 data.warnings（字符串数组），按两期提示授权及筛选后存在异常币种的行数。隐藏字段不参与判断。混币时仅保留可见美元项，整行无可见美元项则跳过，不生成虚假零、排名或选项。

- 隔离 TestClient 与 OrderProfitService.list_order_profit 对账，模拟同账号 a、店铺 1、负责人 A，利润及利润率字段授权。2026-12-18、12-12 至 12-18、12 月整月各自两条当期日行，销售 160.0002、利润 −8、含 SEM 广告 8、利润率展示 −5.00%，与页面字段过滤后未舍入值相等，利润缺项 1。上期一行，三项环比分别为 100%、0%、100%。趋势加总及店铺、负责人排名核对通过。单日模拟日行，多日模拟 SQL 分组返回，未运行真实 SQL。
- 2 月闰日双向异常样例只返回 USD，销售 25、环比 0%，异币利润、广告和对应环比 null。无美元行的异常空集、真实零、同币缺利润、账号店铺及隐藏权限回归通过。
- backend 下执行前述 Python -B -m pytest -p no:cacheprovider -q tests/modules/alert_scripts --tb=short，76 通过（原 02 共 23、03A 共 53）。两个 alert_scripts 目录执行 -m ruff check --no-cache 和 -m ruff format --check --no-cache，7 文件通过。仅在本树更新报表路由、响应模型、接口测试、数据源决策、PRP、契约、登记条目及本文。待独立复验。

## 待验与发布边界

- 已登记 IAM page 和高风险 action，未给任何角色授予权限。角色页面实际读取 app_permissions 活跃记录，现有库需另行获批登记两键并按正常流程审计授权。本次没有迁移或写库。历史 0038 迁移动态读取权限目录，空库重放应复验。
- 未连数据库。真实 PostgreSQL 查询、账号和店铺授权、UID 绑定覆盖率、历史换人、混币、销售及利润逐日对账、月报两期内存与耗时均待验。普通模式当前扫描授权账号的活跃 SKU 别名，日行在内存过滤，需评估量级。
- 未改前端，数据中心 API 文档页面展示、页面帮助、联调和 E2E 待验。没有 Git 写入、部署、生产操作或共享服务调用。
