"""GTIN source isolation and fail-closed formatting."""

from __future__ import annotations

import csv
import json
from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings, SettingsError, get_test_database_url
from app.integrations.walmart.gtin_input import (
    GtinSourceRejected,
    build_gtin_input,
    build_system_gtin_input,
    ensure_worker_gtin_limit,
)


def test_missing_gtin_source_denied(monkeypatch, tmp_path):
    monkeypatch.delenv("SZZSBJ_WALMART_GTIN_SOURCES", raising=False)
    with pytest.raises(GtinSourceRejected, match="GTIN_SOURCE_UNCONFIGURED"):
        build_gtin_input(store_code="CN2502", store_id="123456789", directory=tmp_path)


def test_source_mapping_requires_approved_root(monkeypatch, tmp_path):
    source = tmp_path / "input.csv"
    source.write_text("store_id,item_id,gtin\n123456789,1,12345\n")
    monkeypatch.setenv(
        "SZZSBJ_WALMART_GTIN_SOURCES",
        json.dumps({"CN2502": str(source)}),
    )
    with pytest.raises(GtinSourceRejected, match="GTIN_SOURCE_UNCONFIGURED"):
        build_gtin_input(store_code="CN2502", store_id="123456789", directory=tmp_path)


def test_system_gtin_scoped_rows_and_worker_format(tmp_path):
    session = Mock()
    session.execute.return_value.all.return_value = [("item-1", "00123456789012"), ("item-2", None)]
    generated = build_system_gtin_input(
        session=session,
        source_account_ref="acct-a",
        store_id="123456789",
        directory=tmp_path,
    )
    with generated.open(encoding="utf-8", newline="") as handle:
        assert list(csv.reader(handle)) == [
            ["store_id", "item_id", "gtin"],
            ["123456789", "item-1", "00123456789012"],
            ["123456789", "item-2", ""],
        ]
    query = str(session.execute.call_args.args[0].compile(compile_kwargs={"literal_binds": True}))
    assert "dim_walmart_listings" in query
    assert "source_account_ref = 'acct-a'" in query
    assert "store_id = '123456789'" in query
    assert "platform_code IN ('10008', 'walmart')" in query


def test_system_gtin_empty_source_denied(tmp_path):
    session = Mock()
    session.execute.return_value.all.return_value = []
    with pytest.raises(GtinSourceRejected, match="GTIN_SYSTEM_SOURCE_EMPTY"):
        build_system_gtin_input(
            session=session,
            source_account_ref="acct-a",
            store_id="123456789",
            directory=tmp_path,
        )


def test_worker_gtin_limit_does_not_silently_truncate():
    gtins = [str(i).zfill(12) for i in range(1001)]
    with pytest.raises(GtinSourceRejected, match="GTIN_WORKER_LIMIT_EXCEEDED"):
        ensure_worker_gtin_limit(gtins)
    ensure_worker_gtin_limit(gtins[:1000] + ["", "INVALID", gtins[0]])


def test_system_gtin_platforms_and_scope_postgresql(tmp_path):
    from app.modules.data_pages.models import WalmartListingDimension

    try:
        url = get_test_database_url(Settings())  # type: ignore[call-arg]
    except (SettingsError, ValidationError):
        pytest.skip("isolated PostgreSQL test database is not configured")

    account = f"gtin-{uuid4().hex}"
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    with Session(engine) as session:
        for item, platform, source, store in [
            ("2", "walmart", account, "101"),
            ("1", "10008", account, "101"),
            ("3", "other", account, "101"),
            ("4", "10008", account, "102"),
            ("5", "10008", account + "-other", "101"),
        ]:
            session.add(
                WalmartListingDimension(
                    source_account_ref=source,
                    store_id=store,
                    item_id=item,
                    platform_code=platform,
                    gtin=item.zfill(14),
                    synced_at=datetime.now(UTC),
                )
            )
        session.flush()
        path = build_system_gtin_input(
            session=session, source_account_ref=account, store_id="101", directory=tmp_path
        )
        with path.open(encoding="utf-8", newline="") as handle:
            assert list(csv.reader(handle))[1:] == [
                ["101", "1", "00000000000001"],
                ["101", "2", "00000000000002"],
            ]
