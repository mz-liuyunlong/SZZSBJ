"""Offline registration or V1–V3 replay. Neither command initializes an API client."""

import argparse
import gzip
import hashlib
import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

from app.db.session import get_session_factory

from .ad_campaign_data import InvalidReport
from .ad_delivery_contract import SPECS, Batch, body_for
from .ad_delivery_register import register
from .ad_delivery_store import publish


def restore(marker):
    kind = marker.parent.parent.name
    day = date.fromisoformat(marker.parent.name)
    aid = marker.name.removesuffix(".done.json")
    if kind not in {"keywords", "searchTerms"} or not aid.isdecimal() or int(aid) <= 0:
        raise InvalidReport("unknown scope")
    key, spec = next((k, v) for k, v in SPECS.items() if v.dimension == kind)
    path = marker.with_name(aid + ".jsonl.gz")
    if any(p.is_symlink() for p in (marker, path, marker.parent, marker.parent.parent)):
        raise InvalidReport("symlink")
    meta = json.loads(marker.read_text())
    with path.open("rb") as stream:
        if (
            meta["status"] != "complete"
            or meta["kind"] != kind
            or meta["date"] != str(day)
            or str(meta["advertiser"]) != aid
            or meta["sha256"] != hashlib.file_digest(stream, "sha256").hexdigest()
        ):
            raise InvalidReport("manifest mismatch")
        stream.seek(0)
        batch = None
        legacy = None
        with gzip.open(stream, "rt", encoding="utf8") as f:
            for n, line in enumerate(f, 1):
                r = json.loads(line)
                body = r["request"]
                size = body["pageSize"]
                if type(size) is not int or not 1 <= size <= 200:
                    raise InvalidReport("page size")
                expected = body_for(spec, aid, day, n, size)
                # Unversioned V1 keyword pages omitted only this transport option.
                omitted = "operationSourceType" not in body
                if legacy is not None and omitted != legacy:
                    raise InvalidReport("mixed archive request formats")
                legacy = omitted
                if (
                    kind == "keywords"
                    and "collector_version" not in meta
                    and omitted
                    and body.get("paging") is True
                    and size == 200
                ):
                    expected.pop("operationSourceType")
                if body.get("paging") is False and kind == "keywords" and n == 1:
                    expected["paging"] = False
                for field in ("orderField", "orderType"):
                    if field in body:
                        expected[field] = body[field]
                if (
                    r["provider"] != "lingxing"
                    or r["api"] != spec.api
                    or r["report"] != kind
                    or r["business_date_la"] != str(day)
                    or str(r["advertiser_id"]) != aid
                    or r["page"] != n
                    or body != expected
                ):
                    raise InvalidReport("wrong request scope")
                seen = datetime.fromisoformat(r["received_at"])
                if seen.tzinfo is None:
                    raise InvalidReport("missing timezone")
                if batch is None:
                    batch = Batch(spec, aid, day, seen)
                count = batch.append(body, r["response"])
                if count != r["detail_count"] or r["total"] != batch.total:
                    raise InvalidReport("page metadata")
    if (
        not batch
        or not batch.complete
        or len(batch.pages) != meta["pages"]
        or meta["rows"] != len(batch.rows)
        or meta.get("total", batch.total) != batch.total
    ):
        raise InvalidReport("incomplete archive")
    return key, batch


def inventory(data, manifest):
    """Independent expected scope, never inferred from whichever files survived."""
    start, end = (date.fromisoformat(manifest[k]) for k in ("from", "to"))
    advertisers = [str(a) for a in manifest["advertisers"]]
    days = (end - start).days + 1
    if (
        not 1 <= days <= 366
        or not advertisers
        or len(set(advertisers)) != len(advertisers)
        or any(not a.isascii() or not a.isdecimal() or int(a) <= 0 for a in advertisers)
    ):
        raise InvalidReport("invalid expected scope")
    kinds = ("keywords", "searchTerms")
    expected = {
        data / k / str(start + timedelta(days=i)) / (a + ext)
        for k in kinds
        for i in range(days)
        for a in advertisers
        for ext in (".done.json", ".jsonl.gz")
    }
    actual = {
        p for k in kinds for ext in ("*.done.json", "*.jsonl.gz") for p in (data / k).rglob(ext)
    }
    if expected != actual:
        for path in sorted(expected ^ actual):
            print("MISSING" if path in expected else "EXTRA", path.relative_to(data))
        raise InvalidReport("incomplete archive inventory")
    totals = dict.fromkeys(kinds, 0)
    checked = {}
    for marker in sorted(p for p in expected if p.name.endswith(".done.json")):
        fingerprint = hashlib.sha256(marker.read_bytes()).digest()
        _, batch = restore(marker)
        totals[batch.spec.dimension] += len(batch.rows)
        checked[marker] = fingerprint
    if any(totals[k] != manifest[k] for k in kinds):
        raise InvalidReport("unexpected archive totals")
    print("VALIDATED", len(checked), totals)
    return checked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["register", "import"])
    parser.add_argument("--data", type=Path, help="V3 data/ directory")
    parser.add_argument(
        "--manifest", type=Path, help="JSON: from,to,advertisers,keywords,searchTerms"
    )
    parser.add_argument("--enable-advertisers", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.apply and os.getenv("WALMART_AD_BOOTSTRAP_AUTHORIZED") != "true":
        parser.error("authorization required")
    if args.action == "register":
        for k, s in SPECS.items():
            print(k, s.cron, "UTC")
        if args.apply:
            with get_session_factory().begin() as db:
                register(db, args.enable_advertisers)
        else:
            print("PREVIEW_ONLY")
        return 0
    if not args.data or args.data.is_symlink():
        parser.error("provide the archive data directory")
    if not args.manifest:
        parser.error("import requires an independent --manifest")
    markers = inventory(args.data, json.loads(args.manifest.read_text()))
    if not args.apply:
        return 0
    failures = 0
    for marker in markers:
        try:
            if hashlib.sha256(marker.read_bytes()).digest() != markers[marker]:
                raise InvalidReport("manifest changed")
            key, batch = restore(marker)
            result = "VALID"
            if args.apply:
                with get_session_factory().begin() as db:
                    result = (
                        "STORED"
                        if publish(db, key, batch, archive=True)
                        else getattr(batch, "archive_result", "SKIPPED")
                    )
            if result in {"REVIEW_REQUIRED", "NEWER_INCOMPLETE"}:
                failures += 1
            print(key, batch.day, batch.aid, len(batch.rows), result, flush=True)
        except Exception as exc:
            failures += 1
            print("FAILED", marker.relative_to(args.data), type(exc).__name__, flush=True)
    print("manifests", len(markers), "failures", failures)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
