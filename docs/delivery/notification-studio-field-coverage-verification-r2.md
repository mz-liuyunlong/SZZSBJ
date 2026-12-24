# 通知规则字段覆盖独立验证报告（round 2 · t6 文档追加后的当前字节复核）

| 项 | 值 |
|---|---|
| 文档编号 | NSC-FC-VER-R2-001 |
| 任务 | t7 — 通知规则字段覆盖：t6 文档追加后的最终字节复核（round 2） |
| 团队 | notification-studio-field-coverage |
| 作者 | verifier（独立验证） |
| 日期 | 2026-12-24 |
| 验证对象 | t6 完成后的当前工作区字节（t7 起点 `verdictStartSnapshot`，8 个 reviewedArtifacts） |
| 前序 | t4 报告 NSC-FC-VER-001（`docs/delivery/notification-studio-field-coverage-verification.md`）基于 t5 时字节；t6 对 3 份文档追加后其内容指纹失效（gate blocked）。**本报告不沿用旧 verdict，对当前字节独立重验并重新出结论** |
| 验证结论 | **PASS（对当前字节）** — 3 条验收标准全部通过，无 FAIL |

## 0. 结论摘要

- **sha 复核**：以 team.json 的 t5 `reviewedArtifacts` 8 项为基线，对当前 8 个文件逐个重算 sha256 →
  **只有 3 份文档变化**（`docs/api/notification-studio.md`、`docs/data-sources/decisions/notification-studio.md`、
  `frontend/public/help/notification-studio.html`），**核心 5 文件 sha 完全不变**（studio_sources.py、test_studio.py、
  NotificationStudio.tsx、NotificationStudio.test.tsx、implementation.md）。t4 与 t5 的 reviewedArtifacts 逐项相同；
  t7 `verdictStartSnapshot` 的 8 项 sha 与当前 8 项逐一相等（复跑后仍相等）。
- **仅追加证明**：把 3 份文档中 t6 新增的句子/段落从当前字节里删去，得到的字节其 sha256 **精确等于 t5
  reviewedArtifacts 的旧 sha**（api b66c…、decision 873b…、help 74af…）→ t6 是纯追加（+705B / +531B / +105B），
  无既有字符被改写、无字段口径改动。
- **追加内容核对**：3 份文档追加均为逐页字段计数与验收指引；8 页「前→后」数字与独立重算的旧/新 `DATA` 计数
  8/8 一致（合计 56→124、新增 68）；引用的文件/verdict 均真实存在；help 的「消息展示字段与插入变量同样能选到
  新增字段」与 `fields(k)=Object.keys(data.pages[k])` 的代码事实一致。**无错述**。
- **复跑**：pytest `13 passed, 2 skipped` exit0；ruff check/format exit0；vitest `4 passed (4)`；npm run build exit0。
- 未验证项沿用并重列于 §5（2 个 PG 用例 skipped、无真实 HTTP/E2E）。本轮只写本报告，未改任何实现文件。

## 1. 文件 sha256 证据（t5 基线 → 当前）

### 1.1 核心 5 文件：sha 不变

| 文件 | t5 reviewedArtifacts sha256 | 当前 sha256 | 相同 | 大小（t5→当前） |
|---|---|---|---:|---:|
| `backend/app/modules/notification_rules/studio_sources.py` | `741af2ed6e37d0b1b592055bc4b9d72a92bc3da1795888384c52283e18f4ff14` | `741af2ed6e37d0b1b592055bc4b9d72a92bc3da1795888384c52283e18f4ff14` | ✓ | 21673→21673 |
| `backend/tests/modules/notification_rules/test_studio.py` | `4032e74b04dbd2dfc4facbf69ed58cba31ede929923593b68e3acbad9c50bbb9` | `4032e74b04dbd2dfc4facbf69ed58cba31ede929923593b68e3acbad9c50bbb9` | ✓ | 43675→43675 |
| `frontend/src/pages/settings/NotificationStudio.tsx` | `9e5ee8edd7b303aa6ace34d1b82a5d5afb884da8c743f952dbad889c28a74dc3` | `9e5ee8edd7b303aa6ace34d1b82a5d5afb884da8c743f952dbad889c28a74dc3` | ✓ | 62791→62791 |
| `frontend/src/pages/settings/NotificationStudio.test.tsx` | `131bde4cb0c2f123d7a0f827bf08e810caf7a891a58259b3987007cbaa271fe9` | `131bde4cb0c2f123d7a0f827bf08e810caf7a891a58259b3987007cbaa271fe9` | ✓ | 4889→4889 |
| `docs/delivery/notification-studio-field-coverage-implementation.md` | `9f382591a84d3d76333b46ac23cbc6f4b389af34e397c89bf4cf1b8129528dea` | `9f382591a84d3d76333b46ac23cbc6f4b389af34e397c89bf4cf1b8129528dea` | ✓ | 13473→13473 |

### 1.2 仅 3 份文档变化（t5 → 当前）

| 文件 | t5 sha256 | 当前（t6 后）sha256 | 大小（t5→当前） | 判定 |
|---|---|---|---:|---|
| `docs/api/notification-studio.md` | `b66c34457fe207b3603c722c689c8d835c3ae6468634d67997983f1b103a4aa9` | `cd6f09ce3434565a72b7a4fdd9407f187d7f74397175f15c43fa5901a2dcdf4b` | 8321→9026（+705） | CHANGED |
| `docs/data-sources/decisions/notification-studio.md` | `873b9e2948bf0d17417f7e96c1aa486e92702c9b6bb0d74aa9d72c628d760462` | `ed09997a3676e4911dd3cb18123f2d46b692999059a916168021f9adfdcf9acb` | 5856→6387（+531） | CHANGED |
| `frontend/public/help/notification-studio.html` | `74af264d2045ef71d4c20272f57e720a1fb355127ed2bbfc709276e17c897307` | `a0ac9efbaf92c59e18d8df75fc12eb581666601e4b98a6b3c00082f6302c851a` | 3251→3356（+105） | CHANGED |

- 8 个 reviewedArtifacts 逐项对比：**3 CHANGED（仅上述 3 文档）+ 5 SAME（核心 5 文件）= 8/8**。
- team.json 的 t4 `reviewedArtifacts` 与 t5 `reviewedArtifacts` 逐项全同（8/8）；t7 `verdictStartSnapshot.artifacts`
  8 项 sha 与当前逐项相等（全部命令跑完后再次重算仍相等）。即基线是 t5 审过的字节，不是 t4 后被改的字节。
- 与 t6 handoff 第 100–106 行的「t5 reviewedArtifacts → t6 后」sha 表逐值重算一致；handoff 的 5 个缩短 sha 前缀也与本表一致。
- mtime：3 份文档 00:50:29–00:50:30，handoff 00:52:18；5 个核心文件仍为 t4 时的时间（00:35–00:38）未再变。
- 在 t4 报告（00:44:38）之后到 t7 前，工作区相关产物改动仅为：t5 review 文档、上述 3 份文档、t6 handoff
  与 team 状态文件（及 inbox），没有其他实现/测试/文档被改。

## 2. 「仅追加说明」的字节级还原证明

对当前字节做精确文本还原，然后比 t5 sha256（全部 byte-level，含 CRLF）：

| 文档 | t6 追加内容（当前字节中的新增句/段） | 还原方法 | 还原后 sha == t5? |
|---|---|---|---:|
| `docs/api/notification-studio.md` | 第 21 行「逐页字段数（本轮前 → 本轮后）：…」整段 + 随后的空行 | 删除该段及空行（共 705 B） | ✓ `b66c3445…a4aa9` |
| `docs/data-sources/decisions/notification-studio.md` | 文末「逐页新增字段数：…」整段（第 23 行）+ 之前的空行 | 删除该空行 + 该段（共 531 B） | ✓ `873b9e29…d760462` |
| `frontend/public/help/notification-studio.html` | 第 7 行内插入的句子「条件字段补齐后，消息展示字段与「插入变量」同样能选到该页面的新增字段。」 | 删除该句（105 B） | ✓ `74af264d…7e897307` |

→ 三份文档的 t6 差异**恰好等于新增文本**，删除后字节 sha 与 t5 基线逐字节一致：**无既有文本被修改/删除，纯追加。
未改字段口径或实现陈述**。

t6 追加原文（逐字）见文档：api 第 21 行、decision 第 23 行、help 第 7 行末句；具体措辞为逐页计数与验收指引，
没有新增字段、没有改任何既有字段说明。

## 3. 追加内容与字段覆盖口径的独立核对（无误述）

| 追加声明（t6 三文档） | 独立核对 | 判定 |
|---|---|---:|
| api：逐页字段数（前→后）pmc 8→15、task 8→9、listing 8→16、daily 7→30、order 8→24、wfs 4→4、product 7→10、inventory 6→16；合计 56→124（新增 68） | 用 git HEAD 的 `DATA` 计数与当前 `DATA` 计数重算：8/8 对完全一致；56→124、差 68 一致；解析正则 8 pairs bad=[] | PASS |
| decision：逐页新增字段数 pmc 7、task 1、listing 8、daily 23、order 16、wfs 0、product 3、inventory 10；DATA 合计 56 → 124 | 用 new−old 计数重算：8/8 一致（bad=[]）；sumdiff=68；合计一致 | PASS |
| 「逐字段台账（键、label、单位、来源列）见《需求规格》§3.1」 | t1 §3.1 表确有「建议字段键 / 中文标签 / 单位 / 数据来源列」列（逐项台账） | PASS |
| 「独立验证 PASS 与质量评审 verdict=pass 见 verification.md 与 review.md；最终交付见 handoff.md」 | 三文件存在（19631 / 20126 / 21649 B）；verification.md 有「总体：PASS。无 FAIL…」、review.md 有「最终结论：verdict = pass」、handoff 存在 | PASS |
| help：「消息展示字段与「插入变量」同样能选到该页面的新增字段」 | `NotificationStudio.tsx:413` `fields(k)=Object.keys(data.pages[k])`；消息展示字段 options 用 `fields(k).map(...)`（:1578）、插入变量由 `fields(k).map(id => ...)`（:790）→ 新 DATA 键自动可选，陈述为真 | PASS |

t6 追加中未发现与 t1 台账/字段计数/既有文档相悖的表述；未改变任何字段名、标签、单位、运算符或数量结论。
未发现通过 t6 文档追加引入的语义夸张（例：未说已接新数据源、未说 WFS 有新增、未把 sample/initial 说成业务阈值）。

## 4. 复跑 t4 原验证命令（t6 后当前字节）

| # | 命令 | exit | 实际输出摘要 |
|---|---:|---|---|
| 1 | `cd backend && .venv\Scripts\python.exe -m pytest tests/modules/notification_rules/test_studio.py -q -p no:cacheprovider` | 0 | `.ss............ [100%]` / **`13 passed, 2 skipped in 1.00s`** |
| 2 | `cd backend && .venv\Scripts\python.exe -m ruff check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `All checks passed!` |
| 3 | `cd backend && .venv\Scripts\python.exe -m ruff format --check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `14 files already formatted` |
| 4 | `cd frontend && cmd /c "npx.cmd vitest run src/pages/settings/NotificationStudio.test.tsx --reporter=verbose"` | 0 | `Test Files 1 passed (1)` / **`Tests 4 passed (4)`**（4 个用例 ✓，Duration 4.65s） |
| 5 | `cd frontend && cmd /c "npm.cmd run build"` | 0 | `tsc -b && vite build`；`11245 modules transformed`；`✓ built in 1.30s`；仅既有 chunk warning |

- 与 t4 复跑一致：13/2 → 13/2，vitest 4/4，build exit0；核心 5 文件 sha 与 t4/t5 相同，因此 t4 §3/§4 的
  覆盖与 AC 证据对当前字节仍成立（本轮未重做 68 键全量比对；sha 不变即同一字节）。
- 本机 `npx.ps1` 被 ExecutionPolicy 阻止，用 `cmd /c npx.cmd ...` / `npm.cmd`（与 t4 一致）；vitest 的 jsdom
  `getComputedStyle` 告警为环境噪声，exit 0。
- 复跑后再次重算 8 个 reviewedArtifacts sha：与 t7 起点快照一致（未因运行测试改动）。
- `pytest -v` SKIPPED 仍为 `test_studio_pg`、`test_actual_model_projections_and_empty_rollback`（同 t4）。

## 5. 未验证项 / 残余风险（对当前字节）

- **2 个 PostgreSQL 用例仍 SKIPPED**：`test_studio_pg`、`test_actual_model_projections_and_empty_rollback`（需
  `APP_ENV=test` + `TEST_DATABASE_URL`）。新增 QUERIES 的 SELECT 未在真 Postgres 执行，仍只有静态核对 →
  残余风险同 t4，不因本轮消失；建议有 PG 环境时复跑。
- **无真实 HTTP 接口回放、无浏览器 E2E**（本轮未要求、未做）。
- 未做全量仓库测试（同 t4：整目录 `pytest tests/modules/notification_rules` 在 Windows 因 `fcntl` 2 个无关
  collection error；t4 曾以排除法得 64 passed/42 skipped，本轮未重复）。
- 未逐字复核 t1 §3.2「不纳入」逐项理由、未重审 t5 评审全文；本轮只复核 t6 文档追加 + sha + t4 原命令。
- t4 的非阻断观察仍成立、不改变 verdict：t1 `review_count` op 文本矛盾（按 R-04/R-08 判符合）、
  `Parameter.initial` 放宽 `int | float` 为必要适配、D-01 WFS 0 新增 / D-02 库存预警同源快照。
- 本报告结论只对上述 8 个 sha 的当前字节有效；若之后再改文件须重新验证。

## 6. 验证判定（对当前字节）

| 验收标准（t7） | 结果 | 证据 |
|---|:---:|---|
| 对比 t5 时 sha 与 t6 后 sha：只有 3 文档变化且为补充说明；核心 5 文件 sha 不变 | **PASS** | §1 表（3 CHANGED / 5 SAME）、§2 删除新增文本可还原 t5 sha |
| 复跑 pytest 13 passed/2 skipped、ruff、vitest 4 passed、npm run build 均 exit 0；t6 文档追加与字段覆盖口径一致、无误述 | **PASS** | §4 逐条 exit0；§3 数字 8/8、引用/PASS 文档与 help 陈述均核 |
| 写本报告：对当前字节给出 PASS/FAIL、文件 sha 证据与未验证项；对 t4 旧 verdict 失效后的现字节重验 | **PASS** | 本文件 NSC-FC-VER-R2-001；§0–§5 |

**对当前字节的最终结论：PASS。无 FAIL，无阻断项。** 本报告是 t4 旧 verdict 内容指纹失效后的当前版本重验，
不沿用旧 verdict；建议 t8 评审按本报告重新绑定。
