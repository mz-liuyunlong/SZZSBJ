"""结算利润（店铺 × 月）SP-2：店铺级审核、指定商品、导出的动作权限。

方案 v0.8 §3 第 7 条、§10 第 2 条；导出动作键按导师回复 41 一起登记（导出功能本身在 SP-5）。
照 0101 / 0121 的写法：只登记权限键，不分给角色（发布后由管理员分配）。不加表；
店铺级审核状态、调整、审核记录用 0096 建好的表，只加下面一个索引和一列。

另加一个部分唯一索引（终审要求，原后续票提前）：调整表同一笔（line_key）生效中的
「指定商品 / 改按销售额分」最多一条。应用层先查（409 ADJUSTMENT_EXISTS），数据库兜底；
建索引前先查重，已有重复就拒绝升级（要人工处理）。

另给店铺级项目表加一列 review_hash（审核依据指纹，可空；终审第 3 轮）：重算只在它变了时把已审项目
打回待审，计算版本变了不算。老行为空，下次重算补上、不改审核状态。

- action:finance:settlement-profit:adjust   指定商品、备注（含评价加速器「改按销售额分」）
- action:finance:settlement-profit:review1  店铺级项目 / 调整初审
- action:finance:settlement-profit:review2  店铺级项目 / 调整终审
- action:finance:settlement-profit:export   导出（SP-5 用）

降级：这四个权限已分给角色就拒绝；否则删 review_hash 列、这个索引和这四个权限键（业务数据不动）。

Revision ID: 20261215_0123_settlement_profit_review_permissions
Revises: 20261215_0122_woo_site_coverage
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261215_0123_settlement_profit_review_permissions"
down_revision: str | Sequence[str] | None = "20261215_0122_woo_site_coverage"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PAGE_KEY = "finance_settlement_profit"
TABLE = "manual_settlement_order_adjustments"
INDEX = "uq_manual_settlement_adjustments_one_active"
ITEMS = "fact_settlement_store_month_items"
ONE_ACTIVE_WHERE = (
    "status = 'active' AND (kind = 'assign_item' "
    "OR (kind = 'note' AND amount_field = 'sales_weight'))"
)
PERMISSIONS = (
    ("action:finance:settlement-profit:adjust", "action", "adjust", "结算利润调整", 70082),
    ("action:finance:settlement-profit:review1", "action", "review1", "结算利润初审", 70083),
    ("action:finance:settlement-profit:review2", "action", "review2", "结算利润终审", 70084),
    ("action:finance:settlement-profit:export", "action", "export", "结算利润导出", 70085),
)


def upgrade() -> None:
    bind = op.get_bind()
    duplicated = bind.scalar(
        sa.text(
            f"SELECT count(*) FROM (SELECT line_key FROM {TABLE} WHERE {ONE_ACTIVE_WHERE} "
            "GROUP BY line_key HAVING count(*) > 1) d"
        )
    )
    if duplicated:
        raise RuntimeError(
            "upgrade blocked: settlement adjustments have more than one active assignment "
            "for the same line"
        )
    op.create_index(
        INDEX, TABLE, ["line_key"], unique=True, postgresql_where=sa.text(ONE_ACTIVE_WHERE)
    )
    op.add_column(ITEMS, sa.Column("review_hash", sa.String(length=64), nullable=True))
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
    op.drop_column(ITEMS, "review_hash")
    op.drop_index(INDEX, table_name=TABLE)
    bind.execute(
        sa.text("DELETE FROM app_permissions WHERE permission_key = ANY(:keys)"), {"keys": keys}
    )
