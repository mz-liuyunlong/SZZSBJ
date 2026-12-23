"""Bounded local observation. Never takes database or production credentials as CLI input."""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from app.db.session import get_session_factory
from app.modules.ads_billing.schemas import ADVERTISERS, StoreBatch
from app.modules.ads_billing.store_import import ingest
from app.modules.ads_billing.task import local
from app.modules.data_pages.models import LingxingStoreDimension
from app.modules.integration_sync.models import utc_now
from observe import baseline, read
from sqlalchemy import text


def run_store(args, code, adv):
    (folder,) = [f for f in args.root.glob(code + "-*") if f.is_dir()]
    cached = args.state / (code + ".json")
    if args.mode == "baseline":
        captured, invoices = baseline(folder, adv)
        data = {"captured_at": captured.isoformat(), "invoices": invoices}
    else:
        saved = read(cached)
        if saved["store_code"] != code or saved["advertiser_id"] != adv:
            raise ValueError("cache account")
        result = subprocess.run(
            [
                args.workspace / ".venv/Scripts/python.exe",
                "-B",
                Path(__file__).with_name("observe.py"),
                args.workspace,
                folder,
                adv,
                cached,
            ],
            cwd=args.workspace,
            env={
                k: v
                for k, v in os.environ.items()
                if k
                not in (
                    "PYTHONPATH",
                    "DATABASE_URL",
                    "CELERY_BROKER_URL",
                    "ADS_PILOT_DEVICE_TOKEN",
                )
            },
            capture_output=True,
            check=False,
            timeout=1800,
        )
        if result.returncode == 20:
            raise BlockingIOError("occupied")
        if result.returncode:
            raise RuntimeError("capture failed")
        data = json.loads(result.stdout.decode("utf-8"))
    data.update(store_code=code, advertiser_id=adv, currency_code="USD")
    batch = StoreBatch.model_validate(data)
    if not args.preview:
        archive = args.state / str(datetime.now(UTC).astimezone().date())
        archive.mkdir(exist_ok=True)
        pending = archive / (code + "-" + utc_now().strftime("%H%M%S%f") + ".pending")
        pending.write_text(batch.model_dump_json(), encoding="utf-8")
    with get_session_factory()() as db:
        if (
            not local()
            or db.scalar(text("select current_database()")) != "ads_cn2501_files"
            or db.get_bind().url.host != "127.0.0.1"
        ):
            raise ValueError("local only")
        if not db.scalar(
            text(
                "select 1 from dim_lingxing_stores where source_account_ref='primary' and store_id=:s"
            ),
            {"s": "pilot:" + code},
        ):
            db.add(
                LingxingStoreDimension(
                    source_account_ref="primary",
                    platform_code_raw="Walmart",
                    store_id="pilot:" + code,
                    store_name=folder.name.split("-", 1)[1]
                    .split("(")[0]
                    .split("（")[0],
                    currency_code="USD",
                    synced_at=utc_now(),
                )
            )
        result = ingest(db, batch, commit=not args.preview)
    if not args.preview:
        path = archive / (code + "-" + str(result.run_id) + ".json")
        pending.replace(path)
        tmp = cached.with_suffix(".part")
        tmp.write_text(batch.model_dump_json(), encoding="utf-8")
        tmp.replace(cached)
    print(code, result.model_dump_json(), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["baseline", "observe"])
    parser.add_argument("root", type=Path)
    parser.add_argument("state", type=Path)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    failed = False
    for n, (code, adv) in enumerate(ADVERTISERS.items()):
        if args.mode == "observe" and n:
            time.sleep(30)
        try:
            run_store(args, code, adv)
        except BlockingIOError:
            print(code, "BUSY - stopped without closing existing windows", flush=True)
            return 20
        except Exception as exc:  # noqa: BLE001 - isolate each store; do not print payloads
            print(code, "FAILED", type(exc).__name__, flush=True)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
