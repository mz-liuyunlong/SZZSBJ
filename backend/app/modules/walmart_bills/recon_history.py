"""按官方日期检查或补齐原始报表，不调用写应付流程。"""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable, Mapping
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.modules.walmart_bills import recon_payout_sync as sync
from app.modules.walmart_bills.recon_payout import (
    RECON_DATES_PATH,
    ReconPayoutError,
    parse_available_dates,
    utc_now,
)


def archive(
    session: Session,
    call: sync.WalmartCall,
    stores: Mapping[str, str],
    *,
    apply: bool = False,
    only: date | None = None,
    emit: Callable[..., None] = print,
    pause: Callable[[float], None] = time.sleep,
) -> int:
    """独占一个短生命周期会话。每个账期独立提交，单店限流不影响其他店。"""

    def paced(*args: Any, **kwargs: Any) -> Any:
        pause(0.5)
        return call(*args, **kwargs)

    failures = 0
    for store_id, code in sorted(stores.items()):
        try:
            dates = parse_available_dates(
                sync._get(paced, code, RECON_DATES_PATH, {"reportVersion": "v1"}).data
            )
            if not dates or (only and only not in dates):
                raise ReconPayoutError("WALMART_RECON_DATES_EMPTY")
        except Exception as exc:
            emit(code, sync._error_code(exc))
            failures += 1
            continue
        for day in [only] if only else dates:

            def read(
                cache_only: bool, store_id: str = store_id, code: str = code, day: date = day
            ) -> int:
                return sync._read_report(
                    session,
                    call=paced,
                    store_id=store_id,
                    store_code=code,
                    report_date=day,
                    source_account_ref=sync.SOURCE_REF,
                    now=utc_now(),
                    resume=True,
                    cache_only=cache_only,
                ).page_rows

            try:
                try:
                    count = read(True)
                except ReconPayoutError as exc:
                    if not apply or sync._error_code(exc) != "WALMART_RECON_CACHE_INCOMPLETE":
                        raise
                    count = read(False)
                    session.flush()
                    if read(True) != count:
                        raise ReconPayoutError("WALMART_RECON_VERIFY_FAILED") from None
                    session.commit()
                    emit(code, day, "archived", count)
                else:
                    session.rollback()
                    emit(code, day, "verified", count)
            except Exception as exc:
                error = sync._error_code(exc)
                # 仅对可重试的网络中断保留已校验前缀，拒绝提交损坏页。
                if error in {"WALMART_RECON_RATE_LIMITED", "WALMART_RECON_HTTP_503"}:
                    session.commit()
                    pause(30)
                else:
                    session.rollback()
                emit(code, day, error)
                failures += 1
                if error in {"WALMART_RECON_RATE_LIMITED", "WALMART_RECON_HTTP_503"}:
                    break
    return failures


def main() -> int:
    from app.db.session import get_session_factory

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store")
    parser.add_argument("--date", type=date.fromisoformat)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if not sync.enabled():
        parser.error("WALMART_RECON_DISABLED")
    stores = {
        k: v for k, v in sync.production_store_codes().items() if not args.store or v == args.store
    }
    if not stores or (args.date and not args.store):
        parser.error("WALMART_RECON_INVALID_SCOPE")
    with get_session_factory()() as session:
        return int(
            bool(archive(session, sync.production_call(), stores, apply=args.apply, only=args.date))
        )


if __name__ == "__main__":
    raise SystemExit(main())
