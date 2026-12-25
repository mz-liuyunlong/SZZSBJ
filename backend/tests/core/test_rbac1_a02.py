from app.core.permission_policy_v2 import permission_for_request


def test_followup_id_is_not_a_read():
    path = "/api/listings/evaluation-followups/1234"
    assert (
        permission_for_request("PATCH", path, "")
        == "action:products:listing-management:manage-followups"
    )
    assert permission_for_request("GET", path, "") == "page:products:listing-management:view"
