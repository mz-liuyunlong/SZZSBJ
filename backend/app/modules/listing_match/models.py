from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Numeric, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


def now():
    return datetime.now(UTC)


class Match(Base):
    __tablename__ = "ops_listing_matches"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    batch_id: Mapped[UUID]
    listing_id: Mapped[UUID]
    actor_id: Mapped[str] = mapped_column(String(64))
    actor_name: Mapped[str]
    source_account_ref: Mapped[str]
    source_id: Mapped[str]
    target_id: Mapped[str]
    source_code: Mapped[str]
    target_code: Mapped[str]
    item_id: Mapped[str]
    gtin: Mapped[str]
    sku: Mapped[str]
    msku: Mapped[str]
    price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    currency_code: Mapped[str] = mapped_column(default="USD")
    quantity: Mapped[int]
    snapshot: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str]
    phase: Mapped[str] = mapped_column(default="match")
    reason: Mapped[str] = mapped_column(default="")
    feed_id: Mapped[str | None]
    history: Mapped[list] = mapped_column(JSONB, default=list)
    attempt: Mapped[int] = mapped_column(default=1)
    polls: Mapped[int] = mapped_column(default=0)
    next_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)

    def event(self, note):
        self.history = [
            *self.history,
            dict(time=now().isoformat(), phase=self.phase, feed=self.feed_id, note=note),
        ]

    @property
    def key(self):
        return f"cross:{self.id}:{self.phase}:{self.attempt}"
