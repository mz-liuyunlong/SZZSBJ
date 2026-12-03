"""Refresh the purchase board after a task-center purchase sync; never call Lingxing.

Called by the governed purchase sync handler when a purchase plan / order / receipt run
succeeds. It runs the same two services the manual scripts use, in the same order:
ODS → DWD (:class:`PmcPurchaseDwdPublisher`) then DWD → DWS (:class:`PmcPurchaseDwsRefresher`)
for that account. Both read only succeeded runs and commit or roll back on their own, so a
failure leaves the board on its previous state. The outcome is recorded as an event on the
triggering run.
"""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy.orm import Session

from app.modules.integration_sync.models import IntegrationSyncRunEvent, utc_now
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.pmc_purchase.publisher import PmcPurchaseDwdPublisher, PmcPurchaseDwdPublishError
from app.modules.pmc_purchase.refresh import PmcPurchaseDwsRefresher, PmcPurchaseDwsRefreshError

logger = logging.getLogger("app.pmc_purchase.auto_refresh")


def refresh_purchase_board(session: Session, trigger_run_id: UUID, account: str) -> str:
    """Publish DWD and rebuild DWS for ``account``; returns the recorded message code."""

    code = "PMC_PURCHASE_AUTO_REFRESHED"
    step = "dws"
    try:
        step = "dwd"
        PmcPurchaseDwdPublisher(session).publish(source_account_ref=account)
        step = "dws"
        PmcPurchaseDwsRefresher(session).refresh(source_account_ref=account)
    except (PmcPurchaseDwdPublishError, PmcPurchaseDwsRefreshError) as error:
        session.rollback()
        code = str(error) or "PMC_PURCHASE_AUTO_REFRESH_FAILED"
    except Exception:
        session.rollback()
        code = "PMC_PURCHASE_AUTO_REFRESH_FAILED"
    logger.info("pmc_purchase_auto_refresh run_id=%s step=%s code=%s", trigger_run_id, step, code)
    repository = IntegrationSyncRepository(session)
    repository.add_event(
        IntegrationSyncRunEvent(
            run_id=trigger_run_id,
            sequence_no=repository.next_event_sequence(trigger_run_id),
            event_type="post_publish",
            from_status=None,
            to_status=None,
            message_code=code[:128],
            safe_details={"step": step},
            occurred_at=utc_now(),
            actor_ref="system:pmc-purchase-auto-refresh",
        )
    )
    session.commit()
    return code
