# WFS 库存分页判重

WMT-OFFER-1231 · 后端工程师 · walmart-offer-dedup-1231 · codex/walmart-offer-dedup-1231 · fc10e98f · 独立评审，工作树保留。

## 变更与核对

按 PRPs/walmart-collection-v3.md 和 docs/data-sources/decisions/walmart-collection-v3.md，remote_pipeline 在单店单次运行内优先按 Offer ID 识别库存记录。不同 Offer 可以共享 SKU。遇到相同 Offer、缺少 Offer 且兜底键重复、同一行标识冲突或无标识时停止发布。断点恢复重建同一套校验状态。

原始归档与 CSV 保留每条 Offer 原值，不能把同一条库存按 SKU 复制给其他 Offer。库存流水按唯一 GTIN 查询。库存报表使用 Listing 当前表或每日快照，不读取这份 CSV。未改报表、权限、接口、表结构或调度范围。外部 CSV 使用方须按业务粒度取数，不应把不同 Offer 自动视为独立物理库存。

## 验证与操作

离线测试见 backend/tests/integrations/walmart/test_collection_v3.py。用合成数据验证首次采集、断点续传、同 SKU 两行在途 20 和 0、相同 GTIN 一次流水、重复 Offer 和缺失标识拒绝。未重跑、未部署、未操作 CN2502。生产原任务仍由既有调度管理，发布后自动恢复可能推进待复核任务。若需继续暂停该任务，发布前另行确认。回滚可撤回本次提交，保留已有归档和断点。
