# WFS 看板店铺中文名与领星发货单核对

接口总体状态：READY_FOR_PRP。基线 d4dbaa71。仅提出读取方案，未经 PRP 确认不实现。

| 前置调查项 | 证据与结论 |
|---|---|
| 旧页面 | 新系统 ShipmentBoardPage.tsx 的货件、产品、详情均展示 store_id。无旧系统迁移。 |
| 旧 API | GET /api/pmc/wfs 下的 shipments、shipments/{store_id}/{shipment_id}、products、看板元信息 |
| 旧接口文件位置 | backend/app/modules/pmc_wfs/board_router.py，按来源账号、店铺权限和发布批次限制。 |
| 读取表 | board_models.py 的 WfsShipmentBoardRow、WfsProductBoardRow 及 data_pages/models.py 的 dim_lingxing_stores |
| 表写入方 | board_builder.py 生成看板，领星店铺同步维护维表。当前看板不写店铺。 |
| cron / 脚本 / 外部 API | 复用既有同步和发布，不新增调度，页面不直连。 |
| 人工写库入口 | 不适用。纯读，不维护平行别名表。 |
| 外部平台重新获取可能性 | 依赖现有店铺同步。未同步、冲突时保留 ID，不反查其他账号。 |
| 少量配置数据可行性 | 不采用手填配置，避免与待创建列表口径分叉。 |
| 短期策略 | 先限定授权看板行，再按账号、Walmart 平台和店铺 ID 批查。 |
| 长期策略 | 仍由领星维表负责名称，页面仅显示最新已同步名称。 |

## 数据集与血缘
- REBUILD_SYNC。L7 dim_lingxing_stores.store_name → 去首尾空白 → 可空字符串 store_name。联合键包含 platform_code_raw，需约束 Walmart 平台。同键多个不同名称、空值、未映射均返回 null。仅用于显示和检索，禁止作为数据权限或关联键。
- NEW_SYSTEM_OWNED。L9 看板当前发布行 → 现有账号及店铺范围校验 → 结果集。名称查询不得改变行数、汇总或排序。产品与货件均有 source_account_ref，详情用已授权货件头。
- REBUILD_SYNC。SP 与物流字段继续按 pmc-wfs-pending-shipping-decision.md 由领星维护。只核对已有同步，不改数据来源、日期规则、作废过滤或费用。缺失数据不可推定发货。
- 风险与回退。禁止全局下发店铺清单、跨账号兜底及逐行查询。回退只移除附加名称与搜索，恢复原 store_id 查询。无需迁移、历史回写或外部写权限。
