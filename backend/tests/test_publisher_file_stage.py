from unittest.mock import patch

import pytest

from app.integrations.walmart.file_stage import APPROVED_ENV, REDIS_ENV
from app.integrations.walmart.policy_sync import PolicyMismatch
from scripts.run_walmart_auto_approval import _check_publisher_stage


@pytest.mark.parametrize(
    "env",
    [
        {},
        {APPROVED_ENV: ""},
        {APPROVED_ENV: "true"},
        {APPROVED_ENV: "0"},
        {APPROVED_ENV: "1", REDIS_ENV: "fixture-only"},
    ],
)
def test_eight_store_publisher_rejects_invalid_environment(env: dict[str, str]) -> None:
    with patch.dict("os.environ", env, clear=True), pytest.raises(PolicyMismatch):
        _check_publisher_stage(8)


def test_explicit_contract_modes() -> None:
    with patch.dict("os.environ", {APPROVED_ENV: "1"}, clear=True):
        _check_publisher_stage(8)
    with patch.dict("os.environ", {APPROVED_ENV: "0"}, clear=True):
        _check_publisher_stage(1)
