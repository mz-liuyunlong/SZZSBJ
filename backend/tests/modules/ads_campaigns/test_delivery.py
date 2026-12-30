from decimal import Decimal

from app.modules.ads_campaigns.service import finish, measures


def test_filtered_summary():
    a = measures(
        [
            dict(spend="1", clicks=1, impressions=3, sales=0),
            dict(spend="3", clicks=2, impressions=27, sales=0),
        ]
    )
    assert a["ctr"] == 10 and a["acos"] is None and a["roas"] == 0 and a["orders"] is None
    args = dict(
        account=[], status=[], type=[], search="name", keyword="one\ntwo", page=1, page_size=1
    )
    rows = [
        dict(a, name=n, type="SP", account="A", status="enabled") for n in ("one", "two", "other")
    ]
    result = finish(rows, args)
    assert result["total"] == 2 and result["summary"]["spend"] == Decimal(8)
    assert result["items"][0]["spendShare"] == 50
