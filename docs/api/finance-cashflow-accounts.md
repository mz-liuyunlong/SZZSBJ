# 资金流水 · 账户管理和手工录入

都在 `/api/finance/cashflow` 下面，和日记账一样只有超级管理员能用，不新增权限点，也不改表结构（不加迁移）。

## 账户管理

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/accounts/admin` | 账户列表。识别值只说填了哪几项（`identity_fields`），不返回内容；附 `line_count` |
| POST | `/accounts` | 新增。`account_key` 由后端生成：`平台前缀_币种_尾号`，重名加 `_2` |
| PATCH | `/accounts/{account_key}` | 修改 / 停用 / 启用。`identity` 不传 = 不改；传了整组替换 |

规则：

- 平台（`provider`）：`boc`、`shenzhen_rural_bank`、`cmb`、`payoneer`、`worldfirst`、`pingpong`、`manual`（手工录入，不导入文件）。
- 币种只能是 CNY、USD、CNH；手工账户只能是 CNY，新增和修改都拦（422）。
- 识别值按平台：中行 `inquiry_account`（币种自动带上）；银座 / 招行 `account_no`（完整账号）；派安盈 `feature`（seller / collector）；PingPong `user_no` + `main`，或 `user_no` + `account_id`；万里汇、手工不用。
- 同一份流水不能认成两个启用中的账户：撞了返回 409。
- 已有流水的账户不能改平台和币种（409），没有删除接口，只能停用。停用后导入不再认它，已有流水照常显示。
- 尾号不填就从账号取后 4 位。

错误码：`CASHFLOW_ACCOUNT_REJECTED`（422 填写不合格 / 409 冲突或已有流水）、`CASHFLOW_ACCOUNT_NOT_FOUND`（404）。

注意：账户管理上线后，不要再用上线导入脚本（`deploy_load`）重跑账户部分，否则会把页面上改过的名称等覆盖回文件里的值。

## 手工录入

`POST /manual-lines`，请求：`account_key`、`business_date`、`direction`（in / out）、`amount`（正数，最多 2 位小数）、`description`（必填）、`counterparty_name`、`memo`、`category_code`（可空，空就按规则分类）、`idempotency_key`（重复提交只录一次）。

- 币种跟账户走（rocky 2026-11-05）：页面先选人民币或美元（默认人民币），再选这个币种的账户；人民币默认选名字叫「现金」的。手工账户（现金）只记人民币，其他币种返回 422。现金账户上线时用 `backend/scripts/finance_cash_ensure_cash_account.py --apply` 补一次，不含账号，可重复执行。
- 任何启用中的账户都能录：现金这种手工账户，或者银行 / 平台流水里没有的那笔（比如另外扣的手续费，类别选 F01）。
- 每录一笔，后台记成一次导入：一个批次 + 一个名为「手工录入」的虚拟文件（`provider = manual`，不存原件），流水进 `std_finance_cashflow_lines`，`source_ref = 手工`，事件表记一条 `manual_create`（谁、什么时候录的）。录入后按权限分类、配对及提交审核。
- 待初审手工流水可按下方流程编辑，保留流水号和凭据。手工流水不属于可作废的银行文件批次。
- 日期不能晚于今天；停用的账户不能录。
- 类别不能选 X01（前端不列，后端返回 422）：要剔除就录完后用「剔除」写原因。
- 手工账户（`provider = manual`）没有银行余额：`GET /lines` 返回时按日期、同日录入顺序从第一笔往下累计，剔除的部分不算。期初就录一笔「期初余额」。银行账户上手工录的那笔不填余额，不影响银行余额连续性检查。

错误码：`CASHFLOW_MANUAL_LINE_REJECTED`（422）、`CASHFLOW_ACCOUNT_NOT_FOUND`（404）。

## 招商银行流水 PDF

导入支持招商银行「交易流水」PDF（一网通 / 掌上生活申请的流水证明，pypdf 抽文字，不做 OCR）。

- PDF 里账号只露前 4 后 4 位，按这 8 位 + 每行的币种认账户；没登记就整份拒收并给出尾号。
- 对手信息折行的接回上一笔；每页表头、页码、最后的「温馨提示」都跳过。
- 没有时间和流水号；同一天按 PDF 里的先后顺序，余额链照常检查。
- 招行以外的 PDF 仍然拒收。

## 编辑手工流水

`PATCH /api/finance/cashflow/manual-lines/{line_uid}` 接收手工录入完整表单及必填 expected_version、reason、idempotency_key。同一用户相同请求重试返回 replayed。统一响应 data 含 line_uid、version、replayed。GET /lines 的 manual_entry 用于标记来源，保存时后端另查虚拟文件、唯一归属和 manual_create 事件。

需 page:finance:cash-flow:view、action:finance:cash-flow:journal-manual-entry 和对应 cash_account。摘要备注、类别发生变更时分别另需同前缀 edit-text、edit-category 动作。类别传人工指定值或 null，自动分类不固化。更正账户时 account_key 为目标账户，必填 currency_code（CNY、CNH、USD），须与目标账户实际币种相符。仅改原账户的其他字段可省略 currency_code。原目标两账户均须在授权范围内且启用，现金仅限 CNY。跨币种在页面清空并重新输入 amount，不自动换算。仅允许未锁账 todo，拒绝关联审批、拆分、剔除、配对和人工折算。按账户键排序加锁，复核原账户原月、目标账户目标月及版本。换账户或跨日时移至目标账户当日末尾，同步手工虚拟文件归属与行序，保留创建事件和流水号。manual_edit 事件留存前后值、修改原因、操作人及请求号。现金余额按原有逻辑重新累计，银行流水余额不变。

权限与数据范围不足 403。CASHFLOW_MANUAL_LINE_REJECTED 对应记录不可用 404、状态或幂等冲突 409、字段不合法 422。月锁返回 CASHFLOW_MONTH_CLOSED 409。冲突后重新读取再编辑。
