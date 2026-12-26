import pytest

from app.modules.warehouse_wfs.evidence_schemas import request_transactions


@pytest.mark.parametrize("key", ["dataList", "list"])
def test_request_row_preserves_numbers(key):
    row = '{"uniqueId":' + str(2**60 + 1) + ',"profitItems":{"walmartWfsDeliveryFee":-22.2800}}'
    result = request_transactions('{"data":{"' + key + '":[' + row + ']}}')
    assert result[0].raw_json == row
    assert result[0].fields["/uniqueId"] == str(2**60 + 1)
    assert result[0].fields["/profitItems/walmartWfsDeliveryFee"] == "-22.2800"


@pytest.mark.parametrize("value", [None, "null", "[]", '{"data":{"list":null}}'])
def test_empty_response(value):
    assert request_transactions(value) == []
