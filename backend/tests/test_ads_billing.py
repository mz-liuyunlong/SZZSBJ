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
