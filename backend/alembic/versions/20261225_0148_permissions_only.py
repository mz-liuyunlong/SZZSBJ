"""Register capabilities without implicitly granting existing roles."""

import sqlalchemy as sa

from alembic import op

revision = "20261225_0148_permissions_only"
down_revision = "20261225_0147_restore_actions"
branch_labels = depends_on = None

ENTRIES = [
    (
        "action:pmc:wfs-pending-packing:download",
        "下载箱唛",
        "pmc",
        "pmc_wfs_pending_packing",
        "download",
    ),
    ("action:pmc:wfs-pending-packing:print", "打印箱唛", "pmc", "pmc_wfs_pending_packing", "print"),
    (
        "action:pmc:wfs-pending-packing:preview",
        "分票预览",
        "pmc",
        "pmc_wfs_pending_packing",
        "preview",
    ),
    (
        "action:pmc:wfs-pending-packing:batch",
        "批量创建（需创建权）",
        "pmc",
        "pmc_wfs_pending_packing",
        "batch",
    ),
    ("action:pmc:wfs-pending-packing:retry", "失败重试", "pmc", "pmc_wfs_pending_packing", "retry"),
    (
        "action:pmc:wfs-pending-packing:reconcile",
        "立即回查",
        "pmc",
        "pmc_wfs_pending_packing",
        "reconcile",
    ),
    (
        "action:pmc:wfs-pending-packing:labels",
        "补取箱唛",
        "pmc",
        "pmc_wfs_pending_packing",
        "labels",
    ),
    (
        "action:ai-center:keyword-launch:upload",
        "导入关键词",
        "ai_center",
        "ai_center_keyword_launch",
        "upload",
    ),
    (
        "action:ai-center:keyword-launch:analyze",
        "关键词分析",
        "ai_center",
        "ai_center_keyword_launch",
        "analyze",
    ),
    (
        "action:ai-center:keyword-launch:confirm-walmart",
        "确认沃尔玛来源",
        "ai_center",
        "ai_center_keyword_launch",
        "confirm_walmart",
    ),
    (
        "action:ai-center:keyword-launch:import-asin",
        "导入ASIN",
        "ai_center",
        "ai_center_keyword_launch",
        "import_asin",
    ),
    (
        "action:ai-center:keyword-launch:translate",
        "编辑词库翻译",
        "ai_center",
        "ai_center_keyword_launch",
        "translate",
    ),
    (
        "action:ai-center:keyword-launch:add-words",
        "手工加词",
        "ai_center",
        "ai_center_keyword_launch",
        "add_words",
    ),
    (
        "action:ai-center:keyword-launch:job-create",
        "创建AI任务",
        "ai_center",
        "ai_center_keyword_launch",
        "job_create",
    ),
    (
        "action:ai-center:keyword-launch:job-cancel",
        "取消AI任务",
        "ai_center",
        "ai_center_keyword_launch",
        "job_cancel",
    ),
    (
        "action:ai-center:keyword-launch:job-retry",
        "重试AI任务",
        "ai_center",
        "ai_center_keyword_launch",
        "job_retry",
    ),
    (
        "action:ai-center:keyword-launch:listing-draft",
        "生成Listing草稿",
        "ai_center",
        "ai_center_keyword_launch",
        "listing_draft",
    ),
    (
        "action:ai-center:keyword-launch:jobs-view-others",
        "查看他人任务",
        "ai_center",
        "ai_center_keyword_launch",
        "jobs_view_others",
    ),
    (
        "action:ai-center:keyword-launch:jobs-manage-others",
        "干预他人任务（需查看他人和对应动作）",
        "ai_center",
        "ai_center_keyword_launch",
        "jobs_manage_others",
    ),
    (
        "action:ai-center:keyword-launch:research",
        "商品确认与Amazon调研",
        "ai_center",
        "ai_center_keyword_launch",
        "research",
    ),
    (
        "action:ai-center:keyword-launch:ruleset-create",
        "新建规则集",
        "ai_center",
        "ai_center_keyword_launch",
        "ruleset_create",
    ),
    (
        "action:ai-center:keyword-launch:draft-create",
        "创建评分草稿",
        "ai_center",
        "ai_center_keyword_launch",
        "draft_create",
    ),
    (
        "action:ai-center:keyword-launch:draft-edit",
        "修改评分草稿",
        "ai_center",
        "ai_center_keyword_launch",
        "draft_edit",
    ),
    (
        "action:ai-center:keyword-launch:retire",
        "退役评分规则",
        "ai_center",
        "ai_center_keyword_launch",
        "retire",
    ),
    (
        "action:ai-center:keyword-rules:submit",
        "提交规则裁决",
        "ai_center",
        "ai_center_keyword_launch",
        "submit",
    ),
    (
        "action:ai-center:keyword-rules:review",
        "复核规则裁决",
        "ai_center",
        "ai_center_keyword_launch",
        "review",
    ),
    (
        "action:ai-center:keyword-rules:publish",
        "发布规则",
        "ai_center",
        "ai_center_keyword_launch",
        "publish",
    ),
    (
        "action:products:new-product-analysis:first-purchase",
        "SKU首批采购",
        "products",
        "products_new_product_analysis",
        "first_purchase",
    ),
    (
        "action:warehouse:wfs-fee-alert:legacy-preview",
        "历史案件预览",
        "warehouse",
        "warehouse_wfs_fee_alert",
        "legacy_preview",
    ),
    (
        "action:warehouse:wfs-fee-alert:legacy-execute",
        "历史案件同步",
        "warehouse",
        "warehouse_wfs_fee_alert",
        "legacy_execute",
    ),
    (
        "action:data-center:task-center:scf-read",
        "专用库存读取",
        "data_center",
        "data_center_task_center",
        "scf_read",
    ),
    (
        "action:data-center:task-center:scf-execute",
        "执行专用读取",
        "data_center",
        "data_center_task_center",
        "scf_execute",
    ),
    (
        "page:finance:cash-account-admin:view",
        "资金账户管理（全部账户）",
        "finance",
        "finance_cash_account_admin",
        None,
    ),
    (
        "action:finance:cash-account-admin:accounts-create",
        "新增资金账户",
        "finance",
        "finance_cash_account_admin",
        "accounts_create",
    ),
    (
        "action:finance:cash-account-admin:accounts-edit",
        "修改资金账户",
        "finance",
        "finance_cash_account_admin",
        "accounts_edit",
    ),
    ("page:finance:fx-rates:view", "资金汇率", "finance", "finance_fx_rates", None),
    (
        "action:finance:fx-rates:sync-status",
        "查看汇率同步状态",
        "finance",
        "finance_fx_rates",
        "sync_status",
    ),
    ("action:finance:fx-rates:sync", "手动同步汇率", "finance", "finance_fx_rates", "sync"),
    ("page:ads:sem-campaigns:view", "SEM广告活动（全店）", "ads", "ads_sem_campaigns", None),
    ("page:ads:sem-billing:view", "SEM账单（全店）", "ads", "ads_sem_billing", None),
    ("action:ads:sem-campaigns:export", "SEM活动导出", "ads", "ads_sem_campaigns", "export"),
    ("action:ads:sem-billing:export", "SEM账单导出", "ads", "ads_sem_billing", "export"),
    (
        "page:sales:review-accelerator:view",
        "评价加速器（全店）",
        "sales",
        "sales_review_accelerator",
        None,
    ),
    (
        "action:sales:review-accelerator:export",
        "导出评价加速器",
        "sales",
        "sales_review_accelerator",
        "export",
    ),
    (
        "action:settings:business-config:skills-view",
        "查看技能库",
        "settings",
        "settings_business_config",
        "skills_view",
    ),
    (
        "action:settings:business-config:skills-edit",
        "维护技能库",
        "settings",
        "settings_business_config",
        "skills_edit",
    ),
    (
        "action:settings:business-config:skills-publish",
        "发布及绑定技能",
        "settings",
        "settings_business_config",
        "skills_publish",
    ),
    (
        "action:products:woocommerce-product-management:rules-view",
        "查看独立站规则",
        "products",
        "products_woocommerce_product_management",
        "rules_view",
    ),
    (
        "action:products:woocommerce-product-management:rules-edit",
        "编辑独立站规则",
        "products",
        "products_woocommerce_product_management",
        "rules_edit",
    ),
    (
        "action:products:woocommerce-product-management:publish-records",
        "查看独立站发布记录",
        "products",
        "products_woocommerce_product_management",
        "publish_records",
    ),
]


def upgrade():
    db = op.get_bind()
    for pos, (key, name, module, page, action) in enumerate(ENTRIES, 101000):
        # 0038 imported a live catalog. Some installations already have these
        # rule keys under their original page. Never overwrite their grants.
        if key.startswith("action:ai-center:keyword-rules:") and db.scalar(
            sa.text(
                "SELECT 1 FROM app_permissions WHERE permission_key=:k AND is_active "
                "AND permission_type='action' AND page_key='ai_center_keyword_rules'"
            ),
            {"k": key},
        ):
            continue
        db.execute(
            sa.text("""
            INSERT INTO app_permissions
            (permission_key,name,group_key,description,permission_type,module_key,page_key,
             action_key,risk_level,sort_order,is_active,created_at,updated_at)
            VALUES (:k,:n,:m,:n,:t,:m,:p,:a,'high',:pos,true,now(),now())
        """),
            dict(k=key, n=name, m=module, p=page, a=action, pos=pos, t=key.split(":")[0]),
        )


def downgrade():
    db = op.get_bind()
    for pos, (key, name, module, page, action) in reversed(list(enumerate(ENTRIES, 101000))):
        if key.startswith("action:ai-center:keyword-rules:") and db.scalar(
            sa.text(
                "SELECT 1 FROM app_permissions WHERE permission_key=:k "
                "AND page_key='ai_center_keyword_rules'"
            ),
            {"k": key},
        ):
            continue
        if db.scalar(
            sa.text("SELECT 1 FROM app_role_permissions WHERE permission_key=:k LIMIT 1"),
            {"k": key},
        ):
            raise RuntimeError("Revoke new grants before downgrade")
        result = db.execute(
            sa.text("""
            DELETE FROM app_permissions WHERE permission_key=:k AND name=:n AND description=:n
              AND page_key=:p AND module_key=:m AND group_key=:m AND permission_type=:t
              AND action_key IS NOT DISTINCT FROM :a AND field_key IS NULL
              AND sort_order=:pos AND risk_level='high' AND is_active
        """),
            dict(k=key, n=name, m=module, p=page, a=action, pos=pos, t=key.split(":")[0]),
        )
        if result.rowcount != 1:
            raise RuntimeError("Permission changed: " + key)
