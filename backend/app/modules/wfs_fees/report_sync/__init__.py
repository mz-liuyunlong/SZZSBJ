"""WFS 费用报表自动拉取 v2（WF-1）。

每天排期、一步一个 Celery 任务、由 report_sync.store_route 按店选择公共网关或原线路。

方案：features/finance/context/prp-wfs-fee-report-sync-draft-20261212.md（本地草稿，不入库）；
运行手册：docs/runbooks/finance-wfs-fee-report-sync.md。
"""
