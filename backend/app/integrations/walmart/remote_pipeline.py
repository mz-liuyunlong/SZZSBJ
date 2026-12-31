"""Store-bound V3 GET collection. Publish only complete, verified page archives."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import tempfile
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from app.db.session import get_session_factory
from app.integrations.walmart.collector import CollectorError, _sanitize, _total_count
from app.integrations.walmart.gateway import Actor, GatewayError, public_execution_mode
from app.integrations.walmart.gtin_input import (
    GTIN_RE,
    GtinSourceRejected,
    build_gtin_input,
    build_system_gtin_input,
)
from app.integrations.walmart.remote_daily import convert_verified_run
from app.integrations.walmart.remote_dispatch import (
    ALLOWED_KEYS,
    REMOTE_COLLECTION_STORES,
    RUN_PATTERN,
    DispatchRejected,
    verify_result,
)
from app.integrations.walmart.remote_recovery import _converted_files


def require_v3():
    try:
        if public_execution_mode(os.environ) == "legacy":
            raise DispatchRejected("REMOTE_V3_EXECUTOR_REQUIRED")
    except GatewayError:
        raise DispatchRejected("REMOTE_V3_EXECUTOR_REQUIRED") from None
    root = Path(os.getenv("SZZSBJ_WALMART_REMOTE_ARCHIVE_ROOT", ""))
    if (
        not root.is_absolute()
        or root.is_symlink()
        or not root.is_dir()
        or not os.access(root, os.R_OK | os.W_OK | os.X_OK)
    ):
        raise DispatchRejected("REMOTE_ARCHIVE_INVALID")


def _gateway():
    from app.modules.walmart_scf.persistence import build_production_gateway

    return build_production_gateway(get_session_factory())


def authorize_reads(code, operations):
    require_v3()
    if code not in REMOTE_COLLECTION_STORES:
        raise DispatchRejected("REMOTE_STORE_NOT_APPROVED")
    actor = Actor.system(
        "walmart-remote-collection", operations=frozenset(operations), store_codes=frozenset({code})
    )
    try:
        gateway = _gateway()
        for key in operations:
            op = gateway.authorize(
                actor=actor, store_code=code, operation_key=key, approval_ref=None
            )
            if key not in ALLOWED_KEYS or op.method != "GET" or not op.enabled:
                raise DispatchRejected("REMOTE_OPERATION_DENIED")
        return gateway, actor
    except Exception:
        raise DispatchRejected("REMOTE_V3_UNAVAILABLE") from None


def _inputs(store_code, store_id, account):
    with tempfile.TemporaryDirectory(prefix="walmart-gtin-") as temp:
        if os.getenv("SZZSBJ_WALMART_GTIN_SOURCE_MODE", "system") == "system":
            with get_session_factory()() as session:
                path = build_system_gtin_input(
                    session=session,
                    source_account_ref=account,
                    store_id=store_id,
                    directory=Path(temp),
                )
        else:
            path = build_gtin_input(store_code=store_code, store_id=store_id, directory=Path(temp))
        with path.open(encoding="utf-8-sig", newline="") as handle:
            return [(r["item_id"], r["gtin"].strip()) for r in csv.DictReader(handle)]


def _inventory_fields(row):
    # The daily feed nests these fields. Older responses can be flat.
    info = row.get("itemInformation", {})
    if not isinstance(info, dict):
        raise DispatchRejected("REMOTE_PAGE_IDENTITY_INVALID")

    # An object or boolean must not become a synthetic Offer ID via str().
    for source in (info, row):
        for key in ("offerID", "offerId"):
            value = source.get(key)
            if value is not None and type(value) not in (str, int):
                raise DispatchRejected("REMOTE_PAGE_IDENTITY_INVALID")

    def field(*names):
        values = {
            str(source[name]).strip()
            for source in (info, row)
            for name in names
            if source.get(name) not in (None, "")
        }
        if len(values) > 1:
            raise DispatchRejected("REMOTE_PAGE_IDENTITY_INVALID")
        return next(iter(values), "")

    return field("sku"), field("offerID", "offerId"), field("itemID", "itemId"), field("gtin")


class _InventoryKeys:
    """One store and one scan, including all previously saved pages."""

    def __init__(self) -> None:
        self.offers: set[str] = set()
        self.fallback_has_offer: dict[tuple[str, str], bool] = {}

    def add(self, sku: str, offer: str, item: str) -> None:
        if offer:
            if offer in self.offers:
                raise DispatchRejected("REMOTE_PAGE_IDENTITY_INVALID")
            self.offers.add(offer)
        if not (sku or item):
            if not offer:
                raise DispatchRejected("REMOTE_PAGE_IDENTITY_INVALID")
            return

        # A shared SKU is safe only when both rows have distinct Offer IDs.
        fallback = ("sku", sku) if sku else ("item", item)
        previous = self.fallback_has_offer.get(fallback)
        if previous is not None and not (previous and offer):
            raise DispatchRejected("REMOTE_PAGE_IDENTITY_INVALID")
        self.fallback_has_offer[fallback] = bool(offer)


def _queries(inputs, stock, day, start):
    # Only fill missing GTINs from a unique match in this same run and store.
    resolved = set()
    missing = 0
    for item, value in inputs:
        choices = stock.get(item, set())
        if not value and len(choices) == 1:
            value = next(iter(choices))
        if not GTIN_RE.fullmatch(value):
            missing += 1
            continue
        resolved.add(value)
    if not resolved or len(resolved) > 1000:
        raise GtinSourceRejected("GTIN_SOURCE_INVALID")
    return [
        dict(gtin=g, startDate=start, endDate=day.isoformat()) for g in sorted(resolved)
    ], missing


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _save(path, obj):
    # One rename publishes both page and checksum, never an incomplete cursor.
    data = _json(obj)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(_sha(data).encode() + b"\n" + data)
    os.replace(tmp.name, path)


def _load(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 50 * 1024 * 1024:
        raise DispatchRejected("REMOTE_CHECKPOINT_INVALID")
    digest, _, data = path.read_bytes().partition(b"\n")
    if digest != _sha(data).encode():
        raise DispatchRejected("REMOTE_CHECKPOINT_INVALID")
    return json.loads(data)


def _rows(key, body, params, identity):
    payload = body.get("payload")
    if key in ("inventory_log", "wfs_inventory"):
        field = "inventoryLog" if key == "inventory_log" else "inventory"
        payload = payload.get(field) if isinstance(payload, dict) else None
    if not isinstance(payload, list) or len(payload) > params["limit"]:
        raise DispatchRejected("REMOTE_PAGE_INVALID")
    for row in [body, *payload]:
        if (
            not isinstance(row, dict)
            or row.get("storeCode", identity["store_code"]) != identity["store_code"]
            or str(row.get("storeId", identity["store_id"])) != identity["store_id"]
            or (
                "shipmentId" in params
                and row.get("shipmentId", params["shipmentId"]) != params["shipmentId"]
            )
            or ("gtin" in params and str(row.get("gtin", params["gtin"])) != params["gtin"])
        ):
            raise DispatchRejected("REMOTE_PAGE_IDENTITY_INVALID")
    return payload


class _MovementDrift(DispatchRejected):
    def __init__(self, minimum):
        super().__init__("REMOTE_TOTAL_CHANGED")
        self.minimum = minimum


def _movement_ids(rows):
    ids = []
    for row in rows:
        value = row.get("id")
        if type(value) in (str, int) and str(value).strip():
            ids.append(str(value).strip())
    return ids


class _Pages:
    def __init__(self, folder, identity, gateway, actor):
        self.folder = folder
        self.identity = identity
        self.gateway = gateway
        self.actor = actor
        self.index = 0
        self.guard = folder / ".movement-guard"
        self._finish_refresh()
        self.pending = _load(self.guard) if self.guard.exists() or self.guard.is_symlink() else None
        existing = {p.name for p in folder.glob("*.page")}
        self.cached = len(existing)
        if existing != {f"{i}.page" for i in range(self.cached)}:
            raise DispatchRejected("REMOTE_CHECKPOINT_INVALID")
        self.last = 0.0

    def _finish_refresh(self):
        # A process can stop between individual renames. Finish the validated
        # batch under the store lock before reading any old/new page mixture.
        ready = self.folder / ".movement-ready"
        if ready.is_symlink():
            raise DispatchRejected("REMOTE_CHECKPOINT_INVALID")
        if not ready.exists():
            return
        if not ready.is_dir():
            raise DispatchRejected("REMOTE_CHECKPOINT_INVALID")
        for path in sorted(ready.iterdir(), key=lambda entry: int(entry.stem)):
            request = _load(path)["request"]
            if (
                path.name != f"{int(path.stem)}.page"
                or int(path.stem) < 0
                or request["key"] != "inventory_log"
                or request["run"] != _sha(_json(self.identity))
            ):
                raise DispatchRejected("REMOTE_CHECKPOINT_INVALID")
            os.replace(path, self.folder / path.name)
        # The validated batch is now durable, even if interrupted before rmdir.
        self.guard.unlink(missing_ok=True)
        ready.rmdir()

    def read(self, key, params):
        path = self.folder / f"{self.index}.page"
        request = dict(key=key, params=params, run=_sha(_json(self.identity)))
        if self.index < self.cached:
            page = _load(path)
            if page["request"] != request:
                raise DispatchRejected("REMOTE_CHECKPOINT_INVALID")
            body = page["body"]
        else:
            if path.exists() or path.is_symlink():
                raise DispatchRejected("REMOTE_CHECKPOINT_INVALID")
            time.sleep(max(0, self.last + 1.2 - time.monotonic()))
            self.last = time.monotonic()
            try:
                result = self.gateway.call(
                    self.identity["store_code"], key, actor=self.actor, params=dict(params)
                )
            except Exception:
                raise DispatchRejected("REMOTE_V3_REQUEST_FAILED") from None
            if not result.ok or result.status_code != 200 or not isinstance(result.data, dict):
                raise DispatchRejected("REMOTE_V3_REQUEST_FAILED")
            body, _ = _sanitize(result.data)
        return path, request, body

    def fetch(self, key, query, output):
        if key != "inventory_log":
            yield from self._scan(key, query, output)
            return

        # The caller must never count or publish the discarded prefix.
        start, position = self.index, output.tell()
        observed = set()
        binding = dict(run=_sha(_json(self.identity)), query=query, start=start)
        pending = None
        if self.pending is not None and self.pending["binding"]["start"] <= start:
            if self.pending["binding"] != binding:
                raise DispatchRejected("REMOTE_CHECKPOINT_INVALID")
            pending = self.pending
        try:
            rows = list(self._scan(key, query, output, observed, pending=pending))
        except _MovementDrift as drift:
            if self.index < self.cached:
                raise DispatchRejected("REMOTE_CHECKPOINT_INVALID") from None
            minimum = drift.minimum
            if pending:
                observed.update(pending["ids"])

            # Keep evidence outside the disposable scan. A later retry cannot
            # silently accept an older total or substitute a different ID.
            def remember(count, ids):
                nonlocal minimum
                minimum = max(minimum, count)
                observed.update(ids)
                _save(self.guard, dict(binding=binding, minimum=minimum, ids=sorted(observed)))

            remember(minimum, ())
            output.seek(position)
            output.truncate()
            with tempfile.TemporaryDirectory(dir=self.folder) as tmp:
                stage = Path(tmp) / "pages"
                stage.mkdir()
                fresh = _Pages(stage, self.identity, self.gateway, self.actor)
                fresh.last = self.last
                current = set()
                rows = list(fresh._scan(key, query, output, current, refresh=remember))
                if (
                    len(current) < minimum
                    or not observed <= current
                    or start + fresh.index < self.index
                ):
                    raise DispatchRejected("REMOTE_PAGE_INCOMPLETE") from None
                if start:
                    for i in reversed(range(fresh.index)):
                        (stage / f"{i}.page").rename(stage / f"{start + i}.page")
                stage.rename(self.folder / ".movement-ready")
                self._finish_refresh()
                self.pending = None
                self.index = start + fresh.index
                self.last = fresh.last
        else:
            if pending:
                raise DispatchRejected("REMOTE_CHECKPOINT_INVALID")
        yield from rows

    def _scan(self, key, query, output, observed=None, *, refresh=None, pending=None):
        start_index = self.index
        offset = 0
        total = None
        seen = set()
        for _ in range(100):
            if pending and self.index == self.cached:
                # Replay and verify the old prefix, but do not request its stale tail.
                raise _MovementDrift(pending["minimum"])
            params = {**query, "limit": 100, "offset": offset}
            path, request, body = self.read(key, params)
            rows = _rows(key, body, params, self.identity)
            count = None
            for meta in [
                body,
                body.get("headers"),
                body.get("meta"),
                body.get("pagination"),
                body.get("payload"),
            ]:
                if not isinstance(meta, dict):
                    continue
                if (
                    meta.get("nextCursor")
                    or meta.get("nextPageToken")
                    or str(meta.get("offset", offset)) != str(offset)
                ):
                    raise DispatchRejected("REMOTE_PAGE_INVALID")
                if "totalCount" in meta or "totalRecords" in meta or "total" in meta:
                    value = _total_count(
                        {
                            "headers": {
                                "totalCount": meta.get(
                                    "totalCount", meta.get("totalRecords", meta.get("total"))
                                )
                            }
                        }
                    )
                    if value is None or count not in (None, value):
                        raise DispatchRejected("REMOTE_TOTAL_CHANGED")
                    count = value
            changed = count is not None and total not in (None, count)
            if observed is not None:
                ids = _movement_ids(rows)
                if refresh:
                    refresh(count if count is not None else 0, ids)
                if len(ids) != len(rows):
                    if changed and not refresh and self.index >= self.cached:
                        _save(
                            self.guard,
                            dict(
                                binding=dict(
                                    run=_sha(_json(self.identity)), query=query, start=start_index
                                ),
                                minimum=max(total, count),
                                ids=sorted(observed.union(ids)),
                            ),
                        )
                    raise DispatchRejected("REMOTE_PAGE_IDENTITY_INVALID")
                if (refresh or total is not None) and count is None:
                    raise DispatchRejected("REMOTE_PAGE_INCOMPLETE")
                overlap = len(set(ids)) != len(ids) or not observed.isdisjoint(ids)
                observed.update(ids)
                if changed and not refresh:
                    raise _MovementDrift(max(total, count))
                if overlap:
                    raise DispatchRejected("REMOTE_PAGE_INCOMPLETE")
            if changed:
                raise DispatchRejected("REMOTE_TOTAL_CHANGED")
            if count is not None:
                total = count
            offset += len(rows)
            digest = _sha(_json(rows))
            if digest in seen or (
                total is not None and (offset > total or (not rows and offset < total))
            ):
                raise DispatchRejected("REMOTE_PAGE_INCOMPLETE")
            seen.add(digest)
            more = any(
                isinstance(m, dict)
                and (m.get("hasMore") or m.get("nextOffset") or m.get("nextPage"))
                for m in [
                    body,
                    body.get("meta"),
                    body.get("headers"),
                    body.get("pagination"),
                    body.get("payload"),
                ]
            )
            if more and (not rows or total == offset):
                raise DispatchRejected("REMOTE_PAGE_INCOMPLETE")
            if self.index >= self.cached:
                _save(path, dict(request=request, body=body))
            self.index += 1
            output.write(_json(dict(params=params, body=body)) + b"\n")
            yield from rows
            if not more and (offset == total or (total is None and len(rows) < 100)):
                return
        raise DispatchRejected("REMOTE_PAGE_LIMIT")


def _publish(folder, local, identity, inputs, gateway, actor):
    pages = _Pages(folder, identity, gateway, actor)
    day = date.fromisoformat(identity["date"])
    start = (day - timedelta(days=89)).isoformat()
    shipments = {}
    stock = {}
    inventory_keys = _InventoryKeys()
    files = {}
    outcomes = {}
    with tempfile.TemporaryDirectory(dir=local.parent) as tmp:
        stage = Path(tmp) / "result"
        (stage / "raw").mkdir(parents=True)
        for key in identity["endpoints_requested"]:
            queries = [{}]
            if key == "inbound_shipments":
                queries = [
                    dict(
                        fromCreateDate=start + "T00:00:00.000Z",
                        toCreateDate=day.isoformat() + "T23:59:59.999Z",
                    )
                ]
            elif key == "inbound_shipment_items":
                queries = [dict(shipmentId=s) for s in shipments]
            elif key == "inventory_log":
                queries, missing = _queries(inputs, stock, day, start)
            name = f"raw/{key}.jsonl"
            before = pages.index
            count = 0
            with (stage / name).open("wb") as output:
                for query in queries:
                    for row in pages.fetch(key, query, output):
                        count += 1
                        if key == "wfs_inventory":
                            # Rebuild the same identity set from cached pages on resume.
                            # Movements can legitimately repeat a SKU, so only check stock.
                            sku, offer, item, gtin = _inventory_fields(row)
                            inventory_keys.add(sku, offer, item)
                            if item and gtin:
                                stock.setdefault(item, set()).add(gtin)
                        if key == "inbound_shipments":
                            sid = row.get("shipmentId")
                            if not isinstance(sid, str) or not sid.strip() or sid in shipments:
                                raise DispatchRejected("REMOTE_SHIPMENT_INVALID")
                            shipments[sid] = True
                    if output.tell() > 50 * 1024 * 1024:
                        raise DispatchRejected("REMOTE_RESULT_TOO_LARGE")
            files[name] = {"sha256": _sha((stage / name).read_bytes())}
            outcomes[key] = dict(status="SUCCESS", rows=count, pages=pages.index - before)
            if key == "inventory_log":
                outcomes[key]["missing_gtins"] = missing
        if pages.index < pages.cached or pages.guard.exists():
            raise DispatchRejected("REMOTE_CHECKPOINT_INVALID")
        manifest = dict(
            identity,
            manifest_version=2,
            auth_failed=False,
            credential_files_read=0,
            status="SUCCESS",
            endpoints=outcomes,
            files=files,
        )
        (stage / "manifest.json").write_bytes(_json(manifest))
        hashes = {name: f["sha256"] for name, f in files.items()}
        hashes["manifest.json"] = _sha(_json(manifest))
        (stage / "SHA256SUMS").write_text(
            "".join(f"{v}  {k}\n" for k, v in hashes.items()), encoding="ascii"
        )
        verify_result(stage, run_id=identity["run_id"])
        stage.rename(local)


def collect_store_read_only(
    *,
    store_code,
    operations,
    archive_root,
    run_id=None,
    store_id=None,
    source_account_ref=None,
    recover=False,
):
    """An existing local archive can be converted without any platform request."""
    import fcntl

    from app.modules.walmart_remote.store_mapping import remote_store_code_for

    require_v3()
    if (
        not run_id
        or not RUN_PATTERN.fullmatch(run_id)
        or not store_id
        or not store_id.isdecimal()
        or not source_account_ref
        or store_code not in REMOTE_COLLECTION_STORES
        or remote_store_code_for(store_id) != store_code
    ):
        raise DispatchRejected("REMOTE_STORE_NOT_APPROVED")
    if (
        not operations
        or len(set(operations)) != len(operations)
        or not set(operations) <= ALLOWED_KEYS
    ):
        raise DispatchRejected("REMOTE_OPERATION_DENIED")
    if (
        "inbound_shipment_items" in operations
        and "inbound_shipments" not in operations[: operations.index("inbound_shipment_items")]
    ):
        raise DispatchRejected("REMOTE_SHIPMENT_DEPENDENCY_INVALID")
    parent = archive_root / store_code
    local = parent / run_id
    folder = parent / ("." + run_id + ".pending")
    if (
        not archive_root.is_absolute()
        or not archive_root.is_dir()
        or any(
            p.is_symlink()
            for p in (archive_root, parent, local, folder, local / "raw", archive_root / "daily")
        )
    ):
        raise DispatchRejected("REMOTE_ARCHIVE_INVALID")
    parent.mkdir(mode=0o700, exist_ok=True)
    identity = dict(
        store_id=store_id,
        store_code=store_code,
        run_id=run_id,
        source_account_ref=source_account_ref,
        endpoints_requested=list(operations),
    )
    # Workers share this store directory. Never race another collector or conversion.
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not local.exists():
            if recover and not (folder / "0.page").is_file():
                raise DispatchRejected("REMOTE_RECOVERY_UNCONFIRMED")
            if not recover and folder.exists():
                raise DispatchRejected("REMOTE_ARCHIVE_ALREADY_EXISTS")
            gateway, actor = authorize_reads(store_code, operations)
            inputs = (
                _inputs(store_code, store_id, source_account_ref)
                if "inventory_log" in operations
                else []
            )
            identity["input_sha256"] = _sha(_json(inputs))
            if recover:
                saved = _load(folder / "run")
                identity["date"] = saved.get("date")
                if saved != identity:
                    raise DispatchRejected("REMOTE_CHECKPOINT_INVALID")
            else:
                identity["date"] = datetime.now(UTC).date().isoformat()
                folder.mkdir(mode=0o700)
                _save(folder / "run", identity)
            _publish(folder, local, identity, inputs, gateway, actor)
            # Atomic archive is already durable. Only discard our scratch pages.
            shutil.rmtree(folder, ignore_errors=True)
        verified = verify_result(local, run_id=run_id)
        manifest = json.loads((local / "manifest.json").read_bytes())
        # Older local v2 archives have only store_id and run_id. Accept them only
        # for their original database job; never create a new checkpoint from one.
        if recover and "input_sha256" not in manifest and "source_account_ref" not in manifest:
            identity.pop("source_account_ref")
            if "store_code" not in manifest:
                identity.pop("store_code")
        if any(manifest.get(k) != v for k, v in identity.items()) or not all(
            f"raw/{key}.jsonl" in manifest["files"] for key in operations
        ):
            raise DispatchRejected("REMOTE_RECOVERY_MANIFEST_INVALID")
        root = archive_root / "daily"
        count = _converted_files(root, manifest, store_id, run_id)
        if count is None:
            count = convert_verified_run(
                run_dir=local, output_root=root, run_id=run_id, store_id=store_id
            )["files"]
        return dict(verified, store_code=store_code, files_converted=count, remote_cleaned=False)
    except (GtinSourceRejected, CollectorError) as exc:
        raise DispatchRejected(str(exc)) from None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if isinstance(exc, DispatchRejected):
            raise
        raise DispatchRejected("REMOTE_ARCHIVE_INVALID") from None
    finally:
        os.close(fd)
