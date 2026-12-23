"""WooCommerce stores use the existing governed woo:<UUID> account references."""

from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode
from app.core.auth import Principal, require_principal
from app.core.permissions import has_permission
from app.db.session import get_db_session
from app.modules.integration_sync.dependencies import (
    SourceAccountScopeProvider,
    get_source_account_scope_provider,
    require_source_account_scope,
)
from app.modules.woocommerce_config.service import WooCommerceConfigError

from .task_center import ACCOUNT_PREFIX, parse_store_ref

CATALOG_VIEW = "page:products:woocommerce-product-management:view"
LISTING_VIEW = "page:products:listing-management:view"
PERFORMANCE_VIEW = "page:products:new-product-analysis:view"


@dataclass(frozen=True, slots=True)
class WooScope:
    stores: frozenset[UUID] | None
    accounts: frozenset[str] | None

    def require_store(self, store_id: UUID) -> None:
        if self.stores is not None and store_id not in self.stores:
            deny_scope()


def deny_scope() -> None:
    raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)


def resolve_woo_scope(
    principal: Annotated[Principal, Depends(require_principal)],
    provider: Annotated[
        SourceAccountScopeProvider | None, Depends(get_source_account_scope_provider)
    ],
    session: Annotated[Session, Depends(get_db_session)],
) -> WooScope:
    if has_permission(principal, "*"):
        return WooScope(None, None)
    accounts = require_source_account_scope(principal, provider, session)
    stores = set()
    for account in accounts:
        if not account.startswith(ACCOUNT_PREFIX):
            continue
        try:
            stores.add(parse_store_ref(account))
        except WooCommerceConfigError:
            continue
    return WooScope(frozenset(stores), accounts)
