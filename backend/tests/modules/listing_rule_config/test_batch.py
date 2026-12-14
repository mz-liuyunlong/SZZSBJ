from datetime import date
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from app.modules.listing_rule_config.batch import ListingEvaluationBatchService


def test_retired_diagnostic_never_writes_or_deletes_daily_run():
    session = MagicMock(spec=Session)
    with pytest.raises(RuntimeError, match="LISTING_LEGACY_DIAGNOSTIC_RETIRED"):
        ListingEvaluationBatchService(session).run_daily_diagnostic(
            schedule_date_cn=date(2026, 12, 10),
            cutoff_date_la=date(2026, 12, 8),
            expected_rule_version=2,
        )
    assert session.mock_calls == []
