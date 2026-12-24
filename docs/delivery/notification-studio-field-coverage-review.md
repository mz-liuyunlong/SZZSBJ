# 通知规则字段覆盖质量评审

| 项 | 值 |
|---|---|
| 文档编号 | NSC-FC-REV-001 |
| 任务 | t5 — 通知规则字段覆盖：质量评审（round 1） |
| 团队 | notification-studio-field-coverage |
| 作者 | reviewer（质量评审） |
| 日期 | 2026-12-24 |
| 评审对象 | t3 实现（`docs/delivery/notification-studio-field-coverage-implementation.md`，NSC-FC-IMPL-001）+ t4 独立验证（`docs/delivery/notification-studio-field-coverage-verification.md`，NSC-FC-VER-001） |
| 对照基线 | t1 需求规格 `docs/delivery/notification-studio-field-coverage-requirements.md`（NSC-FC-REQ-001，107031 bytes，SHA256 `7C4F549457CD2103C14440F4AB661743C0E93D4A56363583C5185ABB4FF5729B`） |
| 评审结论 | **PASS（verdict=pass）** — t1 的 R-01~R-15 全部满足，AC-01~AC-14 全部 PASS；无 blocker / high findings |

## 0. 结论摘要

- **verdict = pass**：t1 §4.1 的 R-01~R-15 逐条满足（§3），§4.2 的 AC-01~AC-14 逐条 PASS（§4）；无 blocker / high 严重度问题。
- 本轮由 reviewer 独立复跑：backend `test_studio.py` **13 passed, 2 skipped**（exit 0）；ruff check / format 通过；
  frontend `NotificationStudio.test.tsx` **4 passed (4)**（exit 0）；`npm run build` exit 0。
- 本轮独立静态核对：`DATA` 56 → 124，逐页 `[15, 9, 16, 30, 24, 4, 10, 16]`；从 t1 §3.1 台账解析的 68 个应新增键
  与 DATA 实际新增集合逐页完全一致（缺 0 / 多 0）；旧 56 键的顺序与 metadata 全等；`warehouse_inventory_alert`
  与 `products_listing_management` 同键同 metadata（16=16）；WFS 4 字段未动。
- **findings**：blocker 0 / high 0 / medium 0 / low 3（F-01~F-03，均为非阻断观察或未验证项提示，见 §5）。
  其中 F-01 是 t1 文本自身矛盾（M-INV-10 `review_count`「建议运算符 小于」vs R-04/R-08），t3 按 R-04/R-08
  兼容性优先保留「大于」——**判符合，不因此项判 needs_revision**。
- 范围合规：本评审只新增本文件 `docs/delivery/notification-studio-field-coverage-review.md`，
  **未修改任何实现文件**（`backend/`、`frontend/`、`old-system/` 均未触碰，也未改其它文档）。

## 1. 评审范围、输入与方法

### 1.1 输入

- t1 需求规格全文（769 行）：§1 根因、§2 覆盖矩阵、§3.1 的 68 条台账、§4.1 的 R-01~R-15、§4.2 的 AC-01~AC-14、§5 白名单。
- t3 实现报告（128 行）及 `git diff` 实际改动：`studio_sources.py`、`test_studio.py`、`NotificationStudio.tsx`、
  `NotificationStudio.test.tsx`、三份文档。
- t4 独立验证报告（229 行）。
- 实际代码：`backend/app/modules/notification_rules/studio_sources.py`（440 行）、`backend/tests/modules/notification_rules/test_studio.py`、
  `frontend/src/pages/settings/NotificationStudio.tsx`、`frontend/src/pages/settings/NotificationStudio.test.tsx`。

### 1.2 方法

1. **不照抄自述**：对 t3/t4 的数字逐项用本轮自己执行的命令、自己写的只读脚本复核（见 §1.3、§2）。
2. **对照 git HEAD（232f970c）**：把 `git show HEAD:…/studio_sources.py` 载入内存与当前 `DATA` 对比旧 56 键顺序与
   `model_dump`；与 t1 §3.1 台账逐键对比新增集合与 metadata。
3. **边界归因**：以 mtime（t3 产物 00:35:25–00:38:39）与内容确认 t3 改动集合，并与 §5.1 白名单比对；
   `git status --short -- old-system backend/alembic .env*` 为空。
4. 只读：本轮未改任何实现文件；只新增本评审文档。

### 1.3 本轮 reviewer 独立复跑（亲自执行，非引用他方输出）

| # | 命令（工作目录 `<repo-root>`） | exit | 实际输出摘要 | 判定 |
|---|---|---:|---|---|
| 1 | `cd backend && .venv\Scripts\python.exe -m pytest tests/modules/notification_rules/test_studio.py -q -p no:cacheprovider` | 0 | `.ss............ [100%]` / **`13 passed, 2 skipped in 1.00s`** | PASS |
| 2 | `cd backend && .venv\Scripts\python.exe -m ruff check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `All checks passed!` | PASS |
| 3 | `cd backend && .venv\Scripts\python.exe -m ruff format --check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `14 files already formatted` | PASS |
| 4 | `cd frontend && cmd /c "npx.cmd vitest run src/pages/settings/NotificationStudio.test.tsx"` | 0 | `Test Files 1 passed (1)` / **`Tests 4 passed (4)`**（4 个用例逐条 ✓，4.75s） | PASS |
| 5 | `cd frontend && cmd /c "npm.cmd run build"` | 0 | `tsc -b && vite build`，`✓ built in 1.36s`，仅既有 chunk 体积 warning | PASS |

> 备注：直接经 PowerShell 调 `npx.cmd vitest` 时 PowerShell 会把 jsdom `getComputedStyle()` 的 stderr 噪声当作
> NativeCommandError（报告 4 passed 但 exit code 变 1）；改用 `cmd /c` 捕获真实退出码为 0。与 t4 §2 一致。
> 复跑结果与 t3 报告、t4 §2 的数字一致（13/2、4/4、build exit0、ruff 通过）。

### 1.4 本轮 reviewer 独立静态核对（自写只读脚本）

- 从 `git show HEAD:…studio_sources.py` 载入旧模块：旧 `DATA` 计数 `[8,8,8,7,8,4,7,6]`=56；
  `list(old.DATA)==list(cur.DATA)`（8 个 key 同序）；8 页旧键前缀全部 True；removed=0；旧字段 `model_dump` 变化 0 条。
- 当前 `DATA` 计数：`[15,9,16,30,24,4,10,16]`=124；`list(DATA)==list(QUERIES)`、`len(DATA)==8` 为 True。
- 从 t1 §3.1 解析台账（60 行表 + §3.1.8 散文 8 个 M-INV-01…08 键）=68：逐页
  `{'pmc_purchase_board':7,'data_center_task_center':1,'products_listing_management':8,'sales_daily_sales':23,'sales_order_profit':16,'products_product_management':3,'warehouse_inventory_alert':10}`；
  与 DATA 实际新增集合逐页比较，`missing=[]`、`extra=[]`。
- 68 条 metadata 逐项比对 `(label, unit, sample, initial, op)`：**67/68 完全一致**；唯一差异
  `warehouse_inventory_alert.review_count` 的 `op`（t1 表写「小于」、实际「大于」）→ F-01。
- 同页 `label` 重复：8 页均 0；`set(DATA[INVENTORY])==set(DATA[LISTING])` 为 True，`average_rating.label=平均评分`、
  `review_count.label=评论数`。
- 8 页 `QUERIES`：每个 DATA 键都能在对应 SQL 文本中找到（无缺）；无 `select *`；JOIN 计数与 HEAD 相同
  （仅 `products_product_management` 1→1，其余 0）；派生式文本与 t1 §3.1 一致（抽查 `round(progress_ratio*100) AS progress_percent`、
  `round(return_rate_30d*100,2) AS return_rate_30d`、`round(ad_ratio*100,2) AS ad_ratio`、`round(gross_margin*100,2) AS gross_margin`、
  `round(roi*100,2) AS roi`、`sales_amount - gross_profit_amount AS total_cost_amount`、
  `gross_profit_amount / nullif(order_count,0) AS average_profit_per_order`）。
- 归因：t3 产物文件 8 个（mtime 00:35:25–00:38:39）⊆ §5.1 白名单；5 个 12-21/12-23 的未提交改动（`.gitignore`、
  `backend/app/main.py`、`docs/business-rules/navigation-spec.md`、`frontend/src/config/navigation.ts`、
  `frontend/src/layouts/components/secondaryMenuItems.test.tsx`）早于 t3，不属 t3；t4 只新增 verification 文档（00:44:38）。

## 2. 独立核对证据

### 2.1 逐页字段覆盖（对 t1 §2.9「本轮后可选数」）

| 页面 key | t1 本轮后可选 | `len(DATA[k])` 实测 | t1 本轮补 | 实际新增 | 一致 |
|---|---:|---:|---:|---:|:---:|
| pmc_purchase_board | 15 | 15 | 7 | 7 | ✓ |
| data_center_task_center | 9 | 9 | 1 | 1 | ✓ |
| products_listing_management | 16 | 16 | 8 | 8 | ✓ |
| sales_daily_sales | 30 | 30 | 23 | 23 | ✓ |
| sales_order_profit | 24 | 24 | 16 | 16 | ✓ |
| warehouse_wfs_fee_alert | 4 | 4 | 0 | 0 | ✓ |
| products_product_management | 10 | 10 | 3 | 3 | ✓ |
| warehouse_inventory_alert | 16 | 16 | 10 | 10 | ✓ |
| **合计** | **124** | **124** | **68** | **68** | ✓ |

### 2.2 兼容性（旧 56 字段）

- 旧计数 56 → 当前 124；`list(old.DATA)==list(cur.DATA)` 8 个 key 同序；8 页旧键前缀 `cur[:old_len]==old` 全部 True；
  `removed=0`；旧字段 `model_dump` 变化 0 条（label/unit/sample/initial/op/choices 全等）。
- 新键全部追加在原 dict 之后 → `draft()` 的 `fields(key).slice(0,2)` 默认两条条件不变（旧前缀顺序保持即证）。
- `set(DATA)==set(QUERIES)`、`len(DATA)==8`；`warehouse_inventory_alert` 与 `products_listing_management` 16=16 全等。

### 2.3 前端改动

- `git diff -- frontend/src/pages/settings/NotificationStudio.tsx` 只有新增 2 行：在 `aria-label="条件字段"`（1353）之后
  `showSearch`（1354）、`optionFilterProp="label"`（1355）。`fields = (key) => Object.keys(data.pages[key])`（413）未改；
  `sources/defs`、消息展示字段既有 `showSearch`（1574-1575）、插入变量（1606）未改。`NotificationStudio.test.tsx` 4 用例通过。
- 后端 `evaluate`、`OPS`、`Condition.value` 相对 HEAD 无 diff（未扩类型/运算符）；`studio_api.py`、`studio_runtime.py` 无 diff。

### 2.4 文档与边界

- `docs/api/notification-studio.md`（+6/-2）、`docs/data-sources/decisions/notification-studio.md`（+5/-1，含 2026-12-24 条与
  第 6 行「待重审」）、`frontend/public/help/notification-studio.html`（+1/-1，含「条件字段可下拉搜索」）、
  `docs/delivery/notification-studio-field-coverage-implementation.md`（新）均已见字段覆盖说明；实现报告含 AGENTS §17
  各节与 §2.9 前/后计数。
- `git status --short -- old-system backend/alembic .env*` 空；无 alembic 新文件、无 .env、无新表/接口/权限。
- t3 白名单内改动共 8 个文件（`studio_sources.py` 00:38:13、`test_studio.py` 00:38:15、`NotificationStudio.tsx` 00:35:25、
  `NotificationStudio.test.tsx` 00:36:31、`docs/api/notification-studio.md` 00:36:49、
  `docs/data-sources/decisions/notification-studio.md` 00:36:53、`frontend/public/help/notification-studio.html` 00:36:55、
  `docs/delivery/notification-studio-field-coverage-implementation.md` 00:38:39）。

### 2.5 t4 独立验证报告的评审

- t4 报告含 §2 实际命令输出摘要（exit/结果）、§3 逐页覆盖对照、§4 逐条 AC 独立结果（27 条期望断言 0 失败）、
  §5 R-01~R-15 判定表、§6 未验证项与风险。**有逐条证据与结论**，结构满足独立验证要求。
- 其关键数字（13/2、4/4、build exit0、124、68、[15,9,16,30,24,4,10,16]）与本轮 reviewer 独立复跑一致；
  §6.1 两处非阻断观察（review_count op、`initial` 类型放宽）与 §6.2 未验证项（2 个 PG 用例 skipped、无真实 HTTP）
  也在本评审确认属实。t4 只写自己的 verification 文档，未改实现文件（mtime 00:44:38，其它文件未变）。
- 未发现 t4 验证方法或结论有错误；其「PASS、无 FAIL、无阻断项」的结论本评审同意。

## 3. 逐条 R-01…R-15 评审（对照 t1 §4.1）

| 编号 | 判定 | 评审证据（本轮独立复跑 / 静态核对） |
|---|:---:|---|
| R-01 | PASS | 计数逐页 15/9/16/30/24/4/10/16=124；从 §3.1 台账解析的 68 键与 DATA 新增集合逐页完全一致（缺0/多0）；无 §3.1 以外新增；旧 56 metadata 不变（§2.1、§1.4）。 |
| R-02 | PASS | 8 页 QUERIES 每个新增键的投影别名俱在（无缺）；无 `select *`；JOIN 数与 HEAD 同（无新表/新 join）；派生式与 §3.1 一致（§1.4 抽查列）。 |
| R-03 | PASS | 68 条 metadata `(label,unit,sample,initial,op)` 67/68 一致；唯一差异为 F-01（按 R-04/R-08 判符合）；choices 抽查（lifecycle 9、product_grade、cost_status、buybox_status、is_hijacked、trigger_type）一致；同页 label 重复 0。 |
| R-04 | PASS | 旧 56 键顺序/metadata 全等（changed 0）；新键追加在旧前缀之后；`list(DATA)==list(QUERIES)`、`len(DATA)==8`；默认草稿 `fields(key).slice(0,2)` 依赖的旧前缀保持。 |
| R-05 | PASS | `test_field_coverage_validation_and_render`：新字段/新枚举/messageFields 新键/正文新 label 被接受；`not_a_field`→`invalid page field`、非法 choices、numeric 用枚举 op、未知 messageField、未知 body 变量均 ValueError。 |
| R-06 | PASS | `test_field_coverage_evaluate_examples` 覆盖 AC-01~AC-12 / AC-13 回归（逐条 True/False/None），t4 §4 自写脚本 27/27；`{}`→None、bool/None→None 不 KeyError。 |
| R-07 | PASS | `render` 输出带 unit 与枚举显示值（例：`示例记录 · 划线价：12USD\n12USD Listing管理`）；`messageFields=["strike_price_amount"]`、`body="{划线价} {页面}"` 通过；缺值「暂无数据」。 |
| R-08 | PASS | `set(DATA[INVENTORY])==set(DATA[LISTING])` 16=16 且元数据全等（含 `average_rating` 平均评分、`review_count` 评论数）；copy 时点缺陷已修（`DATA[INVENTORY]` 在 LISTING 完整字典之后复制，studio_sources.py:313-314）。 |
| R-09 | PASS | 前端 diff 只在条件字段 Select 加 `showSearch`（1354）与 `optionFilterProp="label"`（1355），`aria-label="条件字段"`（1353）保留；fields(k)（413）来源未改；vitest 4/4。 |
| R-10 | PASS | `test_studio.py` 15 个 test 函数 -> 13 passed / 2 skipped（基线 7 passed/2 skipped + 6 新用例）；`NotificationStudio.test.tsx` 4 passed；既有断言未改（唯一删除行是 test_studio_pg 手写 DDL 扩列）。 |
| R-11 | PASS | api/decision/help/implementation 四份文档 diff 已见字段覆盖、搜索提示、新日期条及报告（§2.4）。 |
| R-12 | PASS | decision 第 6 行 WFS 句已标「待重审」并新增 2026-12-24 条；DATA[warehouse_wfs_fee_alert] 4 字段与 HEAD 逐字段 `model_dump` 全等、新增 0。 |
| R-13 | PASS | 按 mtime 归因 t3 的 8 个文件 ⊆ §5.1 白名单；`git status old-system backend/alembic .env*` 空；studio_api.py / studio_runtime.py / notificationStudio.ts / navigation.ts 无 t3 diff。 |
| R-14 | PASS | 未改 `Condition.value`/`OPS`/`evaluate` 分类（对 HEAD 无 diff）；新增键集合 == §3.1 台账，无人为塞入 §3.2 列/无来源字段；唯一类型注解改动 `Parameter.initial: int→int\|float` 为必要适配（F-02）。 |
| R-15 | PASS | 实现报告含 Done/Files changed/Commands run/Tests run/Context / docs checked/Risk check/Acceptance checklist/Next step 与 §2.9 前/后计数；来源列保留在 §3.1。 |

**R 汇总：15/15 PASS，0 FAIL。**

## 4. 逐条 AC-01…AC-14 评审（对照 t1 §4.2）

| AC | 页面 / 字段 | 条件 | 独立结果 |
|---|---|---|---:|
| AC-01 | pmc_purchase_board / purchase_cycle_days | 大于 / 7 | PASS（8→True，3→False，{}→None） |
| AC-02 | pmc_purchase_board / sku_cycle_unstable | 属于 / ["是"] | PASS（true→True，false→False） |
| AC-03 | pmc_purchase_board / progress_percent | 小于 / 50 | PASS（40→True，60→False） |
| AC-04 | data_center_task_center / trigger_type | 属于 / ["自动"] | PASS（schedule→True，manual→False） |
| AC-05 | products_listing_management / sale_price_amount | 小于 / 15 | PASS（12→True，20→False） |
| AC-06 | products_listing_management / lifecycle_status | 属于 / ["稳定期"] | PASS（稳定期→True，测品期→False） |
| AC-07 | sales_daily_sales / ad_spend_amount | 大于 / 100 | PASS（150→True，20→False） |
| AC-08 | sales_daily_sales / return_rate_30d | 大于 / 20 | PASS（25→True，5→False） |
| AC-09 | sales_order_profit / gross_margin | 小于 / 10 | PASS（5→True，15→False） |
| AC-10 | sales_order_profit / cost_status | 属于 / ["待补齐"] | PASS（missing→True，complete→False） |
| AC-11 | products_product_management / daily_storage_fee_per_unit_usd | 大于 / 1 | PASS（2→True，0.5→False） |
| AC-12 | warehouse_inventory_alert / average_rating | 小于 / 4 | PASS（3→True，4.5→False） |
| AC-13 | warehouse_wfs_fee_alert / status（既有基线） | 属于 / ["差异"] | PASS（diff→True，ok→False） |
| AC-14 | 任意页 / not_a_field | — | PASS（`ValueError: invalid page field`） |

**AC 汇总：14/14 PASS，0 FAIL。** 依据：t4 §4 自写脚本 27 条断言 0 失败（本轮确认其数字与复跑一致）；
t3 的 `test_field_coverage_evaluate_examples` 逐条覆盖 AC-01~AC-13，AC-14 由 `test_field_coverage_validation_and_render`
的 `pytest.raises(ValueError)` 覆盖。

## 5. 结构化 findings（全部 low，非阻断）

```json
[
  {
    "id": "F-01",
    "severity": "low",
    "problem": "t1 §3.1 M-INV-10 review_count 的「建议运算符 小于」与 R-04（既有 56 字段 metadata 不变）/ R-08（INVENTORY 与 LISTING 同键同 metadata）自相矛盾；既有 LISTING 的 review_count 默认 op=大于。t3 保留 op=大于 并在 implementation.md:57 说明。",
    "requiredFix": "无需改 t3 代码：按 R-04/R-08 兼容性优先判符合。建议下一轮修订 t1 §3.1 M-INV-10 的建议运算符为「大于」。",
    "file": "docs/delivery/notification-studio-field-coverage-requirements.md",
    "line": 581
  },
  {
    "id": "F-02",
    "severity": "low",
    "problem": "Parameter.initial 类型注释由 int 放宽为 int | float（studio_sources.py:20），严格读 t1 §5.1「无其它行为」是超出字面的改动。t1 §3.1 的 M-DAY-19 / M-PRD-02 初值为 0.4，原 int 的 strict 模型无法承载。",
    "requiredFix": "无需改实现：属必要适配（既有 56 条全为 int，model_dump 未变，无行为变化）；建议后续需求文本注明该类型放宽。",
    "file": "backend/app/modules/notification_rules/studio_sources.py",
    "line": 20
  },
  {
    "id": "F-03",
    "severity": "low",
    "problem": "2 个 PostgreSQL 用例（test_studio_pg、test_actual_model_projections_and_empty_rollback）因无 APP_ENV=test + TEST_DATABASE_URL 而 skipped；新增 QUERIES 的 SELECT 未在真实 Postgres 执行，只做了静态核对。",
    "requiredFix": "保持「未验证项」标注；在具备 PG 测试环境时复跑这 2 个用例。本轮不因此阻断。",
    "file": "docs/delivery/notification-studio-field-coverage-verification.md",
    "line": 204
  }
]
```

补充的非问题观察（不列入 findings）：

- `enum_ci` 给 `buybox_status.choices` 追加小写 raw key（如 `lost`）——对应 t1「原值大小写不敏感」的口径，属合理适配；`choices.values()` 仍全是页面显示值。
- 工作区有 5 个早于 t3 的未提交改动（12-21/12-23），不能把全局 `git diff --name-only` 当作 t3 改动；已按 mtime/内容归因（§1.4），集成时勿混入。
- t4 的验证无独立日志文件、为报告内摘要；本轮已重新执行命令确认其数字一致。

## 6. 未验证 / 残余风险（不改变 verdict）

- **PostgreSQL 未实测**：2 个 PG 用例 skipped（同 t4 §6.2）；新增 SQL 的列名/类型/函数只做静态核对。
  可缓解的证据：rounded 列在模型里为 `Numeric(18,6)`（`data_pages/models.py:704,710,752,753,827,828`），
  `round(numeric,int)` 成立；PMC 新列为 Integer/Numeric/Boolean（`pmc_purchase/gate3_models.py:281,289-297`）。
- **无真实 HTTP 接口回放、无浏览器 E2E**（本轮未要求）；`GET pages=DATA`（studio_api.py:188-189）未改只读确认。
- 未逐条复核 t1 §3.2 的「不纳入」理由；未做全量仓库测试（整目录有既有的 Windows fcntl collection error，与 t3 无关，t4 已记）。
- 以上均为 t4 §6 已披露的未验证项，非缺陷，不作为 needs_revision 理由。

## 7. 本次评审的验收与合规

- [x] 评审文档 `docs/delivery/notification-studio-field-coverage-review.md` 已写，含逐条 R/AC 证据与结论（§3/§4）与 verdict（§0）。
- [x] 未修改实现文件：`git status` 相对评审前无新增变化；只新增本评审文档。
- [x] 未越界：未改 `backend/`、`frontend/`、`old-system/`，未改其它交付文档，未改团队状态文件（只读诊断/用 agent_teams_* 工具）。
- [x] `agent_teams_update_task(t5, verdict="pass")` 提交（attempt_id 见任务）。

**最终结论：verdict = pass。**
