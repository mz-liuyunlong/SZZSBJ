"""Per-store export adapter. Baseline and replay modes never touch a browser."""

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

from ads_trace import adapter_event, bind, event, failure, step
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
    # Walmart may filter by billing period even when the transaction is newer.
    lo = min(
        date.fromisoformat(day)
        for i in previous
        for day in (i["transaction_date"], i.get("period_start"))
        if day
    )
    lo = min(lo, today - timedelta(days=366))
    hi = today + timedelta(days=1)
    if os.getenv("ADS_DATE_END"):
        require(hi == date.fromisoformat(os.environ["ADS_DATE_END"]))
        lo = min(lo, date.fromisoformat(os.environ["ADS_DATE_START"]))
    mid = lo + (hi - lo) // 2

    def window(a, b):
        step("查询账单列表", start=str(a), end_exclusive=str(b))
        obj = fetch(
            f"{BASE}/advertisers/{adv}/transactions?transactionFrom={a}&transactionTo={b}"
        )
        event(
            "检查分页",
            rows=len(obj.get("items") or []),
            more=bool(obj.get("hasNextPage")),
            total=obj.get("total") if isinstance(obj.get("total"), int) else None,
        )
        if not obj["items"] and obj.get("total") == 0 and not obj.get("hasNextPage"):
            return []
        rows = rows_for(obj, adv)
        event(
            "核对日期范围",
            outside=sum(
                not a <= date.fromisoformat(r["transactionDate"]) < b for r in rows
            ),
        )
        # Segment endpoints may include the boundary date. Keep the full range
        # strict and require every segment row to match the full snapshot below.
        require(all(lo <= date.fromisoformat(r["transactionDate"]) < hi for r in rows))
        return rows

    rows = window(lo, hi)
    # Allow a billing period to straddle the split. Only the full list drives detail reads.
    overlap = timedelta(days=30)
    left = window(lo, mid + overlap)
    right = window(mid - overlap, hi)
    full = {str(r["invoiceId"]): r for r in rows}
    seen = set()
    conflicts = set()
    for row in left + right:
        key = str(row["invoiceId"])
        seen.add(key)
        if key in full and (
            header(row) != header(full[key])
            or row.get("creditsApplied") != full[key].get("creditsApplied")
        ):
            conflicts.add(key)
    missing = full.keys() - seen
    extra = seen - full.keys()
    step(
        "核对全量及分段列表",
        split=str(mid),
        overlap_days=overlap.days,
        full=len(rows),
        left=len(left),
        right=len(right),
        duplicates=len(left) + len(right) - len(seen),
        segments=len(seen),
        missing=len(missing),
        extra=len(extra),
        conflicts=len(conflicts),
        difference=len(missing) + len(extra),
        sample_tails=[k[-4:] for k in sorted(missing | extra | conflicts)[:8]],
    )
    require(rows and not missing and not extra and not conflicts)
    cached = {i["invoice_id"]: i for i in previous}
    step(
        "核对历史账单覆盖",
        missing=len(cached.keys() - {str(r["invoiceId"]) for r in rows}),
    )
    require(cached.keys() <= {str(r["invoiceId"]) for r in rows})
    invoices = []
    for row in rows:
        key = str(row["invoiceId"])
        old = cached.get(key)
        step(
            "比对账单",
            number=len(invoices) + 1,
            invoice_tail=key[-4:] if key.isdecimal() else None,
        )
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
            event("复用已支付账单明细")
            invoices.append(old)
        else:
            step(
                "下载账单明细",
                number=len(invoices) + 1,
                reason="新增" if old is None else "未支付或字段变化",
            )
            detail = fetch(f"{BASE}/advertiser/{adv}/invoice/{key}/details")
            event("核对明细", lines=len(detail.get("campaignInfo") or []))
            invoices.append(invoice(row, detail, adv))
    event("账单采集完成", invoices=len(invoices))
    return datetime.now(UTC), invoices


def live(workspace, folder, adv, previous):
    step("加载采集适配器")
    spec = importlib.util.spec_from_file_location(
        "billing_adapter", workspace / "batch_download_all_stores.py"
    )
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    adapter.log = adapter_event
    require(adapter.BASE_IPC == "http://127.0.0.1:16851")
    step("连接紫鸟客户端")
    adapter.ensure_client_ready()
    step("读取店铺列表")
    raw = adapter.ipc("getBrowserList")
    event(
        "列表响应",
        ok=str(raw.get("statusCode")) == "0",
        stores=len(raw.get("browserList") or []),
    )
    require(str(raw["statusCode"]) == "0")
    step(
        "核对店铺绑定",
        matches=sum(r.get("browserName") == folder.name for r in raw["browserList"]),
    )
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
            event("检查其他窗口")
            for attempt in range(4):
                state = ipc("getRunningInfo")
                if str(state.get("statusCode")) != "0" or state.get("browsers") == []:
                    break
                if attempt < 3:
                    event("等待其他窗口释放")
                    time.sleep(10)
            if str(state.get("statusCode")) != "0" or state.get("browsers") != []:
                event("窗口占用或查询失败，停止采集")
                raise BlockingIOError("occupied")
            event("请求打开店铺")
            response = ipc(action, **kw)
            owned = str(response.get("statusCode")) == "0"
            event(
                "打开店铺响应",
                ok=owned,
                code=int(response["statusCode"])
                if str(response.get("statusCode")).lstrip("-").isdigit()
                else None,
            )
            return response
        require(owned)
        owned = False
        return ipc(action, **kw)

    adapter.ipc = guarded
    with tempfile.TemporaryDirectory() as temp:
        driver = service = sb = None
        try:
            step("启动店铺及连接浏览器")
            driver, service, sb = adapter.start_store_and_connect(key, Path(temp))
            step("登录 Seller Center")
            handle = adapter.login_seller_center(driver, sb, Path(temp))
            if driver.current_window_handle != handle:
                step("切换卖家中心窗口")
                driver.switch_to.window(handle)
            step("进入广告中心及账单页")
            adapter.navigate_to_billing_manager(driver, Path(temp))
            step("校验广告站点")
            require(urlsplit(driver.current_url).hostname == "advertising.walmart.com")
            step("识别广告主")
            detected = driver.execute_script(r"""
                return performance.getEntriesByType('resource').map(e =>
                  e.name.match(/\/business\/api\/billing\/advertisers?\/(\d+)\//)?.[1]).filter(Boolean)
            """)
            event("广告主核对", count=len(set(detected)), match=set(detected) == {adv})
            require(set(detected) == {adv})

            def fetch(url):
                event("请求限速", seconds=4)
                time.sleep(4)
                event("发起请求")
                (res,) = adapter.js_text_batch(driver, [url])
                event(
                    "接口响应",
                    status=res.get("status")
                    if isinstance(res.get("status"), int)
                    else None,
                    url_match=res.get("url") == url,
                )
                require(res["status"] == 200 and res["url"] == url)
                event("解析响应")
                return json.loads(res["text"], parse_float=str)

            return refresh(fetch, adv, previous, datetime.now(UTC).astimezone().date())
        finally:
            if owned:
                event("清理本次店铺窗口")
                adapter.stop_store_and_clean(sb, key, service)
                event("清理函数返回")


if __name__ == "__main__":
    try:
        workspace, folder, adv, cache = sys.argv[1:]
        bind(Path(folder).name.split("-")[0])
        step("读取历史缓存")
        captured, invoices = live(
            Path(workspace), Path(folder), adv, read(Path(cache))["invoices"]
        )
        print(json.dumps({"captured_at": captured.isoformat(), "invoices": invoices}))
    except BlockingIOError:
        event("占用退出")
        sys.exit(20)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - redact external errors
        failure(exc)
        sys.exit(type(exc).__name__)
