from datetime import date, datetime
from time import perf_counter
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import require_permission
from app.db.session import get_db_session
from app.modules.iam.rbac_repository import RbacRepository

from .service import query

VIEW = "page:ads:campaigns:view"
router = APIRouter(prefix="/api/ads/campaigns", tags=["广告投放查询"])
DB = Annotated[Session, Depends(get_db_session)]
Reader = Annotated[Principal, Depends(require_permission(VIEW))]
Envelope = SuccessEnvelope[dict[str, Any], dict[str, Any]]


class Filters(BaseModel):
    start_date: date
    end_date: date
    account: list[str] = Field(default_factory=list, max_length=200)
    owner: list[str] = Field(default_factory=list, max_length=200)
    ad_type: list[Literal["SP", "SB", "SV"]] = Field(default_factory=list, max_length=3)
    status: list[str] = Field(default_factory=list, max_length=10)
    keyword: str = Field(default="", max_length=4096)
    search: Literal["name", "campaignId", "account", "entityId"] = "name"
    source_account_ref: str = Field(default="", max_length=128)
    store_id: str = Field(default="", max_length=128)
    advertiser_id: str = Field(default="", max_length=128)
    include_owners: bool = True
    sort: Literal["spend", "clicks", "impressions"] = "spend"
    order: Literal["asc", "desc"] = "desc"
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=100, ge=1, le=6000)


def grants(db: Session, principal: Principal) -> list[tuple[list[str], list[str]]]:
    if principal.is_business_super_admin:
        return [(["*"], ["*"])]
    if not principal.user_id.isdecimal():
        return []
    repo = RbacRepository(db)
    effective = {
        k: repo.resolve_business_scope(principal, scope_type=k) for k in ("source_account", "store")
    }
    # Do not combine account rights from one role with store rights from another.
    rows = db.execute(
        text("""
        SELECT u.role_id,s.scope_type,array_agg(DISTINCT s.scope_value)
        FROM app_user_roles u JOIN app_role_permissions p USING(role_id)
        JOIN app_role_data_scopes s USING(role_id)
        WHERE u.user_id=:uid AND p.permission_key=:page
          AND s.scope_type IN ('store','source_account')
        GROUP BY u.role_id,s.scope_type
    """),
        {"uid": int(principal.user_id), "page": VIEW},
    )
    roles: dict[int, dict[str, list[str]]] = {}
    for role, key, items in rows:
        allowed = effective[key]
        scope = allowed if "*" in items else set(items) if "*" in allowed else allowed & set(items)
        roles.setdefault(role, {})[key] = sorted(scope)
    return [
        (s["source_account"], s["store"])
        for s in roles.values()
        if s.get("store") and s.get("source_account")
    ]


def read(
    request: Request,
    db: Session,
    user: Principal,
    f: Filters,
    dim: str = "campaigns",
    cid: str = "",
    response: Response | None = None,
    started: float | None = None,
) -> Envelope:
    if (
        not 0 <= (f.end_date - f.start_date).days <= 365
        or f.end_date > datetime.now(ZoneInfo("America/Los_Angeles")).date()
        or (
            cid
            and (
                not all([f.source_account_ref, f.store_id, f.advertiser_id])
                or len(f.ad_type) != 1
                or len(cid) > 128
            )
        )
    ):
        raise ApiError(code=ErrorCode.VALIDATION_ERROR, status_code=422)
    params = dict(
        start=f.start_date,
        end=f.end_date,
        dim=dim,
        allow_unmapped=user.is_business_super_admin,
        cid=cid,
        source=f.source_account_ref,
        store=f.store_id,
        aid=f.advertiser_id,
        kind=f.ad_type[0] if cid else "",
        type=f.ad_type,
        account=f.account,
        owner=f.owner,
        status=f.status,
        search=f.search,
        keyword=f.keyword,
        include_owners=f.include_owners or bool(f.owner),
        sort=f.sort,
        order=f.order,
        page=f.page,
        page_size=f.page_size,
    )
    try:
        before_scope = perf_counter()
        scope = grants(db, user)
        before_query = perf_counter()
        data, meta = query(db, scope, params)
        after_query = perf_counter()
    except PermissionError:
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403) from None
    except OverflowError:
        raise ApiError(code="ADS_RANGE_TOO_LARGE", status_code=422) from None
    except SQLAlchemyError:
        raise ApiError(code="ADS_SOURCE_UNAVAILABLE", status_code=503) from None
    result = success_response(request, data=jsonable_encoder(data), meta=jsonable_encoder(meta))
    if response is not None and started is not None:
        response.headers["Server-Timing"] = (
            f"deps;dur={(before_scope - started) * 1000:.1f}, "
            f"scope;dur={(before_query - before_scope) * 1000:.1f}, "
            f"listing;dur={(after_query - before_query) * 1000:.1f}, "
            f"encode;dur={(perf_counter() - after_query) * 1000:.1f}"
        )
    return result


async def request_start() -> float:
    return perf_counter()


@router.get("")
def campaigns(
    request: Request,
    response: Response,
    started: Annotated[float, Depends(request_start)],
    db: DB,
    user: Reader,
    f: Annotated[Filters, Query()],
) -> Envelope:
    return read(request, db, user, f, response=response, started=started)


@router.get("/{campaign_id}/{dimension}")
def details(
    request: Request,
    campaign_id: str,
    dimension: Literal["adGroups", "pageTypes", "platforms", "adItems", "keywords", "searchTerms"],
    db: DB,
    user: Reader,
    f: Annotated[Filters, Query()],
) -> Envelope:
    return read(request, db, user, f, dimension, campaign_id)
