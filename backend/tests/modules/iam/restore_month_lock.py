"""Accept the month guard on two real connections, without altering financial records."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.config import get_database_url, get_settings
from app.modules.finance_cashflow.month_guard import guard_months


def main():
    url = get_database_url()
    if (
        not __debug__
        or get_settings().app_env.value != "test"
        or url.host != "db"
        or url.database != "restore_http_test"
    ):
        raise RuntimeError("Requires disposable restore_http_test")
    db = create_engine(url)
    started = Event()

    def contender(target):
        with Session(db) as s:
            s.execute(text("set local lock_timeout='10s'"))
            started.set()
            try:
                guard_months(s, [target])
            except ApiError as exc:
                return exc.code
            return "not-locked"

    with ThreadPoolExecutor(max_workers=1) as pool, Session(db) as s:
        target = s.execute(
            text("""select account_key,business_date from std_finance_cashflow_lines
          where account_key='T00' order by business_date limit 1""")
        ).one()
        s.execute(
            text("""select account_key from dim_finance_cash_accounts
          where account_key='T00' for update""")
        )
        pending = pool.submit(contender, target)
        assert started.wait(10)
        import time

        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if s.scalar(
                text("""select exists(select 1 from pg_stat_activity
                where pg_backend_pid()=ANY(pg_blocking_pids(pid)))""")
            ):
                break
            time.sleep(0.05)
        else:
            raise AssertionError("concurrent writer did not wait for account lock")
        s.rollback()
        assert pending.result(timeout=12) == "CASHFLOW_MONTH_CLOSED"
    print("PASS competing writer waited and rechecked closed month")


if __name__ == "__main__":
    main()
