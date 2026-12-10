# PR #417 — WFS 低价附加费与异常复核

## 业务口径

- 商品管理提供 SKU 基础 WFS 费用；每个订单按当时的结算商品金额/件数比较。
- 标准件售价严格低于 USD 10 每件增加 USD 1；等于 USD 10 不增加，大件重货不适用。其他费用规则、财务及每日销售计算保持现状。
- 官方依据：https://marketplacelearn.walmart.com/guides/Getting%20started/Walmart%20Fulfillment%20Services%20%28WFS%29/WFS-fees
- 领星业务口径：https://www.lingxing.com/help/article/profitStatementV2
- 领星 V2 API 文档：https://apidoc.lingxing.com/new/api-docs/Finance/SettlementProfitList/
- V2 订单级销售金额通过同批次 RAW 和精确销售血缘读取；配置中的商品金额字段、实际金额与真实 Walmart 样本的覆盖率仍须生产验收，禁止用现价替代历史价格。
- 实收高于应收且有效样本、WFS 来源、身份及日期校验通过才自动建案；历史标准确认及完整生命周期销量不再阻断。只有完整销量及同质差额才作生命周期估算；否则展示有效结算样本超额，不伪造累计实收/应收。
- 删除前端内部检测状态列，保留 Case 业务状态；正常证据不覆盖原有正向异常及人工案件记录。

## 上线前/生产只读验收

在具有最新代码、正确生产数据库连接和只读权限的后端环境执行：

    python -m app.modules.warehouse_wfs.review_low_price_cases --run-id <已完成的V2运行UUID>

输出每店有效事实数量、具备售价事实数量、已有案件复核结果。检查事实覆盖率；使用真实高/低价订单对账，验证 USD 9.99/10/10.01 的附加费、混合售价、缺失价格和重复检测。

NO_OVERCHARGE_IN_SELECTED_WINDOW 只表示在选择窗口、当前标准下无多收，不证明其他历史窗口没有异常。same_window_positive_evidence 用于定位同窗口历史误报；需核对原始结算和已有索赔后按现有审批流程处理。INSUFFICIENT_EVIDENCE 不得当作正常。报告命令不调用领星、不建案、不删除或修改案件，事务强制只读。已移走/归档 RAW 或事实不足的集合不能复核。

## 交付边界

新增合成专项测试、实际 GitHub CI 待验证；不声称生产实测通过。无迁移，无生产配置更改，不自动合并。九店全量采集和生产开关/排期保持原验收门禁。
