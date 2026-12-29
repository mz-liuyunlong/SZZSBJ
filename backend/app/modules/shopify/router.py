from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.core.api import ApiError, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import require_super_admin
from app.db.session import get_session_factory
from app.modules.integration_sync.models import IntegrationInterface, IntegrationSyncConfig
from app.modules.woocommerce_config.models import WooCommerceStore
from app.modules.woocommerce_config.service import WooCommerceConfigError, _encrypt
from app.modules.woocommerce_products.auto_publish_policy import BRAND, bindable
from app.modules.woocommerce_products.task_center import allowed_write_target

from .client import HOST_PATTERN, Client, Fault, check
from .contracts import PREFIX, register
from .schema_0161 import catalog, claims, stores

router = APIRouter(prefix="/api/system-config/shopify/stores", tags=["Shopify"])
Admin = Annotated[Principal, Depends(require_super_admin)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(pattern="^" + HOST_PATTERN + "$")
    version: int = Field(ge=0)
    client_id: SecretStr | None = Field(default=None, repr=False, min_length=1, max_length=255)
    client_secret: SecretStr | None = Field(default=None, repr=False, min_length=1, max_length=512)
    enabled: bool = False


class View(BaseModel):
    id: UUID
    brand: str
    host: str
    version: int
    domain: str | None
    publication: str | None
    enabled: bool
    tested_at: datetime | None
    last_test_code: str | None
    synced_at: datetime | None


class Settings(BaseModel):
    shops: list[View]
    woo_id: UUID | None
    schedules: dict[str, bool]
    count: int
    reviews: list[dict[str, str]]


class Binding(BaseModel):
    previous: UUID | None
    store_id: UUID | None
    store_url: str | None


@contextmanager
def writing():
    try:
        allowed_write_target()
        with get_session_factory()() as session, session.begin():
            yield session
    except Fault as exc:
        raise ApiError(code=str(exc), status_code=409) from None
    except WooCommerceConfigError as exc:
        raise ApiError(code=exc.code, status_code=409) from None
    except sa.exc.IntegrityError:
        raise ApiError(code="SHOPIFY_STORE_CONFLICT", status_code=409) from None


def binding(session):
    return session.scalar(sa.select(WooCommerceStore.id).filter_by(publish_brand=BRAND))


@router.get("", operation_id="listShopifyStores")
def read(request: Request, principal: Admin) -> SuccessEnvelope[Settings, None]:
    with get_session_factory()() as s:
        rows = s.execute(sa.select(stores)).mappings().all()
        schedules = {}
        reviews = []
        count = 0
        for row in rows:
            sid = row["id"]
            count = s.scalar(
                sa.select(sa.func.count())
                .select_from(catalog)
                .where(catalog.c.store_id == sid, catalog.c.seen_at == row["synced_at"])
            )
            for task, active in s.execute(
                sa.select(
                    IntegrationInterface.interface_key,
                    IntegrationSyncConfig.is_enabled & IntegrationSyncConfig.schedule_enabled,
                )
                .join(
                    IntegrationSyncConfig,
                    IntegrationInterface.id == IntegrationSyncConfig.interface_id,
                )
                .where(IntegrationSyncConfig.source_account_ref == PREFIX + str(sid))
            ):
                schedules[task] = active
            reviews = [
                dict(item_id=item, state=state)
                for item, state in s.execute(
                    sa.select(claims.c.item_id, claims.c.state)
                    .where(
                        claims.c.store_id == sid,
                        claims.c.state.notin_(["VERIFIED", "DRAFT", "SUBMITTING", "EXISTING"]),
                    )
                    .order_by(claims.c.item_id)
                )
            ]
        return success_response(
            request,
            data=Settings(
                shops=[View.model_validate(row) for row in rows],
                woo_id=binding(s),
                schedules=schedules,
                count=count,
                reviews=reviews,
            ),
            meta=None,
        )


@router.put("/woo-binding", operation_id="bindBrandWooStore")
def bind(request: Request, payload: Binding, principal: Admin) -> SuccessEnvelope[bool, None]:
    with writing() as s:
        s.execute(sa.text("SELECT pg_advisory_xact_lock(hashtextextended('woo-brand-binding',0))"))
        check(binding(s) == payload.previous, "WOO_BINDING_STALE")
        values = dict(updated_at=datetime.now(UTC), updated_by=principal.user_id)
        if payload.previous:
            s.execute(
                sa.update(WooCommerceStore)
                .filter_by(id=payload.previous)
                .values(**values, publish_brand=None)
            )
        if payload.store_id:
            row = s.get(WooCommerceStore, payload.store_id, with_for_update=True)
            check(
                row
                and row.last_test_ok
                and row.store_url == payload.store_url
                and bindable(row.store_url.removeprefix("https://")),
                "WOO_BINDING_INVALID",
            )
            row.publish_brand = BRAND
            row.updated_by = principal.user_id
    return success_response(request, data=True, meta=None)


def current(s, store_id):
    row = s.execute(sa.select(stores).filter_by(id=store_id)).mappings().first()
    if not row:
        raise ApiError(code="SHOPIFY_NOT_FOUND", status_code=404)
    return row


def update(s, row, actor, **values):
    saved = (
        s.execute(
            stores.update()
            .filter_by(id=row["id"], version=row["version"])
            .values(
                **values, version=row["version"] + 1, updated_at=datetime.now(UTC), updated_by=actor
            )
            .returning(stores)
        )
        .mappings()
        .first()
    )
    check(saved, "SHOPIFY_VERSION_CONFLICT")
    return View.model_validate(saved)


@router.post("", operation_id="createShopifyStore")
def create(request: Request, payload: Input, principal: Admin) -> SuccessEnvelope[View, None]:
    with writing() as s:
        check(
            payload.client_id
            and payload.client_secret
            and not payload.enabled
            and payload.version == 0,
            "SHOPIFY_CREDENTIALS_REQUIRED",
        )
        row = (
            s.execute(
                stores.insert()
                .values(
                    id=uuid4(),
                    host=payload.host,
                    brand=BRAND,
                    version=1,
                    client_cipher=_encrypt(payload.client_id.get_secret_value()),
                    secret_cipher=_encrypt(payload.client_secret.get_secret_value()),
                    updated_at=datetime.now(UTC),
                    updated_by=principal.user_id,
                )
                .returning(stores)
            )
            .mappings()
            .one()
        )
        return success_response(request, data=View.model_validate(row), meta=None)


@router.put("/{store_id}", operation_id="updateShopifyStore")
def edit(
    request: Request, store_id: UUID, payload: Input, principal: Admin
) -> SuccessEnvelope[View, None]:
    with writing() as s:
        row = current(s, store_id)
        check(row["version"] == payload.version, "SHOPIFY_VERSION_CONFLICT")
        if payload.host != row["host"]:
            check(payload.client_id and payload.client_secret, "SHOPIFY_CREDENTIALS_REQUIRED")
        changes = {}
        for field, value in [
            ("client_cipher", payload.client_id),
            ("secret_cipher", payload.client_secret),
        ]:
            if value:
                changes[field] = _encrypt(value.get_secret_value())
        if changes:
            changes.update(
                tested_at=None, last_test_code=None, synced_at=None, publication=None, domain=None
            )
        check(
            not payload.enabled or (not changes and row["last_test_code"] == "OK"),
            "SHOPIFY_TEST_REQUIRED",
        )
        value = update(
            s, row, principal.user_id, enabled=payload.enabled, host=payload.host, **changes
        )
        if changes or payload.enabled != row["enabled"]:
            register(s, store_id, payload.enabled)
        return success_response(request, data=value, meta=None)


@router.post("/{store_id}/test", operation_id="testShopifyStore")
def probe(request: Request, store_id: UUID, principal: Admin) -> SuccessEnvelope[View, None]:
    with writing() as s:
        row = current(s, store_id)
        check(not row["enabled"], "SHOPIFY_DISABLE_BEFORE_TEST")
        try:
            result = Client(row).verify()
            code = "OK"
        except Fault as exc:
            result = {}
            code = str(exc)
        except (KeyError, TypeError, ValueError):
            result = {}
            code = "SHOPIFY_RESPONSE_INVALID"
        value = update(
            s,
            row,
            principal.user_id,
            tested_at=datetime.now(UTC),
            last_test_code=code,
            synced_at=None,
            **result,
        )
        return success_response(request, data=value, meta=None)
