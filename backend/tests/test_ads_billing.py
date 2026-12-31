"""Synthetic contracts only. Never import the Windows browser adapter here."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.modules.ads_billing.publish import validate
from app.modules.ads_billing.schemas import Batch


@pytest.fixture
def sample() -> Batch:
    return Batch.model_validate(
        {
            "store_code": "CN2501",
            "advertiser_id": "497124",
            "currency_code": "USD",
            "start": "2026-01-01",
            "end": "2026-01-31",
            "verified_ids": ["100"],
            "captured_at": "2026-02-01T00:00:00Z",
            "invoices": [
                {
                    "invoice_id": "100",
                    "transaction_date": "2026-01-12",
                    "period_start": "2025-12-20",
                    "period_end": "2026-01-10",
                    "payment_status": "PAID",
                    "payment_method": "SELLER_CENTER_DEDUCTION",
                    "bill_type": "1000",
                    "amount": "13.27",
                    "total_delivery_amount": "14.2500",
                    "tax_amount": "0.02",
                    "net_billable_amount": "13.25",
                    "credit_amount": "1",
                    "lines": [
                        {
                            "campaign_id": "200",
                            "campaign_name": "sample",
                            "source_system": "sp",
                            "source_system_id": "300",
                            "charge": "7.1250",
                            "ad_spend": "7.12",
                        }
                    ]
                    * 2,
                }
            ],
        }
    )


def test_credit_tax_and_duplicate_campaign_lines(sample: Batch) -> None:
    validate(sample)


@pytest.mark.parametrize(
    "field",
    ["amount", "tax_amount", "credit_amount", "total_delivery_amount", "net_billable_amount"],
)
def test_unbalanced(sample: Batch, field: str) -> None:
    setattr(sample.invoices[0], field, Decimal("10.0010"))
    with pytest.raises(ValueError, match="reconciliation"):
        validate(sample)


def test_duplicate_invoice(sample: Batch) -> None:
    sample.invoices *= 2
    with pytest.raises(ValueError, match="coverage"):
        validate(sample)


def test_truncated(sample: Batch) -> None:
    sample.verified_ids.append("999")
    with pytest.raises(ValueError, match="coverage"):
        validate(sample)


@pytest.mark.parametrize(
    "key", ["advertiser_id", "currency_code", "store_code", "paymentInstrument"]
)
def test_binding_and_allowlist(sample: Batch, key: str) -> None:
    with pytest.raises(ValidationError):
        Batch.model_validate({**sample.model_dump(), key: "untrusted"})


def test_store_import_reconciles_gross_and_preserves_pending(sample: Batch) -> None:
    from app.modules.ads_billing.schemas import StoreBatch
    from app.modules.ads_billing.store_import import check

    data = sample.model_dump(
        include={"store_code", "currency_code", "advertiser_id", "captured_at", "invoices"}
    )
    with pytest.raises(ValidationError):
        StoreBatch.model_validate({**data, "currency_code": "CNY"})
    batch = StoreBatch.model_validate(data)
    with pytest.raises(ValueError, match="billing currency"):
        check(batch.model_copy(update={"currency_code": "CNY"}))
    check(batch)
    item = batch.invoices[0]
    item.payment_status = "PENDING"
    item.amount = item.total_delivery_amount + item.tax_amount
    check(batch)
    item.amount += Decimal("0.01")
    with pytest.raises(ValueError, match="reconciliation"):
        check(batch)
    batch.store_code = "CN2601"
    with pytest.raises(ValueError, match="unbound"):
        check(batch)


def test_production_account_scope_is_disjoint_from_pilot(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock

    from app.modules.ads_billing import router

    monkeypatch.setattr(router, "local", lambda: False)
    monkeypatch.setattr(router, "staging_preview", lambda _: False)
    refs = frozenset({"pilot:CN2501", "ads:CN2601", "ads:unknown", "primary"})
    from types import SimpleNamespace

    from app.core.auth import Principal
    from app.modules.iam.rbac_repository import RbacRepository

    db = MagicMock()
    db.execute.return_value.all.return_value = [
        SimpleNamespace(store_id="123", code="CN2601", name="CN2601-fixture")
    ]
    monkeypatch.setattr(RbacRepository, "resolve_user_data_scope", lambda *a, **kw: {"123"})
    actor = Principal("1", frozenset({"page:ads:billing:view"}))
    assert router.access(db, actor, refs) == {"ads:CN2601": "123"}
    assert db.execute.call_args.args[1]["codes"] == ["CN2601"]


@pytest.mark.parametrize("store_currency", ["CNY", "USD"])
def test_production_store_mapping_rejects_ambiguity(
    monkeypatch: pytest.MonkeyPatch, store_currency: str
) -> None:
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from app.modules.ads_billing import store_import as loader

    monkeypatch.setattr(loader, "local", lambda: False)
    monkeypatch.setattr(
        loader, "get_settings", lambda: SimpleNamespace(app_env=loader.AppEnvironment.PRODUCTION)
    )
    db = MagicMock()
    row = SimpleNamespace(store_id="123", confirmed_store="123", currency_code=store_currency)
    db.execute.return_value.all.return_value = [row]
    assert loader.resolve_store(db, "CN2501") == ("ads:CN2501", "123")
    for rows in (
        [],
        [SimpleNamespace(store_id="123", confirmed_store=None)],
        [SimpleNamespace(store_id="123", confirmed_store="999")],
        [row, row],
        [SimpleNamespace(store_id="pilot:CN2501", currency_code="USD")],
    ):
        db.execute.return_value.all.return_value = rows
        with pytest.raises(ValueError, match="mapping"):
            loader.resolve_store(db, "CN2501")


def test_dynamic_accounts(tmp_path, monkeypatch):
    import json

    from app.modules.ads_billing.billing_config import load_accounts

    config = tmp_path / "accounts.json"
    monkeypatch.setenv("SZZSBJ_ADS_BILLING_ACCOUNTS_FILE", str(config))
    accounts = {"HK9901": "001", "CN9902": "002"}
    config.write_text(json.dumps({"pilot": "HK9901", "accounts": accounts}))
    assert load_accounts() == (accounts, "HK9901")
    for invalid in (
        {},
        {"HK9901": 1},
        {"CN9902": "001"},
        {"HK9901": "001", "CN9902": "001"},
        {"HK9901": "001", "CN2502": "002"},
        {"HK9901": "abc"},
    ):
        config.write_text(json.dumps({"pilot": "HK9901", "accounts": invalid}))
        with pytest.raises(ValueError, match="ADS_BILLING_CONFIG_INVALID"):
            load_accounts()
    config.write_text('{"pilot":"HK9901","accounts":{"HK9901":"1","HK9901":"2"}}')
    with pytest.raises(ValueError, match="ADS_BILLING_CONFIG_INVALID"):
        load_accounts()


def test_custom_pilot_matches_windows_and_api(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys
    from pathlib import Path

    config = tmp_path / "accounts.json"
    config.write_text('{"pilot":"HK9901","accounts":{"HK9901":"001","CN9902":"002"}}')
    monkeypatch.setenv("SZZSBJ_ADS_BILLING_ACCOUNTS_FILE", str(config))
    backend = Path(__file__).resolve().parents[1]
    probe = """
import sys
from app.modules.ads_billing import schemas
sys.path.insert(0, sys.argv[1])
import ziniao
assert schemas.REF == "pilot:HK9901"
assert schemas.STORE == ziniao.STORE == "HK9901"
assert schemas.ADVERTISER == ziniao.ADV == "001"
assert schemas.Claim.model_fields["advertiser_id"].default == "001"
"""
    subprocess.run(
        [sys.executable, "-B", "-c", probe, str(backend.parent / "scripts/ads_billing")],
        cwd=backend,
        env=os.environ.copy(),
        check=True,
    )
