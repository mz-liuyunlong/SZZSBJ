# 产品管理销售规格交接

按 [数据源决策](../data-sources/decisions/product-management-sales-spec-decision.md) 核对责任人授权。应用代码发布和首批数据操作可以分开，先迁移后读。0167 只增加独立表和索引，无存量改写，无平台写操作。

## 首批
在 backend 环境确认唯一活动账号，核对 Alembic 当前为 0166 且目标只含 0167。单独授权后执行 alembic upgrade 20261231_0167_sales_spec。已核验的 904 条本地清单包含店铺配对及来源摘要，保存在受控目录。禁止把清单放进版本库。首次仅预览。

```sh
python -m app.modules.product_management.sales_spec_batch --manifest "$MANIFEST" --actor "$ACTOR"
```

核对 candidates、seen、eligible、skipped 与 preview，再追加 --confirm "$PREVIEW"。清单哈希、品名、账号、身份或配对不符不能强写。记录写入、首批日志和关闭的任务配置同事务提交。检查实际批次、去重数量、is_enabled 和 schedule_enabled 均为 false、next_run_at 为空，再预览确认 eligible 为零。应用发布前不要启用该任务。

## 增量
通过数据中心既有任务权限管理。启用后只查缺失且有唯一配对的 SKU，调用只读 item_get 核对关联店铺，遇限流停止本批。没有明确值的 SKU 留待后续核验。保留原始来源摘要，日志只记数量和原因。配置关闭时不会执行。人工维护需保留该身份行并将 origin 标为 manual，清空只清 value。不得删除保护行。

## 撤回
关闭任务，按原批次预览。仅原值未变的自动记录可撤回。核对后追加 --confirm "$PREVIEW"。已撤回记录继续阻止自动补入。应用可独立回退，保留表和审计记录。

```sh
python -m app.modules.product_management.sales_spec_batch --revoke "$BATCH" --actor "$ACTOR"
```

验证入口为 backend/tests/test_product_sales_spec.py、frontend/e2e/product-sales-spec.spec.ts 和产品管理页面单测。数据库测试仅使用已迁移的测试库，临时表随事务释放。