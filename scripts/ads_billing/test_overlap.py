"""Offline regression for ADS overlapping windows. No browser, database or real files."""

import unittest
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import observe


class OverlapTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.rows = [
            {
                "invoiceId": str(n),
                "advertiserId": "123",
                "transactionDate": tx,
                "billingPeriod": start + "/" + tx,
                "transactionAmount": "10.00",
                "paymentMethod": "SELLER_CENTER_DEDUCTION",
                "paymentStatus": "PAID",
                "billType": "1000",
                "creditsApplied": "No",
            }
            for n, (start, tx) in enumerate(
                [
                    ("2026-01-01", "2026-01-12"),
                    ("2026-06-12", "2026-06-27"),
                    ("2026-07-01", "2026-07-08"),
                    ("2026-10-02", "2026-10-24"),
                ],
                1,
            )
        ]
        self.previous = [observe.header(r) for r in self.rows]

    def fetch(self, url):
        q = parse_qs(urlsplit(url).query)
        a, b = q["transactionFrom"][0], q["transactionTo"][0]
        self.calls.append((a, b))
        rows = [
            r.copy()
            for r in self.rows
            if a <= r["billingPeriod"][:10] and r["transactionDate"] < b
        ]
        return {"items": rows, "total": 0, "hasNextPage": False}

    def collect(self, fetch):
        with patch.object(observe, "step"), patch.object(observe, "event"):
            return observe.refresh(fetch, "123", self.previous, date(2026, 12, 25))[1]

    def test_crossing_and_deduplication(self):
        self.assertEqual(self.collect(self.fetch), self.previous)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.calls[1][1], "2026-07-25")
        self.assertEqual(self.calls[2][0], "2026-05-26")

    def test_history_window_includes_cross_year_billing_period(self):
        self.rows[0]["billingPeriod"] = "2025-12-20/2026-01-12"
        self.previous = [observe.header(r) for r in self.rows]
        with patch.dict("os.environ", ADS_DATE_START="2025-12-24", ADS_DATE_END="2026-12-26"):
            self.assertEqual(self.collect(self.fetch), self.previous)
        self.assertEqual(self.calls[0][0], "2025-12-20")

    def test_boundary_matches_full_only(self):
        self.rows[2]["transactionDate"] = "2026-07-25"
        self.previous = [observe.header(r) for r in self.rows]

        def inclusive(url):
            result = self.fetch(url)
            if self.calls[-1][1] == "2026-07-25":
                result["items"].append(self.rows[2].copy())
            return result

        self.assertEqual(self.collect(inclusive), self.previous)
        self.rows[2]["transactionDate"] = "2026-12-26"
        with self.assertRaises(ValueError):
            self.collect(inclusive)

    def test_reject_inconsistent_results(self):
        for fault in (
            "missing",
            "extra",
            "conflict",
            "duplicate",
            "wrong_store",
            "paging",
        ):
            self.calls.clear()

            def fetch(url, mode=fault):
                result = self.fetch(url)
                if len(self.calls) == 2:
                    items = result["items"]
                    if mode == "missing":
                        items.pop(0)
                    if mode == "extra":
                        items.append(dict(items[0], invoiceId="999"))
                    if mode == "conflict":
                        items[1]["transactionAmount"] = "0.01"
                    if mode == "duplicate":
                        items.append(items[0])
                    if mode == "wrong_store":
                        items[0]["advertiserId"] = "987"
                    if mode == "paging":
                        result["hasNextPage"] = True
                return result

            with self.subTest(fault=fault), self.assertRaises(ValueError):
                self.collect(fetch)


if __name__ == "__main__":
    unittest.main()
