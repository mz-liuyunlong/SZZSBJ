# 沃尔玛采集 · 数据源决定

READY_FOR_PRP · 2026-12-26 负责人批准第二阶段 A，沿用 Walmart 官方四个只读数据源。L0 原始页由 V3 公共网关按授权来源和店铺取得，按 UTC 执行日期及原 90 日窗口归档。库存与流水读取 payload.inventory、payload.inventoryLog，货件与明细读取 payload 列表。明细绑定 shipmentId，流水绑定原系统或显式配置输入的 GTIN。旧合同保持页级 JSONL、manifest v2、SHA256SUMS、原列序和 UTF-8 BOM CSV。空页与缺页分开，缺失键不补零，身份或校验冲突停止。

页面只读已有任务和店铺维度，写入仍限 walmart_remote_jobs 的任务状态，无新业务表或双写。八店、来源、动作和用户数据范围不变。历史只有远端结果时保留待核实，不再访问旧主机。
