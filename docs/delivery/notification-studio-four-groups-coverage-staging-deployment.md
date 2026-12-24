# 四组菜单数据源 · 247 测试环境部署记录

| 项 | 值 |
|---|---|
| 时间 | 2026-12-24 11:40 +08:00 |
| 目标 | 247 测试环境 192.168.50.247，Compose 项目 `<project>` |
| 入口 | http://192.168.50.247/#/settings/business-config → 设置 → 业务配置 → 通知规则 |
| 前置版本 | backend `<project>-backend:notifcov-20261224`；frontend `releases/20261224014612010278129-5c0fc5cb` |
| 新版本 | backend `<project>-backend:notifcov4g-20261224`（sha256:7e89a547842f569344a59771728f40f43ddcd8245ae966d3968c0e48f1b31e66）；frontend `releases/20261224033727302936610-e49fbe4d` |
| 新 release 目录 | `/opt/<project>/state/staging-notifcov4g-20261224`；快照 commit `e49fbe4dbe90f19f7192e11401f4bcc221fabfdc` |
| 状态 | 已切换：4 个服务 healthy，health 200；DATA 12 页 / 159 字段 |

## 本次内容

- 按 t1/t2 追加 4 个可接入页面 35 字段：`ads_sem_campaigns` 6、`sales_review_accelerator` 2、`products_new_product_analysis` 13、`products_launch_tracking` 14；`DATA` 8→12 页、124→159 字段。
- 含 t7 修复（删除 `products_launch_tracking` 的 `t.data_coverage_json`，保留 `t.data_status`）与 `query_column_reference_issues()` 静态断言。
- 前端只更新了 `help/notification-studio.html` 的四组说明并重建（bundle 名未变）；业务菜单新增「广告」组。

## 已执行

1. 在 staging 快照 worktree（1cfa 基线 + 之前字段覆盖/safeUuid 修复）上叠加本次 5 个文件并提交 `e49fbe4d`；本地 `pytest test_studio.py` 18 passed / 2 skipped；前端 build 成功。
2. 上传并建新 release：`sha256(studio_sources.py)=18890896…91f1`、`sha256(studio_runtime.py)=00454bfb…8de7`；`IMAGE_TAG=notifcov4g-20261224 bash build-images.sh` 成功；新镜像内 `DATA` 计数 `[15,9,16,30,24,4,10,16,6,2,13,14]`，总 159；新增 4 页 key 在尾部。
3. 切换前：redis 六个队列 integration/media/operation-logs/integration-sync/integration-control/notifications 均为 0（空）。
4. 用 `/opt/<project>/state/lock` flock 串行 `./compose.sh up -d --no-build --wait --wait-timeout 180 api celery-worker integration-sync integration-sync-control`，4 个服务 Recreated/Healthy；`curl http://127.0.0.1:8010/health` 200。
5. 前端新 release 解包并原子切换 `current` 从 `…5c0fc5cb` → `…e49fbe4d`；help sha `b190a262…fc57`。

## 浏览器实测（登录态，Playwright Chromium，247）

- `通知规则` tab 正常，pageerror 0 / console error 0 / HTTP≥400 0。
- GET /api/business-rules/notification-studio 200：12 页 / 159 字段；新增 4 页字段数 `6,2,13,14`；新增页标签可见（如 `销售额/点击率/ROAS`、`近7天新增评论/报名状态`、`ROI/退货数量/退货率`、`退货数量/退货率/最终结果`）。
- 业务菜单现在含「广告」组，数据源页面出现 `SEM 广告活动`；`产品` 的数据源选项出现 `新品表现`、`打品跟踪`；`销售` 出现 `评价加速器`。
- 无错误；临时登录会话与测试草稿未遗留。

## 回滚

```bash
cd /opt/<project>/state/staging-notifcov-20261224
flock -n /opt/<project>/state/lock ./compose.sh up -d --no-build --wait --wait-timeout 180 api celery-worker integration-sync integration-sync-control
cd /opt/<project>/frontend
ln -s releases/20261224014612010278129-5c0fc5cb .next-rollback && mv -Tf .next-rollback current
```

旧镜像 / 旧前端保留；无数据库迁移，无需数据库回滚；未动生产、ads487 预览、old-system。

## 未验证

- 2 个 PostgreSQL 用例 skipped；无真库/HTTP E2E（本次 247 实测为合成页面/真实 API）。无真实 `collect`。
