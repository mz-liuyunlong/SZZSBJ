"""Register actions only. Never create or reactivate role grants."""

import sqlalchemy as sa

from alembic import op

revision = "20261224_0145_j01g"
down_revision = "20261224_0144_cash_scope"
branch_labels = depends_on = None
ACTIONS = [
    (
        "action:finance:cash-flow:journal-imports-view",
        "日记账 · 查看导入记录",
        "journal_imports_view",
        "normal",
        70,
    ),
    ("action:finance:cash-flow:journal-import", "日记账 · 导入流水", "journal_import", "high", 71),
    (
        "action:finance:cash-flow:journal-manual-entry",
        "日记账 · 手工录入",
        "journal_manual_entry",
        "high",
        72,
    ),
    (
        "action:finance:cash-flow:journal-edit-text",
        "日记账 · 修改摘要备注",
        "journal_edit_text",
        "normal",
        73,
    ),
    (
        "action:finance:cash-flow:journal-edit-category",
        "日记账 · 修改分类",
        "journal_edit_category",
        "normal",
        74,
    ),
    (
        "action:finance:cash-flow:journal-set-cny",
        "日记账 · 修改折人民币金额",
        "journal_set_cny",
        "high",
        75,
    ),
    (
        "action:finance:cash-flow:journal-confirm-fee",
        "日记账 · 确认手续费",
        "journal_confirm_fee",
        "high",
        76,
    ),
    (
        "action:finance:cash-flow:journal-attach",
        "日记账 · 关联审批单",
        "journal_attach",
        "high",
        77,
    ),
    ("action:finance:cash-flow:journal-detach", "日记账 · 解除关联", "journal_detach", "high", 78),
    ("action:finance:cash-flow:journal-split", "日记账 · 拆分流水", "journal_split", "high", 79),
    (
        "action:finance:cash-flow:journal-unsplit",
        "日记账 · 还原拆分",
        "journal_unsplit",
        "high",
        80,
    ),
    ("action:finance:cash-flow:journal-pair", "日记账 · 配对流水", "journal_pair", "high", 81),
    ("action:finance:cash-flow:journal-unpair", "日记账 · 取消配对", "journal_unpair", "high", 82),
    (
        "action:finance:cash-flow:journal-sync-status",
        "日记账 · 查看同步状态",
        "journal_sync_status",
        "normal",
        83,
    ),
    ("action:finance:cash-flow:journal-sync", "日记账 · 同步审批单", "journal_sync", "high", 84),
    (
        "action:finance:cash-flow:journal-review1",
        "日记账 · 初审通过",
        "journal_review1",
        "high",
        85,
    ),
    (
        "action:finance:cash-flow:journal-reject1",
        "日记账 · 初审驳回",
        "journal_reject1",
        "high",
        86,
    ),
    (
        "action:finance:cash-flow:journal-review2",
        "日记账 · 终审通过",
        "journal_review2",
        "high",
        87,
    ),
    (
        "action:finance:cash-flow:journal-reject2",
        "日记账 · 终审驳回",
        "journal_reject2",
        "high",
        88,
    ),
    (
        "action:finance:cash-flow:journal-close-alert",
        "日记账 · 关闭异常",
        "journal_close_alert",
        "high",
        89,
    ),
    (
        "action:finance:cash-flow:journal-reopen-alert",
        "日记账 · 重开异常",
        "journal_reopen_alert",
        "high",
        90,
    ),
]


def upgrade() -> None:
    bind = op.get_bind()
    for key, name, action, risk, order in ACTIONS:
        bind.execute(
            sa.text("""
            INSERT INTO app_permissions
              (permission_key, name, group_key, description, permission_type, module_key,
               page_key, action_key, risk_level, sort_order, is_active, created_at, updated_at)
            VALUES (:key, :name, 'finance', :description, 'action', 'finance',
                    'finance_cash_flow', :action, :risk, :sort_order, true, now(), now())
            ON CONFLICT (permission_key) DO NOTHING
        """),
            dict(
                key=key,
                name=name,
                description=name + "（一期授权）",
                action=action,
                risk=risk,
                sort_order=order,
            ),
        )


def downgrade() -> None:
    # A fresh install may already have these keys via 0038. Never delete an
    # existing grant or silently leave a role with an unrecognized write.
    bind = op.get_bind()
    for key, name, *_ in ACTIONS:
        if bind.scalar(
            sa.text("SELECT 1 FROM app_role_permissions WHERE permission_key=:key LIMIT 1"),
            {"key": key},
        ):
            raise RuntimeError("Resolve assigned permissions before downgrade")
        bind.execute(
            sa.text(
                "DELETE FROM app_permissions WHERE permission_key=:key AND description=:description"
            ),
            {"key": key, "description": name + "（一期授权）"},
        )
