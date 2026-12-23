"""Read only the assigned account. Never invoke the external batch entry point."""

import contextlib
import csv
import importlib.util
import json
import os
import sys
import tempfile
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

ADV = "497124"
ORIGIN = "https://advertising.walmart.com"
BASE = ORIGIN + "/business/api/billing"


def progress(msg):
    print(msg, file=sys.stderr, flush=True)


def require(condition):
    if not condition:
        raise ValueError("Scope or coverage mismatch")


def project(item, detail, advertiser=ADV):
    require(
        str(item["advertiserId"]) == advertiser and detail["id"] == item["invoiceId"]
    )
    require(
        not item.get("disputed")
        and not item.get("creditMemoInvoiceIds")
        and not item.get("originalInvoiceId")
    )
    start, end = item["billingPeriod"][:10], item["billingPeriod"][11:]
    return {
        "invoice_id": str(item["invoiceId"]),
        "period_start": start,
        "period_end": end,
        "transaction_date": item["transactionDate"],
        "amount": item["transactionAmount"],
        "payment_method": item["paymentMethod"],
        "payment_status": item["paymentStatus"],
        "bill_type": str(item["billType"]),
        "total_delivery_amount": detail["totalDeliveryAmount"],
        "credit_amount": detail["creditAmount"],
        "net_billable_amount": detail["netBillableAmount"],
        "tax_amount": detail["taxAmount"],
        "lines": [
            {
                "campaign_id": str(c["campaignId"]),
                "campaign_name": c["campaignName"],
                "charge": c["campaignAdSpendWithFees"],
                "ad_spend": c["campaignAdSpend"],
                "source_system": c["sourceSystem"],
                "source_system_id": str(c["sourceSystemId"]),
            }
            for c in detail["campaignInfo"]
        ],
    }


def read_export(root, start, end):
    """Read a completed Windows export without loading the browser adapter."""
    (folder,) = [p for p in root.glob("CN2501-*") if p.is_dir()]
    manifest = folder / "store_status.json"
    listing = folder / "payment_activity_raw.json"
    stamp = manifest.stat().st_mtime_ns

    def read(path):
        require(path.resolve().is_relative_to(root.resolve()))
        require(path.stat().st_mtime_ns <= stamp)
        return json.loads(path.read_text(encoding="utf-8-sig"), parse_float=str)

    status = read(manifest)
    require(
        status["status"] == "success"
        and status["store_name"] == folder.name
        and str(status["advertiserId"]) == ADV
        and status["detail_error_count"] == 0
    )
    obj = read(listing)
    rows = obj["items"]
    require(
        0 < len(rows) <= 500
        and len(rows) == status["invoice_list_count"] == status["summary_rows"]
        and obj.get("total") in (0, len(rows))
        and not obj.get("hasNextPage")
    )
    summary = folder / "payment_activity_summary.csv"
    require(
        summary.resolve().is_relative_to(root.resolve())
        and summary.stat().st_mtime_ns <= stamp
    )
    with summary.open(encoding="utf-8-sig", newline="") as stream:
        verified = [row["Invoice ID"] for row in csv.DictReader(stream)]
    ids = [str(row["invoiceId"]) for row in rows]
    require(len(set(ids)) == len(ids) and sorted(ids) == sorted(verified))
    invoices = []
    for row, key in zip(rows, ids, strict=True):
        require(
            key.isdecimal()
            and start <= date.fromisoformat(row["transactionDate"]) <= end
        )
        detail = read(folder / "invoice_details_json" / f"{key}_details.json")
        invoices.append(project(row, detail))
    require(
        sum(len(i["lines"]) for i in invoices) == status["item_rows"]
        and sum(Decimal(i["amount"]) for i in invoices)
        == Decimal(status["total_amount"])
        and manifest.stat().st_mtime_ns == stamp
    )
    return {
        "source": "windows_export",
        "store_code": "CN2501",
        "advertiser_id": ADV,
        "currency_code": "USD",
        "start": start.isoformat(),
        "end": end.isoformat(),
        "verified_ids": verified,
        "invoices": invoices,
        "captured_at": datetime.fromtimestamp(listing.stat().st_mtime, UTC).isoformat(),
    }


def collect(driver, adapter, start, end):
    require(urlsplit(driver.current_url).netloc == "advertising.walmart.com")
    detected = driver.execute_script(r"""
        return performance.getEntriesByType('resource').map(e =>
          e.name.match(/\/business\/api\/billing\/advertisers?\/(\d+)\//)?.[1]).filter(Boolean)
    """)
    require(set(detected) == {ADV})

    def read(urls):
        responses = adapter.js_text_batch(driver, urls)
        require(len(responses) == len(urls))
        require(
            all(r["status"] == 200 and r["url"] == u for r, u in zip(responses, urls))
        )
        return [json.loads(r["text"], parse_float=str) for r in responses]

    def window(lo, hi):
        obj = read(
            [
                f"{BASE}/advertisers/{ADV}/transactions?transactionFrom={lo}&transactionTo={hi}"
            ]
        )[0]
        rows = obj["items"]
        require(obj.get("total") in (0, len(rows)) and not obj.get("hasNextPage"))
        require(
            all(
                str(r["advertiserId"]) == ADV
                and lo <= date.fromisoformat(r["transactionDate"]) < hi
                for r in rows
            )
        )
        return rows

    until = end + timedelta(days=1)
    items = window(start, until)
    require(0 < len(items) <= 500)
    middle = start + (until - start) // 2
    progress(f"Found {len(items)} invoices. Checking independent half windows.")
    verified = []
    for lo, hi in [(start, middle), (middle, until)]:
        time.sleep(3)
        verified.extend(str(i["invoiceId"]) for i in window(lo, hi))
    ids = [str(i["invoiceId"]) for i in items]
    require(
        all(i.isdecimal() for i in ids)
        and len(ids) == len(set(ids))
        and sorted(ids) == sorted(verified)
    )
    invoices = []
    for index in range(0, len(items), 2):
        time.sleep(4)
        details = read(
            [
                f"{BASE}/advertiser/{ADV}/invoice/{i}/details"
                for i in ids[index : index + 2]
            ]
        )
        invoices.extend(
            project(i, d) for i, d in zip(items[index : index + 2], details)
        )
        progress(f"Details {len(invoices)}/{len(items)}")
    return {
        "store_code": "CN2501",
        "advertiser_id": ADV,
        "currency_code": "USD",
        "start": start.isoformat(),
        "end": end.isoformat(),
        "verified_ids": verified,
        "invoices": invoices,
    }


def capture(folder, start, end):
    spec = importlib.util.spec_from_file_location(
        "billing_adapter", folder / "batch_download_all_stores.py"
    )
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    adapter.log = lambda *_: None
    require(adapter.BASE_IPC == "http://127.0.0.1:16851")
    stores = json.loads(
        (folder / "browser_list_cache.json").read_text(encoding="utf-8")
    )
    (store,) = [s for s in stores if s["browserName"].startswith("CN2501-")]
    key = store["browserOauth"]
    import ast

    source = ast.parse(
        (folder / "run_billing_full_flow.py").read_text(encoding="utf-8-sig")
    )
    (bound,) = [
        ast.literal_eval(stmt.value)
        for stmt in source.body
        if isinstance(stmt, ast.Assign)
        and any(
            isinstance(t, ast.Name) and t.id == "TARGET_OAUTH" for t in stmt.targets
        )
    ]
    require(key and key == bound)
    running = adapter.ipc("getRunningInfo")
    require(str(running["statusCode"]) == "0" and running["browsers"] == [])
    from selenium import webdriver
    from selenium.webdriver.chrome.service import Service

    progress("Opening assigned CN2501 environment")
    sb = adapter.ipc(
        "startBrowser",
        timeout=180,
        browserOauth=key,
        isHeadless=0,
        isWaitPluginUpdate=0,
        isLoadUserPlugin=False,
        cookieTypeLoad=0,
        cookieTypeSave=0,
        privacyMode=0,
    )
    require(str(sb["statusCode"]) == "0")
    time.sleep(6)
    root = Path(sb["browserPath"])
    binary = (root.parent if root.is_file() else root) / "webdriver.exe"
    opts = webdriver.ChromeOptions()
    opts.add_experimental_option(
        "debuggerAddress", "127.0.0.1:" + str(int(sb["debuggingPort"]))
    )
    service = Service(executable_path=str(binary))
    try:
        driver = webdriver.Chrome(service=service, options=opts)
        driver.set_page_load_timeout(90)
        driver.set_script_timeout(120)
        driver.get(sb["ipDetectionPage"])
        time.sleep(6)
        clicked, _ = adapter.click_first_native(
            driver,
            "//button[contains(.,'打开账号')] | //div[@role='button'][contains(.,'打开账号')]",
        )
        if not clicked:
            adapter.click_first_native(
                driver, "//*[normalize-space(text())='打开账号']"
            )
        progress("Waiting for existing Seller Center session")
        for _ in range(150):
            h = adapter.find_seller_handle(driver)
            if h and urlsplit(driver.current_url).hostname == "seller.walmart.com":
                break
            time.sleep(3)
        else:
            raise RuntimeError("Manual login required")
        time.sleep(7)
        progress("Opening Billing Manager")
        with tempfile.TemporaryDirectory() as tmp:
            adapter.navigate_to_billing_manager(driver, Path(tmp))
        return collect(driver, adapter, start, end)
    finally:
        service.stop()


if __name__ == "__main__":
    try:
        with open(os.devnull, "w") as null, contextlib.redirect_stdout(null):
            data = capture(
                Path(sys.argv[1]),
                date.fromisoformat(sys.argv[2]),
                date.fromisoformat(sys.argv[3]),
            )
        print(json.dumps(data))
    except (Exception, SystemExit) as e:  # noqa: BLE001 - never emit provider exception data
        progress(
            f"Capture stopped: {type(e).__name__} at line {e.__traceback__.tb_next.tb_lineno if e.__traceback__.tb_next else 0}"
        )
        sys.exit(1)
