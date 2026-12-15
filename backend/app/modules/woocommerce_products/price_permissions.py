"""Authorization for manual Woo price edits, independent of catalog read access."""

from app.core.auth import Principal
from app.core.data_scope import StoreDataScope, StoreScopeKind
from app.core.permissions import has_permission
from app.db.session import get_session_factory
from app.modules.iam.rbac_repository import RbacRepository

PRICE_EDIT_PERMISSION = "action:products:product-management:edit-woo-price"


def resolve_price_store_scope(principal: Principal) -> StoreDataScope:
    """Reuse IAM store grants; user-level entries override the role's entries.

    Woo store IDs are UUIDs, not Walmart store IDs or product/SKU identities.
    Missing grants must never authorize an upstream price write.
    """
    if has_permission(principal, "*"):
        return StoreDataScope.all()
    if not has_permission(principal, PRICE_EDIT_PERMISSION):
        return StoreDataScope.none()
    try:
        user_id = int(principal.user_id)
    except ValueError:
        return StoreDataScope.none()
    if user_id <= 0:
        return StoreDataScope.none()
    with get_session_factory()() as session:
        values = RbacRepository(session).resolve_user_data_scope(
            user_id=user_id, scope_type="store"
        )
    if "*" in values:
        return StoreDataScope.all()
    return StoreDataScope.selected(values) if values else StoreDataScope.none()


def can_edit_store(scope: StoreDataScope, store_id: str) -> bool:
    return scope.kind is StoreScopeKind.ALL or (
        scope.kind is StoreScopeKind.SELECTED and store_id in scope.store_ids
    )
