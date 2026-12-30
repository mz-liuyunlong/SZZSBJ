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
@pytest.mark.parametrize("count", [1, 8, 9, 200])
def test_publisher_rejects_invalid_environment(env: dict[str, str], count: int) -> None:
    with patch.dict("os.environ", env, clear=True), pytest.raises(PolicyMismatch):
        _check_publisher_stage(count)


@pytest.mark.parametrize("count", [1, 8, 9, 200])
def test_explicit_contract_modes(count: int) -> None:
    with patch.dict("os.environ", {APPROVED_ENV: "1"}, clear=True):
        _check_publisher_stage(count)


@pytest.mark.parametrize("count", [0, 201])
def test_invalid_cohort_size(count: int) -> None:
    with patch.dict("os.environ", {APPROVED_ENV: "1"}, clear=True), pytest.raises(PolicyMismatch):
        _check_publisher_stage(count)
