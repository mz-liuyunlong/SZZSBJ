"""Consume a completed inbound archive without making a platform request."""

import json
import logging
from pathlib import Path

from pydantic import AwareDatetime, TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.integrations.walmart.gateway import reviewed_store_id_map
from app.integrations.walmart.remote_dispatch import verify_result
from app.modules.pmc_wfs.shipping_addresses import (
    Address,
    Store,
    Usage,
    identity,
    require_writable_database,
)


def project(db, job, root: Path):
    from app.integrations.walmart.remote_pipeline import _rows

    require_writable_database(db)
    sid, account = job.store_id, job.source_account_ref
    if (
        job.status != "succeeded"
        or not job.files_verified
        or not job.finished_at
        or not root.is_absolute()
        or root.is_symlink()
        or reviewed_store_id_map().get(sid) != job.store_code
        or set(db.scalars(select(Store.source_account_ref).where(Store.store_id == sid)))
        != {account}
    ):
        raise ValueError("Unverified WFS source")
    folder = root / job.store_code / job.run_id
    verify_result(folder, run_id=job.run_id)
    if folder.parent.is_symlink() or (folder / "raw").is_symlink():
        raise ValueError("Invalid WFS archive")
    m = json.loads((folder / "manifest.json").read_bytes())
    endpoint = m["endpoints"]["inbound_shipments"]
    raw = "raw/inbound_shipments.jsonl"
    if (
        m["store_id"] != sid
        or m["source_account_ref"] != account
        or m["store_code"] != job.store_code
        or endpoint["status"] != "SUCCESS"
        or raw not in m["files"]
    ):
        raise ValueError("Mismatched WFS archive")
    seen = set()
    records = []
    parser = TypeAdapter(AwareDatetime)
    for line in (folder / raw).read_bytes().splitlines():
        page = json.loads(line)
        for item in _rows("inbound_shipments", page["body"], page["params"], m):
            shipment = item["shipmentId"]
            if not isinstance(shipment, str) or not shipment.strip() or shipment in seen:
                raise ValueError("Invalid shipment identity")
            seen.add(shipment)
            a = item.get("returnAddress")
            if not isinstance(a, dict):
                continue
            try:
                addr = Address(
                    address_line1=a.get("addressLine1"),
                    address_line2=a.get("addressLine2") or None,
                    city=a.get("city"),
                    state_code=a.get("stateCode"),
                    postal_code=a.get("postalCode"),
                    country_code=a.get("countryCode"),
                ).model_dump(exclude_none=True)
                used = parser.validate_python(item.get("createdDate"))
            except ValidationError:
                continue
            records.append(
                dict(
                    account=account,
                    store_id=sid,
                    shipment_id=shipment,
                    address=addr,
                    address_id=identity(account, sid, addr),
                    used_at=used,
                    synced_at=job.finished_at,
                    run_id=job.run_id,
                )
            )
    if len(seen) != endpoint["rows"]:
        raise ValueError("Incomplete WFS archive")
    if records:
        stmt = insert(Usage)
        db.execute(
            stmt.on_conflict_do_update(
                index_elements=[Usage.account, Usage.store_id, Usage.shipment_id],
                set_={
                    k: stmt.excluded[k]
                    for k in ("address", "address_id", "used_at", "synced_at", "run_id")
                },
                where=Usage.synced_at < stmt.excluded.synced_at,
            ),
            records,
        )


def after_archive(db, job, root):
    try:
        if job.status == "succeeded" and "inbound_shipments" in job.operations:
            project(db, job, Path(root))
            db.commit()
    except Exception:
        db.rollback()
        logging.getLogger(__name__).warning("WFS_ADDRESS_PROJECTION_FAILED")
