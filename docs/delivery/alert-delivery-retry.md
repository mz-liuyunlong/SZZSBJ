# 首批告警投递失败与重试

## 状态与操作

- 默认关闭外发。预演只记录 dry_run，不调用飞书，不写升级回执，不因预演失败开启发送。
- 按业务日和规则组原子领取。running、succeeded、skipped 和 dry_run 均不重复领取。只有开启外发时才能重新领取 failed。旧日期的重试不领取新一天的任务。
- 发送异常、发送端禁用、广播无目标或私信负责人未匹配均记 failed。任务在 30、60、120 秒后重试，最多三次。达到上限仍失败时，核对运行摘要、接收人和飞书回执，再由获授权人员决定是否同日重跑原任务。不得删除运行记录绕过去重。
- summary 中 attempt 为累计尝试次数，confirmed 是当日累计确认 UUID。delivered、failed、deduplicated 是本次尝试的发送成功、发送失败和已确认跳过数。另查 missing_owners、broadcast_unconfigured、execution_error。飞书已确认但回执写入失败时，失败摘要中的 pending_ack 暂存商品回执标识和数据日，同日重试先补写再计算候选。仅记录摘要，不保存正文。
- 每次重试重新计算候选和当前目标。日摘要按规则、日期、目标去重。ARR-05 逐目标逐商品记 ARR-05-ACK，跨天也只补缺项，全部当前目标成功后才写 ARR-05。历史误标无法从旧状态自动辨别，未清除或补发。
- 飞书已接收但响应丢失时，相同投递重用 UUID，仍受平台去重能力限制。候选集变化、进程在外发与本地提交之间退出时需核对实际回执。异常中止留下 running 时不自动抢占，避免并发重复发送。

## 验收和回滚

在 backend 运行 python -m pytest -q tests/modules/alert_scripts tests/db/test_alembic_scaffold.py。集成测试用本机 initdb、pg_ctl 创建临时 PostgreSQL，缺二进制或以 root 执行时跳过相关用例。飞书由模拟对象替代，Celery 以本地同步模式验证重试。

回滚前保持外发关闭，先确认旧队列中不再有带 retry_day 的重试任务，再回退本次代码。无需降级数据库，保留已确认的回执。旧逻辑不认识部分成功回执，恢复发送前须人工核对。
