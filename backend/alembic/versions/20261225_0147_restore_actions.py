"""Restore individually assignable actions without granting roles."""

import sqlalchemy as sa

from alembic import op

revision = "20261225_0147_restore_actions"
down_revision = "20261224_0146_wfs_actions"
branch_labels = depends_on = None
ACTIONS = [
    (
        "action:finance:cash-flow:journal-review1-undo",
        "日记账 · 撤销初审",
        "finance_cash_flow",
        "journal_review1_undo",
        100100,
    ),
    (
        "action:finance:cash-flow:journal-review2-undo",
        "日记账 · 撤销终审",
        "finance_cash_flow",
        "journal_review2_undo",
        100101,
    ),
    (
        "action:finance:cash-flow:journal-exclude",
        "日记账 · 剔除流水",
        "finance_cash_flow",
        "journal_exclude",
        100102,
    ),
    (
        "action:finance:cash-flow:journal-unexclude",
        "日记账 · 撤销剔除",
        "finance_cash_flow",
        "journal_unexclude",
        100103,
    ),
    (
        "action:finance:cash-flow:journal-void-import",
        "日记账 · 整批导入作废",
        "finance_cash_flow",
        "journal_void_import",
        100104,
    ),
    (
        "action:finance:cash-flow:journal-export",
        "日记账 · 导出 Excel",
        "finance_cash_flow",
        "journal_export",
        100105,
    ),
    (
        "action:settings:business-config:notice-edit",
        "编辑通知规则",
        "settings_business_config",
        "notice_edit",
        100106,
    ),
    (
        "action:settings:business-config:notice-trial",
        "通知试发",
        "settings_business_config",
        "notice_trial",
        100107,
    ),
    (
        "action:settings:business-config:notice-send",
        "通知发送",
        "settings_business_config",
        "notice_send",
        100108,
    ),
    (
        "action:settings:business-config:notice-instances",
        "查看通知实例",
        "settings_business_config",
        "notice_instances",
        100109,
    ),
    (
        "action:settings:business-config:notice-deliveries",
        "查看通知投递",
        "settings_business_config",
        "notice_deliveries",
        100110,
    ),
    (
        "action:settings:business-config:connector-audit",
        "查看连接器审计",
        "settings_business_config",
        "connector_audit",
        100111,
    ),
    (
        "action:settings:business-config:ai-usage",
        "查看 AI 用量明细",
        "settings_business_config",
        "ai_usage",
        100112,
    ),
    (
        "action:settings:business-config:connector-edit",
        "管理连接器",
        "settings_business_config",
        "connector_edit",
        100113,
    ),
    (
        "action:settings:business-config:connector-test",
        "测试连接器",
        "settings_business_config",
        "connector_test",
        100114,
    ),
    (
        "action:settings:business-config:route-edit",
        "管理通知路由",
        "settings_business_config",
        "route_edit",
        100115,
    ),
    (
        "action:settings:business-config:template-edit",
        "管理通知模板",
        "settings_business_config",
        "template_edit",
        100116,
    ),
    (
        "action:settings:business-config:decodo-edit",
        "编辑 Decodo 配置",
        "settings_business_config",
        "decodo_edit",
        100117,
    ),
    (
        "action:settings:business-config:notice-channel",
        "批准群与机器人公开字段",
        "settings_business_config",
        "notice_channel",
        100118,
    ),
    (
        "action:settings:business-config:notice-legacy",
        "管理旧版通知规则",
        "settings_business_config",
        "notice_legacy",
        100119,
    ),
    (
        "action:settings:business-config:notice-dispatch",
        "执行旧版通知发送",
        "settings_business_config",
        "notice_dispatch",
        100120,
    ),
    (
        "action:settings:business-config:ai-generate",
        "执行 AI 请求",
        "settings_business_config",
        "ai_generate",
        100121,
    ),
]
WFS = {
    "amount-revoke": "撤销 WFS 金额编辑",
    "review1-revert": "撤回 WFS 初审",
    "review2-revert": "撤回 WFS 终审",
}


def labels(reverse=False):
    for key, name in WFS.items():
        old = name + "（待独立审批）"
        if reverse:
            old, name = name, old
        op.get_bind().execute(
            sa.text("""UPDATE app_permissions SET name=:name,description=:name
        WHERE permission_key=:key AND name=:old AND description=:old"""),
            dict(key="action:finance:wfs-fees:" + key, old=old, name=name),
        )


def upgrade():
    db = op.get_bind()
    for key, name, page, action, pos in ACTIONS:
        module = page.split("_")[0]
        params = dict(k=key, n=name, p=page, a=action, m=module, pos=pos)
        db.execute(
            sa.text("""INSERT INTO app_permissions
        (permission_key,name,group_key,description,permission_type,module_key,page_key,action_key,risk_level,sort_order,is_active,created_at,updated_at)
        VALUES (:k,:n,:m,:n,'action',:m,:p,:a,'high',:pos,true,now(),now())"""),
            params,
        )
    labels()


def downgrade():
    db = op.get_bind()
    for key, name, page, action, pos in ACTIONS:
        if db.scalar(
            sa.text("SELECT 1 FROM app_role_permissions WHERE permission_key=:k LIMIT 1"),
            dict(k=key),
        ):
            raise RuntimeError("Revoke new grants before downgrade")
        deleted = db.execute(
            sa.text(
                """DELETE FROM app_permissions WHERE permission_key=:k
                AND name=:n AND description=:n AND page_key=:p AND action_key=:a
                AND sort_order=:pos AND module_key=:m
                AND risk_level='high' AND permission_type='action' AND is_active"""
            ),
            dict(k=key, n=name, p=page, a=action, pos=pos, m=page.split("_")[0]),
        )
        if deleted.rowcount != 1:
            raise RuntimeError("Modified permission retained: " + key)
    labels(True)
