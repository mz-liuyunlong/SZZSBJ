import io
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.integrations.walmart import remote_pipeline as p

GTIN = "01234567890123"


def page(total, ids):
    return SimpleNamespace(
        ok=True,
        status_code=200,
        data={
            "headers": {"totalCount": total},
            "payload": {"inventoryLog": [{"id": i} for i in ids]},
        },
    )


def read(folder, replies):
    g = Mock()
    g.call.side_effect = replies
    out = io.BytesIO()
    pages = p._Pages(folder, {"store_code": "CN2501", "store_id": "123"}, g, None)
    rows = list(pages.fetch("inventory_log", {"gtin": GTIN}, out))
    assert rows == [
        r
        for line in out.getvalue().splitlines()
        for r in json.loads(line)["body"]["payload"]["inventoryLog"]
    ]
    return [r["id"] for r in rows], [c.kwargs["params"]["offset"] for c in g.call.call_args_list]


def test_resume_117_to_118(tmp_path, monkeypatch):
    monkeypatch.setattr(p.time, "sleep", lambda _: None)
    with pytest.raises(p.DispatchRejected, match="REQUEST_FAILED"):
        read(tmp_path, [page(117, range(100)), TimeoutError()])
    ids, calls = read(
        tmp_path,
        [page(118, range(99, 117)), page(118, [-1, *range(99)]), page(118, range(99, 117))],
    )
    assert ids == list(range(-1, 117)) and calls == [100, 0, 100]
    assert read(tmp_path, []) == (ids, [])


@pytest.mark.parametrize(
    "store", sorted(frozenset("CN2501 CN2601 CN2602 CN2603 HK2612 HK2613 HK2614 HK2615".split()))
)
def test_only_affected_gtin_is_refreshed(tmp_path, monkeypatch, store):
    monkeypatch.setattr(p.time, "sleep", lambda _: None)
    g = Mock()
    q = {"store_code": store, "store_id": "123"}
    first = {"gtin": "01234567890122"}
    query = {"gtin": GTIN}
    g.call.side_effect = [
        page(1, [1]),
        page(2, [2]),
        page(3, [2, 3]),
        page(3, [4, 2]),
        page(3, [3]),
    ]
    out = io.BytesIO()
    scan = p._Pages(tmp_path, q, g, None)
    assert list(scan.fetch("inventory_log", first, out)) == [{"id": 1}]
    assert list(scan.fetch("inventory_log", query, out)) == [{"id": 4}, {"id": 2}, {"id": 3}]
    assert [v.kwargs["params"]["gtin"] for v in g.call.call_args_list] == [
        first["gtin"],
        GTIN,
        GTIN,
        GTIN,
        GTIN,
    ]
    assert all(v.args == (store, "inventory_log") for v in g.call.call_args_list)
    replay = p._Pages(tmp_path, q, g, None)
    buf = io.BytesIO()
    for params in (first, query):
        list(replay.fetch("inventory_log", params, buf))
    assert out.getvalue() == buf.getvalue() and g.call.call_count == 5
    assert scan.index == replay.index == 3


@pytest.mark.parametrize(
    "retry",
    [
        [TimeoutError()],
        [page(3, [1]), TimeoutError()],
        [page(3, [1]), page(4, [2, 3, 4])],
        [page(3, [1]), page(3, [1, 2])],
        [page(3, [4, 2, 3])],
        [page(3, [1, 2, 4])],
        [page(3, [1, 2, None])],
        [page(3, [1, 2, " "])],
        [page(2, [1, 2])],
        [page(3, [1]), page(3, [])],
        [page(3, [1]), page(3, ["1", 3])],
        [
            SimpleNamespace(
                ok=True,
                status_code=200,
                data={"payload": {"inventoryLog": [{"id": 1}, {"id": 2}, {"id": 3}]}},
            )
        ],
        [
            SimpleNamespace(
                ok=True,
                status_code=200,
                data={
                    "headers": {"totalCount": 3},
                    "payload": {"inventoryLog": [{"id": 1, "storeId": "999"}]},
                },
            )
        ],
    ],
)
def test_failed_refresh_retains_checkpoint(tmp_path, monkeypatch, retry):
    monkeypatch.setattr(p.time, "sleep", lambda _: None)
    with pytest.raises(p.DispatchRejected):
        read(tmp_path, [page(2, [1]), TimeoutError()])
    saved = (tmp_path / "0.page").read_bytes()
    with pytest.raises(p.DispatchRejected):
        read(tmp_path, [page(3, [2, 3]), *retry])
    assert {v.name for v in tmp_path.iterdir()} == {"0.page", ".movement-guard"}
    assert (tmp_path / "0.page").read_bytes() == saved
    # Even a rejected attempt may have revealed ID 4 or a higher total.
    assert read(tmp_path, [page(4, [1, 2, 3, 4])]) == ([1, 2, 3, 4], [0])
    assert not (tmp_path / ".movement-guard").exists()


def test_decreasing_total_cannot_silently_drop_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(p.time, "sleep", lambda _: None)
    with pytest.raises(p.DispatchRejected, match="PAGE_INCOMPLETE"):
        read(tmp_path, [page(3, [1]), page(2, [2]), page(2, [1, 2])])


def test_stable_total_with_overlap_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(p.time, "sleep", lambda _: None)
    with pytest.raises(p.DispatchRejected, match="PAGE_INCOMPLETE"):
        read(tmp_path, [page(3, [1, 2]), page(3, [2])])


def test_other_operation_does_not_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(p.time, "sleep", lambda _: None)
    g = Mock()
    g.call.side_effect = [
        SimpleNamespace(
            ok=True,
            status_code=200,
            data={"headers": {"totalCount": n}, "payload": [{"shipmentId": str(n)}]},
        )
        for n in (2, 3)
    ]
    scan = p._Pages(tmp_path, {"store_code": "CN2501", "store_id": "123"}, g, None)
    with pytest.raises(p.DispatchRejected, match="TOTAL_CHANGED"):
        list(scan.fetch("inbound_shipments", {}, io.BytesIO()))
    assert g.call.call_count == 2


def test_interrupted_promotion_finishes_without_get(tmp_path, monkeypatch):
    monkeypatch.setattr(p.time, "sleep", lambda _: None)
    original = p.os.replace

    def interrupt(src, dst):
        if str(src).endswith("1.page") and ".movement-ready" in str(src):
            raise OSError("interrupted")
        original(src, dst)

    with monkeypatch.context() as m:
        m.setattr(p.os, "replace", interrupt)
        with pytest.raises(OSError):
            read(tmp_path, [page(2, [1]), page(3, [1, 2]), page(3, [3, 1]), page(3, [2])])
    assert read(tmp_path, []) == ([3, 1, 2], [])
    assert not (tmp_path / ".movement-ready").exists()


@pytest.mark.parametrize(
    "store", sorted(frozenset("CN2501 CN2601 CN2602 CN2603 HK2612 HK2613 HK2614 HK2615".split()))
)
def test_interrupted_refresh_keeps_peak_and_all_ids(tmp_path, monkeypatch, store):
    monkeypatch.setattr(p.time, "sleep", lambda _: None)
    g = Mock()
    identity = {"store_code": store, "store_id": "123"}

    def run(*replies):
        g.call.side_effect = replies
        scan = p._Pages(tmp_path, identity, g, None)
        return [r["id"] for r in scan.fetch("inventory_log", {"gtin": GTIN}, io.BytesIO())]

    with pytest.raises(p.DispatchRejected, match="REQUEST_FAILED"):
        run(page(117, range(1, 101)), TimeoutError())
    with pytest.raises(p.DispatchRejected, match="REQUEST_FAILED"):
        run(page(118, range(100, 118)), page(118, [999, *range(1, 100)]), TimeoutError())
    with pytest.raises(p.DispatchRejected, match="PAGE_INCOMPLETE"):
        run(page(117, range(1, 101)), page(117, range(101, 118)))
    with pytest.raises(p.DispatchRejected, match="PAGE_INCOMPLETE"):
        run(page(118, range(1, 101)), page(118, range(101, 119)))
    with pytest.raises(p.DispatchRejected, match="REQUEST_FAILED"):
        run(page(120, range(1, 101)), TimeoutError())
    with pytest.raises(p.DispatchRejected, match="PAGE_INCOMPLETE"):
        run(page(119, range(1, 101)), page(119, [*range(101, 119), 999]))
    result = run(page(120, range(1, 101)), page(120, [*range(101, 120), 999]))
    assert result == [*range(1, 120), 999]
    assert run() == result
    offsets = [c.kwargs["params"]["offset"] for c in g.call.call_args_list]
    assert offsets == [0, 100, 100] + [0, 100] * 6


def test_invalid_drift_page_cannot_erase_new_total(tmp_path, monkeypatch):
    monkeypatch.setattr(p.time, "sleep", lambda _: None)
    with pytest.raises(p.DispatchRejected, match="IDENTITY_INVALID"):
        read(tmp_path, [page(2, [1]), page(3, [None, 3])])
    with pytest.raises(p.DispatchRejected, match="PAGE_INCOMPLETE"):
        read(tmp_path, [page(2, [1, 3])])
    assert read(tmp_path, [page(3, [1, 2, 3])]) == ([1, 2, 3], [0])


@pytest.mark.parametrize(
    "store", sorted(frozenset("CN2501 CN2601 CN2602 CN2603 HK2612 HK2613 HK2614 HK2615".split()))
)
@pytest.mark.parametrize(
    "rows", [[{"qty": 2}, {"qty": 2}], [{"id": 1}, {}], [{"id": False}], [{"id": "  "}]]
)
def test_headerless_short_page_requires_ids(tmp_path, store, rows):
    g = Mock()
    g.call.return_value = SimpleNamespace(
        ok=True, status_code=200, data={"payload": {"inventoryLog": rows}}
    )
    scan = p._Pages(tmp_path, {"store_code": store, "store_id": "123"}, g, None)
    with pytest.raises(p.DispatchRejected, match="IDENTITY_INVALID"):
        list(scan.fetch("inventory_log", {"gtin": GTIN}, io.BytesIO()))
    assert not list(tmp_path.iterdir())


def test_guard_bound_to_original_run(tmp_path, monkeypatch):
    monkeypatch.setattr(p.time, "sleep", lambda _: None)
    with pytest.raises(p.DispatchRejected):
        read(tmp_path, [page(2, [1]), page(3, [2, 3]), TimeoutError()])
    guard = tmp_path / ".movement-guard"
    value = p._load(guard)
    value["binding"]["run"] = "different"
    p._save(guard, value)
    with pytest.raises(p.DispatchRejected, match="CHECKPOINT_INVALID"):
        read(tmp_path, [])
    guard.write_bytes(b"broken")
    with pytest.raises(p.DispatchRejected, match="CHECKPOINT_INVALID"):
        read(tmp_path, [])
