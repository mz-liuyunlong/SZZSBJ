from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.modules.new_products import remark_repository as repo
from app.modules.new_products import remark_service as service
from app.modules.new_products.models import NewProductPerformanceRemark as Remark
from app.modules.new_products.remark_schemas import PerformanceRemarkWrite

KEY = ("account-a", "store-a", "001")
OTHER = ("account-a", "store-b", "001")


@pytest.fixture
def db(monkeypatch):
    # Synthetic database only: the PG advisory lock is tested separately by production CI.
    engine = create_engine("sqlite://")
    Remark.__table__.create(engine)
    monkeypatch.setattr(repo, "lock_identity", lambda *_: None)
    monkeypatch.setattr(
        service, "NewProductService", lambda *a, **kw: SimpleNamespace(_listing=lambda *a: object())
    )
    with Session(engine) as session:
        yield session
    engine.dispose()


def payload(value, version, key=KEY):
    return PerformanceRemarkWrite(
        source_account_ref=key[0],
        store_id=key[1],
        item_id=key[2],
        remark=value,
        expected_version=version,
    )


def write(db, value, version, key=KEY):
    return service.save(
        db, None, frozenset({KEY[0]}), payload(value, version, key), "operator", "req"
    )


def test_save_edit_clear_and_audit(db):
    assert write(db, "  remark  ", 0).remark == "remark"
    assert write(db, "remark", 1).version == 1
    assert write(db, "updated", 1).version == 2
    assert write(db, "", 2).version == 3
    rows = db.scalars(select(Remark).order_by(Remark.version)).all()
    assert [(r.before_remark, r.remark, r.actor_id, r.request_id) for r in rows] == [
        ("", "remark", "operator", "req"),
        ("remark", "updated", "operator", "req"),
        ("updated", "", "operator", "req"),
    ]
    assert repo.view(repo.latest_page(db, [KEY])[KEY]).remark == ""


def test_conflict_and_scope(db):
    write(db, "first", 0)
    with pytest.raises(Exception) as exc:
        write(db, "stale", 0)
    assert exc.value.code == "NP_REMARK_VERSION_CONFLICT"
    with pytest.raises(Exception) as exc:
        write(db, "forbidden", 0, ("other-account", "store-a", "001"))
    assert exc.value.code == "DATA_SCOPE_DENIED"
    assert len(db.scalars(select(Remark)).all()) == 1


def test_page_exact_identity(db):
    write(db, "store-a", 0)
    write(db, "store-b", 0, OTHER)
    missing = (KEY[0], "store-c", KEY[2])
    data = {
        "items": [
            {"listing": dict(zip(("source_account_ref", "store_id", "item_id"), k, strict=True))}
            for k in (KEY, OTHER, missing)
        ]
    }
    rows = service.attach_page(db, data, frozenset({KEY[0]}))["items"]
    assert [row["performance_remark"]["remark"] for row in rows] == ["store-a", "store-b", ""]
    assert [row["performance_remark"]["version"] for row in rows] == [1, 1, 0]


@pytest.mark.parametrize("value", ["x" * 501, "bad\x00text"])
def test_invalid_note(value):
    with pytest.raises(ValidationError):
        payload(value, 0)


def test_tracking_and_performance_share_remark(db, monkeypatch):
    monkeypatch.setattr(service, "require_tracking_membership", lambda *args: None)
    write(db, "first", 0)
    saved = service.save(
        db,
        None,
        frozenset({KEY[0]}),
        payload("tracking edit", 1),
        "operator",
        "req-tracking",
        tracking_scope=True,
    )
    assert saved.version == 2 and saved.remark == "tracking edit"
    assert repo.view(repo.latest_page(db, [KEY])[KEY]).remark == "tracking edit"
    assert repo.view(repo.latest_page(db, [OTHER]).get(OTHER)).version == 0
    with pytest.raises(Exception) as exc:
        write(db, "stale performance draft", 1)
    assert exc.value.code == "NP_REMARK_VERSION_CONFLICT"


def test_tracking_rejects_unenrolled_listing(db, monkeypatch):
    from app.modules.new_products import historical_tracking, tracking_read

    monkeypatch.setattr(historical_tracking, "snapshots", lambda *args: {})
    monkeypatch.setattr(tracking_read, "_saved_decisions", lambda *args: {})
    with pytest.raises(Exception) as exc:
        service.save(
            db,
            None,
            frozenset({KEY[0]}),
            payload("not enrolled", 0),
            "operator",
            "req",
            tracking_scope=True,
        )
    assert exc.value.code == "NP_REMARK_NOT_IN_TRACKING"
    assert not repo.latest_page(db, [KEY])


def test_tracking_accepts_historical_enrollment(db, monkeypatch):
    from app.modules.new_products import historical_tracking, tracking_read

    monkeypatch.setattr(historical_tracking, "snapshots", lambda *args: {KEY: {}})
    monkeypatch.setattr(tracking_read, "_saved_decisions", lambda *args: {})
    monkeypatch.setattr(
        service,
        "NewProductService",
        lambda *a, **kw: SimpleNamespace(_listing=lambda *a, **kw: object()),
    )
    saved = service.save(
        db,
        None,
        frozenset({KEY[0]}),
        payload("historical", 0),
        "operator",
        "req",
        tracking_scope=True,
    )
    assert saved.version == 1 and saved.remark == "historical"
