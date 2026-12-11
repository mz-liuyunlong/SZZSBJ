"""Local unit tests for phase-scoped, read-only shared totals."""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from app.modules.listing_rule_config.evaluation_engine import WindowTotalsCache
from app.modules.listing_rule_config.evaluation_publication import (
    ListingEvaluationPublicationService,
)

DAY = date(2026, 12, 8)
START = DAY - timedelta(days=13)


class WindowTotalsTests(TestCase):
    def test_many_listings_one_query_per_window(self):
        load = Mock(return_value={DAY: Decimal("100")})
        cache = WindowTotalsCache()
        for _ in range(3887):
            self.assertEqual(cache.read(START, DAY, load), {DAY: Decimal("100")})
        load.assert_called_once_with(START, DAY)

    def test_different_windows_not_shared(self):
        load = Mock(return_value={DAY: Decimal("100")})
        cache = WindowTotalsCache()
        cache.read(START, DAY, load)
        cache.read(START + timedelta(days=1), DAY, load)
        self.assertEqual(load.call_count, 2)

    def test_publication_pass_reads_independently(self):
        load = Mock(side_effect=[{DAY: Decimal("100")}, {DAY: Decimal("101")}])
        diag, pub = WindowTotalsCache(), WindowTotalsCache()
        self.assertNotEqual(diag.read(START, DAY, load), pub.read(START, DAY, load))
        self.assertEqual(load.call_count, 2)

    def test_unchanged_checked_again(self):
        load = Mock(return_value={DAY: Decimal("100")})
        cache = WindowTotalsCache()
        cache.read(START, DAY, load)
        cache.assert_unchanged(load)
        self.assertEqual(load.call_count, 2)

    def test_changed_amount_fails_closed(self):
        load = Mock(side_effect=[{DAY: Decimal("100")}, {DAY: Decimal("101")}])
        cache = WindowTotalsCache()
        cache.read(START, DAY, load)
        with self.assertRaisesRegex(RuntimeError, "V3_AD_TOTALS_CHANGED_DURING_PUBLICATION"):
            cache.assert_unchanged(load)

    def test_missing_date_fails_closed(self):
        load = Mock(side_effect=[{DAY: Decimal("100")}, {}])
        cache = WindowTotalsCache()
        cache.read(START, DAY, load)
        with self.assertRaisesRegex(RuntimeError, "V3_AD_TOTALS_CHANGED_DURING_PUBLICATION"):
            cache.assert_unchanged(load)

    def test_consumer_mutation_cannot_poison_cache(self):
        load = Mock(return_value={DAY: Decimal("100")})
        cache = WindowTotalsCache()
        cache.read(START, DAY, load)[DAY] = Decimal("0")
        self.assertEqual(cache.read(START, DAY, load)[DAY], Decimal("100"))

    def test_empty_pass_does_not_query(self):
        load = Mock()
        WindowTotalsCache().assert_unchanged(load)
        load.assert_not_called()

    def test_publisher_passes_its_cache_to_shadow(self):
        session = object()
        cache = WindowTotalsCache()
        service = ListingEvaluationPublicationService(session, window_totals=cache)
        listing = SimpleNamespace(id="id", source_account_ref="a")
        run = SimpleNamespace(cutoff_date_la=DAY, rule_version=2)
        with patch(
            "app.modules.listing_rule_config.evaluation_engine.ListingEvaluationEngine"
        ) as shadow:
            service._read(listing, run)
            shadow.assert_called_once_with(session, window_totals=cache)
            shadow.return_value.evaluate.assert_called_once_with(
                listing_id="id",
                account_refs=frozenset({"a"}),
                cutoff=DAY,
                rule_version=2,
                verified_startup_start=None,
            )
