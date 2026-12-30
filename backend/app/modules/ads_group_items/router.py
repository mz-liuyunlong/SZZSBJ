"""SP group membership from the latest observed item configuration."""

import json
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode, ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import require_permission
from app.db.session import get_db_session
from app.modules.iam.rbac_repository import RbacRepository

PAGE = "page:ads:campaigns:view"
router = APIRouter(prefix="/api/ads", tags=["Ads"])


class GroupQuery(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    group: str = Field(default="", max_length=256)
    item_id: str = Field(default="", max_length=128)
    store_id: str = Field(default="", max_length=128)
    page: int = Field(default=1, ge=1, le=1000000)
    page_size: int = Field(default=20, ge=1, le=100)


class Group(BaseModel):
    source_account_ref: str
    advertiser_id: str
    campaign_id: str
    campaign_name: str | None
    ad_group_id: str
    ad_group_name: str | None
    stores: list[str]
    item_ids: list[str]
    observed_at: datetime


class Store(BaseModel):
    id: str
    name: str


class Results(BaseModel):
    rows: list[Group]
    total: int
    stores: list[Store]


def grants(db: Session, user: Principal) -> list[dict[str, str]]:
    if user.is_business_super_admin:
        return [{"account": "*", "store": "*"}]
    if not user.user_id.isdecimal():
        return []
    repo = RbacRepository(db)
    accounts = repo.resolve_business_scope(user, scope_type="source_account")
    stores = repo.resolve_business_scope(user, scope_type="store")
    if not accounts or not stores:
        return []
    # Keep both dimensions tied to the same role that grants the page.
    pairs = db.execute(
        text("""
        SELECT DISTINCT a.scope_value, s.scope_value
        FROM app_user_roles u
        JOIN app_role_permissions p ON p.role_id=u.role_id AND p.permission_key=:page
        JOIN app_role_data_scopes a ON a.role_id=u.role_id AND a.scope_type='source_account'
        JOIN app_role_data_scopes s ON s.role_id=u.role_id AND s.scope_type='store'
        WHERE u.user_id=:uid
    """),
        {"uid": int(user.user_id), "page": PAGE},
    )
    return [
        {"account": a, "store": s}
        for account, store in pairs
        for a in (accounts if account == "*" else {account})
        for s in (stores if store == "*" else {store})
        if ("*" in accounts or a in accounts) and ("*" in stores or s in stores)
    ]


# A group may have multiple items and an item may have multiple ad records.
# Scope individual records before searching, counting or returning store choices.
READ = text("""
WITH rights AS (
    SELECT * FROM jsonb_to_recordset(CAST(:rights AS jsonb)) AS r(account text, store text)
), configs AS MATERIALIZED (
    SELECT source_account_ref, advertiser_id, campaign_id, ad_group_id, ad_item_id,
           item_id, ad_group_name, campaign_name, source_observed_at
    FROM dwd_walmart_ad_item_config_ext c
    WHERE campaign_type_raw='sponsoredProducts'
      AND EXISTS (SELECT FROM rights WHERE account IN ('*', c.source_account_ref))
), latest AS (
    SELECT a.*, (
        SELECT max(business_date_la) FROM fact_walmart_ad_item_sp_daily f
        WHERE f.source_account_ref=a.source_account_ref AND f.advertiser_id=a.advertiser_id
          AND f.ad_type='sp'
    ) business_date_la
    FROM (SELECT DISTINCT source_account_ref, advertiser_id FROM configs) a
), ownership AS (
    SELECT source_account_ref, advertiser_id, campaign_id, ad_group_id, ad_item_id, item_id,
           CASE WHEN count(DISTINCT store_id)=1 AND count(store_id)=count(*)
                THEN nullif(min(store_id),'') END store_id
    FROM latest JOIN fact_walmart_ad_item_sp_daily
      USING(source_account_ref,advertiser_id,business_date_la)
    WHERE ad_type='sp'
    GROUP BY 1,2,3,4,5,6
), visible AS MATERIALIZED (
    SELECT c.*, o.store_id,
           coalesce(d.name, o.store_id, '未匹配店铺') AS store_name
    FROM configs c LEFT JOIN ownership o
      USING(source_account_ref,advertiser_id,campaign_id,ad_group_id,ad_item_id,item_id)
    LEFT JOIN (
        SELECT source_account_ref, store_id, max(nullif(store_name,'')) AS name
        FROM dim_lingxing_stores
        WHERE lower(platform_code)='walmart' OR lower(platform_code_raw)='walmart'
           OR lower(platform_name_raw) IN ('walmart','沃尔玛')
        GROUP BY 1,2
    ) d ON d.source_account_ref=c.source_account_ref AND d.store_id=o.store_id
    WHERE EXISTS (
        SELECT FROM rights r WHERE r.account IN ('*',c.source_account_ref)
          AND ((o.store_id IS NOT NULL AND r.store IN ('*',o.store_id))
            OR (o.store_id IS NULL AND r.account='*' AND r.store='*'))
    )
), grouped AS (
    SELECT source_account_ref, advertiser_id, campaign_id, ad_group_id,
           (array_agg(campaign_name ORDER BY source_observed_at DESC,
                        item_id,ad_item_id))[1] campaign_name,
           (array_agg(ad_group_name ORDER BY source_observed_at DESC,
                        item_id,ad_item_id))[1] ad_group_name,
           array_agg(DISTINCT store_name ORDER BY store_name) stores,
           coalesce(array_agg(DISTINCT item_id ORDER BY item_id)
                    FILTER (WHERE btrim(item_id)<>''), '{}') item_ids,
           max(source_observed_at) observed_at
    FROM visible
    WHERE :store_id='' OR coalesce(store_id,'__unknown__')=:store_id
    GROUP BY 1,2,3,4
    HAVING (:item_id='' OR bool_or(item_id=:item_id))
       AND (:group='' OR strpos(ad_group_id,:group)>0
            OR bool_or(strpos(lower(ad_group_name),lower(:group))>0))
)
SELECT (SELECT count(*) FROM grouped) AS total,
    ARRAY(SELECT row_to_json(g) FROM grouped g
          ORDER BY observed_at DESC,source_account_ref,advertiser_id,campaign_id,ad_group_id
          LIMIT :page_size OFFSET :offset) AS rows,
    ARRAY(SELECT row_to_json(s) FROM (
        SELECT DISTINCT coalesce(store_id,'__unknown__') id, store_name AS name
        FROM visible ORDER BY name,id
    ) s) AS stores
""")


@router.get(
    "/ad-groups/items",
    summary="按广告组查询 SP 商品 ID",
    response_model=SuccessEnvelope[Results, None],
    responses={code: {"model": ErrorEnvelope} for code in (401, 403, 422)},
)
def list_items(
    request: Request,
    query: Annotated[GroupQuery, Query()],
    db: Annotated[Session, Depends(get_db_session)],
    user: Annotated[Principal, Depends(require_permission(PAGE))],
) -> Any:
    rights = grants(db, user)
    if not rights:
        raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)
    params = query.model_dump()
    params.update(rights=json.dumps(rights), offset=(query.page - 1) * query.page_size)
    row = db.execute(READ, params).mappings().one()
    return success_response(request, data=Results.model_validate(row))
