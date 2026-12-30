# Walmart V3 统一接入

已确认范围为单 PR、只改仓库、不部署。Marketplace 唯一出口使用签名 V3、独立审批、共享防重放、逐店限流、幂等账本及审计。保留领星同步、历史记录与当前店铺身份。禁用旧执行模式及任意 HTTP 通道。

数据来源沿用 dim_lingxing_stores、已有审批规则、腾讯云已授权 SCF 和独立签发的店铺身份。发现不等于授权。新增必须核对店铺、正式版本、最小权限及只读验收，先准备再发布，冲突或失败不替换已验证配置。广告另验身份。遵循 docs/data-sources/database-layering-standard.md 和 field-standardization-standard.md，不写生产库。

验收覆盖实际 PostgreSQL、Redis、原八店及扩店、异常隔离、V3 出口检查、SCF 包与完整 CI。发布前检查旧任务在途状态，回滚以已审查快照为准，禁止自动降级。
