"""Archive official v1 reports in private storage. No gateway calls on the web path."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import logging
import re
import tempfile
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile, is_zipfile

from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.modules.walmart_bills.recon_payout import parse_available_dates, report_date_param
from app.modules.walmart_bills.report_details import Details, parse_csv, summarize

LIMIT = 32 * 1024 * 1024


class Report(BaseModel):
    store: str = Field(pattern=r"^[0-9]{1,32}$")
    code: str = Field(pattern=r"^[A-Z0-9_-]{1,32}$")
    day: date
    details: Details
    digest: str = Field(pattern="^[a-f0-9]{64}$")


class Original(BaseModel):
    store: str = Field(pattern=r"^[0-9]{1,32}$")
    code: str = Field(pattern=r"^[A-Z0-9_-]{1,32}$")
    day: date
    currency: str = Field(pattern="^[A-Z]{3}$")
    total: Decimal = Field(allow_inf_nan=False)
    digest: str = Field(pattern="^[a-f0-9]{64}$")
    suffix: str = Field(pattern="^(csv|zip)$")

    details: Details | None = None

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


def report_catalog(root: Path | None, allowed: set[str] | None) -> dict[tuple[str, date], Report]:
    out: dict[tuple[str, date], Report] = {}
    if root:
        for path in (root / "details").glob("*/*/report.json"):
            store = path.parent.parent.name
            if allowed is not None and store not in allowed:
                continue
            try:
                item = Report.model_validate_json(path.read_bytes())
                if (
                    item.store == store
                    and item.day.isoformat() == path.parent.name
                    and (path.parent / "lines.json.gz").is_file()
                ):
                    out[store, item.day] = item
            except (ValueError, OSError):
                continue
    return out


def archive_details(root: Path, store: str, code: str, day: date, data: bytes) -> Report:
    # A validated non-identifying JSON projection is evidence, never a downloadable original.
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
        raw = gz.read(4 * LIMIT + 1)
    if len(raw) > 4 * LIMIT:
        raise ValueError("FILE_SIZE")
    obj = json.loads(raw)
    if obj["day"] != day.isoformat() or obj["code"] != code or not obj["lines"]:
        raise ValueError("REPORT_ID_MISMATCH")
    summary = {
        "Period Start Date": date.fromisoformat(obj["start"]).strftime("%m/%d/%Y"),
        "Period End Date": date.fromisoformat(obj["end"]).strftime("%m/%d/%Y"),
        "Currency": obj["currency"],
        "Total Payable": obj["total"],
    }
    lines = ((kind or "未分类", value, account) for kind, _, value, _, account in obj["lines"])
    net = Decimal(obj["net"]) if "net" in obj else None
    details = summarize(day, summary, lines, None, dated=True, verified_net=net)
    report = Report(
        store=store, code=code, day=day, details=details, digest=hashlib.sha256(data).hexdigest()
    )
    folder = root / "details" / report.store
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / day.isoformat()
    if target.exists():
        if (
            Report.model_validate_json((target / "report.json").read_bytes()) != report
            or (target / "lines.json.gz").read_bytes() != data
        ):
            raise ValueError("VERSION_CONFLICT")
        return report
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        path = Path(tmp)
        (path / "lines.json.gz").write_bytes(data)
        (path / "report.json").write_text(report.model_dump_json(), encoding="utf-8")
        path.rename(target)
    return report


def archive(root: Path, store: str, code: str, day: date, data: bytes) -> Original:
    if not 0 < len(data) <= LIMIT:
        raise ValueError("FILE_SIZE")
    suffix = "csv"
    content = data
    filename = ""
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
            filename = entries[0].filename
            content = z.read(entries[0])
    details = parse_csv(day, content, filename)
    item = Original(
        store=store,
        code=code,
        day=day,
        currency=details.currency,
        details=details,
        total=details.total,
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


def archive_stores() -> dict[str, str]:
    from app.modules.finance_walmart.routing import gateway_stores, uses_gateway
    from app.modules.walmart_bills.recon_payout_sync import production_store_codes

    routes = gateway_stores("RECON")
    # No file credentials for CN2502, including during a future wildcard rollout.
    return {
        key: code
        for key, code in production_store_codes().items()
        if code != "CN2502" and uses_gateway(routes, code)
    }


def main() -> int:
    from app.db.session import get_session_factory
    from app.modules.walmart_bills.recon_payout_sync import enabled
    from app.modules.walmart_scf.persistence import build_production_gateway

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True)
    parser.add_argument("--date", type=date.fromisoformat)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    root = directory()
    if not root or not enabled():
        parser.error("ARCHIVE_DISABLED")
    stores = [key for key, code in archive_stores().items() if code == args.store]
    if len(stores) != 1:
        parser.error("INVALID_STORE")
    store = stores[0]
    gateway = build_production_gateway(get_session_factory())
    return sync_store(root, store, args.store, gateway, args.date, args.apply)


def _actor(code: str):
    from app.integrations.walmart.gateway import Actor

    return Actor.system(
        "walmart-finance-recon",
        operations=["recon_report_dates", "recon_legacy_file"],
        store_codes=[code],
    )


def sync_store(root: Path, store: str, code: str, gateway, only: date | None, apply: bool) -> int:
    actor = _actor(code)
    response = gateway.call(code, "recon_report_dates", actor=actor, params={"reportVersion": "v1"})
    if not response.ok:
        raise RuntimeError("DATES_UNAVAILABLE")
    dates = parse_available_dates(response.data)
    if not dates or only and only not in dates:
        raise ValueError("NO_OFFICIAL_DATE")
    known = catalog(root, {store})
    for day in [only] if only else reversed(dates):
        if (store, day) in known:
            known[store, day].read(root)
            print(code, day, "verified")
            continue
        if not apply:
            print(code, day, "missing")
            continue
        time.sleep(3)
        result = gateway.call(
            code,
            "recon_legacy_file",
            actor=actor,
            params={"reportDate": report_date_param(day), "reportVersion": "v1"},
        )
        if not result.ok or not result.file_bytes:
            raise RuntimeError("ORIGINAL_UNAVAILABLE")
        archive(root, store, code, day, result.file_bytes)
        print(code, day, "archived")
    return 0


def auto_archive() -> None:
    from app.db.session import get_session_factory
    from app.modules.walmart_bills.recon_payout_sync import enabled
    from app.modules.walmart_scf.persistence import build_production_gateway

    root = directory()
    if not root or not enabled():
        raise RuntimeError("ARCHIVE_DISABLED")
    gateway = build_production_gateway(get_session_factory())
    failures = []
    for store, code in archive_stores().items():
        try:
            time.sleep(3)
            sync_store(root, store, code, gateway, None, True)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "recon archive failed store=%s error=%s", code, type(exc).__name__
            )
            failures.append(code)
    if failures:
        raise RuntimeError("ARCHIVE_INCOMPLETE " + ",".join(failures))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        raise SystemExit("ARCHIVE_FAILED " + type(exc).__name__) from None
