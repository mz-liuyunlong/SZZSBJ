import logging
import os
import secrets
from dataclasses import dataclass
from typing import Annotated, Final

from fastapi import Depends, Request
from pydantic import SecretStr

from app.core.api import ApiError, ErrorCode, get_request_id
from app.core.config import SettingsError, get_settings

PUBLIC_ENDPOINT_PATHS: Final[frozenset[str]] = frozenset({"/health"})
PUBLIC_AUTH_ENDPOINT_PATHS: Final[frozenset[str]] = frozenset(
    {
        "/api/auth/login",
        "/api/auth/password-reset/request",
        "/api/auth/password-reset/confirm",
    }
)
PUBLIC_GET_ENDPOINT_PREFIXES: Final[frozenset[str]] = frozenset({"/api/media/image-assets/"})
PREVIEW_AUTH_HEADER: Final = "X-Product-Management-Preview-Token"
PREVIEW_PRINCIPAL_ID: Final = "frontend-preview"
WALMART_MONITOR_INGEST_PATH: Final = "/api/integrations/walmart-monitor/raw-events"
WALMART_MONITOR_PRINCIPAL_ID: Final = "walmart-monitor-service"
WALMART_MONITOR_WRITE_PERMISSION: Final = "integrations:walmart-monitor:write"
WALMART_MONITOR_TARGETS_PATH: Final = "/api/integrations/walmart-monitor/targets"
WALMART_MONITOR_TARGETS_PRINCIPAL_ID: Final = "walmart-monitor-targets-service"
WALMART_MONITOR_TARGETS_READ_PERMISSION: Final = "integrations:walmart-monitor:read"
_PREVIEW_PERMISSIONS: Final = frozenset(
    {
        # Read-only page grants are explicit because canonical request-policy
        # checks never fall back to the broader legacy keys below.
        "page:products:product-management:view",
        "page:products:listing-management:view",
        "page:sales:daily-sales:view",
        "page:sales:order-profit:view",
        "page:aftersales:refund-management:view",
        "page:warehouse:wfs-fee-alert:view",
        "page:settings:fee-rules:view",
        "page:pmc:purchase-board:view",
        "page:pmc:domestic-warehouse-board:view",
        "page:operations:plan:view",
        "page:data-center:task-center:view",
        "products:read",
        "products:pricing_rules:read",
        "products:cost:read",
        "integrations:read",
        "integrations:raw_metadata:read",
        "integrations:update",
        "integrations:execute",
        "sales:daily-sales:read",
        "aftersales:refund-management:read",
        "warehouse:wfs-fee-alert:read",
        "business-rules:read",
        "business-rules:write",
        "business-rules:execute",
        "pmc:purchase:read",
        "pmc:domestic-batch:read",
        "operations:plan:read",
        "operations:plan:write",
    }
)
_PREVIEW_PATH_PREFIXES: Final = frozenset(
    {
        "/api/product-management/",
        "/api/data-pages/",
        "/api/sales/",
        "/api/after-sales/",
        "/api/listings/",
        "/api/warehouse/",
        "/api/business-rules/",
        "/api/pmc/",
        "/api/operations/",
        "/api/operations/plans/",
        "/api/integrations/sync-runs/",
    }
)
_PREVIEW_READ_PATHS: Final[frozenset[str]] = frozenset(
    {
        "/api/user-table-views/product-management",
        "/api/integrations/interfaces",
        "/api/integrations/sync-configs",
        "/api/integrations/sync-runs",
    }
)
_PREVIEW_WRITE_PATHS: Final[frozenset[str]] = frozenset(
    {
        "/api/business-rules/store-commissions",
        "/api/business-rules/store-commissions/deactivate",
        "/api/business-rules/store-commissions/recalculate",
        "/api/operations/plans/import",
        "/api/listings/tags",
        "/api/listings/tags/batch-set",
    }
)
_PREVIEW_WRITE_PATH_PREFIXES: Final[frozenset[str]] = frozenset(
    {
        "/api/operations/plans/products/",
        "/api/listings/tags/",
        "/api/listings/walmart/",
        "/api/integrations/sync-configs/",
        "/api/integrations/sync-runs/",
    }
)
_PREVIEW_WRITE_METHODS: Final[frozenset[str]] = frozenset({"POST", "PATCH", "PUT", "DELETE"})
_LOGGER = logging.getLogger(__name__)


def _constant_time_ascii_equals(provided: str, expected: SecretStr) -> bool:
    try:
        provided_bytes = provided.encode("ascii")
        expected_bytes = expected.get_secret_value().encode("ascii")
        return secrets.compare_digest(provided_bytes, expected_bytes)
    except (UnicodeEncodeError, TypeError, ValueError):
        return False


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: str
    permissions: frozenset[str] = frozenset()
    is_super_admin: bool = False

    @property
    def is_business_super_admin(self) -> bool:
        """Only a persisted IAM identity can override personal scope and reviewer limits."""
        return self.is_super_admin and self.user_id.isdecimal() and int(self.user_id) > 0

    def __post_init__(self) -> None:
        if not self.user_id or self.user_id != self.user_id.strip():
            raise ValueError("user_id must be a non-empty canonical value")
        if any(not key or key != key.strip() for key in self.permissions):
            raise ValueError("permission keys must be non-empty canonical values")


def get_optional_principal(request: Request) -> Principal | None:
    """Return the temporary preview principal or fail closed."""
    authorization = request.headers.get("Authorization")
    path = request.scope.get("path")
    if isinstance(path, str) and path.startswith("/api/ads/billing/device/"):
        from app.modules.ads_billing.task import local

        expected = os.environ.get("ADS_PILOT_DEVICE_TOKEN", "")
        if (
            local()
            and len(expected) >= 40
            and expected.isascii()
            and authorization
            and authorization.isascii()
            and secrets.compare_digest(authorization, "Bearer " + expected)
        ):
            return Principal(
                user_id="ads-pilot-device",
                permissions=frozenset({"device:ads:billing:collect"}),
            )
        return None
    is_monitor_ingest = request.method == "POST" and path == WALMART_MONITOR_INGEST_PATH
    is_monitor_targets = request.method == "GET" and path == WALMART_MONITOR_TARGETS_PATH
    if is_monitor_ingest or is_monitor_targets:
        if not authorization or not authorization.startswith("Bearer "):
            return None
        supplied_token = authorization.removeprefix("Bearer ").strip()
        if not supplied_token:
            return None
        try:
            settings = get_settings()
        except SettingsError:
            return None
        if is_monitor_ingest:
            configured_token = settings.walmart_monitor_ingest_token
            configured = settings.walmart_monitor_ingest_configured
            principal_id = WALMART_MONITOR_PRINCIPAL_ID
            permission = WALMART_MONITOR_WRITE_PERMISSION
        else:
            configured_token = settings.walmart_monitor_targets_token
            configured = settings.walmart_monitor_targets_configured
            principal_id = WALMART_MONITOR_TARGETS_PRINCIPAL_ID
            permission = WALMART_MONITOR_TARGETS_READ_PERMISSION
        if (
            not configured
            or configured_token is None
            or not _constant_time_ascii_equals(supplied_token, configured_token)
        ):
            return None
        return Principal(
            user_id=principal_id,
            permissions=frozenset({permission}),
        )

    if authorization and authorization.startswith("Bearer "):
        access_token = authorization.removeprefix("Bearer ").strip()
        if access_token:
            from app.modules.iam.service import resolve_principal_from_token

            # Invalid or expired credentials return None from the resolver. Database and
            # infrastructure failures must propagate to the safe 5xx handler instead of
            # being misclassified as an anonymous 401 response.
            try:
                token_principal = resolve_principal_from_token(access_token)
            except Exception as exc:
                _LOGGER.error(
                    "auth_resolution_failed request_id=%s stage=resolve_principal "
                    "exception_type=%s",
                    get_request_id(request),
                    type(exc).__name__,
                )
                raise
            if token_principal is not None:
                return token_principal

    path_allowed = isinstance(path, str) and (
        any(path.startswith(prefix) for prefix in _PREVIEW_PATH_PREFIXES)
        or path in _PREVIEW_READ_PATHS
    )
    # Explicit local Decodo research opt-in. Preview credentials remain mandatory.
    # The special-case is unavailable in production and does not grant broad writes.
    decodo_local_preview_write_allowed = (
        request.method == "POST"
        and path
        in {
            "/api/keyword-planning/products/confirm",
            "/api/keyword-planning/amazon/research",
        }
        and os.getenv("APP_ENV", "").strip().lower() == "local"
        and os.getenv("DECODO_LOCAL_TEST_MODE", "").strip() == "1"
        and os.getenv("DECODO_LOCAL_TEST_ENABLE_REAL_CALLS", "").strip() == "1"
    )
    write_allowed = (
        request.method in _PREVIEW_WRITE_METHODS
        and isinstance(path, str)
        and (
            path in _PREVIEW_WRITE_PATHS
            or any(path.startswith(prefix) for prefix in _PREVIEW_WRITE_PATH_PREFIXES)
            or decodo_local_preview_write_allowed
        )
    )
    operation_plan_mutation_allowed = (
        request.method in {"POST", "PATCH"}
        and isinstance(path, str)
        and path.startswith("/api/operations/plans/")
    )
    if not (
        (request.method == "GET" and path_allowed)
        or write_allowed
        or operation_plan_mutation_allowed
    ):
        return None
    try:
        settings = get_settings()
    except SettingsError:
        return None
    configured = settings.product_management_preview_auth_token
    supplied = request.headers.get(PREVIEW_AUTH_HEADER)
    if (
        not settings.product_management_preview_auth_configured
        or configured is None
        or supplied is None
    ):
        return None
    if not _constant_time_ascii_equals(supplied, configured):
        return None
    return Principal(user_id=PREVIEW_PRINCIPAL_ID, permissions=_PREVIEW_PERMISSIONS)


def require_principal(
    principal: Annotated[Principal | None, Depends(get_optional_principal)],
) -> Principal:
    if principal is None:
        raise ApiError(code=ErrorCode.UNAUTHORIZED, status_code=401)
    return principal


def enforce_protected_by_default(
    request: Request,
    principal: Annotated[Principal | None, Depends(get_optional_principal)],
) -> None:
    path = request.scope.get("path")
    if path in PUBLIC_ENDPOINT_PATHS or path in PUBLIC_AUTH_ENDPOINT_PATHS:
        return
    if (
        request.method == "GET"
        and isinstance(path, str)
        and any(path.startswith(prefix) for prefix in PUBLIC_GET_ENDPOINT_PREFIXES)
    ):
        return
    if principal is None:
        raise ApiError(code=ErrorCode.UNAUTHORIZED, status_code=401)
