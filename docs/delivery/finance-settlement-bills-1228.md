# 结算账单交接

沿用已确认页面 PRP。运行 python -m app.modules.walmart_bills.register_bills 注册三个权限定义，不给角色授权。仅业务超级管理员或获授权人员访问。无表结构修改。页面路径 /#/finance/settlement-bills，帮助 /help/settlement-bills.html。

官方文档 https://developer.walmart.com/us-marketplace/reference/getreconreportv1-1 。沿用原件 GET 网关操作 recon_legacy_file，新增可选的 v1 版本字段。需按站点审批并核验契约与映射。仅在授权环境使用 python -m app.modules.walmart_bills.official_files --store 店号 --date YYYY-MM-DD 先检查日期，追加 --apply 归档单期。核对原文件格式、账期、店铺、金额与摘要后，去掉日期可按店归档所有可用日期。同步开关、可写私人媒体卷、店号映射和文件传输授权必须就绪。任务按次执行，无自动出站变更。失败时停止该店，保留已通过的原件。重复执行校验已归档文件，不覆盖版本。严禁绕过测试站隔离或复制生产订单文件。文件受限存放在媒体根目录的 finance-recon-v1/primary，禁止配置为静态文件。下载审计事件 settlement.original.download。

验收含权限、金额、缺件、字节保真、合成 ZIP、异常摘要和页面交互。回滚恢复原前端链接和镜像，保留原件及审计，权限停用前检查引用。测试站以 e54415d8 和 recon-6de85ffb 为底，只叠加本次文件。
