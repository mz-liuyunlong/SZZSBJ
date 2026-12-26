# WM-SSH-01 接口数据源决定 · READY_FOR_PRP

2026-12-25 事项 2 e21、事项 5 e40，负责人批准 P1–P7。仅覆盖 #424 三操作的线路限制。无旧系统、人工录入、双写或新同步源。旧网关基础决策不用于证明实际授权。

|操作 / 粒度|分类、血缘及落点|失败与补偿|
|---|---|---|
|wfs_inbound_shipment_create 每原号 POST|NEW_SYSTEM_OWNED L8 打包单、分票、箱版本、确认 → L0 官方受理 REBUILD_SYNC → ops_wfs_creation_tickets.result|未知保留 ops_wfs_box_holds，只查原号|
|inbound_shipments 同店原号多货件 GET|REBUILD_SYNC L0 官方全页 → L8 同票 shipments，非看板或领星|冲突隔离，保留旧值，人工查|
|wfs_shipment_label 每货件 POST|REBUILD_SYNC L0 官方 PDF → L8 同票 labels，本地存档 NEW_SYSTEM_OWNED|不完整只补缺，禁止重建|

共同输入为 NEW_SYSTEM_OWNED 的 L5 店铺默认值、L6 来源账号和唯一审核店铺映射、L8 ops_wfs_creation_operations。确认实时入库，任务异步派发、180 秒调度不保证时效。L11 evt_wfs_creation_events 与 L12 网关审计台账按确认、票、attempt、原号、摘要与时间追溯。历史不回写。先冻结写入、隔离旧队列与消费者，审核逐店逐动作后方可启用。歧义、缺证停写。未批准真实业务。
