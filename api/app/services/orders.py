"""Orders: one per buyer per show. Status follows the sales until a person starts fulfilment."""

from datetime import UTC, datetime

from sqlalchemy import exists, func, literal, select, union_all
from sqlalchemy.orm import aliased

from ..db import db
from ..models import (
    ChatMessage,
    EventKind,
    Order,
    OrderStatus,
    ParsedEvent,
    ReviewItem,
    ReviewStatus,
    Sale,
    SaleGift,
    SaleStatus,
    Show,
    Sku,
    WhatnotOrder,
    WhatnotOrderItem,
    WhatnotVariant,
)
from ..models.orders import FULFILLMENT
from . import refunds

STANDING = (SaleStatus.detected, SaleStatus.reserved, SaleStatus.paid, SaleStatus.fulfilled)
# The order states Whatnot holds as paid (services/whatnot/orders.PAYMENT).
WHATNOT_PAID = ("pending_fulfillment", "completed")


def _paid_unnamed():
    """SQL: detected, no product named, and Whatnot's own order for it is paid."""
    return (
        (Sale.status == SaleStatus.detected)
        & Sale.sku_id.is_(None)
        & select(WhatnotOrder.id)
        .where(
            WhatnotOrder.organization_id == Sale.organization_id,
            WhatnotOrder.whatnot_id == Sale.external_order_id,
            WhatnotOrder.status.in_(WHATNOT_PAID),
        )
        .exists()
    )


def _listing_off():
    """SQL: a person marked the sale's Whatnot listing "Not one of ours" (link "off")."""
    return (
        select(WhatnotOrderItem.id)
        .join(
            WhatnotVariant,
            (WhatnotVariant.organization_id == WhatnotOrderItem.organization_id)
            & (WhatnotVariant.whatnot_id == WhatnotOrderItem.variant_id),
        )
        .where(WhatnotOrderItem.sale_id == Sale.id, WhatnotVariant.link == "off")
        .exists()
    )


def to_pick_sales(*where) -> list[Sale]:
    """The sales (narrowed by `where`) that are wins Whatnot says are paid whose product
    nobody has named yet ("CHOOSE ANY…": the winner picks in chat), oldest first. Such a
    sale stays `detected` here (it holds no stock and is not paid in the app until its
    product is named, `pipeline.resolve`); the screens show it as "paid on Whatnot, product
    to pick". Derived on every read from Whatnot's own order, never stored.

    The one rule for such a win: the tiles, the orders, the pick list, the refused "Ignore"
    (`pipeline.must_name`) and the question asked again (`pipeline.ask_for_product`) all
    read it. A listing a person marked "Not one of ours" takes its wins out (the shop said
    it is no product of its own: they may be ignored, and once ignored they are settled,
    `settled_unnamed_sales`), except a title that says the winner
    chooses (`rules.is_choice_title`): that listing is a lot, never one product, so "not one
    of ours" says nothing about the product the winner picks from the shop's shelves.
    A settled win that left in its buyer's parcel is out too, even once its listing is
    linked to a product (`_left_in_parcel`): it is never asked about or named again.
    One query; the few candidates are filtered here so the title rule stays in rules.py."""
    from . import rules

    off = _listing_off().label("off")
    rows = db.session.execute(
        select(Sale, off)
        .where(_paid_unnamed(), ~_left_unnamed_sql(), *where)
        .order_by(Sale.ordered_at.nulls_last(), Sale.id)
    ).all()
    return [sale for sale, is_off in rows if not is_off or rules.is_choice_title(sale.item_text)]


def to_pick_ids(sale_ids) -> set[int]:
    """Which of these sales are paid on Whatnot with their product still to pick (one query)."""
    ids = list(sale_ids)
    if not ids:
        return set()
    return {s.id for s in to_pick_sales(Sale.id.in_(ids))}


# Whatnot's word for an auction win (services/whatnot/orders.AUCTION): only an auction's
# declined attempt can be paid on a retry here. "Buy it now" orders are left alone.
_AUCTION = "auction"


def buy_it_now_ids(sales) -> set[int]:
    """The ids of these sales that Whatnot's own order says were bought with "Buy it now"
    (its `transaction_type`, by the sale's `external_order_id`): one query for all of them,
    for the screens' "Buy it now" word. Never stored on the sale."""
    sales = [s for s in sales if s.external_order_id]
    if not sales:
        return set()
    org_id = sales[0].organization_id
    bought = set(
        db.session.scalars(
            select(WhatnotOrder.whatnot_id).where(
                WhatnotOrder.organization_id == org_id,
                WhatnotOrder.whatnot_id.in_({s.external_order_id for s in sales}),
                WhatnotOrder.transaction_type == "buy_it_now",
            )
        )
    )
    return {s.id for s in sales if s.external_order_id in bought}


def paid_on_retry(sales) -> dict[int, int]:
    """Which of these declined sales were paid on a retry: declined sale id → the standing
    sale of the later, paid Whatnot order for the same win.

    A card declined at the win and paid a while later is two orders on Whatnot, a failed one
    and a paid one. The app pairs them when it reads them (`whatnot/orders._skip_retried`),
    but only within half an hour, and builds before 2026-11-14 recorded the payment as a
    second sale. Either way the declined sale is history, not a decline: the win stands as
    its retry's sale. Derived on every read, never stored: if the retry's sale stops
    standing (Whatnot cancels it), the declined sale reads as declined again. It changes
    no money and no stock; the screens only stop calling it declined.

    Two queries for any number of sales, none when no sale could be one."""
    ids = [
        s.id
        for s in sales
        if s.status is SaleStatus.payment_failed and s.external_order_id and s.id is not None
    ]
    if not ids:
        return {}
    declined, retry = aliased(Sale), aliased(Sale)
    failed, paid = aliased(WhatnotOrder), aliased(WhatnotOrder)
    # When each sale's own win line (a chat line or the video player's banner) was read.
    declined_event, retry_event = aliased(ParsedEvent), aliased(ParsedEvent)
    declined_line, retry_line = aliased(ChatMessage), aliased(ChatMessage)
    pairs = db.session.execute(
        select(declined, failed, retry, paid, declined_line.captured_at, retry_line.captured_at)
        .select_from(declined)
        .join(
            failed,
            (failed.organization_id == declined.organization_id)
            & (failed.whatnot_id == declined.external_order_id),
        )
        .join(
            retry,
            (retry.organization_id == declined.organization_id)
            & (func.lower(retry.buyer_username) == func.lower(declined.buyer_username))
            & (retry.id != declined.id)
            & retry.status.in_(STANDING)
            & retry.external_order_id.is_not(None),
        )
        .join(
            paid,
            (paid.organization_id == declined.organization_id)
            & (paid.whatnot_id == retry.external_order_id),
        )
        .outerjoin(declined_event, declined_event.id == declined.event_id)
        .outerjoin(declined_line, declined_line.id == declined_event.message_id)
        .outerjoin(retry_event, retry_event.id == retry.event_id)
        .outerjoin(retry_line, retry_line.id == retry_event.message_id)
        .where(
            declined.id.in_(ids),
            failed.status == "failed",
            paid.status.in_(WHATNOT_PAID),
            # Narrows the rows only (a busy buyer has many standing sales); `_is_retry` decides.
            paid.whatnot_show_id == failed.whatnot_show_id,
            paid.ordered_at > failed.ordered_at,
        )
        .order_by(declined.id, paid.ordered_at, retry.id)
    ).all()
    if not pairs:
        return {}
    # Whatnot's listing ids of both orders: two listings are two auctions, never one win.
    listings: dict[int, set[str]] = {}
    for order_id, product_id in db.session.execute(
        select(WhatnotOrderItem.order_id, WhatnotOrderItem.product_id).where(
            WhatnotOrderItem.order_id.in_({o.id for _, f, _, p, *_ in pairs for o in (f, p)})
        )
    ):
        if product_id:
            listings.setdefault(order_id, set()).add(product_id)
    out: dict[int, int] = {}
    for d, f, r, p, d_won, r_won in pairs:
        if d.id not in out and _is_retry(
            d, f, r, p, listings, declined_won=d_won or d.ordered_at, retry_won=r_won
        ):
            out[d.id] = r.id
    return out


def _is_retry(
    declined: Sale,
    failed: WhatnotOrder,
    retry: Sale,
    paid: WhatnotOrder,
    listings: dict[int, set[str]],
    *,
    declined_won: datetime | None = None,
    retry_won: datetime | None = None,
) -> bool:
    """Whether `paid` (the order of the standing sale `retry`) is the paid retry of the win
    whose attempt `failed` declined `declined`. The query already holds the shop, the buyer
    (name, case aside), `failed` saying failed, `paid` saying paid and `retry` standing.
    `listings` maps a Whatnot order's row id to the listing ids of its items.
    `declined_won`: when the declined sale was won (its win line, else its order time).
    `retry_won`: when the retry's sale's OWN win line was read, None when Whatnot's order
    made it (a retry is a charge, never a new win banner)."""
    from .pipeline import SAME_WIN_WINDOW, auction_of  # one numbered lot of one show: one win

    # Lot numbers start again in every show: both orders must be pinned to the same one.
    if not failed.whatnot_show_id or failed.whatnot_show_id != paid.whatnot_show_id:
        return False
    # Only a payment placed after the declined attempt can be its retry; no time, no proof.
    if failed.ordered_at is None or paid.ordered_at is None:
        return False
    if paid.ordered_at <= failed.ordered_at:
        return False
    # "Buy it now" orders are left alone: only an auction is one win per lot.
    if failed.transaction_type != _AUCTION or paid.transaction_type != _AUCTION:
        return False
    # The same numbered lot (Javier's rule: the same buyer on the same lot is the same win).
    # A title with no lot number may be won many times, so it names no one win.
    lot = auction_of(declined.item_text)
    if lot is None or lot != auction_of(retry.item_text):
        return False
    # Two listings are two auctions; a listing unknown on one side does not refuse it.
    were, are = listings.get(failed.id), listings.get(paid.id)
    if were and are and were.isdisjoint(are):
        return False
    # The retry's sale was read as a win of its own: it is this win only when that line is
    # this win's (another laptop's copy, half an hour at most, as `pipeline.holders`). A later
    # banner is the lot auctioned again; its payment says nothing about this decline.
    if retry_won is not None:
        first = declined_won or failed.ordered_at
        if first is None or abs(retry_won - first) > SAME_WIN_WINDOW:
            return False
    return True


def _question_ignored():
    """SQL: a person ignored the sale's "which product is that?" question (a dismissed
    unmatched_item) and nothing about the sale is open in Review."""
    ignored = (
        select(ReviewItem.id)
        .where(
            ReviewItem.sale_id == Sale.id,
            ReviewItem.reason == "unmatched_item",
            ReviewItem.status == ReviewStatus.dismissed,
        )
        .exists()
    )
    still_open = (
        select(ReviewItem.id)
        .where(ReviewItem.sale_id == Sale.id, ReviewItem.status == ReviewStatus.open)
        .exists()
    )
    return ignored & ~still_open


def _left_unnamed_sql():
    """SQL: the sale went out in its buyer's parcel with no product named: its order
    shipped with it (`_left_in_parcel`) and its "which product is that?" question is
    closed. Whatever else is open about it in Review (a price that differs, a money
    question) never brings the product question back: the unit is gone, so naming it now
    would take a second unit out of stock."""
    asked = (
        select(ReviewItem.id)
        .where(
            ReviewItem.sale_id == Sale.id,
            ReviewItem.reason == "unmatched_item",
            ReviewItem.status == ReviewStatus.dismissed,
        )
        .exists()
    )
    return _left_in_parcel() & asked


def left_unnamed_ids(sales) -> set[int]:
    """Which of these sales (Sale rows) left in a parcel with no product named
    (`_left_unnamed_sql`). One query, and none when no sale could be.

    Whatever Whatnot's order says today: it may have been cancelled or declined since the
    parcel left, and until that is applied here the sale still stands. The unit is gone
    either way, so what refuses naming it (`pipeline._refuse_naming_what_left`) must not
    depend on the payment."""
    ids = [s.id for s in sales if _maybe_settled(s) and s.id is not None]
    if not ids:
        return set()
    return set(
        db.session.scalars(
            select(Sale.id).where(
                Sale.id.in_(ids),
                Sale.status == SaleStatus.detected,
                Sale.sku_id.is_(None),
                _left_unnamed_sql(),
            )
        )
    )


def _left_in_parcel():
    """SQL: the sale's order has shipped and the sale was recorded before the parcel left,
    so it went out with it. A win recorded later joined a parcel already gone
    (`_won_after_shipping`): it is in no box, and still has to be named and sent."""
    return (
        select(Order.id)
        .where(
            Order.id == Sale.order_id,
            Order.status == OrderStatus.shipped,
            Order.shipped_at.is_not(None),
            Sale.created_at <= Order.shipped_at,
        )
        .exists()
    )


def settled_unnamed_sales(*where) -> list[Sale]:
    """The sales (narrowed by `where`) that are settled with no product: a win Whatnot says
    is paid (`_paid_unnamed`), on a listing a person marked "Not one of ours"
    (`_listing_off`) whose title does not say the winner chooses (so not a `to_pick_sales`
    win), and whose question a person ignored, with nothing about it open in Review.

    The one rule for such a win. The buyer paid and the shop said it is none of its
    products: it no longer keeps its order open (`refresh`, `verified`), so the order is
    paid, picked, packed and shipped, by hand or by the carrier. The sale itself stays as it
    is: `detected`, no product, no stock held, never paid or fulfilled here, never on the
    pick list; its money counts as paid at what Whatnot charged (`dashboard`). Derived on
    every read, never stored. Linking the listing to a product or opening its question
    again undoes it, except once it left in its buyer's parcel (`_left_in_parcel`): then it
    stays settled, and is never asked about or named from its listing again."""
    from . import rules

    gone = _left_unnamed_sql().label("gone")
    found = db.session.execute(
        select(Sale, gone)
        .where(
            _paid_unnamed(),
            (_listing_off() & _question_ignored()) | _left_unnamed_sql(),
            *where,
        )
        .order_by(Sale.id)
    ).all()
    # A title that says the winner chooses is never "not one of ours"; but one that left in
    # its parcel is settled like any other (its money still counts, nobody is asked).
    return [s for s, left in found if left or not rules.is_choice_title(s.item_text or "")]


def _maybe_settled(s: Sale) -> bool:
    """Could be settled with no product (checked without the database): a standing win with
    no product that Whatnot's order made or claimed."""
    return s.status is SaleStatus.detected and s.sku_id is None and bool(s.external_order_id)


def settled_unnamed_ids(sales) -> set[int]:
    """Which of these sales (Sale rows) are settled with no product (`settled_unnamed_sales`).
    One query for all of them, and none when no sale could be: a list of orders asks once."""
    ids = [s.id for s in sales if _maybe_settled(s) and s.id is not None]
    if not ids:
        return set()
    return {s.id for s in settled_unnamed_sales(Sale.id.in_(ids))}


# When a sale has more than one open decision, a screen acts on the one a person can settle
# from where they are (the Orders row, the show's sales): the unknown item first, then a
# declined payment.
REVIEW_RANK = {
    "unmatched_item": 0,
    "insufficient_stock": 1,
    "payment_declined": 2,
    "decline_seen": 3,  # the stream showed the card declined; Whatnot's order has not said yet
    "lot_won_twice": 4,  # the stream showed the lot won by two buyers
    # Whatnot refunded the win: said first on the row, where the "Refunded" badge reads it.
    "order_refunded": -1,
}


def open_reviews(sale_ids) -> dict[int, ReviewItem]:
    """sale id → the open review item waiting on it, the first by `REVIEW_RANK` (one query)."""
    ids = [i for i in sale_ids if i is not None]
    if not ids:
        return {}
    items = db.session.scalars(
        select(ReviewItem)
        .where(ReviewItem.sale_id.in_(ids), ReviewItem.status == ReviewStatus.open)
        .order_by(ReviewItem.id)
    ).all()
    best: dict[int, ReviewItem] = {}
    for r in items:
        held = best.get(r.sale_id)
        if held is None or REVIEW_RANK.get(r.reason, 9) < REVIEW_RANK.get(held.reason, 9):
            best[r.sale_id] = r
    return best


def _waiting(order: Order, settled: set[int] | None = None) -> list[Sale]:
    """The order's standing sales that keep it from being paid: every one not paid or
    shipped, except a win settled with no product (`settled_unnamed_sales`). `settled` is
    the ids of such wins when the caller looked them up for many orders at once; otherwise
    the database is asked only when every sale left could be one."""
    waiting = [
        s
        for s in order.sales
        if s.status in STANDING and s.status not in (SaleStatus.paid, SaleStatus.fulfilled)
    ]
    if not waiting or not all(_maybe_settled(s) for s in waiting):
        return waiting
    if settled is None:
        if any(s.id is None for s in waiting):
            db.session.flush()
        settled = settled_unnamed_ids(waiting)
    return [s for s in waiting if s.id not in settled]


# The questions the carrier's news answers for a win that left with no product named: what
# was it? Money questions (a card shown declined, a lot two buyers were shown winning, a win
# after shipping) are never closed by it.
PRODUCT_QUESTIONS = ("unmatched_item", "low_confidence")
# What such a sale says of itself (`_left_unnamed`); the screens word it from this.
LEFT_UNNAMED_REASON = "shipped with no product named (the carrier has it)"


def paid_unnamed_ids(sales) -> set[int]:
    """Which of these sales (Sale rows) are wins Whatnot's own order says are paid, with no
    product named here (`_paid_unnamed`). One query, and none when no sale could be."""
    ids = [s.id for s in sales if _maybe_settled(s) and s.id is not None]
    if not ids:
        return set()
    return set(db.session.scalars(select(Sale.id).where(Sale.id.in_(ids), _paid_unnamed())))


def _goes_with_the_parcel(sale: Sale, *, paid_on_whatnot: bool) -> bool:
    """Whether the carrier's news settles this sale, which still keeps its order open: it
    left in the buyer's parcel, so nobody is asked about it any more (Javier's call,
    2026-11-21: staff fix the count in Inventory by hand).

    `sale` is standing and neither paid nor shipped here: `detected` (no product, nothing
    held in stock) or `reserved` (a product is held, the payment not settled).
    `paid_on_whatnot`: Whatnot's own order for it is paid."""
    # Only a win Whatnot's own order says is paid, with no product named (Javier's call,
    # 2026-11-21). A win only chat saw is in no parcel, and a reserved sale holds stock
    # nobody has settled: both stay for a person.
    return paid_on_whatnot and sale.status is SaleStatus.detected and sale.sku_id is None


def held_from_the_carrier(
    order: Order, *, settled: set[int] | None = None, paid_unnamed: set[int] | None = None
) -> list[Sale]:
    """The order's sales that keep it from being shipped when the carrier has its parcel:
    the waiting ones (`_waiting`) the parcel does not take with it
    (`_goes_with_the_parcel`). `settled` / `paid_unnamed`: the ids looked up for many
    orders at once (`settled_unnamed_ids`, `paid_unnamed_ids`)."""
    waiting = _waiting(order, settled)
    if not waiting:
        return []
    if paid_unnamed is None:
        if any(s.id is None for s in waiting):
            db.session.flush()
        paid_unnamed = paid_unnamed_ids(waiting)
    return [
        s for s in waiting if not _goes_with_the_parcel(s, paid_on_whatnot=s.id in paid_unnamed)
    ]


def _left_unnamed(sale: Sale) -> None:
    """The sale went out in its buyer's parcel with no product named. Its product questions
    are closed, so it is never on the pick list or asked about again
    (`_left_in_parcel` with `_question_ignored`). The sale stays as it is: no product, no
    stock held or moved, never paid or fulfilled here."""
    asked = False
    for item in db.session.scalars(
        select(ReviewItem).where(
            ReviewItem.sale_id == sale.id, ReviewItem.reason.in_(PRODUCT_QUESTIONS)
        )
    ):
        if item.status is ReviewStatus.open:
            item.status = ReviewStatus.dismissed
            item.resolution = {"by": "shipped"}
            item.resolved_at = datetime.now(UTC)
        asked = asked or (item.reason == "unmatched_item" and item.status is ReviewStatus.dismissed)
    if not asked:
        # Nobody was asked yet: the closed question is what says "left with no product".
        db.session.add(
            ReviewItem(
                organization_id=sale.organization_id,
                show_id=sale.show_id,
                sale_id=sale.id,
                reason="unmatched_item",
                summary=f'{sale.buyer_username} bought "{sale.item_text or "(no item named)"}"'
                " and it shipped before its product was named.",
                status=ReviewStatus.dismissed,
                resolution={"by": "shipped"},
                resolved_at=datetime.now(UTC),
            )
        )
    sale.status_reason = LEFT_UNNAMED_REASON


class OrderError(ValueError):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def attach(sale: Sale) -> Order:
    """Put a sale on its buyer's order for the show (creating it), then refresh the order status.
    A name is one person whatever its case (chat says "Lani808", Whatnot "lani808"), as it is
    everywhere else the app looks a buyer up; the order keeps the spelling it was made with."""
    order = db.session.scalar(
        select(Order)
        .where(
            Order.show_id == sale.show_id,
            func.lower(Order.buyer_username) == sale.buyer_username.lower(),
        )
        .order_by(Order.id)
        .limit(1)
        .with_for_update()
    )
    if order is None:
        order = Order(
            organization_id=sale.organization_id,
            show_id=sale.show_id,
            buyer_username=sale.buyer_username,
        )
        db.session.add(order)
        db.session.flush()
    sale.order = order
    sale.order_id = order.id
    if order.status is OrderStatus.shipped and sale.status in STANDING:
        _won_after_shipping(sale)
    refresh(order)
    return order


def _won_after_shipping(sale: Sale) -> None:
    """A win joined an order whose package already left. Nothing moves it into a package (the
    pick list leaves shipped orders out, and `refresh` never touches fulfilment), so a person
    is told: pack it as its own parcel, or tell the buyer."""
    from . import pipeline

    pipeline.open_review(
        sale.organization_id,
        "won_after_shipping",
        f"{sale.buyer_username} won {sale.item_text or 'another lot'} after their order had "
        "already shipped. It is in no package and on no pick list: send it on its own or "
        "tell the buyer.",
        show_id=sale.show_id,
        sale_id=sale.id,
    )


def refresh(order: Order, *, settled: set[int] | None = None) -> Order:
    """Derive open / paid / cancelled from the sales; never touch picking / packed / shipped.
    Whatnot charges every win, so an order is paid (ready to pick) as soon as its items are
    known; it stays open only while a sale still needs a person (item not recognised). A
    win settled with no product (`settled_unnamed_sales`) needs nobody: the order is paid
    with it, even when it is the order's only item. `settled`: see `_waiting`."""
    if order.status in FULFILLMENT:
        return order
    if not any(s.status in STANDING for s in order.sales):
        order.status = OrderStatus.cancelled
    elif not _waiting(order, settled):
        order.status = OrderStatus.paid
    else:
        order.status = OrderStatus.open
    return order


# The steps that put an item in a box (going back a step is always allowed).
_FORWARD = {
    OrderStatus.paid: (OrderStatus.picking,),
    OrderStatus.picking: (OrderStatus.packed,),
    OrderStatus.packed: (OrderStatus.shipped,),
}


_DOUBT = {
    "decline_seen": (
        "Whatnot showed a card declined for an item in this order, and its order has not "
        "said yet whether it was paid. Wait for it, or settle it in Review."
    ),
    "lot_won_twice": (
        "An item in this order is a lot that two buyers were shown winning. Wait for "
        "Whatnot's orders to settle it, or settle it in Review."
    ),
}


# Whatnot refunded a win of this order (`refunds`): nothing of the order goes in a box, or a
# package, until a person has answered it in Review.
REFUNDED_WORDS = (
    "Whatnot refunded an item in this order. Do not pack or ship it until someone settles "
    "it in Review: cancel the win, or pack it anyway."
)


def in_doubt(order: Order) -> str | None:
    """Why nothing of this order goes in a box yet, or None. One of its standing sales has
    an open question only Whatnot's order (or a person) can answer: the stream showed its
    card declined (`pipeline.flag_decline`), or showed the lot won by two buyers
    (`pipeline.ask_which_win`). The sale still counts as paid meanwhile."""
    ids = [s.id for s in order.sales if s.status in STANDING]
    if not ids:
        return None
    return db.session.scalar(
        select(ReviewItem.reason)
        .where(
            ReviewItem.sale_id.in_(ids),
            ReviewItem.status == ReviewStatus.open,
            ReviewItem.reason.in_(tuple(_DOUBT)),
        )
        .order_by(ReviewItem.id)
        .limit(1)
    )


def card_in_doubt(order: Order) -> bool:
    return in_doubt(order) is not None


def verified(order: Order, *, settled: set[int] | None = None) -> bool:
    """Every item may go in a box: each standing sale is paid (or shipped), or is a win
    settled with no product, which goes in the parcel as Whatnot sold it and is never
    marked shipped here. `settled`: see `_waiting`."""
    return any(s.status in STANDING for s in order.sales) and not _waiting(order, settled)


def ship_by_carrier(order: Order, *, tracking: str | None, actor_label: str = "Whatnot") -> Order:
    """The carrier has the buyer's package(s) (Whatnot's shipment status says so): the
    order is shipped, whichever step of picking or packing the app had it at. Nobody has
    to click through steps that already happened on the packing table. Its paid sales
    become fulfilled, as when a person marks it shipped; nothing moves in stock (the
    units left the shelf when they were paid).

    An order still open goes too when everything that kept it open left in the parcel
    (`held_from_the_carrier`): a win with no product named is closed as it is
    (`_left_unnamed`), with no stock change; the count is a person's to fix in Inventory."""
    from . import pipeline
    from .inventory import Actor

    if order.status not in (
        OrderStatus.open,
        OrderStatus.paid,
        OrderStatus.picking,
        OrderStatus.packed,
    ):
        raise OrderError(f"cannot mark a {order.status.value} order shipped")
    if not any(s.status in STANDING for s in order.sales):
        raise OrderError("nothing in this order stands")
    if held_from_the_carrier(order):
        raise OrderError("every item must be paid before fulfilment (see Review)")
    for s in _waiting(order):
        _left_unnamed(s)
    now = datetime.now(UTC)
    order.picked_at = order.picked_at or now
    order.packed_at = order.packed_at or now
    order.shipped_at = now
    order.status = OrderStatus.shipped
    order.tracking = (tracking or order.tracking or "").strip()[:120] or None
    for s in order.sales:
        if s.status is SaleStatus.paid:
            pipeline.set_sale_status(
                s,
                SaleStatus.fulfilled,
                reason="shipped (the carrier has it)",
                actor=Actor("whatnot", None, actor_label),
            )
    return order


def advance(
    order: Order,
    new_status: OrderStatus,
    *,
    actor_label: str,
    tracking: str | None = None,
    packed_by: str | None = None,
) -> Order:
    """picking → packed → shipped, only for verified orders; shipped marks the sales fulfilled.
    `packed_by` (the packer's name) is written on the first move to packed, as on the paper slip."""
    from . import pipeline
    from .inventory import Actor

    allowed = {
        OrderStatus.paid: {OrderStatus.picking},
        OrderStatus.picking: {OrderStatus.packed, OrderStatus.paid},
        OrderStatus.packed: {OrderStatus.shipped, OrderStatus.picking},
        OrderStatus.shipped: set(),
        OrderStatus.open: set(),
        OrderStatus.cancelled: set(),
    }
    if new_status not in allowed[order.status]:
        if order.status is OrderStatus.open:
            if to_pick_ids(s.id for s in order.sales):
                # Paid, but nothing is held for a win until its product is named: the packer
                # cannot pull it yet.
                raise OrderError(
                    "An item in this order is paid on Whatnot but its product is not named "
                    "yet: name the winner's pick in Review first."
                )
            raise OrderError("an item in this order still needs a decision in Review")
        raise OrderError(f"cannot go from {order.status.value} to {new_status.value}")
    if not verified(order):
        raise OrderError("every item must be paid before fulfilment (see Review)")
    if new_status in _FORWARD.get(order.status, ()) and (why := in_doubt(order)) is not None:
        raise OrderError(_DOUBT[why])
    if new_status in _FORWARD.get(order.status, ()) and refunds.held(order):
        raise OrderError(REFUNDED_WORDS)
    now = datetime.now(UTC)
    order.status = new_status
    if new_status is OrderStatus.picking:
        order.picked_at = now
    elif new_status is OrderStatus.packed:
        order.packed_at = now
        order.packed_by = order.packed_by or (packed_by or "").strip()[:80] or None
    elif new_status is OrderStatus.shipped:
        order.shipped_at = now
        order.tracking = (tracking or order.tracking or "").strip() or None
        for s in order.sales:
            if s.status is SaleStatus.paid:
                pipeline.set_sale_status(
                    s,
                    SaleStatus.fulfilled,
                    reason="shipped",
                    actor=Actor("user", None, actor_label),
                )
    return order


def gifts_for(order: Order) -> list[dict]:
    """Gift lines the host or platform gave this buyer in the order's show (the slip's Gift
    rows). Gifts are events, not sales: they hold no stock and carry no price."""
    rows = db.session.execute(
        select(ParsedEvent.item_text, ParsedEvent.message_id)
        .where(
            ParsedEvent.show_id == order.show_id,
            ParsedEvent.kind == EventKind.gift,
            ParsedEvent.confidence >= 0.8,
            func.lower(ParsedEvent.buyer_username) == order.buyer_username.lower(),
        )
        .order_by(ParsedEvent.id)
    ).all()
    from ..models import ChatMessage

    seqs = dict(
        db.session.execute(
            select(ChatMessage.id, ChatMessage.seq).where(
                ChatMessage.id.in_([m for _, m in rows] or [0])
            )
        ).all()
    )
    return [{"item": item, "seq": seqs.get(mid)} for item, mid in rows]


def pick_list(show: Show) -> list[dict]:
    """Per-SKU quantities to pull for the show's paid items not shipped yet. A paid item is
    pulled even while its order is still open because another win of the buyer waits for
    its product (that win is listed by `to_pick`): leaving it out made a buyer's named
    items vanish from the list until the last one was named."""
    from . import sale_items

    line = sale_items.lines()  # a win with two products pulls two products
    # A gift (services/sale_gifts.py) is pulled from the shelf like any product: its own rows
    # beside the win's products, whatever the win's payment, counted apart in `gifts`.
    items = (
        select(
            line.c.sale_id.label("sale_id"),
            line.c.sku_id.label("sku_id"),
            line.c.quantity.label("quantity"),
            literal(0).label("gift"),
        )
        .join(Sale, Sale.id == line.c.sale_id)
        .where(Sale.status.in_((SaleStatus.paid, SaleStatus.fulfilled)))
    )
    gifts = (
        select(
            SaleGift.sale_id.label("sale_id"),
            SaleGift.sku_id.label("sku_id"),
            SaleGift.quantity.label("quantity"),
            SaleGift.quantity.label("gift"),
        )
        .join(Sale, Sale.id == SaleGift.sale_id)
        .where(SaleGift.closed_at.is_(None), Sale.status.in_(STANDING))
    )
    pulled = union_all(items, gifts).subquery("pulled")
    rows = db.session.execute(
        select(
            Sku,
            func.sum(pulled.c.quantity),
            func.count(func.distinct(Sale.order_id)),
            func.sum(pulled.c.gift),
        )
        .join(pulled, pulled.c.sku_id == Sku.id)
        .join(Sale, Sale.id == pulled.c.sale_id)
        .join(Order, Order.id == Sale.order_id)
        .where(
            Sale.show_id == show.id,
            Order.status.in_(
                (OrderStatus.open, OrderStatus.paid, OrderStatus.picking, OrderStatus.packed)
            ),
            # A win Whatnot refunded is not pulled until a person has answered it.
            ~exists().where(
                ReviewItem.sale_id == Sale.id,
                ReviewItem.status == ReviewStatus.open,
                ReviewItem.reason == refunds.REASON,
            ),
        )
        .group_by(Sku.id)
        .order_by(Sku.code)
    ).all()
    return [
        {
            "skuId": sku.id,
            "code": sku.code,
            "product": sku.product.name,
            "variant": sku.name,
            "quantity": int(q),
            "orders": int(n),
            # How many of `quantity` are gifts given with a win (never sold).
            "gifts": int(gift),
        }
        for sku, q, n, gift in rows
    ]


def to_pick(show: Show) -> list[dict]:
    """The show's wins Whatnot says are paid whose product is still to pick (`to_pick_sales`),
    oldest first, each with what the pick worker found in the winner's chat, if it looked.
    The pick list shows them as rows to settle instead of leaving them out."""
    from . import rules

    sales = to_pick_sales(Sale.show_id == show.id)
    refunded = refunds.held_sale_ids(s.id for s in sales)
    sales = [s for s in sales if s.id not in refunded]
    asked: dict[int, tuple[int, dict | None]] = {}
    if sales:
        for sale_id, review_id, proposal in db.session.execute(
            select(ReviewItem.sale_id, ReviewItem.id, ReviewItem.proposal)
            .where(
                ReviewItem.sale_id.in_([s.id for s in sales]),
                ReviewItem.status == ReviewStatus.open,
                ReviewItem.reason == "unmatched_item",
            )
            .order_by(ReviewItem.id)
        ):
            asked.setdefault(sale_id, (review_id, proposal))
    out = []
    for sale in sales:
        review_id, proposal = asked.get(sale.id, (None, None))
        pick = (proposal or {}).get("pick") if isinstance(proposal, dict) else None
        out.append(
            {
                "saleId": sale.id,
                "orderId": sale.order_id,
                "buyer": sale.buyer_username,
                "lot": rules.lot_label(sale.item_text or "", sale.auction_type or ""),
                "item": sale.item_text,
                "quantity": sale.quantity,
                "priceCents": sale.price_cents,
                "reviewId": review_id,
                # What the winner typed, as the pick worker read it (services/picks.py).
                "pick": (
                    {k: pick.get(k) for k in ("state", "spot", "name") if pick.get(k) is not None}
                    if isinstance(pick, dict)
                    else None
                ),
            }
        )
    return out
