# 采购计划失败通知 V2

状态 Approved for implementation。负责人确认以采购计划为试点，并授权独立工作树及合成验证。源决策见 `docs/data-sources/decisions/notification-purchase-plan-failure.md`。

- 已提交的失败运行 → 已激活的规则版本 → 幂等持久投递记录 → 既有 Celery 通知队列 → 飞书应用机器人。
- V2 提供管理员试发、启用或暂停、发送结果；使用现有业务配置中心。首版启用单群、单账户、即时文本、固定安全模板，覆盖规则版本、条件匹配、冷却和每日上限。
- 现有草稿和离线模拟继续使用原接口。激活接口锁定一个已保存的规则版本；更换版本须先暂停。试发只允许固定验收文本、试点群和有权管理员。
- 后端允许范围 `notification_rules` 模块、飞书客户端的群文本方法、现有通知 Tick 适配、必要的 Alembic 迁移、针对性测试和交付文档。前端允许范围为业务配置中心的通知规则试点面板及其对应 API 封装和测试。
- 默认关闭，受部署配置限制为非生产试点。合成验收覆盖重复、命中与排除、重启后重试、权限、暂停和发送回执。真实发送不得使用生产凭据。
- 关闭试点开关或暂停激活规则，保留投递记录与已发审计。迁移回退有审计数据时失败关闭。

## 部署变量与固定验收文本

- 完整环境变量名（`docs/` 不写项目前缀，全名记在这里，对应部署说明见 `docs/frontend/notification-purchase-plan-pilot.md`）：
  - `SZZSBJ_NOTIFICATION_PILOT_ENABLED=true` 开启运行能力，缺省关闭。
  - `SZZSBJ_NOTIFICATION_PILOT_CONFIG_ID`：`lingxing / purchasePlanList / primary` 对应的配置 UUID。
  - `SZZSBJ_NOTIFICATION_PILOT_CHAT_ID`：唯一批准的飞书会话（群 ID）。
- 完整固定验收文本：`SZZSBJ 通知链路验收`（对应 `runtime_service.TEST_MESSAGE`）。

## 本地验证

- 独立 PostgreSQL 18 使用迁移 0123 建测试表。合成采购计划失败 → 运行条件判定 → 去重入队 → 现有 Celery Tick → 飞书模拟回执通过。覆盖启用前与非目标条件、重试 UUID、结果未知和暂停。
- 定向后端 41 项通过。Windows 下仓库全任务导入因既有 Walmart 模块依赖 `fcntl` 不能完成，已从定向通过数排除。
- 前端定向 10 项通过，定向 ESLint 及生产构建通过。构建仍提示主包体积超过默认阈值。
- 未在正式环境执行迁移或启用试点。指定会话真实收件待非生产飞书机器人环境验证。
