"""Read-only staging worker. Run only through the authenticated SSH launcher."""

import json
import os
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from sqlalchemy import text

from app.db.session import get_session_factory
from app.modules.integration_sync.schemas import SyncFailureQuery
from app.modules.integration_sync.service import IntegrationSyncService


def approved_sources(current: frozenset[str], allowed: set[str]) -> frozenset[str]:
    refs = frozenset(
        ref
        for ref in current
        if not ref.startswith(("shopify:", "system:"))
        and sha256(ref.encode()).hexdigest() in allowed
    )
    if not refs or len(refs) != len(allowed):
        raise ValueError("source coverage changed")
    return refs


def scan(
    service: IntegrationSyncService,
    refs: frozenset[str],
    start: datetime,
    end: datetime,
    page_size: int = 100,
) -> list[dict[str, object]]:
    if start >= end:
        raise ValueError("invalid interval")
    items: list[dict[str, object]] = []
    while start < end:
        stop = min(end, start + timedelta(days=1))
        page = 1
        seen = set()
        expected = None
        while True:
            query = SyncFailureQuery(from_at=start, to_at=stop, page=page, page_size=page_size)
            data, total = service.list_failures(query, refs)
            if expected is None:
                expected = total
            if total != expected or len(data.items) != min(total - len(seen), page_size):
                raise ValueError("incomplete page")
            for item in data.items:
                if item.run_id in seen or not start <= item.occurred_at < stop:
                    raise ValueError("inconsistent row")
                seen.add(item.run_id)
                items.append(item.model_dump(mode="json"))
            if len(seen) == total:
                break
            page += 1
        start = stop
    return items


def main() -> None:
    if os.environ.get("APP_ENV") != "staging":
        raise SystemExit("staging only")
    request = json.load(sys.stdin)
    with get_session_factory()() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        db.execute(text("SET LOCAL statement_timeout = '15s'"))
        service = IntegrationSyncService(db)
        refs = approved_sources(
            service.repository.list_configured_source_account_refs(), set(request["approved"])
        )
        end = datetime.now(UTC)
        last = request.get("last")
        start = (
            datetime.fromisoformat(last) - timedelta(minutes=30)
            if last
            else end - timedelta(days=1)
        )
        if last and datetime.fromisoformat(last) > end:
            raise ValueError("checkpoint ahead of clock")
        records = scan(service, refs, start, end)
        print(json.dumps({"until": end.isoformat(), "sources": len(refs), "items": records}))


if __name__ == "__main__":
    main()
