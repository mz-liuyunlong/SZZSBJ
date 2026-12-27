# PMC WFS 发货地址数据源决策

接口总体状态：READY_FOR_PRP。负责人已确认发货地址等于退货地址，按当前店铺选择或新增。此为本系统业务约定，不推断 Walmart 有独立发货地址字段。核对 origin/main aadf846d。

| 前置调查项 | 证据及结论 |
|---|---|
| 旧页面 | 本系统 CreationDialog.tsx 逐字段填写退货地址，目标为单一下拉。不读取 old-system。 |
| 旧 API | GET /creation-defaults 可返回一个默认地址，POST /creation-operations 接收 return_address。无多地址簿。 |
| 旧接口文件位置 | backend/app/modules/pmc_wfs 下 pending_router.py、store_defaults.py、creation_schemas.py、walmart_gateway.py |
| 读取表 | ref_wfs_store_creation_defaults 仅存默认值，不充当地址簿。ops_wfs_creation_operations 的快照只用于追溯。 |
| 表写入方 | 店铺设置维护默认值，CreationService 维护提交快照。新增店铺地址和历史投影分开维护，禁止双写旧配置。 |
| cron / 脚本 / 外部 API | app/integrations/walmart/remote_pipeline.py 将已验证的 inbound_shipments 归档到 raw/inbound_shipments.jsonl。remote_daily.py 声明 addressLine1/2、city、stateCode、countryCode、postalCode。仅消费经过校验且归属唯一的成功归档，不在打开弹窗时调用平台。 |
| 人工写库入口 | 仅授权用户在新增弹窗保存至当前店铺。操作人、请求号、版本、来源和时间进入审计；不修改 Walmart 账户设置。 |
| 外部平台重新获取可能性 | CN2602 只读抽查确认历史货件 returnAddress 与五组样例匹配。shipnodes 不等于历史候选；shipToAddress 是目的仓。领星 return_addresses 是拼接文本，不能保证保留邮编，不自动补全。 |
| 少量配置数据可行性 | 仅用户新增地址由本系统维护。历史同步未覆盖时提示并允许手工添加，禁止猜测地址。 |
| 短期策略 | 通过已有成功归档按店铺增量投影。没有合格归档时仅用本店人工新增地址，不将未验证的数据当有效地址。 |
| 长期策略 | 同一投影可从合格历史归档重建；人工地址持久化独立于投影重建。历史时间范围取实际覆盖，不宣称全量。 |

## 数据集分类与血缘
- REBUILD_SYNC。Walmart 历史入仓记录 L0 → 已校验归档 L2 → 按账号、店铺、shipmentId 唯一的地址记录 L3 → L9 分组候选。每个货件只计一次；重复、迟到、冲突记录不可增计；createdDate 为使用时间，UTC 存储，Asia/Taipei 展示。同步失败保持上次成功结果，附最后同步时间。原档不下发。
- NEW_SYSTEM_OWNED。L10 本店人工地址只新增，规范化键按来源账号、店铺、国家、州、市、邮编、街道两行去重，唯一约束处理并发。原文保留，规范化只处理大小写及空格，不丢门牌、单元、邮编前导零。与历史相同只展示一条，人工保存不增加使用次数。L12 保留审计，不在应用日志输出原文。
- NEW_SYSTEM_OWNED。选择值校验归属后写入既有本次创建快照，return_address 映射为 Walmart returnAddress。若历史有第二行，必须完整保留至网关，禁止静默截断。禁止用店铺默认值覆盖用户选择。
- 退出与回滚。新对象仅通过 Alembic 增量添加。停用新增入口及消费任务，保留审计、地址与创建快照。既有审批、签名和读取范围不放宽。
