"""Resolve trusted ownership before computing any user-visible dimensions."""

from collections import defaultdict
from dataclasses import replace

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode
from app.core.auth import Principal
from app.modules.data_pages.models import DailySalesItemDayMart as Mart
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.product_management.daily_sales_costs import normalize_sku_key


def denied() -> ApiError:
    return ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)


def scopes(session: Session, principal: Principal) -> tuple[frozenset[str], set[str]]:
    if (
        not principal.user_id.isascii()
        or not principal.user_id.isdecimal()
        or int(principal.user_id) <= 0
    ):
        raise denied()
    # The integration dependency recognises the wildcard for a server-resolved root.
    root = principal.is_super_admin or "*" in principal.permissions
    effective = replace(principal, permissions=frozenset({"*"})) if root else principal
    accounts = require_source_account_scope(effective, None, session)
    stores = (
        {"*"}
        if root
        else RbacRepository(session).resolve_user_data_scope(
            user_id=int(principal.user_id), scope_type="store"
        )
    )
    if not stores:
        raise denied()
    return accounts, stores


def own_keys(session: Session, accounts: frozenset[str], user_id: int) -> set[tuple[str, str, str]]:
    # Include competing UIDs, unmapped products and all three cost aliases. Filtering
    # this query by app_user_id would make a shared alias appear uniquely owned.
    records = session.execute(
        text("""
        select i.source_account_ref account, p.sku product_sku,
               i.lingxing_sku_code identity_sku, c.lingxing_sku_code current_sku,
               nullif(btrim(c.owner_uid),'') uid,
               coalesce(nullif(btrim(c.owner_name),''),nullif(btrim(c.owner_uid),'')) label,
               m.app_user_id
        from dwd_lingxing_sku_identity_index i
        left join products p on p.id=i.product_id and p.deleted_at is null
        left join dwd_lingxing_sku_product_info_current c
          on c.identity_id=i.id and c.source_account_ref=i.source_account_ref
        left join (
            select source_account_ref, owner_uid, app_user_id,
                   count(*) over (partition by source_account_ref, app_user_id) binding_count
            from ops_lingxing_owner_user_mappings
            where source_account_ref=any(:accounts)
        ) m
          on m.source_account_ref=i.source_account_ref and m.owner_uid=btrim(c.owner_uid)
         and m.binding_count=1
        where i.is_active=true and i.source_account_ref=any(:accounts)
    """),
        {"accounts": sorted(accounts)},
    ).mappings()
    aliases = defaultdict(set)
    labels = defaultdict(set)
    bindings = defaultdict(set)
    user_uids = defaultdict(set)
    for r in records:
        account, uid, label = r["account"], r["uid"], r["label"]
        if account not in accounts:
            continue
        bindings[account, uid].add(r["app_user_id"])
        if r["app_user_id"] == user_id:
            user_uids[account].add(uid)
        labels[account, label].add(uid)
        for field in ("product_sku", "identity_sku", "current_sku"):
            key = normalize_sku_key(r[field])
            if key:
                aliases[account, key].add((uid, label))
    allowed = set()
    for (account, key), candidates in aliases.items():
        if len(candidates) != 1:
            continue
        uid, label = next(iter(candidates))
        if (
            uid
            and label
            and user_uids[account] == {uid}
            and labels[account, label] == {uid}
            and bindings[account, uid] == {user_id}
        ):
            allowed.add((account, key, label))
    if not allowed:
        raise denied()
    return allowed


def visible(
    row: Mart, accounts: frozenset[str], stores: set[str], own: set[tuple[str, str, str]] | None
) -> bool:
    if row.source_account_ref not in accounts or ("*" not in stores and row.store_id not in stores):
        return False
    if own is None:
        return True
    return (row.source_account_ref, normalize_sku_key(row.local_sku), row.owner_ref) in own
