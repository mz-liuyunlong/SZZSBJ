# 财务 Walmart 公共网关

统一使用[受保护 V3](walmart-v3-enrollment.md)。按已批准的映射和任务范围选店。未授权店铺保留历史数据，禁止出站。

- [SEM](../docs/runbooks/walmart-sem-sync.md) 扣费、报表创建、回查和下载。已提交报表沿用原申请号，结果不明时先核验。
- [WFS](../docs/runbooks/finance-wfs-fee-report-sync.md) 保留账期、评价、申请引用及文件去重。
- [打款对账](../docs/api/finance-payout-recon.md) 仅使用已审核的两个只读操作。保留已有进度、审核及重试规则。

上线前对照[接入手册](../docs/runbooks/walmart-v3-enrollment.md)核实全部授权店铺。出现异常先暂停受影响任务，核对审计与在途回执，不重发未知写入。
