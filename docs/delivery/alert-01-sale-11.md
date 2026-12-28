# ALERT-01 · SALE-11 候选、日志行覆盖与人工填写判定

工作树 C:/Users/herring/orca/workspaces/SZZSBJ/alert-01-20261225，分支 codex/alert-01-20261225，基线 4bf00e0358c25d57eeae8caf9860d1d631d54202。开始时 git status --short 为空。

依据 D:/projects/SZZSBJ/docs/delivery/ 下 alert-scripts-handoff-20261225.md §3 白名单，仅复制缺失包入口 backend/app/modules/alert_scripts/__init__.py，源与目标相对路径相同，SHA256 均为 09A6D303348E20DC3D95D5CECA213B6FF3530BEF9455523065AF733DDE4794C3。没有复制第一批任务、发送器、环境配置、迁移或其他工作区修改。

## 后端模块设计方案

2026-12-26 按架构师转达的负责人事项 13 事件 e451，追加只读判定和隔离测试。接续时仍为上述基线，已有模块目录、包入口、两个 SALE-11 文件、专测、本文档六项变动。本轮只修改 sale_11.py、sale_11_repository.py、test_sale_11.py 和本文档。未接入 ALERT-06。

### API Route / Pydantic Schema
无 HTTP 入口。页面、接口及需 PRP 的后续工作暂挂。

### Service
sale_11.candidate_preview(listings, logs) 只计算行覆盖。当前 Listing 的 product_grade 为 D，WFS 可售量为有限正数，排除归档、测品、清货、断货。生命周期为空时不额外排除。同键冲突时排除优先。无评估快照回退。

matches 以 (source_account_ref, store_id, item_id) 原值精确关联，保留空结果。covered 为有行候选数，分母为 len(matches)，days 按候选去重日期。人工 id、系统 legacy_id 各自去重，同来源同 ID 不同内容（按所选字段）整组剔除。diagnostics 统计缺键、重复、冲突和候选外日志。ambiguous_mskus 列出同账号店铺一个 MSKU 对应多个商品的情况，含非候选冲突项。multiple_listing_mskus 和 msku_mismatches 分别列出一商品多码及日志与当前码不符。MSKU 不参与匹配。

新增 sale_11.decide_fills，复用同一候选池。notify_at 必须带时区。先取北京时间 Asia/Shanghai 的通知日，向前 4 个自然日的零时为起点，通知时刻为终点。两端转 UTC 后闭区间比较。例，2026-12-26 北京时间 00:30 对应 UTC 窗口 [2026-12-21 16:00, 2026-12-25 16:30]。不按日志业务日、固定 120 小时或连续五个填报日计算。

| 结果 | 判定 |
|---|---|
| excluded | 同三键至少一条独立确证的人工非空首次填写在窗口内。无需 submitted，不判断动作质量，“今日无运营”也算。 |
| pending | 可能关联的缺键记录、同来源同 ID 冲突、未知来源、首次填写时间缺失或无时区、查询失败或不完整。缺键仅影响其余已知键相符的候选。独立确证优先。 |
| eligible | 确认来源完整，且无窗口内填写、无待核证据。仅返回候选键。 |

确证首版空白和纯系统事件不计。多版空白或历史丢失无法证明原文为空，按待核处理。Fill.first_filled_at 只接受有依据的首次非空保存时间。手工与历史人工均适用，测试中的历史确证时间为合成证据。

### Repository
sale_11_repository.load_preview(conn, start, end) 由调用者提供已获授权的 SQLAlchemy 只读连接及闭区间日期。全量读 mart_listing_management_current，以三键 EXISTS 检查 listing_archive_states，按 log_date 和 event_date 读取 ops_manual_operation_logs 与 ops_system_operation_events。含草稿及历史行，不取正文。查询失败向上传递。日期范围应控制在验收所需窗口，两个查询的一致性由调用者事务保证。

新增 sale_11_repository.load_fill_decision(conn, notify_at, sources_complete=False)。原日期预览不能作为填写判定输入。新查询直接读取 ops_manual_operation_logs 全部人工记录，不按日期预筛，不查系统事件。SQL 仅返回三键、id、source_kind、revision、created_at、updated_at 和去空白后的 has_content 布尔值，正文不离库。

| 证据 | 可确认范围 |
|---|---|
| backend/alembic/versions/20261019_0046_operation_logs.py 第 49–85 行，backend/app/modules/operation_logs/service.py 第 444–481 行 | 新人工插入时正文与 revision=1 同时保存。仅首版非空且 created_at 与 updated_at 一致时，以带时区的数据库创建时间作为首次保存证据。两列默认 now()，代表数据库事务时间，无法证明客户端键入或提交落盘时刻。 |
| service.py 第 472–481 行 | 编辑会覆盖正文并递增 revision。空草稿后补填或多次编辑缺首次非空时间，当前非空则待核。不能用末次编辑时间推断。 |
| service.py 第 140–166 行及迁移 0046 | legacy 的 created_at 为导入时间，source_updated_at 为无时区的源更新时间，log_date 仅为日期。当前库中的非空历史人工无法证明首次填写时间，保留待核。 |

调用方须保证授权全范围、一致读快照，以及人工和历史来源完整覆盖至通知时刻。仅具备这些证据时才传 sources_complete=True，默认不产生零条候选。行数校验、人工主键查重和零行占位只能发现部分读取异常，不能证明上游同步完整。查询异常看 query_issue，即使 Listing 查询失败导致没有可枚举的键，也不能按正常零条处理。全表扫描成本、来源完整性、实际时间精度及事务边界均待实库授权验证。

### Model / Migration、Integration、Celery Task
均无。未增加动作质量判断、告警状态、调度或发送。

### 权限与操作日志
仅内部授权全范围预览，不对用户开放。无写入或权限变更。回滚移除本切片与目录条目，共用包入口若已被其他任务采用则保留。

### 测试方案
backend 下用 Python 3.13.18 隔离环境运行以下命令。Ruff 通过，pytest 59 项通过，含原 49 项与本轮 10 项。

~~~powershell
.venv/Scripts/ruff.exe check app/modules/alert_scripts tests/modules/alert_scripts
.venv/Scripts/ruff.exe format --check app/modules/alert_scripts tests/modules/alert_scripts
.venv/Scripts/python.exe -m pytest --noconftest --disable-plugin-autoload -q tests/modules/alert_scripts
~~~

复验首尾及前后 1 微秒、通知后、跨账号店铺商品、MSKU 差异、草稿补填、历史与系统、缺键冲突、查询失败、截断、零行和无完整性证明。仅模拟连接与合成样例。SQLAlchemy 2.0.52 PostgreSQL 方言离线编译通过，SQL 去空白参数与 Python isspace 全字符集比对一致。尚未在 PostgreSQL 执行，交接历史数量不作为验收断言。

### P1 草稿清空与 P3 Listing 缺失复验

按 operation_logs/service.py 第 444–481 行的写入规则模拟同一 ID 的插入和覆盖，sources_complete=True。首版在窗口起点非空，通知前 1 微秒改为空格，revision 从 1 递增到 2。修前由 excluded 变为 eligible 且 query_issue 为空。修后由 excluded 变为 pending，原因 blank_history_unknown。此时查询本身成功，须检查逐键 pending。现有表只留末版，无法从空白新版本还原首版正文。若独立确证窗口内首次填写，仍排除。

仓储保留 revision、created_at、updated_at。仅原生人工首版、带时区且创建更新时间一致的空白快照可直接忽略。同一时刻多版仍待核，同一 ID 不同版本冲突按 conflicting_id 处理。原先空白单测同时带有确证填写时间，已改为首版空白且无填写时间，另测确证后清空。

原 Listing 全丢时 query_issue 为空。新 SQL 以单行左连接和 count(l.present) 返回真零占位，真零时 total_rows=0 且 present 为空，整个结果流丢失时返回 incomplete_listings。仅验证结果流，不能证明上游已同步完整。

在上方 pytest 命令末尾追加 `-k "fill_clear or fill_blank_without or fill_first_blank or fill_version_conflict or fill_listing_missing"`，10 项通过。四条查询使用 SQLAlchemy PostgreSQL 方言离线编译通过。未执行真实日志写入、实库 SQL 或通知。

### P3 重复计数复验

在 pytest 命令末尾追加 `-k conflict_permutations --tb=short` 可单跑两组回归。两件商品均为候选，人工日志同 ID 的 A、A、B 全排列，第二组另加同 ID 系统日志 A。修复前两组均在重复数断言失败，分别有 2/6、8/24 个排列漏计。原逻辑仅与首行比较，现额外记录冲突组内出现过的其他完整 Log 值，各值从第二次出现起计重复。

修复后 6 个排列均为重复 1、冲突 1、覆盖 0。跨来源 24 个排列均为重复 1、冲突 1、覆盖 1。复验时同时检查人工冲突组全部隔离，仅保留系统 A 的一行及一个日志日，B 无匹配。候选筛选和查询未调整。
