# Listing 管理 · 跨店跟卖 v1

五个接口均位于 `/api/listings/cross-sell/`，沿用标准 envelope。要求持久化身份、Listing 页面查看和 `action:products:listing-management:cross-sell`。以服务端账号、店铺权限和经审查的店铺映射为准。无权限返回 403，输入格式错误 422，身份冲突、选项过期或任务不可重试返回 409。只读范围同时约束原店和目标店。

| 方法和路径 | 输入 | 返回 data |
|---|---|---|
| POST preview | ids 为同账号的 MART 行 UUID 数组，上限 200 | 店铺数组 id、code、name、skip（跳过的行 UUID） |
| POST submit | batch_id UUID，confirmed 必须为 true，targets 为 1–50 个店铺 ID，lines 最多 200 行，组合上限 1000 | batch_id 和 queued（新入队数，非上架成功数） |
| GET records | page 从 1 起，每页 30 条，可选 keyword、store、actor、day（台北日期）、status | total、items、counts、stores、actors，按提交时间倒序 |
| POST recheck/{job_id} | 路径参数为任务 UUID，仅限本人或有范围的业务超管核实 review | queued，重复申请或无权处置返回 409 |
| POST retry | confirmed 必须为 true，ids 为可重试的任务 UUID 数组，最多 200 | queued |

lines 每行传 listing_id、source_id、sku、item_id、msku、price（正 USD，分位为 9，分店价同样校验）、quantity（商品净含量件数，非库存）、destinations（本次确认可提交的目标店 ID 到编码映射）、overrides（可选，目标店 ID 到独立售价）。提交时核对标识，预览已排除的组合不得自动增加。请求未取得确认先查记录。
记录含 id、batch_id、actor_name、source_code、target_code、item_id、sku、msku、price、quantity、status、phase、reason、feed_id、history、created_at、retryable 和 can_check。时间为带时区时间；phase 为 match 或 convert。状态 running 处理中，success 已回读，skipped 已跳过，released 跟卖未成立，failed 保留原操作，review 待核实，checking 核实中。history 保存阶段、时间、回执及安全摘要，不返回网关凭据或原始请求。

重试有回执的任务只续查。无回执且已明确可重试时，重新读取原店的标题、品牌、图片和包装资料，核对原账号、双店、商品、GTIN 和来源 MSKU 后保存变更历史。目标 MSKU、定价、件数和处理阶段保持不变。

核实接口不接受手填结论或替换 Feed ID。仅安排原阶段只读核实。运行中筛选含 review 和 checking，失败筛选含 released。counts 在账号、店铺、提交人、关键词、日期过滤后按状态分组，不受分页影响。核实不会放开普通重试权限。证据冲突仍返回待核实，确认跟卖已落地可继续原授权的 WFS 步骤。
