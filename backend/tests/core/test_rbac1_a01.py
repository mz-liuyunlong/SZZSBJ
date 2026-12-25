import pytest

from app.core.permission_policy_v2 import permission_for_request


@pytest.mark.parametrize(
    "suffix,expected",
    [
        *[
            (s, "view")
            for s in (
                "query",
                "batch-search",
                "summary/query",
                "summary/batch-search",
                "facet-options",
                "facet-options/batch",
            )
        ],
        ("export/query", "export"),
        ("export/batch-search", "export"),
        ("42/archive", "archive"),
        ("42/restore", "restore"),
        ("lifecycle/batch-set", "edit-lifecycle"),
    ],
)
def test_listing_post(suffix, expected):
    kind = "page" if expected == "view" else "action"
    assert permission_for_request("POST", "/api/listings/walmart/" + suffix, "products:read") == (
        f"{kind}:products:listing-management:{expected}"
    )
