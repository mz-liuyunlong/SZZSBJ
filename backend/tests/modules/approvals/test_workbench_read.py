from app.core.auth import Principal
from app.modules.approvals.schemas import ApprovalQuery
from app.modules.approvals.workbench_purchase_read import _display_owner, _page_sql
from app.modules.approvals.workbench_read import _clearance_match, _merge_page
from app.modules.new_products.testing_profit import _ADS_SQL, _DAILY_SQL


def test_page_and_counts_share_source_reads():
    calls = []

    def group(name, n):
        def fetch(page, size):
            calls.append((name, page, size))
            return [f"{name}:{i}" for i in range((page - 1) * size, min(n, page * size))], n

        return name, 100, fetch

    groups = [
        group("clearance", 2),
        group("np_purchase", 4),
        group("purchase", 1),
        group("newProduct", 2),
        group("wfs", 3),
        group("finance", 0),
    ]
    rows, total, counts = _merge_page(ApprovalQuery(page=1, page_size=5), groups)
    assert rows == ["clearance:0", "clearance:1", "np_purchase:0", "np_purchase:1", "np_purchase:2"]
    assert total == 12 and counts["purchase"] == 5 and counts["newProduct"] == 2
    assert len(calls) == 6
    rows, total, _ = _merge_page(ApprovalQuery(page=2, page_size=5), groups)
    assert rows == ["np_purchase:3", "purchase:0", "newProduct:0", "newProduct:1", "wfs:0"]
    rows, total, _ = _merge_page(
        ApprovalQuery(approval_type="purchase_exception", page=1, page_size=5), groups
    )
    assert (
        rows == ["np_purchase:0", "np_purchase:1", "np_purchase:2", "np_purchase:3", "purchase:0"]
        and total == 5
    )


def test_exact_filters_and_per_identity_profit_cutoff():
    assert _clearance_match(
        {"risk_at_submission": "high", "local_sku": "ABC-123"},
        ApprovalQuery(risk_level="high", keyword="abc"),
    )
    assert not _clearance_match(
        {"risk_at_submission": "low", "local_sku": "ABC-123"},
        ApprovalQuery(risk_level="high", keyword="abc"),
    )
    for stmt in (_DAILY_SQL, _ADS_SQL):
        sql = _page_sql(stmt).text
        assert "w.cutoff" in sql and ":cutoff" not in sql and "cutoff date" in sql


def test_purchase_display_owner_prefers_recorded_and_scoped_listing():
    assert _display_owner("Recorded", "Current", "Catalog") == "Recorded"
    for empty in (None, "", " ", "-", "—", "未分配", "负责人待确认"):
        assert _display_owner(empty, "Current", "Catalog") == "Current"
        assert _display_owner(empty, None, "Catalog") == "Catalog"
        assert _display_owner(empty, None, None) == empty


def test_purchase_catalog_matches_canonical_page_permission(monkeypatch):
    from types import SimpleNamespace

    from app.core.api import ApiError, ErrorCode
    from app.modules.approvals import workbench_purchase_read as mod
    from app.modules.approvals.sensitive_fields import PURCHASE_COST_PERMISSION

    account, sku = "account-a", "SKU-1"
    keys = {(account, sku)}
    calls = []

    class FakeService:
        def __init__(self, session):
            pass

        def list_skus(self, query, accounts, *, include_costs):
            calls.append((accounts, include_costs))
            rows = [
                SimpleNamespace(
                    source_account_ref=account,
                    sku=sku,
                    owner_name="Owner",
                    purchase_cost_cny="12.34",
                ),
                SimpleNamespace(
                    source_account_ref="account-b",
                    sku=sku,
                    owner_name="Other",
                    purchase_cost_cny="99.99",
                ),
            ]
            return SimpleNamespace(items=rows), len(rows), None, None

    monkeypatch.setattr(mod, "ProductManagementService", FakeService)
    monkeypatch.setattr(mod, "get_product_scope_provider", lambda: None)
    monkeypatch.setattr(mod, "require_product_scope", lambda principal, provider: None)
    page = "page:products:product-management:view"
    field = PURCHASE_COST_PERMISSION
    scope = frozenset({account})

    def read(*permissions):
        return mod._catalog(None, Principal(user_id="42", permissions=permissions), scope, keys)

    assert read("page:data-center:approval-workspace:view") == {}
    assert read("products:read", field) == {}
    assert calls == []
    assert read(page) == {(account, sku): ("Owner", None)}
    assert read(page, field) == {(account, sku): ("Owner", "12.34")}
    assert read("*") == {(account, sku): ("Owner", "12.34")}
    assert calls == [(scope, False), (scope, True), (scope, True)]

    def deny_scope(principal, provider):
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)

    monkeypatch.setattr(mod, "require_product_scope", deny_scope)
    assert read(page, field) == {}
    assert len(calls) == 3
