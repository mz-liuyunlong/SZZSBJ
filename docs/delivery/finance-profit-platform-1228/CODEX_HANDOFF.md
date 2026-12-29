# 最新展示范围
最新口径为只读展示。基线 f88c6e92 的 calc.py、compute.py 已逐文件比对一致。列表通过 display_sources.py 临时校验和组装明细，不写快照、不改动店铺待分配、不增商品行，不用新增费用和收入重算利润。原币利润和原货本沿用旧字段。缺资料或已冻结则新增明细待核实。隔离库中加载原版 service.py 与新版同时查询，整月 35、单期 25，共 60 次，累计 60 次商品行比对，原利润无差异。后端 208、Vitest 32、Playwright 5 通过，Ruff、ESLint、tsc 和 diff 检查通过。Windows 仅模拟 fcntl 导入。后续已按授权只读核对 11 月各店商品行，两种币种的原结算利润一致。未发布，正式容量未验证。

# 结算利润本地交接

- 主执行为结算利润开发。工作树 D:/projects/SZZSBJ-profit-platform-1228，codex/profit-platform-1228，基线 f88c6e92。包含以前的核对、分类及收入展示批次，勿重复合入。标签轮换在独立 D:/projects/SZZSBJ-tab-fifo-20-1228，codex/tab-fifo-20-1228，基线 880e9c8d。均未提交或发 PR。按项目规则由负责人分开提交前后端和标签页。
- 变更集中在 store_month 的分类、收入、其他平台费用只读查询和 summary，结算利润页组件、表头、测试和帮助。详见同目录上级 finance-profit-platform-1228.md。新增已入账税费分组、两种币种的利润构成、纯利明细、广告差异提示。小额打包费折算保护和归档交易去重。财务口径和回退见 docs/api/finance-settlement-profit.md 及 docs/runbooks/finance-settlement-profit-store-month.md。
- 验证为本地合成数据。隔离 PostgreSQL 迁移到 0157 后，pytest 206 项通过，覆盖订单规则、重算、审核、权限、价格、队列、分摊、税费相抵及历史回退。Windows 以空模块替代 fcntl 导入，未验证 Linux 文件锁。结算及 WFS 导出 Vitest 33 项，标签页独立测试 20 项，Playwright 5 项在专用端口通过。tsc、ESLint、Ruff 和 diff 检查通过。临时测试配置已清理，隔离库已停。未连生产、未重算历史、未上线。
- 保留项。佣金和税费补充见 PRPs/finance-profit-commission-tax-1228.md，仅草案。运费补贴缺字段。退货报告按要求暂停，弃置货本不扣，普通库存弃置操作费保留，退货中心弃置费沿用核账排除。打包费仅有独立依据才展示，不新增扣款，真实单据覆盖未知。公司分摊按零，样品费占位。WFS 跳到店铺账期，其余来源跳页面。生产容量、实际财务验收和两分支合并验收未执行。
- 佣金和税费入账调整已取消。禁止自行恢复退货报告任务。回退时先移除可选查询参数并恢复原页面，再回退新增投影，保留历史快照。标签页可独立回退。
补充验证。WFS 核对入口要求页面权限及 field:finance:wfs-fees:amount，缺字段权限时不请求账期。Playwright 验证目标页实际 lines 请求的 store_id 和 report_key、返回账期列表按钮。另在隔离前端副本组合本分支与 20 标签改动，预置 20 个路径后点击 WFS 明细，确认保留首页、移除最早业务页、末尾追加并激活 WFS。组合验证两项通过，未合并 Git 分支。
