from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app.modules.integration_sync.models import IntegrationInterface, IntegrationSyncConfig

from .client import ENDPOINT, check

SYNC = "shopifyProducts"
PUBLISH = "shopifyAutoPublish"
LABELS = {SYNC: "Shopify 商品同步", PUBLISH: "Shopify 自动上架"}
PREFIX = "shopify:"


def contract(key):
    # The registry requires distinct method/path pairs. Fragments are local operation identifiers.
    return dict(
        provider="shopify",
        interface_key=key,
        method="POST",
        endpoint_path=ENDPOINT + "#" + key,
        request_kind="offset_page",
        handler_key="shopify." + key + ".v1",
        contract_version="v1",
    )


def matches(interface):
    key = interface.interface_key
    return key in LABELS and all(getattr(interface, k, None) == v for k, v in contract(key).items())


def register(session, store_id, enabled):
    ref = PREFIX + str(store_id)
    for key, label in LABELS.items():
        session.execute(
            insert(IntegrationInterface)
            .values(id=uuid4(), **contract(key), display_name=label, outbound_enabled=True)
            .on_conflict_do_nothing()
        )
        interface = session.scalar(
            sa.select(IntegrationInterface).filter_by(provider="shopify", interface_key=key)
        )
        check(interface and matches(interface), "SHOPIFY_CONTRACT_CONFLICT")
        stmt = insert(IntegrationSyncConfig).values(
            id=uuid4(),
            interface_id=interface.id,
            source_account_ref=ref,
            is_enabled=enabled and key == SYNC,
            schedule_enabled=False,
            schedule_timezone="UTC",
            max_attempts=1,
        )
        changes = dict(
            is_enabled=enabled and key == SYNC,
            schedule_enabled=False,
            next_run_at=None,
            updated_at=sa.func.now(),
        )
        session.execute(
            stmt.on_conflict_do_update(
                index_elements=["interface_id", "source_account_ref"], set_=changes
            )
        )
