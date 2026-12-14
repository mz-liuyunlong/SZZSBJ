"""Bounded, all-or-nothing pagination for approved read-only Walmart operations.

No network, queue or database coupling is introduced. A configured WalmartClient
does the protected SCF dispatch; results are returned only if pagination ends
cleanly. This prevents publishing silently truncated pages.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from app.integrations.walmart.client import WalmartClient
from app.integrations.walmart.contracts import ContractError
from app.integrations.walmart.scf_bridge import GatewayRejected


class PaginationRejected(RuntimeError):
    """Stable error code; does not include raw Walmart payloads or parameters."""


@dataclass(frozen=True, slots=True)
class PageContract:
    operation: str
    items_path: tuple[str, ...]
    mode: Literal["offset", "cursor"]
    limit_field: str = "limit"
    offset_field: str = "offset"
    cursor_field: str = "nextCursor"
    next_cursor_path: tuple[str, ...] = ()
    total_path: tuple[str, ...] = ()
    identity_path: tuple[str, ...] = ()
    strict_snapshot: bool = False


def _lookup(payload: Any, path: tuple[str, ...]) -> Any:
    current = payload
    for name in path:
        if not isinstance(current, Mapping) or name not in current:
            raise PaginationRejected("WALMART_PAGE_SHAPE_CHANGED")
        current = current[name]
    return current


def collect_read_pages(
    client: WalmartClient,
    *,
    store_code: str,
    contract: PageContract,
    params: Mapping[str, str | int | bool] | None = None,
    page_size: int = 50,
    max_pages: int = 50,
    max_items: int = 2500,
    retry_attempts: int = 1,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[dict[str, Any], ...]:
    """Return full bounded page set or fail, never return a partial result.

    Optional bounded GET retries resume the same page in memory. A process
    restart discards the partial scan. Rate limits and policy denials are not
    retried here; the task scheduler must respect the provider cooldown.
    """
    if not 1 <= page_size <= 100 or not 1 <= max_pages <= 100:
        raise PaginationRejected("WALMART_PAGE_LIMIT_INVALID")
    if not 1 <= max_items <= 10000:
        raise PaginationRejected("WALMART_PAGE_LIMIT_INVALID")
    if not contract.items_path or contract.mode == "cursor" and not contract.next_cursor_path:
        raise PaginationRejected("WALMART_PAGE_CONTRACT_INVALID")
    if type(retry_attempts) is not int or not 1 <= retry_attempts <= 3:
        raise PaginationRejected("WALMART_PAGE_RETRY_INVALID")
    operation = client.registry.get(contract.operation)
    if operation.method != "GET" or operation.is_write:
        raise PaginationRejected("WALMART_PAGE_WRITE_FORBIDDEN")
    single_use_cursor = contract.operation == "inventories_list"
    if single_use_cursor and (
        contract.mode != "cursor"
        or contract.cursor_field != "nextCursor"
        or not contract.next_cursor_path
        or page_size > 50
    ):
        raise PaginationRejected("WALMART_PAGE_CONTRACT_INVALID")
    base = dict(params or {})
    forbidden = {contract.limit_field, contract.offset_field, contract.cursor_field}
    if forbidden.intersection(base):
        raise PaginationRejected("WALMART_PAGE_PARAMETER_CONFLICT")
    collected: list[dict[str, Any]] = []
    offset = 0
    cursor: str | None = None
    seen_cursors: set[str] = set()
    seen_identities: set[tuple[type, str | int]] = set()
    expected_total: int | None = None
    for page_index in range(max_pages):
        query = dict(base)
        query[contract.limit_field] = page_size
        if contract.mode == "offset":
            query[contract.offset_field] = offset
        elif cursor is not None:
            query[contract.cursor_field] = cursor
        # Even a timed-out request might have consumed the provider's cursor.
        # Restart the whole scan on failure rather than replaying it.
        page_attempts = 1 if single_use_cursor else retry_attempts
        for attempt in range(page_attempts):
            try:
                result = client.call(
                    store_code,
                    contract.operation,
                    params=query,
                    allow_writes=False,
                )
            except ContractError:
                raise
            except GatewayRejected as error:
                if str(error) != "WALMART_GATEWAY_UNAVAILABLE" or attempt + 1 == page_attempts:
                    raise PaginationRejected("WALMART_PAGE_REQUEST_FAILED") from None
            except Exception:
                raise PaginationRejected("WALMART_PAGE_REQUEST_FAILED") from None
            else:
                if 200 <= result.status_code < 300:
                    break
                if result.status_code == 429:
                    code = (
                        "WALMART_PAGE_RATE_LIMITED"
                        if retry_attempts > 1 or single_use_cursor
                        else "WALMART_PAGE_REQUEST_FAILED"
                    )
                    raise PaginationRejected(code)
                if result.status_code not in (500, 502, 503, 504) or attempt + 1 == page_attempts:
                    raise PaginationRejected("WALMART_PAGE_REQUEST_FAILED")
            time.sleep(2 ** (attempt + 1))
        else:
            raise PaginationRejected("WALMART_PAGE_REQUEST_FAILED")
        items = _lookup(result.data, contract.items_path)
        if not isinstance(items, list) or len(items) > page_size:
            raise PaginationRejected("WALMART_PAGE_SHAPE_CHANGED")
        if any(not isinstance(item, dict) for item in items):
            raise PaginationRejected("WALMART_PAGE_SHAPE_CHANGED")
        if len(collected) + len(items) > max_items:
            raise PaginationRejected("WALMART_PAGE_ITEM_LIMIT_EXCEEDED")
        if contract.identity_path:
            for item in items:
                identity = _lookup(item, contract.identity_path)
                if type(identity) not in (str, int) or identity == "":
                    raise PaginationRejected("WALMART_PAGE_SHAPE_CHANGED")
                marker = (type(identity), identity)
                if marker in seen_identities:
                    raise PaginationRejected("WALMART_PAGE_DUPLICATE_IDENTITY")
                seen_identities.add(marker)
        collected.extend(items)
        total = _lookup(result.data, contract.total_path) if contract.total_path else None
        if total is not None and (type(total) is not int or total < 0):
            raise PaginationRejected("WALMART_PAGE_SHAPE_CHANGED")
        if contract.total_path and contract.strict_snapshot:
            if total is None:
                raise PaginationRejected("WALMART_PAGE_SHAPE_CHANGED")
            if expected_total is None:
                expected_total = total
            elif expected_total != total:
                raise PaginationRejected("WALMART_PAGE_TOTAL_CHANGED")
        if progress is not None:
            progress(page_index + 1, len(collected))
        if contract.mode == "offset":
            offset += len(items)
            if total is not None:
                if len(collected) > total:
                    raise PaginationRejected("WALMART_PAGE_SHAPE_CHANGED")
                if len(collected) == total:
                    return tuple(collected)
                if not items:
                    raise PaginationRejected("WALMART_PAGE_INCOMPLETE")
            elif len(items) < page_size:
                return tuple(collected)
        else:
            if single_use_cursor:
                parent = _lookup(result.data, contract.next_cursor_path[:-1])
                if not isinstance(parent, Mapping):
                    raise PaginationRejected("WALMART_PAGE_SHAPE_CHANGED")
                next_cursor = parent.get(contract.next_cursor_path[-1])
            else:
                next_cursor = _lookup(result.data, contract.next_cursor_path)
            if next_cursor in (None, ""):
                if total is not None and len(collected) != total:
                    raise PaginationRejected("WALMART_PAGE_INCOMPLETE")
                return tuple(collected)
            if not isinstance(next_cursor, str) or len(next_cursor) > 2048:
                raise PaginationRejected("WALMART_PAGE_SHAPE_CHANGED")
            if next_cursor in seen_cursors or not items:
                raise PaginationRejected("WALMART_PAGE_CURSOR_LOOP")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
    raise PaginationRejected("WALMART_PAGE_LIMIT_REACHED")
