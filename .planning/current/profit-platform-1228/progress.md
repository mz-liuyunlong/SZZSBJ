新工作树基于 f88c6e92，接续上批 30 个相关文件。隔离 PG 版本 20261226_0157_base_data_capture。
上批基线通过 pytest 173、Vitest 32、Playwright 4，仅使用隔离库，未连接生产。
负责人确认站外推广费直接取领星，无手工录入表；样品费占位。完成费用快照、分类与列表，打包费只扣可核实独立额，弃置货本保留待核。pytest 177、Vitest 32、Playwright 4、tsc、ESLint、Ruff、git diff --check 通过。隔离数据库已停止。未执行生产操作。
补充弃置货本核对说明，区分店铺账期告警、资料不足和未计入。未改计费，未重启报表排查。页面 Vitest 32、Playwright 4、ESLint、tsc -b 通过，使用模拟数据。
核对已入账税费、利润分项、汇率舍入、广告差额和帮助。pytest 206、Vitest 33、独立标签页 20、Playwright 5 通过。未接入的新账单类型列入草案，详见 docs/delivery/finance-profit-platform-1228/CODEX_HANDOFF.md。
补充验证。WFS 核对入口要求页面权限及 field:finance:wfs-fees:amount，缺字段权限时不请求账期。Playwright 验证目标页实际 lines 请求的 store_id 和 report_key、返回账期列表按钮。另在隔离前端副本组合本分支与 20 标签改动，预置 20 个路径后点击 WFS 明细，确认保留首页、移除最早业务页、末尾追加并激活 WFS。组合验证两项通过，未合并 Git 分支。
最新口径为只读展示。基线 f88c6e92 的 calc.py、compute.py 已逐文件比对一致。列表通过 display_sources.py 临时校验和组装明细，不写快照、不改动店铺待分配、不增商品行，不用新增费用和收入重算利润。原币利润和原货本沿用旧字段。缺资料或已冻结则新增明细待核实。隔离库中加载原版 service.py 与新版同时查询，整月 35、单期 25，共 60 次，累计 60 次商品行比对，原利润无差异。后端 208、Vitest 32、Playwright 5 通过，Ruff、ESLint、tsc 和 diff 检查通过。Windows 仅模拟 fcntl 导入。未连接生产，未发布。真实数据和请求时读取明细的正式容量未验证。
