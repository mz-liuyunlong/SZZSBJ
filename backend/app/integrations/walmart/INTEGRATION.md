# Walmart Marketplace 接入规范

所有 Marketplace 操作只走共享签名 V3。协议版本与 Walmart 官方 URL 中的版本是两个独立概念。官方账单原件等名称含 legacy 的操作仍使用 V3。领星数据源和广告设备导入各自保留权限边界。

## 业务调用

先在 reviewed_registry() 查找操作及字段。业务进程仅通过 build_production_gateway 获取实例。页面使用经过权限与店铺范围检查的用户身份。后台任务仅声明本任务实际需要的操作和店铺。以下为已授权同步任务的只读示例。

```python
from app.db.session import get_session_factory
from app.integrations.walmart.gateway import Actor, active_store_id_map
from app.modules.walmart_scf.persistence import build_production_gateway


def inventory(store_id):
    store = active_store_id_map()[store_id]
    actor = Actor.system("inventory-sync", store_codes=[store], operations=["wfs_inventory"])
    gateway = build_production_gateway(get_session_factory())
    return gateway.call(store, "wfs_inventory", actor=actor, params={"limit": 1})
```

禁止业务模块自行创建云调用客户端、拼接 Walmart URL、读取卖家凭据、切换出口或绕过审批。禁止把店铺名、同步开关或云函数存在视为授权。未配置店铺停止出站，其他已接入店铺继续。不得将验证失败改为默认放行。

## 写入和恢复

申请报表、文件、分页、写入均沿用网关的限流、扫描锁、审计、签名及防重放。写入先保存业务幂等标识，绑定任务执行租约，校验独立审批。未知结果先回查，禁止自动重提。WFS 预览必须解析真实方案，禁止以待核验回执作为成功。验收不得使用真实建单。

## 发布

执行模式只能为 protected-shared，协议为 3。使用按店绑定的正式函数版本、共享控制表、受保护 VPC 和证书校验。新契约须验证签名、执行器、审批、速率、原始响应、失败恢复及 ZIP 隔离测试。执行 scripts/ci-preflight.sh rules 和完整 CI。参阅[审批与发布](../../../../docs/runbooks/walmart-v3-read-approval.md)及[新店接入](../../../../docs/runbooks/walmart-v3-enrollment.md)。
