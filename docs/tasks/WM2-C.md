# 数据中心沃尔玛四项只读采集 · WM2-C

/api/integrations/walmart-remote 保留 GET /stores、GET /jobs、GET /jobs/{id}、POST /jobs、POST /jobs/{id}/recover。沿用 page:data-center:walmart-remote:view、action:data-center:walmart-remote:create 和 recover，校验店铺与来源范围。walmart_remote_jobs 记录同一运行。网关 GET wfs_inventory、inbound_shipments、inbound_shipment_items、inventory_log 按页校验后生成原 v2 清单和日 CSV。保留原 GTIN 来源、洛杉矶调度和八店边界。

手动选择已就绪店铺和操作，先货件后明细。重复请求键与不同参数冲突时返回 409。异常先查任务及原归档。仅以原运行恢复有效断点或重建缺失转换，缺少可信记录停留复核。旧远端独有文件需上线前人工盘点。需 Linux 共享归档目录支持文件锁和原子重命名。

## 交接与回滚

基线 50a6fb0e。隔离模拟记录随 PR，真实店铺、存量任务和线上配置未核对。上线前另行核对并获准。停派发、停消费者并核对队列，无在途后回退构件。保持执行开关关闭，保留数据库、台账和归档。禁止恢复业务 SSH。复升核对摘要及权限后再启用。

## 修复复验

库存从缓存页重建已见标识，遇到分页重叠停止发布。支持嵌套商品字段，仅从本次同店唯一匹配中补齐 GTIN。247 隔离环境 43 项通过，断点恢复、定时采集、历史归档与回滚复升快照核对通过。使用模拟上游。
