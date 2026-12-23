"""Offline checks for the Windows file-only listener. No external adapters."""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import agent
from ziniao import read_export


class ExportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "CN2501-test"
        self.details = self.folder / "invoice_details_json"
        self.details.mkdir(parents=True)
        self.item = {
            "invoiceId": 123,
            "advertiserId": 497124,
            "billingPeriod": "2026-01-01/2026-01-15",
            "transactionDate": "2026-01-16",
            "transactionAmount": 10.25,
            "paymentMethod": "SELLER_CENTER_DEDUCTION",
            "paymentStatus": "PAID",
            "billType": 1000,
            "paymentInstrument": "not-for-upload",
        }
        self.detail = {
            "id": 123,
            "totalDeliveryAmount": 10.25,
            "creditAmount": 0,
            "netBillableAmount": 10.25,
            "taxAmount": 0,
            "campaignInfo": [
                {
                    "campaignId": 1,
                    "campaignName": "test",
                    "campaignAdSpendWithFees": 10.25,
                    "campaignAdSpend": 10.25,
                    "sourceSystem": "sp",
                    "sourceSystemId": 2,
                }
            ],
        }
        self.status = {
            "status": "success",
            "store_name": self.folder.name,
            "advertiserId": 497124,
            "invoice_list_count": 1,
            "summary_rows": 1,
            "item_rows": 1,
            "detail_error_count": 0,
            "total_amount": 10.25,
            "browserOauth": "not-for-upload",
        }

    def read(self, verified="123"):
        for path, obj in [
            (
                self.folder / "payment_activity_raw.json",
                {"total": 0, "items": [self.item]},
            ),
            (self.details / "123_details.json", self.detail),
        ]:
            path.write_text(json.dumps(obj), encoding="utf-8")
        (self.folder / "payment_activity_summary.csv").write_text(
            "Invoice ID\n" + verified + "\n", encoding="utf-8"
        )
        (self.folder / "store_status.json").write_text(
            json.dumps(self.status), encoding="utf-8"
        )
        return read_export(self.root, date(2026, 1, 1), date(2026, 1, 31))

    def test_projection(self):
        data = self.read()
        self.assertEqual(data["source"], "windows_export")
        self.assertNotIn("not-for-upload", json.dumps(data))
        self.assertEqual(data["invoices"][0]["amount"], "10.25")

    def test_mismatches(self):
        with self.assertRaises(ValueError):
            self.read("999")
        for obj, change in [
            (self.item, {"advertiserId": 99}),
            (self.status, {"item_rows": 2}),
            (self.detail, {"id": 777}),
            (self.status, {"status": "failed"}),
        ]:
            with patch.dict(obj, change), self.assertRaises(ValueError):
                self.read()

    def test_idle(self):
        with (
            patch.object(agent, "api", return_value=None) as api,
            patch.object(agent, "capture") as capture,
        ):
            agent.run(self.root, self.root / "absent", self.root)
            api.assert_called_once_with("claim", body={})
            capture.assert_not_called()

    def test_no_browser_fallback(self):
        with (
            patch.object(agent.subprocess, "run") as browser,
            self.assertRaises(FileNotFoundError),
        ):
            agent.capture(
                self.root, {"start": "2026-01-01", "end": "2026-01-31"}, self.root
            )
        browser.assert_not_called()


if __name__ == "__main__":
    unittest.main()
