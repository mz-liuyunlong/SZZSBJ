# WooCommerce 自动上架生产 SOP（0117）

## 上线门禁
- 以最新 main 已合并的 0116 为基线，仅新增 0117；完整 CI、Listing PostgreSQL 和 WooCommerce PostgreSQL 专项全部通过。
- 部署 0117 后，由负责人验收八站独占刊登条件，再执行后端 `python -m app.modules.woocommerce_products.auto_publish_task --apply`。首次注册默认开启、售价 Listing + USD 2、每日 UTC 06:00；后续注册保留操作员设置。
- 不修改历史商品；禁止重复使用 V6 或其他临时刊登脚本。

## 独占刊登通道验收
全局 PostgreSQL advisory lock 只覆盖 SZZSBJ 正式执行器，不覆盖 WordPress 后台、第三方插件、导入工具及其他 API 凭证。环境变量是负责人验收声明，不是远端权限锁。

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

## 日常验收
Listing 最近一次同步必须成功且不超过24小时。任务中心检查批次结果；独立站产品管理的刊登记录显示成功、REJECTED、UNKNOWN、SYNC_PENDING 等状态。明确拒绝且读回确认不存在的商品可按重试规则修正；未知结果只查原站，不重复 POST。远端成功但本地失败只补入库。
回滚前确认无刊登证据或已注册任务；不删除远端商品，不直接清除持久化声明。

本 SOP 是运行约束，不是对 WordPress 管理员的技术强制。尚未实际验收八站权限和真实批量查询之前，不得宣称并发风险已完全消除。
