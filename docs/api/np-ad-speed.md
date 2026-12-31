# 新品测评出单速度

沿用新品表现列表和评分详情的 facts 对象、页面和字段权限及账号店铺范围，无新增接口。

| 字段 | 说明 |
| --- | --- |
| speed_start_la | 洛杉矶出单速度起算日，缺失为 null |
| speed_start_source | campaign_start 表示领星广告活动开始日，pending 表示尚无有效开始日 |
| speed_elapsed_days | 从活动开始到数据截止日的自然日数，含首日 |
| first_order_day | 窗口内首个有效订单所在天数，未出单或无证据时为空 |
| effective_orders_14d | 活动开始当日至第 14 天且不晚于截止日的有效订单数，待核实时为空 |

历史快照保留原来源和结果。elapsed_days、first_order_date 和 valid_orders_14d 保持原含义。新字段不含广告账号或原始报文。
