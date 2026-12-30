"""Contend on identical batches while an independent Lingxing writer refreshes inventory."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker

from app.core.auth import Principal
from app.modules.listing_match import service as svc
from app.modules.listing_match import tasks
from app.modules.listing_match.models import Match, now
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic
from tests.modules.listing_match.test_cross_store import ingest
from tests.modules.listing_match.test_flow import make


@pytest.fixture
def factory(listing_db):
    url = admin_url()
    name = create_database(url, "match_load")
    engine = create_engine(url.set(database=name))
    try:
        migration = _alembic(url, name, "head")
        assert migration.returncode == 0, migration.stderr[-800:]
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()
        drop_database(url, name)


def test_parallel_max_batch_and_worker_isolation(factory, monkeypatch):
    shops = {str(i): f"HK{i + 2600}" for i in range(1, 7)}
    targets = {k: v for k, v in shops.items() if k != "1"}
    monkeypatch.setattr(svc, "reviewed_store_id_map", lambda: shops)
    monkeypatch.setattr(
        svc.RbacRepository, "get_user", lambda *_: dict(is_active=True, display_name="synthetic")
    )
    monkeypatch.setattr(svc, "snapshot", lambda db, r: dict(make().snapshot, gtin=r.gtin))
    lines = []
    with factory.begin() as db:
        for sid in shops:
            db.add(
                svc.Store(
                    source_account_ref="primary",
                    store_id=sid,
                    platform_code="walmart",
                    platform_code_raw="10008",
                    is_sync=True,
                    synced_at=now(),
                )
            )
        for i in range(200):
            row = svc.Listing(
                id=uuid4(),
                source_account_ref="primary",
                store_id="1",
                item_id=str(90000 + i),
                local_sku=f"P{i}",
                gtin=f"{i + 1:014d}",
                calculated_at=now(),
            )
            db.add(row)
            lines.append(
                svc.Line(
                    listing_id=row.id,
                    sku=row.local_sku,
                    source_id="1",
                    item_id=row.item_id,
                    msku=row.local_sku + "-1U",
                    price=30.09,
                    quantity=15,
                    destinations=targets,
                )
            )
    barrier = Barrier(5)

    def submit():
        with factory() as db:
            access = svc.Access(db, Principal("7", frozenset({"*"})), {"primary"})
            payload = svc.Submit(
                batch_id=uuid4(), confirmed=True, targets=list(targets), lines=lines
            )
            barrier.wait(timeout=30)
            return svc.submit(access, payload)["queued"]

    def sync(qty):
        with factory.begin() as db:
            db.execute(text("SET LOCAL lock_timeout='3s'"))
            ingest(db, [("1", 42, qty)])

    with ThreadPoolExecutor(max_workers=5) as pool:
        runs = [pool.submit(submit) for _ in range(4)]
        barrier.wait(timeout=30)
        sync(7)
        assert sum(r.result(timeout=120) for r in runs) == 1000
    entered = Event()
    release = Event()
    processed = []

    def stalled(db, j, factory):
        processed.append(j.id)
        entered.set()
        assert release.wait(timeout=30)
        j.status = "success"

    monkeypatch.setattr(tasks, "get_session_factory", lambda: factory)
    monkeypatch.setattr(tasks, "process", stalled)
    with ThreadPoolExecutor(max_workers=6) as pool:
        active = pool.submit(tasks.tick.run)
        try:
            assert entered.wait(timeout=10)
            others = [pool.submit(tasks.tick.run) for _ in range(4)]
            sync(11)
            for run in others:
                run.result(timeout=10)
            assert len(processed) == 1
        finally:
            release.set()
        active.result(timeout=30)
    assert 1 <= len(processed) <= 8 and len(set(processed)) == len(processed)
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(Match)) == 4000
        assert (
            db.scalar(select(func.count()).select_from(Match).where(Match.status == "skipped"))
            == 3000
        )
        assert (
            db.scalar(select(svc.Dim.wfs_available_quantity).where(svc.Dim.store_id == "1")) == 11
        )
