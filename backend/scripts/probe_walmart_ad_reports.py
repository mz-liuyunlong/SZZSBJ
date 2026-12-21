"""Bounded, read-only credential check. No RAW storage, database writes or queue."""

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import AppEnvironment, SettingsError, get_settings  # noqa: E402
from app.modules.integration_sync.ad_daily import REPORTS, validate_row  # noqa: E402
from app.modules.integration_sync.data_pages_real_sync import (  # noqa: E402
    DataPagesRealHttpClient,
    _field,
    _total_of,
    data_pages_client,
)


def probe(client: DataPagesRealHttpClient, day: date) -> bool:
    listing = client.post(
        "walmart_advertiser_list",
        {"paging": True, "page": 1, "limit": 100},
        page_no=1,
        page_size=100,
        label="advertisers",
    )
    if listing.provider_code not in (0, 200) or not listing.rows:
        return False
    advertiser = _field(listing.rows[0], "advertiserId", "advertiser_id")
    if not advertiser or not advertiser.isdecimal():
        return False
    ok = True
    for kind in ("SB", "SV"):
        report = REPORTS[kind]
        response = client.post(
            report.parser,
            {
                "advertiserIds": [int(advertiser)],
                "campaignType": list(report.filters),
                "startDate": day.isoformat(),
                "endDate": day.isoformat(),
                "pageNum": 1,
                "pageSize": 3,
                "paging": True,
            },
            page_no=1,
            page_size=3,
            label=kind,
        )
        if response.provider_code not in (0, 200):
            print(kind, "PROVIDER_REJECTED", response.provider_code)
            ok = False
            continue
        payload = response.response_json
        data = payload.get("data") if isinstance(payload, dict) else None
        rows = data.get("list") if isinstance(data, dict) else data
        if not isinstance(rows, list) or len(rows) > 3 or list(response.rows) != rows:
            print(kind, "INVALID_RESPONSE")
            ok = False
            continue
        for row in response.rows:
            validate_row(row, kind, advertiser)
        if rows:
            print(kind, "FIELDS_VERIFIED", len(rows))
        elif _total_of(data if isinstance(data, dict) and "total" in data else payload) == 0:
            print(kind, "EMPTY_SAMPLE_FIELDS_UNVERIFIED")
        else:
            print(kind, "EMPTY_SAMPLE_UNCONFIRMED")
            ok = False
    return ok


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--day", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    try:
        settings = get_settings()
        if (
            settings.app_env is AppEnvironment.TEST
            or not settings.lingxing_enable_real_calls
            or not settings.data_pages_real_sync_authorized
        ):
            print("ADS_PROBE_RUNTIME_DISABLED")
            return 2
        with data_pages_client() as client:
            return 0 if probe(client, args.day) else 1
    except SettingsError:
        print("ADS_PROBE_SETTINGS_UNAVAILABLE")
        return 2
    except Exception:
        print("ADS_PROBE_FAILED")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
