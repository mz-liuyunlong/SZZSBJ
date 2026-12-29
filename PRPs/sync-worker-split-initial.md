# 同步隔离及部署优化需求
## FEATURE
同机七个业务容器，普通更新不影响无关同步。先在 247 完成部署和回退演练。
## BUSINESS RULES
总同步并发仍为 3。保护运行中任务和已排队记录，保持调度唯一。
## NAVIGATION / PERMISSION / DATA SOURCE
沿用现有入口、权限与任务中心登记，不扩展服务凭据和数据范围。
## UI REQUIREMENTS / API REQUIREMENTS
无页面和业务接口改动。
## DOCUMENTATION / TESTS
交付切换手册、验收记录、故障恢复步骤。测试任务采用隔离的合成数据。
## FORBIDDEN
不碰生产、真实外部接口、534/535 开关、旧系统或现有测试站业务队列。
## ACCEPTANCE
服务独立更新可追踪，部署失败后可恢复，调度连续，现有任务无遗漏。
