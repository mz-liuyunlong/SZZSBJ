"""结算利润（店铺 × 月）SP-2：店铺级审核、指定商品、导出的动作权限。

方案 v0.8 §3 第 7 条、§10 第 2 条；导出动作键按导师回复 41 一起登记（导出功能本身在 SP-5）。
照 0101 / 0121 的写法：只登记权限键，不分给角色（发布后由管理员分配）；表结构不动
（店铺级审核状态、调整、审核记录用 0096 建好的表）。

- action:finance:settlement-profit:adjust   指定商品、备注（含评价加速器「改按销售额分」）
- action:finance:settlement-profit:review1  店铺级项目 / 调整初审
- action:finance:settlement-profit:review2  店铺级项目 / 调整终审
- action:finance:settlement-profit:export   导出（SP-5 用）

降级：这四个权限已分给角色就拒绝；否则只删这四个权限键。

Revision ID: 20261215_0122_settlement_profit_review_permissions
Revises: 20261214_0121_settlement_profit_store_month
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261215_0122_settlement_profit_review_permissions"
down_revision: str | Sequence[str] | None = "20261214_0121_settlement_profit_store_month"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PAGE_KEY = "finance_settlement_profit"
PERMISSIONS = (
    ("action:finance:settlement-profit:adjust", "action", "adjust", "结算利润调整", 70082),
    ("action:finance:settlement-profit:review1", "action", "review1", "结算利润初审", 70083),
    ("action:finance:settlement-profit:review2", "action", "review2", "结算利润终审", 70084),
    ("action:finance:settlement-profit:export", "action", "export", "结算利润导出", 70085),
)


def upgrade() -> None:
    bind = op.get_bind()
    for key, kind, action, name, sort in PERMISSIONS:
        bind.execute(
            sa.text(
                """INSERT INTO app_permissions
         (permission_key,name,group_key,description,permission_type,module_key,page_key,
          action_key,field_key,risk_level,sort_order,is_active,created_at,updated_at)
         VALUES (:key,:name,'finance',:name,:kind,'finance',:page,
          :action,NULL,'normal',:sort,true,now(),now())
         ON CONFLICT(permission_key) DO NOTHING"""
            ),
            {
                "key": key,
                "name": name,
                "kind": kind,
                "action": action,
                "page": PAGE_KEY,
                "sort": sort,
            },
        )


def downgrade() -> None:
    bind = op.get_bind()
    keys = [key for key, *_ in PERMISSIONS]
    if bind.scalar(
        sa.text("SELECT count(*) FROM app_role_permissions WHERE permission_key = ANY(:keys)"),
        {"keys": keys},
    ):
        raise RuntimeError(
            "rollback blocked: settlement profit review permissions are assigned to roles"
        )
    bind.execute(
        sa.text("DELETE FROM app_permissions WHERE permission_key = ANY(:keys)"), {"keys": keys}
    )
