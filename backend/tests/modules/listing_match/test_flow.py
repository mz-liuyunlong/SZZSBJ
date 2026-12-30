import base64
import json
from decimal import Decimal
from types import SimpleNamespace as N
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal
from app.core.permission_policy_v2 import permission_for_request
from app.integrations.walmart.unified_api import reviewed_registry
from app.modules.listing_match import service as svc
from app.modules.listing_match.models import Match, now
from app.modules.listing_match.provider import Exists, Later, Remote, Stop, Unknown
from app.modules.listing_match.tasks import step


def make():
    return Match(
        id=uuid4(),
        source_code="CN2602",
        target_code="HK2615",
        actor_id="7",
        item_id="12345",
        gtin="00450367602490",
        msku="X-1U",
        sku="X",
        price=Decimal("41.39"),
        phase="match",
        status="running",
        attempt=1,
        history=[],
        quantity=15,
        snapshot=dict(
            gtin="00450367602490",
            source_msku="X-1B",
            title="15 Pack Jars",
            brand="Example",
            image="https://i5.walmartimages.com/asr/x.jpeg",
            measures=["945", "55", "14", "13"],
        ),
    )


class Gateway:
    def __init__(self, job, monkeypatch):
        monkeypatch.setenv("SZZSBJ_WALMART_FILE_STAGE_APPROVED", "1")
        self.registry = reviewed_registry()
        self.ledger = N(status=lambda k: None, pending_attempt=lambda k: None)
        self.writes = []
        self.j = job
        self.stock = 0
        self.itemid = job.item_id
        self.fail = False
        self.exists = False
        self.ready = True

    def call(self, store, op, *, actor, params, body=None, idempotency_key=None):
        j = self.j
        assert store in actor.store_codes and op in actor.operations
        self.registry.prepare(op, params=params, body=body, allow_writes=body is not None)
        if body:
            assert store == j.target_code
            self.writes.append(
                (op, json.loads(base64.b64decode(body["file"]["data_base64"])), idempotency_key)
            )
            result = {"feedId": "test@" + j.phase}
        elif op == "item_get":
            src = store == j.source_code
            if not src and not self.writes and not self.exists:
                return N(status_code=404, ok=False)
            result = dict(
                ItemResponse=[
                    dict(
                        mart="WALMART_US",
                        sku=j.snapshot["source_msku"] if src else j.msku,
                        lifecycleStatus="ACTIVE",
                        publishedStatus="PUBLISHED",
                        itemId=j.item_id if src else self.itemid,
                        gtin=j.gtin,
                        wpid="ABC",
                        productName="15 Pack Jars",
                        productType="Food Storage Jars & Containers",
                        condition="New",
                        price=dict(currency="USD", amount=float(j.price)),
                        availability="Out_of_stock",
                        variantGroupId="A",
                        variantGroupInfo=dict(
                            groupingAttributes=[dict(name="count_per_pack", value="15")]
                        ),
                    )
                ]
            )
        elif op == "shipping_shipnodes_list":
            result = [dict(shipNode="123", nodeType="PHYSICAL", status="ACTIVE")]
        elif op == "wfs_inventory":
            rows = (
                [
                    dict(
                        itemInformation=dict(
                            itemID=j.item_id, sku=j.msku, gtin=j.gtin, brand="Example"
                        ),
                        inventoryData=dict(
                            publishingStatus="Published",
                            itemLifecycle="Active",
                            availableUnits=0,
                            reservedUnits=0,
                            onhandUnits=0,
                            inboundUnits=0,
                        ),
                    )
                ]
                if len(self.writes) == 2
                else []
            )
            result = dict(headers=dict(totalCount=len(rows)), payload=dict(inventory=rows))
        elif op == "inventory_by_sku_nodes":
            result = dict(
                sku=j.msku,
                nodes=[
                    dict(
                        shipNode="123",
                        inputQty=dict(amount=self.stock),
                        availToSellQty=0,
                        reservedQty=dict(amount=0),
                    )
                ],
            )
        elif op == "feed_item_status":
            result = dict(
                feedId=j.feed_id,
                feedStatus="PROCESSED" if self.ready else "RECEIVED",
                itemsReceived=1,
                itemsSucceeded=int(not self.fail),
                itemsFailed=int(self.fail),
                itemDetails=dict(
                    itemIngestionStatus=[
                        dict(
                            sku=j.msku,
                            itemid="",
                            ingestionStatus="ERROR" if self.fail else "SUCCESS",
                        )
                    ]
                ),
            )
        else:
            raise AssertionError(op)
        return N(ok=True, http_ok=True, status_code=200, data=result)


def test_success(monkeypatch):
    j = make()
    g = Gateway(j, monkeypatch)
    for _ in range(4):
        step(g, j, Remote(g, j))
    assert j.status == "success"
    (a, fb, k1), (b, wfs, k2) = g.writes
    assert k1 != k2 and (a, b) == ("feed_submit_mp_item_match", "feed_submit_omni_wfs")
    row = fb["MPItem"][0]["Item"]
    assert row["ShippingWeight"] == 2.083 and row["inventory"] == [
        dict(fulfillmentCenterID="123", quantity=0)
    ]
    item = wfs["SupplierItem"][0]
    each = item["TradeItem"]["each"]
    assert each == dict(eachDepth=21.6, eachWidth=5.5, eachHeight=5.1, eachWeight=2.0834)
    assert all(type(each[k]) is float for k in ("eachDepth", "eachWidth", "eachHeight"))
    assert item["Orderable"]["price"] == 41.39
    assert next(iter(item["Visible"].values()))["netContent"]["productNetContentMeasure"] == 15


@pytest.mark.parametrize(
    "attr,value,error", [("stock", 3, Stop), ("itemid", "222", Stop), ("ready", False, Later)]
)
def test_block_conversion(monkeypatch, attr, value, error):
    j = make()
    g = Gateway(j, monkeypatch)
    step(g, j, Remote(g, j))
    setattr(g, attr, value)
    with pytest.raises(error):
        step(g, j, Remote(g, j))
    assert j.phase == "match" and j.feed_id and len(g.writes) == 1


def test_wfs_retry(monkeypatch):
    j = make()
    g = Gateway(j, monkeypatch)
    for _ in range(3):
        step(g, j, Remote(g, j))
    g.fail = True
    g.writes.pop()
    step(g, j, Remote(g, j))
    assert j.status == "failed" and j.phase == "convert" and j.attempt == 2 and not j.feed_id
    g.fail = False
    j.status = "running"
    step(g, j, Remote(g, j))
    assert g.writes[-1][0] == "feed_submit_omni_wfs"


def test_guard(monkeypatch):
    j = make()
    g = Gateway(j, monkeypatch)
    g.exists = True
    with pytest.raises(Exists):
        step(g, j, Remote(g, j))
    j.quantity = 10
    with pytest.raises(Stop):
        step(g, j, Remote(g, j))
    g.ledger.status = lambda k: "unknown"
    with pytest.raises(Unknown):
        step(g, j, Remote(g, j))
    assert not g.writes
    with pytest.raises(ApiError):
        svc.Access(None, Principal("8", frozenset({svc.PAGE})), {"acct"})
    for suffix in ("preview", "submit", "retry", "records", "recheck/1"):
        assert (
            permission_for_request(
                "GET" if suffix == "records" else "POST",
                "/api/listings/cross-sell/" + suffix,
                svc.PAGE,
            )
            == svc.ACTION
        )


def test_pg_dedup_and_scope(monkeypatch, listing_db):
    from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
    from tests.db.test_domestic_chain_postgresql import _alembic

    url = admin_url()
    name = create_database(url, "match")
    engine = create_engine(url.set(database=name))
    try:
        migration = _alembic(url, name, "head")
        assert migration.returncode == 0, migration.stderr[-800:]
        with Session(engine, expire_on_commit=False) as db:
            monkeypatch.setattr(
                svc, "reviewed_store_id_map", lambda: {"1": "CN2602", "2": "HK2615", "3": "HK2614"}
            )
            monkeypatch.setattr(
                svc.RbacRepository,
                "get_user",
                lambda *a: dict(is_active=True, display_name="fixture"),
            )
            monkeypatch.setattr(svc, "snapshot", lambda db, row: make().snapshot)
            a = svc.Access(db, Principal("7", frozenset({"*"})), {"acct"})
            for sid in ("1", "2", "3"):
                db.add(
                    svc.Store(
                        source_account_ref="acct",
                        store_id=sid,
                        platform_code="walmart",
                        platform_code_raw="10008",
                        is_sync=True,
                        synced_at=now(),
                    )
                )
            x = svc.Listing(
                source_account_ref="acct",
                store_id="1",
                item_id="12345",
                local_sku="X",
                gtin=make().gtin,
                calculated_at=now(),
            )
            db.add(x)
            db.commit()
            payload = svc.Submit(
                batch_id=uuid4(),
                confirmed=True,
                targets=["1", "2", "3"],
                lines=[
                    svc.Line(
                        listing_id=x.id,
                        sku="X",
                        source_id="1",
                        item_id="12345",
                        msku="X-1U",
                        price=Decimal("41.39"),
                        quantity=15,
                        overrides={"3": Decimal("39.99")},
                        destinations={"2": "HK2615", "3": "HK2614"},
                    )
                ],
            )
            with monkeypatch.context() as missing:

                def incomplete(db, row):
                    return svc.dimensions_cm(svc.Pack())

                missing.setattr(svc, "snapshot", incomplete)
                assert svc.submit(a, payload)["queued"] == 0
                failures = db.scalars(select(Match).where(Match.status == "released")).all()
                assert len(failures) == 2
                assert all("产品管理补充" in j.reason and not j.feed_id for j in failures)
            payload.batch_id = uuid4()
            assert svc.submit(a, payload)["queued"] == 2
            assert svc.submit(a, payload)["queued"] == 0
            payload.batch_id = uuid4()
            assert svc.submit(a, payload)["queued"] == 0
            assert dict(
                db.execute(
                    select(Match.target_id, Match.price).where(Match.status == "running")
                ).all()
            ) == {"2": Decimal("41.39"), "3": Decimal("39.99")}
            # Closing the browser between steps must not prevent a fresh worker resuming.
            from sqlalchemy.orm import sessionmaker

            from app.modules.listing_match import tasks

            factory = sessionmaker(engine, expire_on_commit=False)
            item = db.scalar(select(Match).where(Match.target_id == "2", Match.status == "running"))
            item_id = item.id
            gw = Gateway(item, monkeypatch)
            gw.delegated_stores = {"HK2615"}
            monkeypatch.setattr(tasks, "build_production_gateway", lambda factory: gw)
            monkeypatch.setattr(tasks, "public_execution_mode", lambda env: "protected-shared")
            monkeypatch.setattr(
                tasks, "check_scope", lambda current, j: svc.Access(current, a.user, a.accounts)
            )
            monkeypatch.setattr(tasks, "snapshot", svc.snapshot)
            db.commit()
            for _ in range(4):
                with factory.begin() as other:
                    current = other.get(Match, item_id)
                    gw.j = current
                    tasks.process(other, current, factory)
            db.expire_all()
            assert db.get(Match, item_id).status == "success"
            assert len(gw.writes) == 2
            from app.modules.listing_match import router

            monkeypatch.setattr(router, "result", lambda request, data: data)
            check = db.scalar(
                select(Match).where(Match.target_id == "3", Match.status == "running")
            )
            check.status = "review"
            db.commit()
            report = router.records(None, a, page=1, keyword="", status="running")
            assert report["total"] == 1 and report["items"][0]["can_check"]
            assert not report["items"][0]["retryable"]
            with pytest.raises(ApiError):
                router.retry(None, a, svc.Retry(ids=[check.id], confirmed=True))
            a.stores = {"1", "2"}
            with pytest.raises(ApiError):
                router.recheck(None, a, check.id)
            a.stores = {"1", "2", "3"}
            assert router.recheck(None, a, check.id)["queued"] == 1
            assert check.status == "checking"
            with pytest.raises(ApiError):
                router.recheck(None, a, check.id)
            a.stores = {"1", "2"}
            assert all(r.target_id != "3" for r in db.scalars(a.scope(select(Match))))
            with pytest.raises(ApiError):
                svc.submit(a, payload)
    finally:
        engine.dispose()
        drop_database(url, name)


@pytest.mark.parametrize(
    "package,product,expected",
    [
        (("55", "1.27", "2.54"), ("12", "13", "14"), (21.6, 0.5, 1.0)),
        ((None, "14", "13"), ("0.254", "1.397", "2.5399"), (0.1, 0.5, 0.9)),
        (("55", "14", "13"), ("30", "20", "10"), (21.6, 5.5, 5.1)),
        ((None, "14", "13"), ("30", "20", "10"), (11.8, 7.8, 3.9)),
        (("55", "0", "13"), ("5.0799", "5.08", "5.0801"), (1.9, 2.0, 2.0)),
        ((None, None, None), ("2.54", "7.62", "25.4"), (1, 3, 10)),
    ],
)
def test_dimension_priority_and_truncation(package, product, expected):
    info = svc.Pack()
    for prefix, values in (("package", package), ("product", product)):
        for axis, value in zip(("length", "width", "height"), values, strict=True):
            setattr(info, f"{prefix}_{axis}_cm", Decimal(value) if value else None)
    assert tuple(map(svc.dimension_inches, svc.dimensions_cm(info))) == expected


def test_never_mix_axes_or_substitute_carton_or_send_zero():
    p = svc.Pack(
        package_length_cm=Decimal("10"),
        package_height_cm=Decimal("15"),
        product_width_cm=Decimal("12"),
        box_length_cm=Decimal("30"),
        box_width_cm=Decimal("30"),
        box_height_cm=Decimal("30"),
    )
    with pytest.raises(svc.DimensionError, match="产品管理补充"):
        svc.dimensions_cm(p)
    p.package_width_cm = Decimal("0.2539")
    with pytest.raises(svc.DimensionError, match="换算后为 0 英寸"):
        svc.dimensions_cm(p)


def test_mixed_dimension_feed(monkeypatch):
    j = make()
    j.snapshot["measures"] = ["945", "5.0799", "2.54", "1.397"]
    gw = Gateway(j, monkeypatch)
    for _ in range(3):
        step(gw, j, Remote(gw, j))
    each = gw.writes[1][1]["SupplierItem"][0]["TradeItem"]["each"]
    assert each == dict(eachDepth=1.9, eachWidth=1.0, eachHeight=0.5, eachWeight=2.0834)


@pytest.mark.parametrize(
    "field,value,error",
    [
        ("publishedStatus", "UNPUBLISHED", Later),
        ("lifecycleStatus", "RETIRED", Later),
        ("publishingStatus", "Unpublished", Later),
        ("itemLifecycle", "Retired", Later),
        ("inputQty", 9, Stop),
        ("reservedQty", 1, Stop),
        ("availToSellQty", 1, Stop),
        ("reservedQty", None, Stop),
        ("reservedUnits", 1, Stop),
    ],
)
def test_final_requires_live_offer_and_zero_nodes(monkeypatch, field, value, error):
    job = make()
    g = Gateway(job, monkeypatch)
    for _ in range(3):
        step(g, job, Remote(g, job))
    original = g.call

    def changed(store, op, **kwargs):
        r = original(store, op, **kwargs)
        if op == "item_get" and store == job.target_code:
            r.data["ItemResponse"][0][field] = value
        elif op == "wfs_inventory":
            r.data["payload"]["inventory"][0]["inventoryData"][field] = value
        elif op == "inventory_by_sku_nodes":
            r.data["nodes"][0][field] = value
        return r

    g.call = changed
    with pytest.raises(error):
        step(g, job, Remote(g, job))
    assert job.feed_id and job.status != "success"
    g.call = original
    step(g, job, Remote(g, job))
    assert job.status == "success" and len(g.writes) == 2


@pytest.mark.parametrize("phase", ["match", "convert"])
@pytest.mark.parametrize("status", ["ERROR", "FAILED"])
def test_file_rejected_before_item_processing(monkeypatch, phase, status):
    j = make()
    g = Gateway(j, monkeypatch)
    if phase == "convert":
        for _ in range(2):
            step(g, j, Remote(g, j))
    j.feed_id = "rejected"
    original = g.call
    payload = dict(feedStatus=status, feedId=j.feed_id, itemsSucceeded=1)

    def read(store, op, **kwargs):
        if op == "feed_item_status":
            return N(ok=True, status_code=200, data=payload)
        return original(store, op, **kwargs)

    g.call = read
    with pytest.raises(Unknown):
        step(g, j, Remote(g, j))
    if status == "ERROR":
        del payload["itemsSucceeded"]
        with pytest.raises(Unknown):
            step(g, j, Remote(g, j))
    payload.update(itemsSucceeded=0, itemsFailed=0, itemsReceived=0)
    if phase == "match":
        g.exists = True
        with pytest.raises(Unknown):
            step(g, j, Remote(g, j))
        g.exists = False
    old_key = j.key
    step(g, j, Remote(g, j))
    assert j.status == ("released" if phase == "match" else "failed")
    assert not j.feed_id and j.key != old_key and j.phase == phase
    j.status = "running"
    step(g, j, Remote(g, j))
    assert [r[0] for r in g.writes] == ["feed_submit_mp_item_match"] + (
        ["feed_submit_omni_wfs"] if phase == "convert" else []
    )


def test_refresh_rechecks_identity_and_preserves_history(monkeypatch):
    j = make()
    j.phase = "convert"
    j.source_id = "1"
    j.target_id = "2"
    before = j.snapshot.copy()
    row = N(store_id="1", item_id=j.item_id, local_sku=j.sku)
    monkeypatch.setattr(
        svc,
        "source_rows",
        lambda *_: (
            j.source_account_ref,
            {j.listing_id: row},
            {"1": (j.source_code,), "2": (j.target_code,)},
        ),
    )
    updated = dict(before, brand="Fixed", measures=["945", "56", "14", "13"])
    monkeypatch.setattr(svc, "snapshot", lambda *_: updated)
    j.feed_id = "keep"
    svc.refresh_for_retry(None, j)
    assert j.snapshot == before
    j.feed_id = None
    svc.refresh_for_retry(N(db=None), j)
    assert j.history[-1]["previous_snapshot"] == before and j.snapshot == updated
    assert j.phase == "convert" and j.price == Decimal("41.39")
    for key in ["source_msku", "gtin"]:
        monkeypatch.setattr(
            svc, "snapshot", lambda *_, field=key: dict(updated, **{field: "other"})
        )
        with pytest.raises(ApiError):
            svc.refresh_for_retry(N(db=None), j)
    g = Gateway(j, monkeypatch)
    g.exists = True
    step(g, j, Remote(g, j))
    [(operation, body, _)] = g.writes
    assert operation == "feed_submit_omni_wfs"
    item = body["SupplierItem"][0]
    assert next(iter(item["Visible"].values()))["brand"] == "Fixed"
    assert item["TradeItem"]["each"]["eachDepth"] == 22.0


def test_new_price_ends_in_nine():
    from pydantic import TypeAdapter, ValidationError

    from app.modules.listing_match.service import Price

    adapter = TypeAdapter(Price)
    assert adapter.validate_python("41.39") == Decimal("41.39")
    for price in ("41.38", "41.90", "41.399"):
        with pytest.raises(ValidationError):
            adapter.validate_python(price)


@pytest.mark.parametrize(
    "field,value",
    [
        ("itemsReceived", 2),
        ("itemsFailed", True),
        ("itemsSucceeded", 1),
        ("feedId", "other"),
        ("feedType", "OMNI_WFS"),
        ("itemid", "other"),
        ("sku", "other"),
        (
            "productIdentifiers",
            {"productIdentifier": [{"productIdType": "GTIN", "productId": "wrong"}]},
        ),
    ],
)
def test_conflicting_rejection_never_releases(monkeypatch, field, value):
    j = make()
    g = Gateway(j, monkeypatch)
    step(g, j, Remote(g, j))
    key = j.key
    g.fail = True
    orig = g.call

    def read(store, op, **kw):
        res = orig(store, op, **kw)
        if op == "feed_item_status":
            data = res.data
            if field in ("itemid", "sku", "productIdentifiers"):
                data = data["itemDetails"]["itemIngestionStatus"][0]
            data[field] = value
        return res

    g.call = read
    with pytest.raises(Unknown):
        step(g, j, Remote(g, j))
    assert j.key == key and j.feed_id and len(g.writes) == 1


@pytest.mark.parametrize(
    "ledger,exists,status",
    [
        ("unknown", False, "review"),
        ("attempting", True, "review"),
        (None, False, "review"),
        ("failed", False, "released"),
        ("failed", True, "review"),
        ("ok", True, "running"),
        ("unknown", True, "running"),
    ],
)
def test_read_only_reconciliation(monkeypatch, ledger, exists, status):
    from app.modules.listing_match import tasks

    j = make()
    j.status = "checking"
    j.polls = 0
    g = Gateway(j, monkeypatch)
    g.exists = exists
    g.ledger.status = lambda k: ledger
    g.delegated_stores = {j.target_code}
    monkeypatch.setattr(tasks, "check_scope", lambda *args: None)
    monkeypatch.setattr(tasks, "public_execution_mode", lambda *_: "protected-shared")
    monkeypatch.setattr(tasks, "build_production_gateway", lambda *_: g)
    tasks.process(None, j, None)
    assert j.status == status and not g.writes
    assert j.phase == ("convert" if status == "running" else "match")


def test_review_existing_feed_continues_without_resend(monkeypatch):
    j = make()
    g = Gateway(j, monkeypatch)
    step(g, j, Remote(g, j))
    j.status = "checking"
    step(g, j, Remote(g, j))
    assert j.status == "running" and j.phase == "convert" and len(g.writes) == 1
    step(g, j, Remote(g, j))
    j.status = "checking"
    j.feed_id = None
    g.ledger.status = lambda k: "unknown"
    step(g, j, Remote(g, j))
    assert j.status == "success" and len(g.writes) == 2


def test_different_offer_price_stops_conversion(monkeypatch):
    job = make()
    g = Gateway(job, monkeypatch)
    step(g, job, Remote(g, job))
    orig = g.call

    def mismatched(store, op, **kw):
        r = orig(store, op, **kw)
        if store == job.target_code and op == "item_get":
            r.data["ItemResponse"][0]["price"]["amount"] = 41.38
        return r

    g.call = mismatched
    with pytest.raises(Stop, match="目标售价不一致"):
        step(g, job, Remote(g, job))
    assert len(g.writes) == 1 and job.phase == "match" and job.feed_id
