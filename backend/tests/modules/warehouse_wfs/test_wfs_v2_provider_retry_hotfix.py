from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.integrations.lingxing.wfs_settlement_v2_client import WfsV2PageClient


def envelope(code: int, attempts: int = 1) -> Mock:
    result = Mock(
        attempt_no=attempts,
        response_code=200,
        response_json={"code": code},
        is_success=code == 0,
        error_code=None if code == 0 else "PROVIDER_ERROR",
    )
    result.model_copy.side_effect = lambda *, update: SimpleNamespace(
        is_success=result.is_success,
        attempt_no=update["attempt_no"],
    )
    return result


@pytest.mark.parametrize(
    ("codes", "budgets", "success"),
    [
        ([500, 0], [3, 2], True),
        ([500, 500, 500], [3, 2, 1], False),
        ([400], [3], False),
    ],
)
def test_provider_error_retry_budget(codes, budgets, success):
    client = Mock()
    client._fetch_page.side_effect = [envelope(code) for code in codes]

    result = WfsV2PageClient._fetch_v2_with_provider_retry(client, Mock(), Mock())

    assert result.is_success is success
    assert result.attempt_no == len(codes)
    assert [call.kwargs["max_attempts"] for call in client._fetch_page.call_args_list] == budgets
    assert client._wait.call_count == len(codes) - 1


def test_transport_attempts_share_provider_retry_budget():
    client = Mock()
    client._fetch_page.side_effect = [envelope(500, 2), envelope(0)]

    result = WfsV2PageClient._fetch_v2_with_provider_retry(client, Mock(), Mock())

    assert result.is_success
    assert result.attempt_no == 3
    assert [call.kwargs["max_attempts"] for call in client._fetch_page.call_args_list] == [3, 1]


def test_http_429_retries_with_cooldown():
    client = Mock()
    limited = envelope(429)
    limited.error_code = "HTTP_ERROR"
    limited.response_code = 429
    client._fetch_page.side_effect = [limited, envelope(0)]

    result = WfsV2PageClient._fetch_v2_with_provider_retry(client, Mock(), Mock())

    assert result.is_success
    assert result.attempt_no == 2
    client._wait.assert_called_once_with(60.0)
