# 结算利润站外广告扣款明细

沿用 fin-store-total-1222 已有数据。负责人已确认按广告扣款行周期核对商品日报，未匹配消耗单列。仅读取 primary 同店 mart_walmart_bill_periods.walmart_account_rows 中 Walmart Product Advertising 的行级日期，与有效 USD 账单按期键、入账日和有符号金额唯一匹配。分页不全只能使用已有正向证据，缺行不能证明没有扣款。领星已发布日报仍由 read_ads 校验，归店证据、SEM 和店铺实扣逻辑不变。无新增端点、表、同步、外调或权限。
