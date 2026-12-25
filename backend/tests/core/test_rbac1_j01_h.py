import pytest

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.finance_cashflow.access import PAGE, PREFIX, JournalAccess
from app.modules.finance_cashflow.high_risk import authorize_reset


def journal(*actions):
    return JournalAccess(
        Principal("100", frozenset([PAGE, *(PREFIX + a for a in actions)])), frozenset({"wallet"})
    )


@pytest.mark.parametrize(
    "action", ["review1_undo", "review2_undo", "exclude", "unexclude", "void-import"]
)
def test_each_action_is_independent(action):
    key = action.replace("_", "-")
    single = journal(key)
    basic = journal("manual-entry", "edit-category", "review1", "review2", "import")
    assert not basic.allowed(key)
    assert single.allowed(key)
    if action != "void-import":
        single.check_event(action)
        with pytest.raises(ApiError) as error:
            basic.check_event(action)
        assert error.value.status_code == 403
    single.check_accounts("wallet")
    with pytest.raises(ApiError):
        single.check_accounts("wallet", "other")


@pytest.mark.parametrize(
    ("stage", "needed"), [("ok1", ["review1-undo"]), ("ok2", ["review1-undo", "review2-undo"])]
)
def test_auto_reset_needs_all_undo_actions(stage, needed):
    authorize_reset(journal(*needed), stage)
    for action in needed:
        with pytest.raises(ApiError) as error:
            authorize_reset(journal(*(set(needed) - {action})), stage)
        assert error.value.status_code == 403
