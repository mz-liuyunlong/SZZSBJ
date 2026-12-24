"""Read-only eligibility and immutable comparisons for the approved B1–B9 batch."""

from collections import Counter
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from app.modules.iam.phase1_plan import digest, require

from . import journal as j
from .models import FinanceCashLine, FinanceCashLineState
from .month_guard import closed_months
from .review_evidence import CORRECTIONS, REVIEWS, evidence, replay
from .supplement import Supplement


class CorrectionManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template: Literal["review511-v1", "review511-v2"]
    environment: Literal["test", "staging", "production"]
    database: str
    release: str = Field(pattern=r"^[0-9a-f]{40}$")
    batch: str = Field(pattern=r"^RC511-[a-zA-Z0-9_-]{1,40}$")
    expires: AwareDatetime
    targets: list[str] = Field(min_length=75, max_length=113)
    protected: list[str] = Field(min_length=380, max_length=380)

    supplement: Supplement | None = None
    original: list[str] | None = None
    protected_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    def check(self):
        if self.supplement is not None:
            require(
                self.template == "review511-v2"
                and not set(self.supplement.lines).intersection(self.targets + self.protected),
                "supplement-overlap",
            )
        if self.template == "review511-v2":
            require(
                len(self.targets) == 113
                and self.original is not None
                and len(self.original) == len(set(self.original)) == 75
                and set(self.original) < set(self.targets)
                and self.protected_digest,
                "original-roster",
            )
        else:
            require(
                len(self.targets) == 75 and self.original is None and self.protected_digest is None,
                "legacy-roster",
            )
        require(
            len(set(self.targets + self.protected)) == len(self.targets) + 380
            and all(k and k == k.strip() for k in self.targets + self.protected),
            "invalid-roster",
        )


def current_lines(s):
    return {
        line.line_uid: (line, state)
        for line, state in s.execute(
            select(FinanceCashLine, FinanceCashLineState)
            .outerjoin(
                FinanceCashLineState, FinanceCashLine.line_uid == FinanceCashLineState.line_uid
            )
            .where(FinanceCashLine.voided_at.is_(None))
            .order_by(FinanceCashLine.line_uid)
        )
    }


def validate_distribution(lines):
    split = Counter((line.account_key, line.business_date.strftime("%Y-%m")) for line in lines)
    accounts = {a for a, _ in split}
    pairs = sorted((split[a, "2026-11"], split[a, "2026-12"]) for a in accounts)
    require(
        pairs == [(0, n) for n in [2, 4, 6, 6, 9, 11, 13, 18, 38]] + [(4, 2)] and len(split) == 11,
        "period-drift",
    )


def candidate(s, line, admins):
    uploaders, events = evidence(s, line)
    require(not any(e.kind in CORRECTIONS for e in events), "previous-correction")
    handlers, prior = replay(uploaders, events)
    transitions = [
        e
        for e in events
        if e.kind in REVIEWS | {j.KIND_REVIEW1_UNDO, j.KIND_REVIEW2_UNDO, j.KIND_AUTO_RESET}
    ]
    require(
        prior and transitions and transitions[-1].id == prior.id and prior.actor in uploaders,
        "not-current-self-review",
    )
    require(len(admins - handlers) >= 2, "insufficient-independent-reviewers")
    return prior


def inspect_targets(s, m, lines):
    expected = set(m.targets)
    require(
        {k for k, (_, st) in lines.items() if st and st.stage == j.STAGE_OK1} == expected,
        "target-drift",
    )
    require(
        {k for k, (_, st) in lines.items() if st and st.stage == j.STAGE_OK2} == set(m.protected),
        "final-drift",
    )
    validate_distribution([lines[k][0] for k in expected])
    admins = {
        str(i)
        for i in s.scalars(text("select id from app_users where is_active=1 and is_super_admin=1"))
    }
    return {k: candidate(s, lines[k][0], admins) for k in sorted(expected)}


def _records(s, sql):
    return list(s.scalars(text(sql)))


def ledger(s, m):
    # Compare database-level values, including NULL states, versions, time and decimal precision.
    locked = closed_months(s, set(s.scalars(select(FinanceCashLine.account_key))))
    states = dict(
        s.execute(
            text(
                "select line_uid,to_jsonb(t)::text from "
                "manual_finance_cash_line_state t order by line_uid"
            )
        ).all()
    )
    events = s.execute(
        text(
            "select line_uid,kind,to_jsonb(t)::text from "
            "evt_finance_cash_line_reviews t order by id"
        )
    ).all()
    facts = dict(
        s.execute(
            text(
                "select line_uid,to_jsonb(t)::text from std_finance_cashflow_lines "
                "t order by line_uid"
            )
        ).all()
    )
    targets = set(m.targets)
    frozen = set(m.protected)
    frozen_projection = [(k, facts.get(k), states.get(k)) for k in sorted(frozen)]
    amounts = _records(
        s,
        (
            "select "
            "jsonb_build_array(account_key,currency_code, "
            "date_trunc('month',business_date),count(*),sum(amount))::text "
            "from std_finance_cashflow_lines where voided_at is null group by "
            "account_key,currency_code,date_trunc('month',business_date) order "
            "by 1"
        ),
    )
    history = {k: [] for k in targets}
    for k, _, record in events:
        if k in targets:
            history[k].append(record)
    protected = digest([frozen_projection, [record for k, _, record in events if k in frozen]])
    invariant = digest(
        [
            facts,
            amounts,
            {k: v for k, v in states.items() if k not in targets},
            [r for k, kind, r in events if k not in targets or kind not in CORRECTIONS],
            list(
                s.scalars(
                    text(
                        "select "
                        "(to_jsonb(t)-'stage'-'version'-'updated_at' "
                        "-'stage_reason'-'review_note')::text "
                        "from manual_finance_cash_line_state t where line_uid=any(:ids) "
                        "order by line_uid"
                    ),
                    {"ids": m.targets},
                )
            ),
            _records(
                s,
                (
                    "select to_jsonb(t)::text from landing_finance_cashflow_imports t "
                    "order by import_id"
                ),
            ),
            _records(
                s,
                (
                    "select to_jsonb(t)::text from "
                    "std_finance_cashflow_line_occurrences t order by 1"
                ),
            ),
            _records(
                s, "select to_jsonb(t)::text from raw_finance_cashflow_files t order by file_id"
            ),
            _records(
                s,
                ("select to_jsonb(t)::text from dim_finance_cash_accounts t order by account_key"),
            ),
            sorted(locked),
            datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y-%m"),
        ]
    )
    return {
        "protected": protected,
        "invariant": invariant,
        "locked_months": len(locked),
        "target": digest([(k, states.get(k), history[k]) for k in sorted(targets)]),
        "events": len(events),
        "amounts": digest(amounts),
    }
