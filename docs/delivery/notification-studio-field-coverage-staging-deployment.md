# 通知规则字段覆盖 · 247 测试环境部署记录

| 项 | 值 |
|---|---|
| 时间 | 2026-12-24 09:28 +08:00（01:28 UTC） |
| 目标 | 247 测试环境 192.168.50.247，Compose 项目 `<project>` |
| 入口 | http://192.168.50.247/#/settings/business-config → 设置 → 业务配置 → 通知规则 |
| 前置版本 | image `<project>-backend:1cfa80f037e67b6a7cfa0c2b7c2e77ce2f379eec`；frontend `releases/20261221103001650187028-c7ebe3f69680` |
| 新版本 | image `<project>-backend:notifcov-20261224`（sha256:fccdf343d5ada8120f0f47214e2f9dad857ea61993fdef3c942fc606421150b9）；frontend `releases/20261224012831762702462-a350706f` |
| 部署状态 | 已切换，4 个服务 healthy；DATA 56→124；health 200 |
| 未改 | 数据库/迁移、Redis、env、ads487 预览、生产、old-system |

## 来源与快照

- 以 247 当前 staging 基线 `1cfa80f0` 建立临时 worktree `<staging-worktree>`（分支 `codex/notification-field-coverage-staging`），只叠加本次字段覆盖涉及的 4 个源码文件（`backend/app/modules/notification_rules/studio_sources.py`、`backend/tests/modules/notification_rules/test_studio.py`、`frontend/src/pages/settings/NotificationStudio.tsx`、`frontend/src/pages/settings/NotificationStudio.test.tsx`）及 `frontend/public/help/notification-studio.html`；提交 `a350706f13569e61d20e6c93d348600b0cf37ee9`。
- 未带入主工作区中与本次无关的未提交改动。该快照在本地 `pytest tests/modules/notification_rules/test_studio.py` 为 `13 passed, 2 skipped`。
- 新 release 目录 `/opt/<project>/state/staging-notifcov-20261224`（从 `staging-1cfa80f037e6` 复制）；旧 `staging-1cfa80f037e6` 与旧镜像仍保留。

## 已执行

1. 复制当前 staging 到新 release 目录，只替换 `studio_sources.py`（sha256 741af2ed…4ff14），`IMAGE_TAG=notifcov-20261224 bash infra/deploy/build-images.sh` 构建成功，新镜像内 `DATA` = `[15, 9, 16, 30, 24, 4, 10, 16]`，总 124（旧 56 → 新 124，8 页）；`purchase_cycle_days` 等新字段存在。无新表、无迁移。
2. 切换前确认 six queues（integration/media/operation-logs/integration-sync/integration-control/notifications）长度均为 0，Celery inspect active/scheduled 为空，3 个 worker 节点在线。
3. 用 `flock /opt/<project>/state/lock` 串行执行 `./compose.sh up -d --no-build --wait --wait-timeout 180 api celery-worker integration-sync integration-sync-control`（新 state），4 个服务重建并全部 Healthy；失败分支自动回退旧 state（未发生）。
4. 发布前端 dist 到 `/opt/<project>/frontend/releases/20261224012831762702462-a350706f`，原子切换 `current` symlink（旧目标记录为 `releases/20261221103001650187028-c7ebe3f69680`）。本地 dist 与 247 文件 sha256 一致：index.html `550f6c21…23b`、`assets/index-DtsnOkfU.js` `26a160d5…a3d`、help `a0ac9efb…51a`；bundle 含 optionFilterProp。
5. Windows 侧访问 http://192.168.50.247/ 返回 200 且引用新 `index-DtsnOkfU.js`；未登录访问 `/api/business-rules/notification-studio` 返回 401（既有权限门禁，未改）。

## 验证结果

- `curl http://127.0.0.1:8010/health` → 200 `{"success":true,"data":{"status":"ok"}}`
- `docker exec <project>-api-1 python` 读 `studio_sources.DATA` → `[15, 9, 16, 30, 24, 4, 10, 16]` 共 124；`purchase_cycle_days.label == 采购交期`；`warehouse_inventory_alert` 含 `average_rating` / `review_count`
- 4 个 `<project>-*` 容器（api / celery-worker / integration-sync / integration-sync-control）均 `Up ... (healthy)`，镜像 `<project>-backend:notifcov-20261224`
- API 启动日志正常；未出现 error

## 回滚（未执行，备用）

```bash
cd /opt/<project>/state/staging-1cfa80f037e6
flock -n /opt/<project>/state/lock ./compose.sh up -d --no-build --wait --wait-timeout 180 api celery-worker integration-sync integration-sync-control
cd /opt/<project>/frontend
ln -s releases/20261221103001650187028-c7ebe3f69680 .next-rollback && mv -Tf .next-rollback current
```

旧镜像/旧前端仍存在；未做数据库迁移，无需数据库回滚。

## 未验证 / 边界

- 未以登录态在浏览器实际点击「设置 → 业务配置 → 通知规则」验证下拉（无测试账号密码，未猜）；页面资源与 API 数据已确认。
- 未在 247 跑完整 pytest/浏览器 E2E；本地快照 `test_studio.py` 13 passed、2 skipped，`socket`/数据访问静态核对同 t4。
- 仅动 247 测试环境 `<project>`；未动生产、未动 `ads487` 预览、未改环境变量/密钥、未改数据库。

## 2026-12-24 09:45 热修

首次发布后点击「通知规则」出现 `crypto.randomUUID is not a function` 白屏（明文 HTTP 非安全上下文缺少该 API）。
已用 `safeUuid.ts` 的 `getRandomValues` 回退修复并仅重发前端：`releases/20261224014612010278129-5c0fc5cb`（快照 `5c0fc5cb`）；已用真实 247 登录态浏览器验证通过。详见 `docs/delivery/notification-studio-field-coverage-staging-hotfix.md`。
本文件上文的「未验证」不再适用：已做登录态页面验证。
