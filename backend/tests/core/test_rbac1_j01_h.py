import pytest

from app.core.api import ApiError
from app.modules.finance_cashflow.high_risk import require_approval


@pytest.mark.parametrize(
    "action", ["review1_undo", "review2_undo", "exclude", "unexclude", "void-import"]
)
def test_high_risk_requires_real_approval(action):
    with pytest.raises(ApiError) as error:
        require_approval(action)
    assert error.value.status_code == 403
