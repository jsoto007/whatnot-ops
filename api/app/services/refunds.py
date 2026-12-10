"""Whatnot refunded a win: nobody packs or ships it until a person has looked.

Whatnot has no "refunded" order status. A refund shows up only in its financial ledger, as
an `ORDER_REFUND` line (a negative amount) naming Whatnot's order for the lot, which is
`Sale.external_order_id`. When the ledger read stores such a line for the FIRST time (the
upsert says so, `store` never counts or selects first) and the order is one of a standing
sale here, a Review question `order_refunded` opens on that sale. While it is open:

  * the buyer's box is in Need review and "Mark ready to pack" never covers it
    (`order_board`),
  * the order cannot move into picking, packed or shipped (`orders.advance`),
  * the win is left off the pick list (`orders.pick_list`) and the slip is not packable
    (`order_slips`),
  * no label is made or printed for the buyer (`whatnot/shipping`).

ONE rule says what "held by a refund" means (`HOLDING`, `held_order_ids`): the question is
open, its sale is still waiting to be packed (not cancelled, not shipped) and its order has
not shipped. A sale Whatnot later cancels, or an order the carrier has, lets go by itself.

A person answers it in Review: "Cancel this win" (the ordinary cancel, stock back) or
"Pack it anyway" (the refund was only shipping or a discount; `pipeline.resolve`,
action `pack_anyway`). The AI never answers it. A refund of a win whose order already
shipped holds nothing (the box is gone); it leaves a plain note, `refunded_after_shipping`.

Key: one open question per sale. A second refund line while one is open adds to the same
question (its lines are listed in `proposal`, which never carries an `action`: nothing
here is a suggestion to apply). A line is only ever looked at once, because only the insert
that creates it reaches this module, so reading the ledger again opens nothing twice.

Known gaps: a refund line stored before this existed, or before its sale had its Whatnot
order id, opens nothing; and a refund made after a label is printed cannot be caught.
"""

from sqlalchemy import func, select

from ..db import db
from ..models import Order, OrderStatus, ReviewItem, ReviewStatus, Sale, SaleStatus, Show
from ..models.shipments import WhatnotShipment

REASON = "order_refunded"
LATE_REASON = "refunded_after_shipping"
# Whatnot's own name for a refund line in its ledger.
REFUND = "ORDER_REFUND"
# A sale that is still to be packed: a refund on any other (cancelled, declined, shipped)
# holds nothing.
HOLDING = (SaleStatus.detected, SaleStatus.reserved, SaleStatus.paid)

WORDS = (
    "Do not pack it until someone checks: cancel the win, or pack it anyway if the refund "
    "was only for shipping or a discount."
)


def _money(cents: int) -> str:
    from .pipeline import money

    return money(cents)


def _summary(sale: Sale, total: int) -> str:
    what = sale.item_text or (sale.sku.code if sale.sku else "this win")
    return f"Whatnot refunded {_money(total)} on {sale.buyer_username}'s win of {what}. {WORDS}"


def open_for(org_id: int, lines: list[tuple[str, str | None, int]]) -> dict:
    """`lines`: (transaction id, Whatnot order id, signed amount in cents) of ORDER_REFUND
    lines the ledger read has just inserted for the first time. Opens or extends the
    question for each sale they name. Returns how many sales were held (`held`), how many
    refunds came after the order shipped (`late`) and how many named no sale here
    (`unknown`). Runs inside the ledger read's savepoint: a file that turns out unreadable
    leaves no question behind."""
    from . import pipeline

    out = {"held": 0, "late": 0, "unknown": 0}
    # A refund is a negative line; a positive one is not money back to the buyer.
    refunds = [(t, o, -a) for t, o, a in lines if o and a < 0]
    if not refunds:
        return out
    sales: dict[str, list[Sale]] = {}
    for sale in db.session.scalars(
        select(Sale)
        .where(
            Sale.organization_id == org_id,
            Sale.external_order_id.in_({o for _, o, _ in refunds}),
            # A declined win too: it may be paid again, and the refund read meanwhile must
            # still be standing then (the line is stored once and never looked at again).
            Sale.status.in_(HOLDING + (SaleStatus.fulfilled, SaleStatus.payment_failed)),
        )
        # Locked, in id order, before the look-then-open below: two ledger reads storing
        # two different refund lines of one sale must open ONE question, never two.
        .order_by(Sale.id)
        .with_for_update(of=Sale)
        .execution_options(populate_existing=True)
    ):
        sales.setdefault(sale.external_order_id, []).append(sale)
    asked: dict[int, ReviewItem] = {}
    for txn, order_id, cents in refunds:
        found = sales.get(order_id)
        if not found:
            out["unknown"] += 1
            continue
        for sale in found:
            if sale.status is SaleStatus.payment_failed and (
                sale.order is not None and sale.order.status is OrderStatus.shipped
            ):
                continue  # the buyer's package left without it: nothing to hold or tell
            shipped = sale.status is SaleStatus.fulfilled or (
                sale.order is not None and sale.order.status is OrderStatus.shipped
            )
            if shipped:
                out["late"] += 1
                pipeline.open_review(
                    org_id,
                    LATE_REASON,
                    f"Whatnot refunded {_money(cents)} on {sale.buyer_username}'s win of "
                    f"{sale.item_text or 'a lot'} after its order shipped. The package has "
                    "gone: tell the buyer, or ask for it back if the whole win was refunded.",
                    show_id=sale.show_id,
                    sale_id=sale.id,
                    proposal={"refunds": [{"id": txn, "cents": cents}], "cents": cents},
                )
                continue
            item = asked.get(sale.id) or db.session.scalar(
                select(ReviewItem)
                .where(
                    ReviewItem.sale_id == sale.id,
                    ReviewItem.reason == REASON,
                    ReviewItem.status == ReviewStatus.open,
                )
                .order_by(ReviewItem.id)
                .limit(1)
            )
            if item is None:
                item = pipeline.open_review(
                    org_id,
                    REASON,
                    _summary(sale, cents),
                    show_id=sale.show_id,
                    sale_id=sale.id,
                    proposal={"refunds": [{"id": txn, "cents": cents}], "cents": cents},
                )
                out["held"] += 1
            else:
                seen = list((item.proposal or {}).get("refunds") or [])
                if not any(r.get("id") == txn for r in seen):
                    seen.append({"id": txn, "cents": cents})
                    total = sum(int(r.get("cents") or 0) for r in seen)
                    item.proposal = {"refunds": seen, "cents": total}
                    item.summary = _summary(sale, total)
            asked[sale.id] = item
    return out


def held_order_ids(order_ids) -> set[int]:
    """The ids of these orders with an open `order_refunded` question on a sale still to be
    packed, the order not shipped (one query). The one rule every gate reads."""
    ids = [i for i in order_ids if i is not None]
    if not ids:
        return set()
    return set(
        db.session.scalars(
            select(Sale.order_id)
            .join(ReviewItem, ReviewItem.sale_id == Sale.id)
            .join(Order, Order.id == Sale.order_id)
            .where(
                Sale.order_id.in_(ids),
                Sale.status.in_(HOLDING),
                Order.status != OrderStatus.shipped,
                ReviewItem.status == ReviewStatus.open,
                ReviewItem.reason == REASON,
            )
        )
    )


def held_shipment_ids(org_id: int, whatnot_ids) -> set[str]:
    """Which of these Whatnot packages hold an item whose sale has an open refund question, in
    ANY show (one query). A package can carry wins of two shows, and a label for it cannot be
    taken back. The package-level rule `held_for_shipment` also applies to one package."""
    from ..models import WhatnotOrder, WhatnotOrderItem

    ids = [i for i in whatnot_ids if i]
    if not ids:
        return set()
    return set(
        db.session.scalars(
            select(WhatnotOrderItem.whatnot_shipment_id)
            .join(WhatnotOrder, WhatnotOrder.id == WhatnotOrderItem.order_id)
            .join(
                Sale,
                (Sale.id == WhatnotOrderItem.sale_id)
                | (
                    (Sale.organization_id == org_id)
                    & (Sale.external_order_id == WhatnotOrder.whatnot_id)
                ),
            )
            .join(ReviewItem, ReviewItem.sale_id == Sale.id)
            .outerjoin(Order, Order.id == Sale.order_id)
            .where(
                WhatnotOrderItem.organization_id == org_id,
                WhatnotOrderItem.whatnot_shipment_id.in_(ids),
                Sale.organization_id == org_id,
                ReviewItem.status == ReviewStatus.open,
                ReviewItem.reason == REASON,
                Sale.status.in_(HOLDING),
                (Order.id.is_(None)) | (Order.status != OrderStatus.shipped),
            )
            .distinct()
        )
    )


def held(order: Order) -> bool:
    return order.id in held_order_ids([order.id])


def held_sale_ids(sale_ids) -> set[int]:
    """The ids of these sales with an open `order_refunded` question (the order not shipped)."""
    ids = [i for i in sale_ids if i is not None]
    if not ids:
        return set()
    return set(
        db.session.scalars(
            select(ReviewItem.sale_id)
            .join(Sale, Sale.id == ReviewItem.sale_id)
            .outerjoin(Order, Order.id == Sale.order_id)
            .where(
                ReviewItem.sale_id.in_(ids),
                ReviewItem.status == ReviewStatus.open,
                ReviewItem.reason == REASON,
                Sale.status.in_(HOLDING),
                (Order.id.is_(None)) | (Order.status != OrderStatus.shipped),
            )
        )
    )


def held_for_shipment(row: WhatnotShipment) -> bool:
    """Whether the buyer this package belongs to is held by a refund in the show it is for:
    any order of that buyer (any recording of the Whatnot show) with a refund open."""
    from ..models import WhatnotOrder, WhatnotOrderItem, WhatnotShow

    if not row.whatnot_id:
        return False
    if held_shipment_ids(row.organization_id, [row.whatnot_id]):
        return True
    pairs = db.session.execute(
        select(WhatnotOrder.whatnot_show_id, WhatnotOrder.buyer_username)
        .join(WhatnotOrderItem, WhatnotOrderItem.order_id == WhatnotOrder.id)
        .where(
            WhatnotOrder.organization_id == row.organization_id,
            WhatnotOrderItem.whatnot_shipment_id == row.whatnot_id,
        )
    ).all()
    for whatnot_show_id, name in set(pairs):
        if not name or not whatnot_show_id:
            continue
        mine = db.session.scalars(
            select(Order.id)
            .join(Show, Show.id == Order.show_id)
            .join(WhatnotShow, WhatnotShow.id == Show.whatnot_show_id)
            .where(
                Order.organization_id == row.organization_id,
                WhatnotShow.whatnot_id == whatnot_show_id,
                func.lower(func.ltrim(Order.buyer_username, "@")) == name.lstrip("@").lower(),
            )
        ).all()
        if held_order_ids(mine):
            return True
    return False


def watching(org_id: int) -> bool:
    """Whether a refund could still stop a box: a show that ended within `sync.PARCELS_AFTER`
    has an order not shipped yet (open, paid, picking or packed). The timer reads the ledger
    sooner while this holds (`results.ledger_due`)."""
    from sqlalchemy import exists

    from .whatnot import showend, sync

    ids = [ws.id for ws, _ in showend.ended_within(org_id, sync.PARCELS_AFTER)]
    if not ids:
        return False
    return bool(
        db.session.scalar(
            select(
                exists().where(
                    Order.organization_id == org_id,
                    Order.status.in_(
                        (
                            OrderStatus.open,
                            OrderStatus.paid,
                            OrderStatus.picking,
                            OrderStatus.packed,
                        )
                    ),
                    Order.show_id == Show.id,
                    Show.whatnot_show_id.in_(ids),
                )
            )
        )
    )
