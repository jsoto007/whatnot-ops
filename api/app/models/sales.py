import enum
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..db import db
from .core import ChatMessage, Show, utcnow
from .inventory import Sku


class EventKind(enum.StrEnum):
    sale = "sale"  # the platform or host confirmed a purchase
    claim = "claim"  # a buyer says "mine" / "I'll take 2" (evidence, not a sale)
    gift = "gift"  # giveaway / free item
    cancel = "cancel"
    payment_failed = "payment_failed"
    no_pick = "no_pick"  # auction ended without a winner
    listing = "listing"  # host announces the item up for auction
    chatter = "chatter"


EVENT_ENUM = Enum(EventKind, name="event_kind", values_callable=lambda e: [m.value for m in e])


class SaleStatus(enum.StrEnum):
    detected = "detected"  # seen, not reserved yet (item not recognised)
    reserved = "reserved"
    paid = "paid"
    cancelled = "cancelled"
    payment_failed = "payment_failed"
    fulfilled = "fulfilled"


SALE_STATUS_ENUM = Enum(
    SaleStatus, name="sale_status", values_callable=lambda e: [m.value for m in e]
)


class ParsedEvent(db.Model):
    """What one chat line means. One per message; re-parsing replaces events that led nowhere."""

    __tablename__ = "parsed_events"
    __table_args__ = (
        UniqueConstraint("message_id", name="uq_parsed_events_message"),
        Index("ix_parsed_events_show_kind", "show_id", "kind"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    show_id: Mapped[int] = mapped_column(ForeignKey("shows.id"), nullable=False)
    message_id: Mapped[int] = mapped_column(ForeignKey("chat_messages.id"), nullable=False)
    kind: Mapped[EventKind] = mapped_column(EVENT_ENUM, nullable=False)
    buyer_username: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    item_text: Mapped[str] = mapped_column(String(240), nullable=False, default="")
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    price_cents: Mapped[int | None] = mapped_column(Integer)
    auction_type: Mapped[str] = mapped_column(String(24), nullable=False, default="")
    rule: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    details: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    message: Mapped[ChatMessage] = relationship()
    show: Mapped[Show] = relationship()


class Sale(db.Model):
    __tablename__ = "sales"
    __table_args__ = (
        Index("ix_sales_show_buyer", "show_id", "buyer_username"),
        Index("ix_sales_org_status", "organization_id", "status"),
        # The parser's shop-wide "same win?" lookups (migration 0017).
        Index(
            "ix_sales_org_lower_buyer",
            "organization_id",
            text("lower(buyer_username)"),
            "price_cents",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    show_id: Mapped[int] = mapped_column(ForeignKey("shows.id"), nullable=False)
    event_id: Mapped[int | None] = mapped_column(ForeignKey("parsed_events.id"), unique=True)
    buyer_username: Mapped[str] = mapped_column(String(80), nullable=False)
    sku_id: Mapped[int | None] = mapped_column(ForeignKey("skus.id"), index=True)
    item_text: Mapped[str] = mapped_column(String(240), nullable=False, default="")
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    price_cents: Mapped[int | None] = mapped_column(Integer)
    auction_type: Mapped[str] = mapped_column(String(24), nullable=False, default="")
    status: Mapped[SaleStatus] = mapped_column(
        SALE_STATUS_ENUM, nullable=False, default=SaleStatus.detected
    )
    status_reason: Mapped[str | None] = mapped_column(String(240))
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), index=True)
    external_order_id: Mapped[str | None] = mapped_column(String(80))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When Whatnot first recorded an order for this win, for a sale tied to a Whatnot order
    # (for a card declined and then paid: the declined attempt, which is when the lot was
    # won). A sale the app first learnt of from Whatnot has no chat line: this is then its
    # win time.
    ordered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    flagged: Mapped[bool] = mapped_column(db.Boolean, nullable=False, default=False)
    # Free gifts packed with this lot ("Gift 2" on the order slips). Set by a person only.
    gift_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # How many products this win may hold, when a person set it on the sale. None: one, or
    # what an offer typed in chat says for its lot (services/offers.py).
    products_allowed: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    show: Mapped[Show] = relationship()
    sku: Mapped[Sku | None] = relationship()
    event: Mapped[ParsedEvent | None] = relationship()
    order: Mapped["Order | None"] = relationship(back_populates="sales")  # noqa: F821
    order: Mapped["Order | None"] = relationship(back_populates="sales")  # noqa: F821


class SaleItem(db.Model):
    """One product of a sale (services/sale_items.py). A sale's first row keeps the sale's own
    keys in the stock ledger; a row opened later (the product was changed, or a second
    product added) holds its stock under its own id. `closed_at`: the row's product was
    changed or taken off, and its stock went back."""

    __tablename__ = "sale_items"
    __table_args__ = (
        Index("ix_sale_items_sale", "sale_id"),
        Index("ix_sale_items_sku", "sku_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    sale_id: Mapped[int] = mapped_column(ForeignKey("sales.id", ondelete="CASCADE"), nullable=False)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    first: Mapped[bool] = mapped_column(
        db.Boolean, nullable=False, default=False, server_default="false"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    sku: Mapped[Sku] = relationship()


# A sale's products now (its open rows, oldest first). Read-only: rows are made and closed
# only by services/sale_items.py.
Sale.open_items = relationship(
    SaleItem,
    primaryjoin=lambda: (SaleItem.sale_id == Sale.id) & SaleItem.closed_at.is_(None),
    order_by=lambda: SaleItem.id,
    viewonly=True,
)


class SaleGift(db.Model):
    """A gift that goes in the box with a win: a real product taken from stock, free
    (services/sale_gifts.py). It is never a `SaleItem`: it has no price, so it takes no part
    of the win's money (`sale_items.split`, revenue, counts). One row per gift unit.

    Stock leaves when the row is made (reserve + commit under ("sale_gift", row id)) and comes
    back, once, as a restock under the same key when the row is taken off or changed, or when
    the win is cancelled before picking began, or 30 days after a decline
    nobody paid. `held_since` is set while the win's card is
    declined (the gift stays held). `closed_at` is set when the row stops being a gift
    of the sale, `closed_why` says how ("removed", "changed", "sale closed", or "sale closed
    after picking": the unit may be in the box, so nothing went back). `request_id` is the
    form's own id for the attempt: a retried request finds its row instead of making another."""

    __tablename__ = "sale_gifts"
    __table_args__ = (
        Index("ix_sale_gifts_sale", "sale_id"),
        Index("ix_sale_gifts_org", "organization_id"),
        Index("ix_sale_gifts_sku", "sku_id"),
        Index("ix_sale_gifts_held", "held_since", postgresql_where=text("held_since IS NOT NULL")),
        Index(
            "uq_sale_gifts_request",
            "organization_id",
            "request_id",
            unique=True,
            postgresql_where=text("request_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    sale_id: Mapped[int] = mapped_column(ForeignKey("sales.id", ondelete="CASCADE"), nullable=False)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    request_id: Mapped[str | None] = mapped_column(String(64))
    # When the win's card was declined and the gift was kept held (Javier's call, 2026-12-07):
    # set at the decline, cleared when the sale stands again or the gift moves to the sale that
    # was paid, the clock the 30-day sweep reads. NULL while the win stands.
    held_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Whether the unit could already be in the box AT THE DECLINE (picking had begun). A held
    # gift is off the pick list and the slips, so it cannot enter the box afterwards: every
    # way of letting it go reads this, never the order's status now. NULL while not held.
    held_in_box: Mapped[bool | None] = mapped_column(Boolean)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    closed_why: Mapped[str | None] = mapped_column(String(40))

    sku: Mapped[Sku] = relationship()


# A sale's gifts now (open rows, oldest first). Read-only: rows are made and closed only by
# services/sale_gifts.py.
Sale.open_gifts = relationship(
    SaleGift,
    primaryjoin=lambda: (SaleGift.sale_id == Sale.id) & SaleGift.closed_at.is_(None),
    order_by=lambda: SaleGift.id,
    viewonly=True,
)


class GiveawayItem(db.Model):
    """The product a person chose for a giveaway Whatnot lists (services/giveaways.py). A
    giveaway is not a sale: no price, and it stays out of sales counts and revenue. Keyed by
    Whatnot's own id of the order line, so reading the orders again never loses the choice.
    One open row per giveaway: a changed product closes the row (`closed_at`, its stock
    went back) and opens another, each with its own key in the stock ledger."""

    __tablename__ = "giveaway_items"
    __table_args__ = (
        Index(
            "uq_giveaway_items_open",
            "organization_id",
            "whatnot_item_id",
            unique=True,
            postgresql_where=text("closed_at IS NULL"),
        ),
        Index("ix_giveaway_items_sku", "sku_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    whatnot_item_id: Mapped[str] = mapped_column(String(20), nullable=False)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    assigned_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    sku: Mapped[Sku] = relationship()


class ReviewStatus(enum.StrEnum):
    open = "open"
    resolved = "resolved"
    dismissed = "dismissed"


REVIEW_STATUS_ENUM = Enum(
    ReviewStatus, name="review_status", values_callable=lambda e: [m.value for m in e]
)


class ReviewItem(db.Model):
    """Something a person must decide. Rules, inventory gates and (Phase 6) AI all land here."""

    __tablename__ = "review_items"
    __table_args__ = (
        Index("ix_review_items_org_status", "organization_id", "status"),
        Index("ix_review_items_show_status", "show_id", "status"),
        Index("ix_review_items_sale_id", "sale_id"),
        Index("ix_review_items_message_id", "message_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    show_id: Mapped[int | None] = mapped_column(ForeignKey("shows.id"))
    message_id: Mapped[int | None] = mapped_column(ForeignKey("chat_messages.id"))
    event_id: Mapped[int | None] = mapped_column(ForeignKey("parsed_events.id"))
    sale_id: Mapped[int | None] = mapped_column(ForeignKey("sales.id"))
    reason: Mapped[str] = mapped_column(String(40), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    proposal: Mapped[dict | None] = mapped_column(JSON)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="rule")
    status: Mapped[ReviewStatus] = mapped_column(
        REVIEW_STATUS_ENUM, nullable=False, default=ReviewStatus.open
    )
    resolution: Mapped[dict | None] = mapped_column(JSON)
    resolved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    message: Mapped[ChatMessage | None] = relationship()
    sale: Mapped[Sale | None] = relationship()


class JobStatus(enum.StrEnum):
    queued = "queued"
    running = "running"
    done = "done"
    failed = "failed"


JOB_STATUS_ENUM = Enum(JobStatus, name="job_status", values_callable=lambda e: [m.value for m in e])


class Job(db.Model):
    """Postgres-backed queue: workers claim with SELECT … FOR UPDATE SKIP LOCKED."""

    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_status_run_at", "status", "run_at"),
        # A show's latest parse job, read on its page (routes/shows._stats).
        Index("ix_jobs_kind_show", "kind", text("(payload ->> 'show_id')")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id"))
    kind: Mapped[str] = mapped_column(String(48), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    dedupe_key: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[JobStatus] = mapped_column(
        JOB_STATUS_ENUM, nullable=False, default=JobStatus.queued
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    locked_by: Mapped[str | None] = mapped_column(String(80))
    # While running: the last time its worker said it was alive (database time). Stamped at
    # the claim and every few seconds beside the handler; cleared when the job leaves
    # running. A silent one is given back by jobs.requeue_stale().
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
