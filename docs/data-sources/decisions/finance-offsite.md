# 站外推广费数据源决策 · READY_FOR_PRP

负责人确认只改变站外推广费的利润口径。沿用 primary 领星多平台结算利润 V2，按店铺完整采集的订单维度 USD、settlementTime、uniqueId、profitItems.customPromotionFee。原始归档 → 已验证采集 → 账期快照 → 利润。查询不访问外部平台。缺档与零值分开，明细回查不能入账。既有补数据接口仅增加店铺约束，复用原权限、任务事件和运行窗口。版本 offsite_v1，仅未关闭的账期按确认后的重算生效。其他平台费仍只展示。