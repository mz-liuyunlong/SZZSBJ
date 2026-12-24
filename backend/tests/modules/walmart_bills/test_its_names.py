from app.modules.settlement_profit.store_month.bill_types import destination
from app.modules.settlement_profit.transaction_types import describe
from app.modules.walmart_bills.recon_payout import account_rows_note
from app.modules.wfs_fees.reader import fee_types


def test_its_display_only():
    fees = {f.code: f.name for f in fee_types()}
    assert fees["InventoryTransferFee"] == "ITS调拨费"
    assert fees["InboundTransportationFee"] == "入库运输费"
    assert destination("WFS InventoryTransferFee") == "transfer_fee"
    for code in ("InventoryTransferFee", "WFS InventoryTransferFee"):
        info = describe("Adjustment", code, "Fee/Reimbursement")
        assert info and "ITS调拨费" in info.name_zh
        assert info.transaction_description == code and info.category == "store"
        row = {"Transaction Type": "Adjustment", "Transaction Description": code}
        assert account_rows_note([row]) == "ITS调拨费 1 行"
        assert row["Transaction Description"] == code
    assert (
        account_rows_note([{"Transaction Type": "Internal Transfer"}]) == "Internal Transfer 1 行"
    )
