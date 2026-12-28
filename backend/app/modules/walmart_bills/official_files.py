"""Archive official v1 reports in private storage. No gateway calls on the web path."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import re
import tempfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile, is_zipfile

from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.modules.walmart_bills.recon_payout import parse_available_dates, report_date_param

LIMIT = 32 * 1024 * 1024


class Original(BaseModel):
    store: str = Field(pattern=r"^[0-9]{1,32}$")
    code: str = Field(pattern=r"^[A-Z0-9_-]{1,32}$")
    day: date
    currency: str = Field(pattern="^[A-Z]{3}$")
    total: Decimal = Field(allow_inf_nan=False)
    digest: str = Field(pattern="^[a-f0-9]{64}$")
    suffix: str = Field(pattern="^(csv|zip)$")

    def read(self, root: Path) -> bytes:
        path = root / self.store / self.day.isoformat() / ("official." + self.suffix)
        if path.stat().st_size > LIMIT:
            raise ValueError("FILE_SIZE")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != self.digest:
            raise ValueError("FILE_CHANGED")
        return data


def directory() -> Path | None:
    base = get_settings().media_storage_root
    return base / "finance-recon-v1" / "primary" if base else None


def catalog(root: Path | None, allowed: set[str] | None) -> dict[tuple[str, date], Original]:
    out: dict[tuple[str, date], Original] = {}
    if root:
        for path in root.glob("*/*/index.json"):
            store = path.parent.parent.name
            if allowed is not None and store not in allowed:
                continue
            try:
                item = Original.model_validate_json(path.read_bytes())
                if (
                    item.store == store
                    and item.day.isoformat() == path.parent.name
                    and (path.parent / ("official." + item.suffix)).is_file()
                ):
                    out[store, item.day] = item
            except (OSError, ValueError):
                continue
    return out


def archive(root: Path, store: str, code: str, day: date, data: bytes) -> Original:
    if not 0 < len(data) <= LIMIT:
        raise ValueError("FILE_SIZE")
    suffix = "csv"
    content = data
    if is_zipfile(io.BytesIO(data)):
        suffix = "zip"
        with ZipFile(io.BytesIO(data)) as z:
            entries = z.infolist()
            if (
                len(entries) != 1
                or not re.fullmatch(r"[^/\\:]+\.csv", entries[0].filename, re.I)
                or entries[0].file_size > 4 * LIMIT
            ):
                raise ValueError("UNEXPECTED_ARCHIVE")
            content = z.read(entries[0])
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
    totals = []
    for row in reader:
        if not row.get("Transaction Type") or None in row or None in row.values():
            raise ValueError("INVALID_REPORT")
        if row["Transaction Type"] == "PaymentSummary":
            totals.append(row)
    if len(totals) != 1:
        raise ValueError("SUMMARY_MISSING")
    summary = totals[0]
    end = datetime.strptime(summary["Period End Date"][:10], "%m/%d/%Y").date()
    if not 0 <= (day - end).days <= 14:
        raise ValueError("REPORT_DATE_MISMATCH")
    item = Original(
        store=store,
        code=code,
        day=day,
        currency=summary["Currency"],
        total=Decimal(summary["Total Payable"].replace(",", "")),
        digest=hashlib.sha256(data).hexdigest(),
        suffix=suffix,
    )
    folder = root / item.store
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / day.isoformat()
    if target.exists():
        existing = Original.model_validate_json((target / "index.json").read_bytes())
        if existing != item or existing.read(root) != data:
            raise ValueError("VERSION_CONFLICT")
        return item
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        path = Path(tmp)
        (path / ("official." + item.suffix)).write_bytes(data)
        (path / "index.json").write_text(item.model_dump_json(), encoding="utf-8")
        path.rename(target)
    return item


def main() -> int:
    from app.db.session import get_session_factory
    from app.integrations.walmart.gateway import Actor
    from app.modules.walmart_bills.recon_payout_sync import enabled, production_store_codes
    from app.modules.walmart_scf.persistence import build_production_gateway

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True)
    parser.add_argument("--date", type=date.fromisoformat)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    root = directory()
    if not root or not enabled():
        parser.error("ARCHIVE_DISABLED")
    stores = [key for key, code in production_store_codes().items() if code == args.store]
    if len(stores) != 1:
        parser.error("INVALID_STORE")
    store = stores[0]
    gateway = build_production_gateway(get_session_factory())
    actor = Actor.system(
        "walmart-finance-recon",
        operations=["recon_report_dates", "recon_legacy_file"],
        store_codes=[args.store],
    )
    response = gateway.call(
        args.store, "recon_report_dates", actor=actor, params={"reportVersion": "v1"}
    )
    if not response.ok:
        raise RuntimeError("DATES_UNAVAILABLE")
    dates = parse_available_dates(response.data)
    if not dates or args.date and args.date not in dates:
        parser.error("NO_OFFICIAL_DATE")
    known = catalog(root, {store})
    for day in [args.date] if args.date else dates:
        if (store, day) in known:
            known[store, day].read(root)
            print(args.store, day, "verified")
            continue
        if not args.apply:
            print(args.store, day, "missing")
            continue
        result = gateway.call(
            args.store,
            "recon_legacy_file",
            actor=actor,
            params={"reportDate": report_date_param(day), "reportVersion": "v1"},
        )
        if not result.ok or not result.file_bytes:
            raise RuntimeError("ORIGINAL_UNAVAILABLE")
        archive(root, store, args.store, day, result.file_bytes)
        print(args.store, day, "archived")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        raise SystemExit("ARCHIVE_FAILED " + type(exc).__name__) from None
