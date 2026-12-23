"""Per-store export adapter. Baseline and replay modes never touch a browser."""

import csv
import importlib.util
import json
import sys
import tempfile
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from ziniao import BASE, project, require


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), parse_float=str)


def header(row):
    return project(
        row,
        {
            "id": row["invoiceId"],
            "totalDeliveryAmount": 0,
            "creditAmount": 0,
            "netBillableAmount": 0,
            "taxAmount": 0,
            "campaignInfo": [],
        },
        str(row["advertiserId"]),
    )


def invoice(row, detail, adv):
    if detail["creditAmount"] is None:
        require(
            Decimal(detail["totalDeliveryAmount"])
            == Decimal(detail["netBillableAmount"])
        )
        detail["creditAmount"] = 0
    return project(row, detail, adv)


def rows_for(obj, adv):
    rows = obj["items"]
    ids = [str(i["invoiceId"]) for i in rows]
    require(0 < len(ids) <= 500 and len(set(ids)) == len(ids))
    require(obj.get("total") in (0, len(ids)) and not obj.get("hasNextPage"))
    require(
        all(
            str(r["advertiserId"]) == adv and str(r["invoiceId"]).isdigit()
            for r in rows
        )
    )
    return rows


def baseline(folder, adv):
    status = read(folder / "store_status.json")
    path = folder / "payment_activity_raw.json"
    rows = rows_for(read(path), adv)
    require(status["status"] == "success" and status["detail_error_count"] == 0)
    require(status["store_name"] == folder.name and str(status["advertiserId"]) == adv)
    require(status["summary_rows"] == len(rows) == status["invoice_list_count"])
    with (folder / "payment_activity_summary.csv").open(
        encoding="utf-8-sig", newline=""
    ) as fh:
        require(
            sorted(r["Invoice ID"] for r in csv.DictReader(fh))
            == sorted(str(r["invoiceId"]) for r in rows)
        )
    invoices = [
        invoice(
            r,
            read(
                folder
                / "invoice_details_json"
                / (str(r["invoiceId"]) + "_details.json")
            ),
            adv,
        )
        for r in rows
    ]
    require(sum(len(i["lines"]) for i in invoices) == status["item_rows"])
    require(
        sum(Decimal(i["amount"]) for i in invoices) == Decimal(status["total_amount"])
    )
    return datetime.fromtimestamp(path.stat().st_mtime, UTC), invoices


def refresh(fetch, adv, previous, today):
    # Confirm the complete list against two smaller, independent date queries.
    lo = date.fromisoformat(min(i["transaction_date"] for i in previous))
    lo = min(lo, today - timedelta(days=366))
    hi = today + timedelta(days=1)
    mid = lo + (hi - lo) // 2

    def window(a, b):
        obj = fetch(
            f"{BASE}/advertisers/{adv}/transactions?transactionFrom={a}&transactionTo={b}"
        )
        if not obj["items"] and obj.get("total") == 0 and not obj.get("hasNextPage"):
            return []
        rows = rows_for(obj, adv)
        require(all(a <= date.fromisoformat(r["transactionDate"]) < b for r in rows))
        return rows

    rows = window(lo, hi)
    verified = window(lo, mid) + window(mid, hi)
    require(
        rows
        and sorted(map(str, (r["invoiceId"] for r in rows)))
        == sorted(str(r["invoiceId"]) for r in verified)
    )
    cached = {i["invoice_id"]: i for i in previous}
    require(cached.keys() <= {str(r["invoiceId"]) for r in rows})
    invoices = []
    for row in rows:
        key = str(row["invoiceId"])
        old = cached.get(key)
        current = header(row)
        same = (
            old
            and old["payment_status"] == "PAID"
            and all(
                old[k] == current[k]
                for k in (
                    "invoice_id",
                    "transaction_date",
                    "payment_method",
                    "payment_status",
                    "period_start",
                    "period_end",
                    "bill_type",
                )
            )
        )
        if (
            same
            and Decimal(old["amount"]) == Decimal(current["amount"])
            and (str(row.get("creditsApplied")).lower() in ("yes", "true"))
            == (Decimal(old["credit_amount"]) > 0)
        ):
            invoices.append(old)
        else:
            detail = fetch(f"{BASE}/advertiser/{adv}/invoice/{key}/details")
            invoices.append(invoice(row, detail, adv))
    return datetime.now(UTC), invoices


def live(workspace, folder, adv, previous):
    spec = importlib.util.spec_from_file_location(
        "billing_adapter", workspace / "batch_download_all_stores.py"
    )
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    adapter.log = lambda *_: None
    require(adapter.BASE_IPC == "http://127.0.0.1:16851")
    adapter.ensure_client_ready()
    raw = adapter.ipc("getBrowserList")
    require(str(raw["statusCode"]) == "0")
    (store,) = [r for r in raw["browserList"] if r.get("browserName") == folder.name]
    key = store["browserOauth"]
    require(key and key == read(folder / "store_status.json")["browserOauth"])
    ipc = adapter.ipc
    owned = False

    def guarded(action, **kw):
        nonlocal owned
        require(
            kw.get("browserOauth") == key and action in ("startBrowser", "stopBrowser")
        )
        if action == "startBrowser":
            state = ipc("getRunningInfo")
            if str(state.get("statusCode")) != "0" or state.get("browsers") != []:
                raise BlockingIOError("occupied")
            response = ipc(action, **kw)
            owned = str(response.get("statusCode")) == "0"
            return response
        require(owned)
        owned = False
        return ipc(action, **kw)

    adapter.ipc = guarded
    with tempfile.TemporaryDirectory() as temp:
        driver = service = sb = None
        try:
            driver, service, sb = adapter.start_store_and_connect(key, Path(temp))
            handle = adapter.login_seller_center(driver, sb, Path(temp))
            driver.switch_to.window(handle)
            adapter.navigate_to_billing_manager(driver, Path(temp))
            require(urlsplit(driver.current_url).hostname == "advertising.walmart.com")
            detected = driver.execute_script(r"""
                return performance.getEntriesByType('resource').map(e =>
                  e.name.match(/\/business\/api\/billing\/advertisers?\/(\d+)\//)?.[1]).filter(Boolean)
            """)
            require(set(detected) == {adv})

            def fetch(url):
                time.sleep(4)
                (res,) = adapter.js_text_batch(driver, [url])
                require(res["status"] == 200 and res["url"] == url)
                return json.loads(res["text"], parse_float=str)

            return refresh(fetch, adv, previous, datetime.now(UTC).astimezone().date())
        finally:
            if owned:
                adapter.stop_store_and_clean(sb, key, service)


if __name__ == "__main__":
    try:
        workspace, folder, adv, cache = sys.argv[1:]
        captured, invoices = live(
            Path(workspace), Path(folder), adv, read(Path(cache))["invoices"]
        )
        print(json.dumps({"captured_at": captured.isoformat(), "invoices": invoices}))
    except BlockingIOError:
        sys.exit(20)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - redact external errors
        sys.exit(type(exc).__name__)
