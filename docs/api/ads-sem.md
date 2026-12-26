# 广告 → SEM 接口（PR-SEM-1）

沃尔玛 SEM（Sponsored Search）广告的扣费、返还和每日效果，供「广告 → SEM」分组下「SEM 广告活动」「SEM 账单」两页使用。全部只读。

## 权限

暂时只给超管（Rocky 2026-12-01）。非超管访问返回 403。以后统一设计权限时再新增权限点、分给角色。

导出（Rocky 2026-12-14）：每页单独一个导出动作键，同时要能看这一页（现在 = 超管）：

| 接口 | 导出动作键 |
|---|---|
| `GET /api/ads/sem/campaigns/export` | `action:ads:sem-campaigns:export` |
| `GET /api/ads/sem/billing/export` | `action:ads:sem-billing:export` |

SEM 页面开放给角色时，这两个键和 `page:ads:sem:view` 一起登记进权限表，默认只给管理员。

## 公共参数

| 参数 | 说明 |
|---|---|
| `granularity` | `day` / `week` / `month` / `year`。周从周一开始。 |
| `start`、`end` | 日期区间（含两端），`end` 不能早于 `start`，区间不超过 3 年。页面默认按日、当月 1 日到今天。 |
| `currency` | `USD`（默认）/ `CNY`。人民币按每条数据所在自然月的财务汇率（领星「我的汇率」）逐月换算后合计；有月份没有汇率时金额为空，`fx_missing_months` 列出这些月份。 |
| `store_id` | 可重复，领星店铺 ID（纯数字），不传 = 全部店铺。 |

店铺名称只从店铺维表（`dim_lingxing_stores`）取，维表里没有的店铺名称为空。

## GET /api/ads/sem/billing — SEM 账单

每行 = 时间 × 店铺，另给一行合计 `totals`。

| 字段 | 口径 |
|---|---|
| `bill_charge` | 沃尔玛账单里「Campaigns / SEM Marketing / SEM Marketing Fee」的负数行合计（扣费） |
| `bill_refund` | 同上的正数行合计（返还，公司收入，不分摊到产品） |
| `bill_net` | 扣费 + 返还 |
| `api_charge`、`api_refund` | SEM 扣费记录接口的负数 / 正数合计，只用于核对 |
| `charge_diff`、`refund_diff` | 账单 − 接口；不为 0 时页面标红 |

- 账单行按自己的日期（`posted_date`）归日、周、月、年；返还记在出现返还的那一行所在的时间（Rocky 2026-12-01）。
- 接口行按扣费日期（`invoice_date`，接口原样日期，不换时区）归。
- 2026-12-01 生产核对：2026-04 ~ 11 共 971 个"店 × 天"里，扣费 967 个、返还 963 个当天对上，各店合计相等。对不上的几天是同一笔钱在账单里早或晚记了一天（凌晨的返还记到前一天、偶尔两笔并到后一天），按日看会一正一负，看月合计。
- 记账以账单两列为准；账单还没出来的那几天，可以先看接口的数。

## GET /api/ads/sem/campaigns — SEM 广告活动

一行 = 时间 × 店铺 × 广告活动 × 一个商品 ID（Rocky 2026-12-14，原来是活动主行 + 展开商品）；
同一商品同一天在几个广告活动里，每个活动各一行。另给全部筛选结果的合计 `totals`。

| 参数 | 说明 |
|---|---|
| `campaign` | 广告活动 ID（精确）或名称（包含） |
| `sku_or_item` | 精确匹配（去空格、不分大小写）：报表自带的 SKU、Listing 管理的 MSKU、本地 SKU，或商品 ID |
| `owner` | 负责人（包含），口径同下面的负责人 |
| `page`、`page_size` | 分页，`page_size` 最大 200，默认 50 |

每行字段：`period`、`store_id`、`store_name`、`campaign_id`、`campaign_name`、`item_id`、`matched`、
`msku`、`local_sku`、`product_name`、`owner`、`metrics`（`impressions`、`clicks`、`ctr`、`ad_spend`、`sales`、`roas`）。

- 指标：展示、点击、花费、销售额按合计；点击率 = 点击 / 展示，ROAS = 销售额 / 花费，分母为 0 时为空。
- 商品信息照 Listing 管理：按「店铺 + 商品 ID」对 Listing 管理当前数据，取 MSKU、本地 SKU、品名（Listing 本地品名）、
  负责人（产品管理里本地 SKU 的负责人，只取这一个；产品管理里没有就为空，页面写「—」，不用 Listing 表自己的负责人兜底，
  Rocky 2026-12-16：新系统产品管理负责人就是 Listing 的负责人）。负责人筛选同一口径。
  对不上时 `matched = false`，`msku` 用报表自带的 SKU，`local_sku`、`product_name`、`owner` 为空，页面写「未匹配」。
- 排序：时间倒序 → 店铺 → 花费从高到低 → 活动 → 商品。
- 报表晚约 2 天，最近两天可能是空的。
- 2026-12-01 生产核对：效果报表按日期的花费 = 扣费记录按计费日期的扣费，各店合计比例 1.0000。

## GET /api/ads/sem/campaigns/export、GET /api/ads/sem/billing/export — 导出 Excel

参数同对应的查询接口（不带分页），导出全部行，一次最多 5 万行，超过返回 422 `EXPORT_TOO_LARGE`（不截断）。
列名、列序和页面一致；广告活动页的两行格拆成单独的列（店铺、负责人、广告活动、广告活动 ID、商品 ID、品名、SKU、MSKU）。
商品 ID、MSKU 写成文字，金额写成数字（列名带币种），点击率写成百分数。
每次导出（成功或失败）写一条审计事件（`iam_audit_events`，`event_type = finance_export`，`target_key` =
`ads_sem_campaigns` / `ads_sem_billing`），记筛选条件、行数和文件名；要真实登录账号。

## GET /api/ads/sem/freshness — 数据新鲜度

效果报表和扣费记录的最新日期、最后一次拉到扣费记录的时间。同步的开关、定时、运行记录和失败记录在任务中心看。

## GET /api/ads/sem/stores — 店铺筛选项（PR-SEM-3）

只列有 SEM 数据的店铺：账单 SEM 行、扣费记录、效果报表三处任一出现过即算。返回 `items`，每项 `store_id`、`store_name`；按店铺名排序，店铺维表里没有名字的排最后，`store_name` 为 null，页面显示成「店铺编号（店铺维表无此店）」。不收参数。

## 错误码

| 码 | HTTP | 说明 |
|---|---|---|
| `SEM_RANGE_INVALID` | 422 | 日期区间不合格 |
| `SEM_PAGE_INVALID` | 422 | 分页参数不合格 |
| `SEM_STORE_INVALID` | 422 | 店铺参数不是纯数字 |
| `EXPORT_TOO_LARGE` | 422 | 导出超过 5 万行，先缩小筛选 |

## 店铺下拉查询维护说明

仍取同一来源下有效的 SEM 账单、扣费记录、效果报表的并集，不限日期，店名和排序规则不变。账单分支的三项交易分类、未删除和未缺失条件与局部索引保持一致，账号仍用绑定参数。业务条件变动时同步检查索引和执行计划。

迁移 20261226_0149_sem_stores 并发建立 ix_ods_lingxing_walmart_bill_lines_sem_stores。独立回退到 20261225_0148_permissions_only。若与订单类型优化一起发布，先合并本迁移，再串接订单迁移，并同步更新迁移链测试。

本地 108.6 万行合成账单，命中 1310 行，账单分支从全表扫描变为仅索引扫描，9 家店逐项一致。全接口另含扣费、效果和店名查询。

发布时检查索引有效性、构建期间 I/O 和同步写入延迟。若并发构建中断，检查同名无效索引并按运维流程处理后重试。发布后用同一只读快照对比完整结果，并用 EXPLAIN (ANALYZE, BUFFERS) 复核实际读取和耗时。无需回填或重算。
