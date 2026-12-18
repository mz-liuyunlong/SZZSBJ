# WooCommerce 自动上架生产 SOP（八站全覆盖）

## 上线门禁
- 2026-12-15 负责人确认：全部 Listing Item ID 覆盖全部八站，唯一键为 Item ID + 目标站点，不再全局去重或均衡分配。
- 迁移前禁用自动刊登任务及调度，确认无 queued/running 刊登任务。升级至当前单一 Alembic head 前须通过完整 CI 与隔离 PostgreSQL 专项；不通过不得部署。
- 迁移保留旧声明与未指定站点的 REVIEW 历史，不改变生产开关。旧 SUBMITTING/UNKNOWN 不得直接改为 PREPARED。
- 首次安装时，由负责人验收八站独占刊登条件，再执行后端 `python -m app.modules.woocommerce_products.auto_publish_task --apply`。首次注册默认开启、售价 Listing + USD 2、每日 UTC 06:00；后续注册保留操作员设置。
- 不修改历史商品；禁止重复使用 V6 或其他临时刊登脚本。

## 独占刊登通道验收
全局 PostgreSQL advisory lock 只覆盖 本系统正式执行器，不覆盖 WordPress 后台、第三方插件、导入工具及其他 API 凭证。环境变量是负责人验收声明，不是远端权限锁。

逐站检查 aqdmz.com、buhelor.com、hijunmi.com、indigywve.com、llsngfown.com、lylhzrmdgc.com、nytyu.com、stlrmhawer.com：
1. 审核 WordPress 用户、角色及 WooCommerce REST API keys，指定唯一受控刊登服务身份。移除普通运营账号的商品创建权限（保留必要查看权限）；管理员及其他有写权限的账号遵守维护流程。不得仅凭角色名称推断权限。
2. 停止其他自动创建插件、导入、CLI、旧脚本和外部刊登接口；确认无正在执行的写任务。
3. 验证普通运营身份不能通过后台新建、复制商品、批量导入或 REST 创建；使用隔离测试环境验证，不向生产站创建测试商品。记录站点、验证时间、验证人和证据。
4. 确认八站完整目录、历史 Item ID 映射、批量 SKU 查询、同名品牌分类和 USD 币种均通过；任何站点不能确认则不启用生产写入。
5. 负责人批准后配置 Worker 环境。该声明不得代替前述权限与流程验收。

## 服务器配置
先确认实际消费 WooCommerce 任务的 systemd Worker（可能是专用 integration-sync Worker，也可能是通用 Celery Worker）；使用任务中心配置和服务定义核实，不凭服务名称猜测。不得修改其他队列或清理 Redis。

在确认无正在执行的任务后，为实际消费者添加 systemd drop-in：
```ini
[Service]
Environment=WOO_EXCLUSIVE_PUBLISH_CHANNEL_CONFIRMED=true
```
使用 `sudo systemctl edit <实际消费者服务名>`，然后 `sudo systemctl daemon-reload`，经负责人批准且消费者已空闲后重启对应服务。若多个消费者可接收该任务，则逐一配置和验证。不要打印完整进程环境或凭证。

验收：
```bash
UNIT='<实际消费者服务名>'
PID=$(systemctl show "$UNIT" -p MainPID --value)
test "$PID" -gt 1
sudo grep -zFxq 'WOO_EXCLUSIVE_PUBLISH_CHANNEL_CONFIRMED=true' "/proc/$PID/environ"
echo EXCLUSIVE_CHANNEL_ENV_PRESENT=YES
systemctl is-active "$UNIT"
```
只有上述八站验收全部通过、环境变量生效且正式任务注册后，才允许生产刊登。开关缺失时执行器返回 WOO_EXCLUSIVE_CHANNEL_NOT_CONFIRMED，不发新建商品 POST。

## 人工维护及恢复
1. 在任务中心关闭自动刊登调度并禁用该任务，同时关闭业务自动上架开关；等正在执行的任务自然结束，确认没有 queued/running 的自动刊登任务、旧脚本或尚在发送的 POST。不能仅凭开关状态判断已停止。
2. 撤销独占声明（从对应服务 drop-in 移除该环境变量或设 false，按上述空闲重启流程验收）。确有人工操作需求时，负责人临时授权一个操作人，先核对八站 Item ID 和未决声明；UNKNOWN/SUBMITTING/SYNC_PENDING 等未决商品不得人工重建。
3. 完成人工维护后收回临时权限，重新完整同步八站并核对身份冲突，恢复独占验收和环境配置，最后再开启业务及任务中心开关。
4. 如发现并发创建或重复身份，立即停止新增，保留全部历史记录，人工核实；不自动删除或覆盖商品。

## 八站补齐和验收
- 每次读取全部八站完整目录，以独立的 (站点, Item ID) 判定已存在、缺失和待核实；已有商品（含未发布商品）不自动修改或重建。标题/MSKU 歧义只阻止对应站点的创建。
- 每个待刊登站点使用本站品牌和分类，售价默认 Listing + USD 2，不受库存限制。缺价格/标题/图片单独记录，继续处理其他合格商品。
- PREPARED 表示尚未调用新建商品接口，可在完整检查后继续。SUBMITTING 表示可能已经发送；只 GET 原站核实，未发现商品也不能证明此前未发送。旧未决 Item ID 21584716315 的 aqdmz.com 声明遵循相同规则，不自动清除；其他七站可独立补齐。
- 发送前提交数据库事务，释放 lease 行；心跳使用独立 session，锁等待上限 5 秒。单批工作预算 4 小时，剩余合格缺失站点留待下次执行；任务错误 WOO_PUBLISH_BACKLOG_REMAINING 表示仍有计划未处理，并非成功。
- 上线后先人工触发一次受控执行，再通过八站完整只读核查计算已发布 pair / (有效 Item ID 数 × 8)，区分重复、未发布、未知和资料缺失。不得沿用旧的任一站已刊登覆盖率。确认正常后恢复每日 UTC 06:00（北京时间 14:00）调度；既有配置不会被 bootstrap 自动重新开启。

## 日常验收
Listing 最近一次同步必须成功且不超过24小时。任务中心检查批次结果；独立站产品管理的刊登记录显示成功、REJECTED、UNKNOWN、SYNC_PENDING 等状态。明确拒绝且读回确认不存在的商品可按重试规则修正；未知结果只查原站，不重复 POST。远端成功但本地失败只补入库。
回滚前停止任务并确认空闲；迁移降级遇到同 Item ID 多站历史或 PREPARED 声明时拒绝执行。优先保留数据并向前修复；不删除远端商品，不直接清除持久化声明。

本 SOP 是运行约束，不是对 WordPress 管理员的技术强制。尚未实际验收八站权限和真实批量查询之前，不得宣称并发风险已完全消除。
