# WFS 店铺设置 API（C1，迁移 0113）

2026-12-08。来源：`PRPs/pmc-wfs-creation.md`、`docs/data-sources/decisions/pmc-wfs-store-settings-decision.md`。复用统一 `SuccessEnvelope`。不调领星、不调 Walmart。

## 权限与范围

前缀 `/api/pmc/wfs/store-settings`。查看需 `page:pmc:wfs-store-settings:view`；保存另需 `action:pmc:wfs-store-settings:manage`。两个权限只登记，不默认授予任何角色。店铺按用户的来源账号范围和店铺数据范围过滤；范围外的店铺返回 403 `DATA_SCOPE_DENIED`。

保存先过国内仓同一道数据库写入保护（`require_writable_database`，环境与数据库地址不匹配时 403 `LOCAL_DATABASE_ONLY`；生产不拦）。

## 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `` | `common`：每个来源账号一行「全部店铺通用」（`store_id = "*"`）；`items`：可见店铺各一行；`can_manage`：当前用户能否保存 |
| PUT | `/{store_id}` | 保存一家店（或 `*`）的默认值，返回保存后的行；每次保存在 `evt_wfs_settings_changes` 追加一条记录 |

## 行字段

| 字段 | 含义 |
|---|---|
| store_id / store_name / source_account_ref | 店铺 ID（`*` = 全部店铺通用）、店铺名、来源账号 |
| transport | `LTL` 零担 / `SMALL_PARCEL` 小包裹 / `FTL` 整车 |
| ship_date_offset | 发货日往后天数（0～120） |
| pallet_boxes / mixed_boxes | 每托盘箱数（1～100）/ 混装箱数（0～1000） |
| carrier_opt | `own` 自有承运人 / `wm` Walmart 合作承运人 |
| its | 默认是否选 ITS |
| return_address | 退货地址（街道、城市、两位大写州代码、5 位邮编、`US`），可为空；填就要填全 |
| level | `store` 本店铺单独设置 / `common` 沿用（或就是）全部店铺通用 / `default` 系统默认值 |
| updated_by / updated_at | 本行最后保存人和时间（沿用的行为空） |

## 保存请求

`transport`、`ship_date_offset`、`pallet_boxes`、`mixed_boxes`、`carrier_opt` 必填；`its` 默认 false；`return_address` 可为 null；`reason` 选填（空时记默认原因）；`source_account_ref` 只用于 `*`：能看到多个来源账号时必须指明，否则 409（`details.reason = ACCOUNT_REQUIRED`）。两人同时第一次保存同一家店，后到的返回 409（`CHANGED`），刷新后再改。

## 取值顺序（C2 建货件时也按这个）

本店铺那一行 → 同来源账号的「全部店铺通用」→ 系统默认（LTL、15 天、16 箱、0、自有承运人、不选 ITS、无退货地址）。建货件弹窗里改的值只用于那一次，不回写这里。
