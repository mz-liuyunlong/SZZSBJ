"""Synthetic approved provider; no production source is admitted by these fixtures."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app.core.auth import Principal
from app.modules.automation.catalog import build_catalog_snapshot
from app.modules.automation.contracts import ContractError
from app.modules.automation.manifest import SourceManifest
from app.modules.automation.provider_sdk import (
    AdapterBinding,
    ProviderReader,
    SourcePage,
    SourceRecord,
)

_NOW = datetime(2026, 1, 15, tzinfo=UTC)
_SOURCE = "synthetic.provider"
_ACCOUNT = "synthetic-account"


def _manifest(
    *, capabilities: list[str] | None = None, history_days: int = 0, max_scan: int = 2
) -> SourceManifest:
    common = {
        "label": "Synthetic",
        "dictionary_ref": "synthetic-dictionary",
        "nullable": False,
        "lineage_ref": "synthetic-lineage",
        "owner_ref": "synthetic-owner",
        "sensitivity": "internal",
        "field_permission": "synthetic-field-read",
    }
    return SourceManifest.model_validate(
        {
            "schema_version": 1,
            "source_key": _SOURCE,
            "version": 1,
            "lifecycle": "approved",
            "contract_ref": "synthetic-contract",
            "authority_ref": "synthetic-authority",
            "owner_ref": "synthetic-owner",
            "provider_kind": "approved_read_model",
            "adapter_key": "synthetic.adapter",
            "capabilities": capabilities or ["scan", "get_by_keys"],
            "grain": "synthetic_object",
            "identity": ["object_id"],
            "scope_fields": ["account_ref"],
            "source_revision": "revision",
            "as_of": "as_of",
            "fields": [
                {
                    "field_id": "object_id",
                    "type": "id",
                    **{**common, "field_permission": "synthetic-identity-read"},
                },
                {"field_id": "account_ref", "type": "id", **common},
                {"field_id": "revision", "type": "id", **common},
                {"field_id": "as_of", "type": "timestamp", "timezone": "UTC", **common},
                {"field_id": "metric", "type": "integer", **common},
            ],
            "freshness": {"max_age_seconds": 86400, "timezone": "UTC"},
            "limits": {
                "max_page": 2,
                "max_scan": max_scan,
                "timeout_seconds": 3,
                "history_days": history_days,
            },
            "approval_ref": "synthetic-approval",
        }
    )


def _reader(engine, adapter, *, capabilities=None, history_days=0, max_scan=2) -> ProviderReader:
    catalog = build_catalog_snapshot(
        [],
        [_manifest(capabilities=capabilities, history_days=history_days, max_scan=max_scan)],
        implementation_allowlist={},
        adapter_allowlist=frozenset({"synthetic.adapter"}),
        verify_approval=lambda _entry: True,  # Test double, not a production approval.
    )
    return ProviderReader(
        engine=engine,
        catalog=catalog,
        bindings={"synthetic.adapter": AdapterBinding(adapter, "synthetic-source-read")},
    )


def _record(
    *,
    account: str = _ACCOUNT,
    key: str = "synthetic-object",
    fields=None,
    as_of: datetime = _NOW,
    revision: str = "synthetic-revision",
) -> SourceRecord:
    return SourceRecord(
        object_key=(key,),
        scope_key=account,
        source_version=1,
        source_revision=revision,
        as_of=as_of,
        values=fields if fields is not None else {"metric": 1},
    )


def _engine():
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing provider test outside isolated automation database")
    return create_engine(url, hide_parameters=True)


def test_provider_scan_and_get_are_bounded_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine()
    calls: list[tuple[str, tuple[str, ...]]] = []

    def authorize(**kwargs):
        calls.append((kwargs["source_account_ref"], kwargs["field_permission_keys"]))

    monkeypatch.setattr("app.modules.automation.provider_sdk.require_automation_access", authorize)

    class Adapter:
        def scan(self, session, *, source_account_ref, fields, as_of, cursor, limit):
            assert session.scalar(text("SHOW transaction_read_only")) == "on"
            assert session.scalar(text("SHOW transaction_isolation")) == "repeatable read"
            assert session.scalar(text("SHOW statement_timeout")) == "3s"
            assert (source_account_ref, fields, as_of, cursor, limit) == (
                _ACCOUNT,
                frozenset({"metric"}),
                _NOW,
                None,
                2,
            )
            return SourcePage((_record(),), "next-synthetic-cursor")

        def get_by_keys(self, session, *, source_account_ref, keys, fields, as_of):
            assert session.scalar(text("SHOW transaction_read_only")) == "on"
            assert (source_account_ref, keys, fields, as_of) == (
                _ACCOUNT,
                (("synthetic-object",),),
                frozenset({"metric"}),
                _NOW,
            )
            return (_record(),)

    try:
        reader = _reader(engine, Adapter())
        principal = Principal("synthetic-user", frozenset())
        page = reader.scan(
            principal=principal,
            source_key=_SOURCE,
            version=1,
            source_account_ref=_ACCOUNT,
            fields=frozenset({"metric"}),
            as_of=_NOW,
            limit=2,
        )
        assert len(page.records) == 1 and page.next_cursor == "next-synthetic-cursor"
        assert reader.get_by_keys(
            principal=principal,
            source_key=_SOURCE,
            version=1,
            source_account_ref=_ACCOUNT,
            keys=(("synthetic-object",),),
            fields=frozenset({"metric"}),
            as_of=_NOW,
        ) == (_record(),)
        assert calls == [(_ACCOUNT, ("synthetic-field-read", "synthetic-identity-read"))] * 2
    finally:
        engine.dispose()


def test_provider_rejects_unapproved_field_and_unsupported_capability() -> None:
    engine = _engine()
    adapter = Mock()
    try:
        reader = _reader(engine, adapter, capabilities=["get_by_keys"])
        args = dict(
            principal=Principal("synthetic-user", frozenset()),
            source_key=_SOURCE,
            version=1,
            source_account_ref=_ACCOUNT,
            fields=frozenset({"metric"}),
            as_of=_NOW,
        )
        with pytest.raises(ContractError, match="UNSUPPORTED_CAPABILITY"):
            reader.scan(**args)
        with pytest.raises(ContractError, match="SOURCE_FIELD_NOT_ALLOWED"):
            reader.get_by_keys(**{**args, "fields": frozenset({"private_field"})}, keys=(("x",),))
        with pytest.raises(ContractError, match="INVALID_SOURCE_KEYS"):
            reader.get_by_keys(**args, keys=(("x",), ("x",)))
        adapter.scan.assert_not_called()
        adapter.get_by_keys.assert_not_called()
    finally:
        engine.dispose()


def test_get_by_keys_preserves_requested_order(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine()
    monkeypatch.setattr(
        "app.modules.automation.provider_sdk.require_automation_access", lambda **_: None
    )

    class Adapter:
        def get_by_keys(self, _session, *, keys, **_kwargs):
            return tuple(_record(key=key[0]) for key in keys)

    try:
        reader = _reader(engine, Adapter())
        result = reader.get_by_keys(
            principal=Principal("synthetic-user", frozenset()),
            source_key=_SOURCE,
            version=1,
            source_account_ref=_ACCOUNT,
            keys=(("synthetic-z",), ("synthetic-a",)),
            fields=frozenset({"metric"}),
            as_of=_NOW,
        )
        assert [record.object_key for record in result] == [
            ("synthetic-z",),
            ("synthetic-a",),
        ]
        Adapter.get_by_keys = lambda self, _session, *, keys, **_kwargs: tuple(
            _record(key=key[0]) for key in reversed(keys)
        )
        with pytest.raises(ContractError, match="SOURCE_RECORD_CONTRACT_FAILED"):
            reader.get_by_keys(
                principal=Principal("synthetic-user", frozenset()),
                source_key=_SOURCE,
                version=1,
                source_account_ref=_ACCOUNT,
                keys=(("synthetic-z",), ("synthetic-a",)),
                fields=frozenset({"metric"}),
                as_of=_NOW,
            )
    finally:
        engine.dispose()


def test_provider_rejects_cross_account_and_extra_field(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine()
    monkeypatch.setattr(
        "app.modules.automation.provider_sdk.require_automation_access", lambda **_: None
    )

    class Adapter:
        def scan(self, *_args, **_kwargs):
            return SourcePage((_record(account="other-account"),))

    try:
        reader = _reader(engine, Adapter())
        args = dict(
            principal=Principal("synthetic-user", frozenset()),
            source_key=_SOURCE,
            version=1,
            source_account_ref=_ACCOUNT,
            fields=frozenset({"metric"}),
            as_of=_NOW,
            limit=2,
        )
        with pytest.raises(ContractError, match="SOURCE_RECORD_CONTRACT_FAILED"):
            reader.scan(**args)
        Adapter.scan = lambda self, *_args, **_kwargs: SourcePage(
            (replace(_record(), source_version=2),)
        )
        with pytest.raises(ContractError, match="SOURCE_RECORD_CONTRACT_FAILED"):
            reader.scan(**args)
        Adapter.scan = lambda self, *_args, **_kwargs: SourcePage(
            (_record(fields={"private_field": "secret"}),)
        )
        with pytest.raises(ContractError, match="SOURCE_RECORD_CONTRACT_FAILED"):
            reader.scan(**args)
    finally:
        engine.dispose()


def test_provider_blocks_adapter_writes_and_rolls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine()
    monkeypatch.setattr(
        "app.modules.automation.provider_sdk.require_automation_access", lambda **_: None
    )

    class Adapter:
        def scan(self, session, **_kwargs):
            session.execute(text("CREATE TEMP TABLE synthetic_provider_write_blocked (id integer)"))
            return SourcePage(())

    try:
        reader = _reader(engine, Adapter())
        with pytest.raises(DBAPIError):
            reader.scan(
                principal=Principal("synthetic-user", frozenset()),
                source_key=_SOURCE,
                version=1,
                source_account_ref=_ACCOUNT,
                fields=frozenset({"metric"}),
                as_of=_NOW,
                limit=2,
            )
        with engine.connect() as connection:
            assert (
                connection.scalar(
                    text("SELECT to_regclass('pg_temp.synthetic_provider_write_blocked')")
                )
                is None
            )
    finally:
        engine.dispose()


def test_snapshot_scan_uses_one_transaction_and_rejects_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _engine()
    monkeypatch.setattr(
        "app.modules.automation.provider_sdk.require_automation_access", lambda **_: None
    )
    snapshots: list[tuple[int, str]] = []

    class Adapter:
        def scan(self, session, *, cursor, limit, **_kwargs):
            snapshots.append(
                (
                    session.scalar(text("SELECT pg_backend_pid()")),
                    session.scalar(text("SELECT txid_current_snapshot()")),
                )
            )
            if cursor is None:
                assert limit in {1, 2}
                return SourcePage((_record(key="synthetic-a"),), "synthetic-next")
            assert cursor == "synthetic-next"
            assert limit == 1
            return SourcePage((_record(key="synthetic-b"),))

    try:
        reader = _reader(engine, Adapter())
        args = dict(
            principal=Principal("synthetic-user", frozenset()),
            source_key=_SOURCE,
            version=1,
            source_account_ref=_ACCOUNT,
            fields=frozenset({"metric"}),
            as_of=_NOW,
        )
        rows = reader.scan_snapshot(**args, max_records=2)
        assert [row.object_key for row in rows] == [("synthetic-a",), ("synthetic-b",)]
        assert len(set(snapshots)) == 1
        with pytest.raises(ContractError, match="SOURCE_SCAN_LIMIT_EXCEEDED"):
            reader.scan_snapshot(**args, max_records=1)
    finally:
        engine.dispose()


def test_history_snapshot_is_bounded_and_keeps_distinct_observations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _engine()
    monkeypatch.setattr(
        "app.modules.automation.provider_sdk.require_automation_access", lambda **_: None
    )
    first_at = datetime(2026, 1, 14, 12, tzinfo=UTC)
    second_at = datetime(2026, 1, 14, 18, tzinfo=UTC)
    start_at = datetime(2026, 1, 14, tzinfo=UTC)
    observed_transactions: list[tuple[int, str]] = []

    class Adapter:
        def history(self, session, *, keys, cursor, limit, **_kwargs):
            assert keys == (("synthetic-object",),)
            assert session.scalar(text("SHOW transaction_read_only")) == "on"
            observed_transactions.append(
                (
                    session.scalar(text("SELECT pg_backend_pid()")),
                    session.scalar(text("SELECT txid_current_snapshot()")),
                )
            )
            if cursor is None:
                assert limit in {1, 2}
                return SourcePage((_record(as_of=first_at),), "synthetic-history-next")
            assert cursor == "synthetic-history-next" and limit == 1
            return SourcePage((_record(as_of=second_at),))

    try:
        reader = _reader(engine, Adapter(), capabilities=["history"], history_days=1)
        args = dict(
            principal=Principal("synthetic-user", frozenset()),
            source_key=_SOURCE,
            version=1,
            source_account_ref=_ACCOUNT,
            keys=(("synthetic-object",),),
            fields=frozenset({"metric"}),
            snapshot_at=_NOW,
            start_at=start_at,
            end_at=_NOW,
        )
        rows = reader.history_snapshot(**args, max_records=2)
        assert [row.as_of for row in rows] == [first_at, second_at]
        assert len(set(observed_transactions)) == 1
        with pytest.raises(ContractError, match="SOURCE_SCAN_LIMIT_EXCEEDED"):
            reader.history_snapshot(**args, max_records=1)
        with pytest.raises(ContractError, match="SOURCE_HISTORY_WINDOW_EXCEEDED"):
            reader.history_snapshot(
                **{**args, "start_at": datetime(2026, 1, 13, tzinfo=UTC)},
                max_records=2,
            )
        with pytest.raises(ContractError, match="SOURCE_RECORD_CONTRACT_FAILED"):
            reader.history_snapshot(**{**args, "snapshot_at": first_at}, max_records=2)
    finally:
        engine.dispose()


def test_history_requires_declared_and_bound_capability() -> None:
    engine = _engine()
    args = dict(
        principal=Principal("synthetic-user", frozenset()),
        source_key=_SOURCE,
        version=1,
        source_account_ref=_ACCOUNT,
        keys=(("synthetic-object",),),
        fields=frozenset({"metric"}),
        snapshot_at=_NOW,
        start_at=datetime(2026, 1, 14, tzinfo=UTC),
        end_at=_NOW,
        max_records=1,
    )
    try:
        with pytest.raises(ContractError, match="UNSUPPORTED_CAPABILITY"):
            _reader(engine, Mock()).history_snapshot(**args)
        with pytest.raises(ContractError, match="ADAPTER_CAPABILITY_NOT_BOUND"):
            _reader(engine, object(), capabilities=["history"], history_days=1).history_snapshot(
                **args
            )
    finally:
        engine.dispose()


def test_snapshot_scan_rejects_cursor_cycle(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine()
    monkeypatch.setattr(
        "app.modules.automation.provider_sdk.require_automation_access", lambda **_: None
    )

    class Adapter:
        def scan(self, _session, *, cursor, **_kwargs):
            if cursor is None:
                return SourcePage((_record(key="synthetic-a"),), "cursor-a")
            if cursor == "cursor-a":
                return SourcePage((_record(key="synthetic-b"),), "cursor-b")
            return SourcePage((_record(key="synthetic-c"),), "cursor-a")

    try:
        reader = _reader(engine, Adapter(), max_scan=3)
        with pytest.raises(ContractError, match="SOURCE_CURSOR_INVALID"):
            reader.scan_snapshot(
                principal=Principal("synthetic-user", frozenset()),
                source_key=_SOURCE,
                version=1,
                source_account_ref=_ACCOUNT,
                fields=frozenset({"metric"}),
                as_of=_NOW,
                max_records=3,
            )
    finally:
        engine.dispose()
