# ADS 账单和单店试点操作与交接

## 配置与核对

使用 `SZZSBJ_ADS_BILLING_ACCOUNTS_FILE` 指定完整 JSON，未设置时使用 `backend/app/modules/ads_billing/billing_accounts.json`。`accounts` 是店铺编码到广告主 ID 字符串的允许名单，`pilot` 必须指向其中一家。不可重复、不含 CN2502。仅允许 CN/HK 加四位数字。后端与 Windows 试点使用同一版本的配置和代码，保留 backend 下的标准库配置模块。处理完在途任务后再切换，重新启动对应进程。

正式派单、领取、导入时，primary 店铺维表必须唯一，广告主必须有 confirmed 绑定且目录不得冲突。上线前在授权环境的 backend 目录执行 `python -m app.modules.ads_billing.daily check CN2501 CN2601 CN2602 CN2603 HK2612 HK2613 HK2614 HK2615`，只读，任一未确认返回 1。未核对实际生产绑定。缺失会阻止相应店铺派单。不得通过改配置重分配已有历史账单，已有账单的账号换绑需要另行核对历史范围。权限、账单币种、对账口径和原任务审计不变。
