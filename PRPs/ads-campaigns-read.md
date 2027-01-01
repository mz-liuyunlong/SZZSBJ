# 投放管理 V8 操作说明

在已应用 V7 的工作区更新，保留 main 的广告基础迁移 0158。Mac 不执行迁移。重启开发后端，确保前端代理指向这个后端。不要向浏览器提供数据库连接或领星密钥。页面只读服务器数据库。

## 初始化服务器数据

仅部署 #575 不会自动拉取活动或汇总旧日报。先在 Ubuntu 确认生产数据库已经执行广告基础迁移，并且运行中的 integration-sync 镜像来自包含 #575 的版本。

```bash
cd /tmp
sudo -u postgres psql -X -d szzsbj_app -v ON_ERROR_STOP=1 <<'SQL'
BEGIN READ ONLY;
SELECT version_num FROM alembic_version;
SELECT to_regclass('biz_ads_campaign_config'), to_regclass('mart_ads_campaign_daily'),
       to_regclass('gov_ads_delivery_coverage');
ROLLBACK;
SQL
```

如果表缺失，请先完成正式部署。以下在 Mac 仓库根目录执行，SERVER 填写你现有的 SSH 登录目标。示例适用于已有 Docker 权限的服务器用户。脚本从标准输入送入容器，不需要在服务器安装补丁或复制密钥。

```bash
SERVER='替换为服务器SSH登录目标'
run_ads_v8() {
  ssh -T "$SERVER" docker exec -i -w /srv/backend szzsbj-production-integration-sync-1 python -B -u - "$@" < backend/scripts/sync_ads_sp_campaigns.py
}
run_ads_v8 --advertiser 571910
run_ads_v8 --history --advertiser 571910 --start 2026-12-26 --end 2026-12-26
```

第一条调用领星查询，核对 rows、daily_budgets 和 pages。第二条只查数据库，核对活动数、商品行数和花费。预览不发布数据。出现 STOP、账号失败或预算覆盖异常时先排查，不要扩大范围。

## 经确认后写入服务器数据库

仅在已获准初始化生产数据后执行。先给单账号写入并验证页面，再处理全部 primary 广告主。需要容器已允许结构化写入，SP 还需允许真实查询和原始数据写入。脚本不改变权限或平台广告。

```bash
run_ads_v8 --advertiser 571910 --apply &&
run_ads_v8 --history --advertiser 571910 --start 2026-12-26 --end 2026-12-26 --apply
```

检查该广告主已配置的每日预算、开始时间、策略及 12 月 26 日汇总。通过后在低峰期执行全量。可用 --start 和 --end 按洛杉矶业务日分段，日期包含两端。

```bash
run_ads_v8 --apply &&
run_ads_v8 --history --apply
```

SP 每个账号独立提交。部分失败时按失败账号重试，检查所有账号成功后再执行历史汇总。历史按日期从新到旧逐日提交，失败的日期回滚，已完成日期保留。重跑同批数据不会重复累加。预览只做统计，正式写入还会校验归属、行数和金额。勿与大批量同步同时初始化。

本补丁不安装定时任务。后续可按现有 SP 同步频率刷新活动配置，在商品日报发布成功后汇总本批涉及的所有业务日期，包括历史修订日期。未刷新前配置仍是上次成功值。

## 验收

- GET /api/ads/campaigns 按洛杉矶当天初始化和重置。可选历史范围最长 366 天。列表分页，汇总随筛选变化。没有当天日报时仍可看活动配置，不能把旧日期的花费算到当天。
- GET /api/ads/campaigns/{campaign_id}/{dimension} 保留 adGroups、adItems 查询。检查跨店访问拒绝、空态、负责人筛选、预算为零、重复汇总与日报更新。
- 仅使用隔离 PostgreSQL 设置 DELIVERY_TEST_POSTGRES_URL。在 backend 执行 python -m pytest tests/modules/ads_campaigns，在 frontend 执行 npx vitest run src/pages/ads/campaigns。禁止用生产库运行测试。
