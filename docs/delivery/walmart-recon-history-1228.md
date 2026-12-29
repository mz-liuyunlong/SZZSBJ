# 九店官方结算历史归档

单独运行，默认只查官方可用日期与本地完整性。仅在有授权的后端环境使用现有财务同步身份和开关，测试站不开放外部调用。执行前核对目标环境、店铺映射、备份和磁盘，暂停并发补拉，保留执行前 RAW 快照以及执行日志和批次清单，限制访问。

```sh
python -m app.modules.walmart_bills.recon_history --store CN2502 --date 2026-11-03
python -m app.modules.walmart_bills.recon_history --store CN2502 --date 2026-11-03 --apply
python -m app.modules.walmart_bills.recon_history --apply
python -m app.modules.walmart_bills.recon_history
```

验收以执行时官方清单为准。检查每期 verified 或 archived 及行数。缺失或异常返回非零。按实际字节偏移验证同批页、摘要、行数、汇总和末页。遇到限流保留前缀并停止该店，等待额度恢复后重跑。其他错误按店期核实，损坏页人工复核。不得将原始明细输出到日志。再次运行应无新写入。独立会话不触碰财务期、配对、审核、月结或利润。历史账单在原始层归档，不直接发布到财务页面。

回退停止任务，按执行日志与快照核对店期、页偏移及摘要，仅移除该批新增页并恢复该批覆盖的旧页，发生后续更新则停止处理。测试环境回退使用原 Compose 入口和原镜像。
