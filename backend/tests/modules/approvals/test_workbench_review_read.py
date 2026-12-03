from types import SimpleNamespace

from app.modules.approvals.workbench_review_read import (
    REVIEW_TYPE,
    enrich_review_page,
    review_display,
    review_identity,
)


def _record():
    row = SimpleNamespace(
        id="00000000-0000-0000-0000-000000000001",
        version=1,
        approval_type=REVIEW_TYPE,
        business_ref="registry-1",
        source_account_ref="account-a",
        status="submitted",
    )
    saved = {
        **vars(row),
        "snapshot": {
            "source_account_ref": "account-a",
            "registry_id": "registry-1",
            "store_id": "store-a",
            "item_id": "item-a",
        },
    }
    return row, saved


def test_identity_requires_account_registry_and_version():
    row, saved = _record()
    assert review_identity(row, saved) == ("account-a", "store-a", "item-a")
    assert review_identity(row, {**saved, "version": 2}) is None
    assert (
        review_identity(
            row, {**saved, "snapshot": {**saved["snapshot"], "source_account_ref": "other"}}
        )
        is None
    )
    assert (
        review_identity(row, {**saved, "snapshot": {**saved["snapshot"], "registry_id": "other"}})
        is None
    )


def test_display_does_not_invent_owner_or_sku():
    key = ("account-a", "store-a", "item-a")
    result = review_display(key, {"local_sku": "SKU-1", "local_name": "商品", "owner_name": ""})
    assert result["sku"] == "SKU-1" and result["product_name"] == "商品"
    assert result["owner_name"] is None and result["store_name"] is None
    assert result["application_source"] == "operator"


def test_no_review_rows_never_open_source():
    row, _ = _record()
    row.approval_type = "new_product_purchase"
    assert enrich_review_page(None, None, frozenset({"account-a"}), None, [row]) == {}


def test_review_preload_uses_exact_identity_and_never_reads_cost(monkeypatch):
    from app.modules.approvals import workbench_review_read as module

    row, saved = _record()
    detail = {"snapshot": saved["snapshot"], "id": row.id}
    monkeypatch.setattr(module, "serialized", lambda value: value)
    result = module._review_preload(
        row,
        ("account-a", "store-a", "item-a"),
        detail,
        {"listing": {"item_id": "item-a"}},
        {"rows": []},
    )
    assert result["detail"] is detail
    assert result["read"]["application_id"] == row.id
    assert result["read"]["version"] == 1
    assert result["read"]["source_account_ref"] == "account-a"
    assert result["read"]["store_id"] == "store-a"
    assert result["read"]["item_id"] == "item-a"
    assert result["read"]["unit_purchase_cost_cny"] is None
    assert module._review_preload(row, ("account-a", "store-a", "item-a"), None, None, None) is None


def test_review_detail_refuses_applicant_drift():
    from app.modules.approvals import workbench_review_read as module

    row, saved = _record()
    row.applicant_id = "user-a"
    assert module._review_detail(row, {**saved, "applicant_id": "user-b"}, [], "reviewer") is None
