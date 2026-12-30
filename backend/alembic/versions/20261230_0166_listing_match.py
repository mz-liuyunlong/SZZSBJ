"""Cross-store offer operations only. No grants or changes to listing facts."""

from alembic import op

revision = "20261230_0166_listing_match"
down_revision = "20261230_0165_clearance_expiry"
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE ops_listing_matches (
        id uuid primary key, batch_id uuid not null, actor_id varchar(64) not null,
        actor_name text not null, source_account_ref varchar(128) not null,
        listing_id uuid not null, source_id varchar(128) not null, target_id varchar(128) not null,
        source_code varchar(32) not null, target_code varchar(32) not null,
        item_id varchar(128) not null, gtin varchar(32) not null, sku text not null,
        msku varchar(50) not null, price numeric(18,4) not null check(price>0),
        currency_code varchar(3) not null check(currency_code='USD'),
        quantity integer not null check(quantity>0), snapshot jsonb not null,
        status varchar(32) not null, phase varchar(32) not null,
        reason text not null, feed_id text, history jsonb not null,
        attempt integer not null, polls integer not null, next_at timestamptz not null,
        created_at timestamptz not null, updated_at timestamptz not null,
        unique(batch_id, listing_id,target_id)
    )""")
    for col in ("gtin", "item_id", "msku"):
        op.execute(f"""CREATE UNIQUE INDEX uq_match_{col} ON ops_listing_matches(target_code,{col})
                     WHERE status NOT IN ('skipped','released')""")
    op.execute(
        "CREATE INDEX ix_match_due ON ops_listing_matches(next_at) "
        "WHERE status IN ('running','checking')"
    )
    op.execute("CREATE INDEX ix_match_history ON ops_listing_matches(created_at DESC)")
    op.execute("""INSERT INTO app_permissions
        (permission_key,name,group_key,description,permission_type,module_key,page_key,
         action_key,risk_level,sort_order,is_active,created_at,updated_at)
        VALUES ('action:products:listing-management:cross-sell','跨店跟卖','products',
        '提交零库存跟卖、转换WFS、查看记录和重试','action','products',
        'products_listing_management','cross-sell','high',102110,true,now(),now())""")


def downgrade():
    import sqlalchemy as sa

    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS(SELECT FROM ops_listing_matches) OR EXISTS(SELECT FROM "
            "app_role_permissions WHERE permission_key="
            "'action:products:listing-management:cross-sell')"
        )
    ):
        raise RuntimeError("Preserve operation evidence and revoke grants before rollback")
    op.execute(
        "DELETE FROM app_permissions WHERE permission_key="
        "'action:products:listing-management:cross-sell'"
    )
    op.drop_table("ops_listing_matches")
