# 财务 WFS 报表定向补拉 · 数据源决策

2026-12-22，基于 bc2f3371，只读核对仓库。接口总体状态为 `READY_FOR_PRP`。没有待选的数据源。报表来源与写入责任沿用 [财务 WFS PRP §17](../../../PRPs/finance-wfs-fees-v1.md)。定向触发的实现范围见[补充 PRP](../../../PRPs/finance-wfs-report-backfill.md)，负责人已确认本地实现。

| 调查项 | 证据及结论 |
|---|---|
| 旧页面、旧 API、旧接口文件 | 不适用。本次入口为新系统 SyncTaskPage；不涉及旧系统。 |
| 读取表、表写入方 | 任务中心服务维护 gov_integration_sync_configs、gov_integration_sync_runs 与事件；IAM 维护 source_account、store 授权；财务排期和步骤 Worker 维护 ops_walmart_wfs_report_jobs。 |
| 定时、脚本、外部 API | 财务目录声明每五分钟扫描；handler 排期并投步骤。steps.py 经 store_route.py 列报表、申请、查状态、下载，随后按原导入规则落库。 |
| 人工入口 | 任务中心提交原因和范围；财务页已有上传及一键拉取。补拉走服务事务。 |
| 重新获取可能性 | 可用性取决于店铺线路、权限、供应商可提供的历史期间及生成状态。可预览范围不构成上游可交付证明。 |
| 少量配置 | 财务白名单、已审核店铺映射与子服务器别名归部署方维护；请求只传店铺 ID。 |
| 短期与长期 | 本地用合成身份、店铺与报表响应；发布后继续用既有治理表和异步导入。无需旧库退出或双写。 |

| 字段组 / 分类 | 唯一权威来源、转换与新鲜度 |
|---|---|
| 候选店 NEW_SYSTEM_OWNED | 按当前请求人的任务配置权限、来源账号和 IAM store 授权，取与 eligible_stores 的交集。以 store_id 关联已审核 store_code；针对提交和执行重新判断。 |
| 范围和运行状态 NEW_SYSTEM_OWNED | 接收操作人选择的类型与日历期间。仓储月份展开为月首月末。运行创建时固化；每步以 job.status、request_id 和 file_ids 更新进度。运行时间存 UTC。 |
| 费用明细 REBUILD_SYNC | 沃尔玛 SETTLEMENT / WFS_STORAGE_FEE 是报表来源。由既有财务 Worker 导入后供页面读取；金额和币种来自原报表。没有新增利润公式、换汇或分摊。本地试点对账参照 USD。 |
| 原件 ARCHIVE_ONLY | 沿用现有归档和个人信息检查。原件用于追溯；预览只读授权、任务元数据和配置。 |

数据源批准沿用 WF-1 的子服务器路线。正式共享网关支持报表契约，但此财务调用方尚走 store_server。严格共享模式拒绝此路径；本任务不授权更改模式或迁移调用方。生产线路就绪、真实申请及对账需另有票据。


## 2026-12-24 仓储费账期补充

负责人确认手动和定时统一按已结束的实际结算账期补缺。按 primary、授权店铺、有效账单读取 mart_walmart_bill_periods 的 Walmart 起止日。两端都缺失时只接受相同店铺和 report_key 下有效 WFS StorageFee 行唯一的 periodRange。不用交易日期极值、固定 14 天或其他店铺推算。平台结束日为下一期首日，报表请求取前一天为含尾日期。

以 raw_walmart_wfs_fee_files 的 parsed、empty 和 ops_walmart_wfs_report_jobs 的 imported、empty 为已覆盖依据，连续区间可合并。部分重叠保留待核，拒收记录不作为覆盖依据。沿用原权限、网关、任务快照、原件存档和费用入库规则，不重算利润。
