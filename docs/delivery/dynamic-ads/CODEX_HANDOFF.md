# ADS 账单和单店试点操作与交接

后端工程师 · DYN-ADS-1230 · dyn-ads-1230 · codex/dyn-ads-1230 · fc10e98f · 独立评审，工作树保留。

[配置、核对与生效方式](../../../backend/app/modules/ads_billing/DYNAMIC_CONFIG.md)

## 验收和回滚

本地隔离 PostgreSQL + Redis 与接口测试 50 项，Windows 文件和重叠校验 8 项通过。未连接生产或修改真实服务，未改接口合同、权限和历史。保留原配置与变更记录，回滚时恢复原值并重新加载相应进程，或回退本模块提交。后续按独立 PR 评审。范围见 PRPs/dynamic-ads.md。
