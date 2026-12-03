"""Bounded read boundary for explicitly approved automation source adapters."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, TypeVar
from zoneinfo import ZoneInfo

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.core.auth import Principal
from app.modules.automation.authorization import require_automation_access
from app.modules.automation.catalog import CatalogSnapshot
from app.modules.automation.contracts import ContractError
from app.modules.automation.manifest import SourceManifest


@dataclass(frozen=True, slots=True)
class SourceRecord:
    object_key: tuple[str, ...]
    scope_key: str
    source_version: int
    source_revision: str
    as_of: datetime
    values: Mapping[str, object]
    quality: str = "VALID"
    tombstone: bool = False


@dataclass(frozen=True, slots=True)
class SourcePage:
    records: tuple[SourceRecord, ...]
    next_cursor: str | None = None


class ReadAdapter(Protocol):
    """Fixed implementation; an adapter owns its parameterized SQL and stable ordering."""

    def scan(
        self,
        session: Session,
        *,
        source_account_ref: str,
        fields: frozenset[str],
        as_of: datetime,
        cursor: str | None,
        limit: int,
    ) -> SourcePage: ...

    def get_by_keys(
        self,
        session: Session,
        *,
        source_account_ref: str,
        keys: tuple[tuple[str, ...], ...],
        fields: frozenset[str],
        as_of: datetime,
    ) -> tuple[SourceRecord, ...]: ...

    def history(
        self,
        session: Session,
        *,
        source_account_ref: str,
        keys: tuple[tuple[str, ...], ...],
        fields: frozenset[str],
        snapshot_at: datetime,
        start_at: datetime,
        end_at: datetime,
        cursor: str | None,
        limit: int,
    ) -> SourcePage: ...


@dataclass(frozen=True, slots=True)
class AdapterBinding:
    adapter: ReadAdapter
    source_permission_key: str


_T = TypeVar("_T")


class ProviderReader:
    """Admit only catalog versions and code-bound adapters; never accept caller SQL."""

    def __init__(
        self,
        *,
        engine: Engine,
        catalog: CatalogSnapshot,
        bindings: Mapping[str, AdapterBinding],
    ) -> None:
        self.engine = engine
        self.catalog = catalog
        self.bindings = dict(bindings)

    def _prepare(
        self,
        *,
        source_key: str,
        version: int,
        capability: str,
        fields: frozenset[str],
    ) -> tuple[SourceManifest, AdapterBinding, tuple[str, ...]]:
        manifest = self.catalog.source(source_key, version)
        if capability not in manifest.capabilities:
            raise ContractError("UNSUPPORTED_CAPABILITY")
        binding = self.bindings.get(manifest.adapter_key)
        if binding is None or not binding.source_permission_key:
            raise ContractError("ADAPTER_NOT_BOUND")
        declared = {field.field_id: field for field in manifest.fields}
        if not fields or not fields <= declared.keys():
            raise ContractError("SOURCE_FIELD_NOT_ALLOWED")
        if manifest.source_revision is None or manifest.as_of is None:
            raise ContractError("SOURCE_REVISION_AND_AS_OF_REQUIRED")
        visible = set(fields) | set(manifest.identity) | set(manifest.scope_fields)
        visible.update((manifest.source_revision, manifest.as_of))
        permissions = tuple(sorted({declared[field].field_permission for field in visible}))
        return manifest, binding, permissions

    def _read(self, callback: Callable[[Session], _T], *, timeout_seconds: int) -> _T:
        if self.engine.dialect.name != "postgresql":
            raise ContractError("READ_ONLY_POSTGRESQL_REQUIRED")
        with self.engine.connect() as connection:
            transaction = connection.begin()
            try:
                connection.exec_driver_sql(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                )
                connection.exec_driver_sql(
                    "SELECT set_config('statement_timeout', %s, true)",
                    (str(timeout_seconds * 1000),),
                )
                with Session(bind=connection) as session:
                    return callback(session)
            finally:
                transaction.rollback()

    @staticmethod
    def _validate_records(
        records: tuple[SourceRecord, ...],
        *,
        manifest: SourceManifest,
        source_account_ref: str,
        fields: frozenset[str],
        as_of: datetime,
        limit: int,
        ordered: bool = False,
    ) -> None:
        if not isinstance(records, tuple) or len(records) > limit:
            raise ContractError("SOURCE_PAGE_LIMIT_EXCEEDED")
        seen: set[tuple[str, ...]] = set()
        previous: tuple[str, ...] | None = None
        for record in records:
            if (
                not isinstance(record, SourceRecord)
                or not isinstance(record.object_key, tuple)
                or not isinstance(record.scope_key, str)
                or not isinstance(record.as_of, datetime)
                or not isinstance(record.values, Mapping)
                or not isinstance(record.quality, str)
                or not isinstance(record.tombstone, bool)
                or type(record.source_version) is not int
                or record.source_version != manifest.version
                or not isinstance(record.source_revision, str)
                or len(record.object_key) != len(manifest.identity)
                or any(not isinstance(value, str) or not value for value in record.object_key)
                or not record.source_revision
                or record.as_of.tzinfo is None
                or record.scope_key != source_account_ref
                or record.as_of > as_of
                or not record.values.keys() <= fields
                or record.quality not in {"VALID", "MISSING", "STALE", "INVALID"}
                or record.object_key in seen
                or (ordered and previous is not None and record.object_key <= previous)
            ):
                raise ContractError("SOURCE_RECORD_CONTRACT_FAILED")
            seen.add(record.object_key)
            previous = record.object_key

    def scan(
        self,
        *,
        principal: Principal,
        source_key: str,
        version: int,
        source_account_ref: str,
        fields: frozenset[str],
        as_of: datetime,
        cursor: str | None = None,
        limit: int = 100,
    ) -> SourcePage:
        if not isinstance(fields, frozenset) or not all(isinstance(field, str) for field in fields):
            raise ContractError("SOURCE_FIELD_NOT_ALLOWED")
        manifest, binding, permissions = self._prepare(
            source_key=source_key, version=version, capability="scan", fields=fields
        )
        if (
            not isinstance(as_of, datetime)
            or as_of.tzinfo is None
            or type(limit) is not int
            or not 1 <= limit <= manifest.limits.max_page
            or (
                cursor is not None
                and (not isinstance(cursor, str) or not cursor or len(cursor) > 256)
            )
        ):
            raise ContractError("INVALID_SOURCE_PAGE")

        def read(session: Session) -> SourcePage:
            require_automation_access(
                session=session,
                principal=principal,
                action="preview",
                source_permission_key=binding.source_permission_key,
                source_account_ref=source_account_ref,
                field_permission_keys=permissions,
            )
            page = binding.adapter.scan(
                session,
                source_account_ref=source_account_ref,
                fields=fields,
                as_of=as_of,
                cursor=cursor,
                limit=limit,
            )
            if not isinstance(page, SourcePage):
                raise ContractError("SOURCE_PAGE_CONTRACT_FAILED")
            self._validate_records(
                page.records,
                manifest=manifest,
                source_account_ref=source_account_ref,
                fields=fields,
                as_of=as_of,
                limit=limit,
                ordered=True,
            )
            if page.next_cursor is not None and (
                not isinstance(page.next_cursor, str)
                or not page.next_cursor
                or not page.records
                or page.next_cursor == cursor
                or len(page.next_cursor) > 256
            ):
                raise ContractError("SOURCE_CURSOR_INVALID")
            return page

        return self._read(read, timeout_seconds=manifest.limits.timeout_seconds)

    def scan_snapshot(
        self,
        *,
        principal: Principal,
        source_key: str,
        version: int,
        source_account_ref: str,
        fields: frozenset[str],
        as_of: datetime,
        max_records: int,
    ) -> tuple[SourceRecord, ...]:
        """Read all pages inside one repeatable snapshot; reject an incomplete cap."""
        if not isinstance(fields, frozenset) or not all(isinstance(field, str) for field in fields):
            raise ContractError("SOURCE_FIELD_NOT_ALLOWED")
        manifest, binding, permissions = self._prepare(
            source_key=source_key, version=version, capability="scan", fields=fields
        )
        if (
            not isinstance(as_of, datetime)
            or as_of.tzinfo is None
            or type(max_records) is not int
            or not 1 <= max_records <= manifest.limits.max_scan
        ):
            raise ContractError("INVALID_SOURCE_SCAN_LIMIT")

        def read(session: Session) -> tuple[SourceRecord, ...]:
            require_automation_access(
                session=session,
                principal=principal,
                action="preview",
                source_permission_key=binding.source_permission_key,
                source_account_ref=source_account_ref,
                field_permission_keys=permissions,
            )
            found: list[SourceRecord] = []
            seen: set[tuple[str, ...]] = set()
            seen_cursors: set[str] = set()
            cursor: str | None = None
            while True:
                remaining = max_records - len(found)
                page = binding.adapter.scan(
                    session,
                    source_account_ref=source_account_ref,
                    fields=fields,
                    as_of=as_of,
                    cursor=cursor,
                    limit=min(remaining, manifest.limits.max_page),
                )
                if not isinstance(page, SourcePage):
                    raise ContractError("SOURCE_PAGE_CONTRACT_FAILED")
                self._validate_records(
                    page.records,
                    manifest=manifest,
                    source_account_ref=source_account_ref,
                    fields=fields,
                    as_of=as_of,
                    limit=min(remaining, manifest.limits.max_page),
                    ordered=True,
                )
                for record in page.records:
                    if record.object_key in seen or (
                        found and record.object_key <= found[-1].object_key
                    ):
                        raise ContractError("SOURCE_RECORD_CONTRACT_FAILED")
                    seen.add(record.object_key)
                    found.append(record)
                if page.next_cursor is None:
                    return tuple(found)
                if (
                    not isinstance(page.next_cursor, str)
                    or not page.next_cursor
                    or page.next_cursor in seen_cursors
                    or len(page.next_cursor) > 256
                    or not page.records
                ):
                    raise ContractError("SOURCE_CURSOR_INVALID")
                if len(found) >= max_records:
                    raise ContractError("SOURCE_SCAN_LIMIT_EXCEEDED")
                seen_cursors.add(page.next_cursor)
                cursor = page.next_cursor

        return self._read(read, timeout_seconds=manifest.limits.timeout_seconds)

    def get_by_keys(
        self,
        *,
        principal: Principal,
        source_key: str,
        version: int,
        source_account_ref: str,
        keys: tuple[tuple[str, ...], ...],
        fields: frozenset[str],
        as_of: datetime,
    ) -> tuple[SourceRecord, ...]:
        if not isinstance(fields, frozenset) or not all(isinstance(field, str) for field in fields):
            raise ContractError("SOURCE_FIELD_NOT_ALLOWED")
        manifest, binding, permissions = self._prepare(
            source_key=source_key, version=version, capability="get_by_keys", fields=fields
        )
        if (
            not isinstance(as_of, datetime)
            or as_of.tzinfo is None
            or not isinstance(keys, tuple)
            or not keys
            or len(keys) > manifest.limits.max_page
            or any(
                not isinstance(key, tuple)
                or len(key) != len(manifest.identity)
                or any(not isinstance(value, str) or not value for value in key)
                for key in keys
            )
        ):
            raise ContractError("INVALID_SOURCE_KEYS")
        if len(set(keys)) != len(keys):
            raise ContractError("INVALID_SOURCE_KEYS")

        def read(session: Session) -> tuple[SourceRecord, ...]:
            require_automation_access(
                session=session,
                principal=principal,
                action="preview",
                source_permission_key=binding.source_permission_key,
                source_account_ref=source_account_ref,
                field_permission_keys=permissions,
            )
            records = binding.adapter.get_by_keys(
                session,
                source_account_ref=source_account_ref,
                keys=keys,
                fields=fields,
                as_of=as_of,
            )
            self._validate_records(
                records,
                manifest=manifest,
                source_account_ref=source_account_ref,
                fields=fields,
                as_of=as_of,
                limit=len(keys),
            )
            positions = {key: index for index, key in enumerate(keys)}
            if any(record.object_key not in positions for record in records) or any(
                positions[left.object_key] >= positions[right.object_key]
                for left, right in zip(records, records[1:], strict=False)
            ):
                raise ContractError("SOURCE_RECORD_CONTRACT_FAILED")
            return records

        return self._read(read, timeout_seconds=manifest.limits.timeout_seconds)

    def history_snapshot(
        self,
        *,
        principal: Principal,
        source_key: str,
        version: int,
        source_account_ref: str,
        keys: tuple[tuple[str, ...], ...],
        fields: frozenset[str],
        snapshot_at: datetime,
        start_at: datetime,
        end_at: datetime,
        max_records: int,
    ) -> tuple[SourceRecord, ...]:
        """Read bounded history in one snapshot; preserve distinct observed revisions."""
        if not isinstance(fields, frozenset) or not all(isinstance(field, str) for field in fields):
            raise ContractError("SOURCE_FIELD_NOT_ALLOWED")
        manifest, binding, permissions = self._prepare(
            source_key=source_key, version=version, capability="history", fields=fields
        )
        if (
            not isinstance(start_at, datetime)
            or start_at.tzinfo is None
            or not isinstance(end_at, datetime)
            or end_at.tzinfo is None
            or not isinstance(snapshot_at, datetime)
            or snapshot_at.tzinfo is None
            or start_at >= end_at
            or not isinstance(keys, tuple)
            or not keys
            or len(keys) > manifest.limits.max_page
            or any(
                not isinstance(key, tuple)
                or len(key) != len(manifest.identity)
                or any(not isinstance(value, str) or not value for value in key)
                for key in keys
            )
            or len(set(keys)) != len(keys)
            or type(max_records) is not int
            or not 1 <= max_records <= manifest.limits.max_scan
        ):
            raise ContractError("INVALID_SOURCE_HISTORY_REQUEST")
        local_zone = ZoneInfo(manifest.freshness.timezone)
        business_days = (
            end_at.astimezone(local_zone).date() - start_at.astimezone(local_zone).date()
        ).days
        if manifest.limits.history_days == 0 or business_days > manifest.limits.history_days:
            raise ContractError("SOURCE_HISTORY_WINDOW_EXCEEDED")
        history_method = getattr(binding.adapter, "history", None)
        if not callable(history_method):
            raise ContractError("ADAPTER_CAPABILITY_NOT_BOUND")

        def read(session: Session) -> tuple[SourceRecord, ...]:
            require_automation_access(
                session=session,
                principal=principal,
                action="preview",
                source_permission_key=binding.source_permission_key,
                source_account_ref=source_account_ref,
                field_permission_keys=permissions,
            )
            requested = set(keys)
            found: list[SourceRecord] = []
            seen: set[tuple[tuple[str, ...], datetime, str]] = set()
            seen_cursors: set[str] = set()
            cursor: str | None = None
            while True:
                page = history_method(
                    session,
                    source_account_ref=source_account_ref,
                    keys=keys,
                    fields=fields,
                    snapshot_at=snapshot_at,
                    start_at=start_at,
                    end_at=end_at,
                    cursor=cursor,
                    limit=min(manifest.limits.max_page, max_records - len(found)),
                )
                if not isinstance(page, SourcePage):
                    raise ContractError("SOURCE_PAGE_CONTRACT_FAILED")
                if len(page.records) > min(manifest.limits.max_page, max_records - len(found)):
                    raise ContractError("SOURCE_PAGE_LIMIT_EXCEEDED")
                for record in page.records:
                    self._validate_records(
                        (record,),
                        manifest=manifest,
                        source_account_ref=source_account_ref,
                        fields=fields,
                        as_of=snapshot_at,
                        limit=1,
                    )
                    identity = (record.object_key, record.as_of, record.source_revision)
                    if record.object_key not in requested or identity in seen:
                        raise ContractError("SOURCE_RECORD_CONTRACT_FAILED")
                    seen.add(identity)
                    found.append(record)
                if page.next_cursor is None:
                    return tuple(found)
                if (
                    not isinstance(page.next_cursor, str)
                    or not page.next_cursor
                    or page.next_cursor in seen_cursors
                    or len(page.next_cursor) > 256
                    or not page.records
                ):
                    raise ContractError("SOURCE_CURSOR_INVALID")
                if len(found) >= max_records:
                    raise ContractError("SOURCE_SCAN_LIMIT_EXCEEDED")
                seen_cursors.add(page.next_cursor)
                cursor = page.next_cursor

        return self._read(read, timeout_seconds=manifest.limits.timeout_seconds)
