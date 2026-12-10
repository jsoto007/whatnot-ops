"""Gifts with a win: a real product taken from stock, free.

Staff can put a product in a buyer's box as a gift ("the 🎁 button" beside every product
picker). It is stock, so a unit leaves the shelf and the count follows what the record says
went in the box, as for a giveaway (services/giveaways.py). It is never money:

- A gift is a `SaleGift` row, never a `SaleItem`. A `SaleItem` takes part of the win's price
  (`sale_items.split`) and is counted by every revenue and sales reader; a gift has no price
  and none of those readers sees it. Nothing here touches `Sale.sku_id`, `price_cents` or
  `quantity`, and the pick worker never names a gift.
- One row per gift unit. Its stock moves only through `inventory.move()`, under its own key
  ("sale_gift", the row's id): reserve + commit when it is given (the unit is out at once, the
  shop cannot "reserve" a freebie), a restock when it goes back. The ledger holds each kind of
  movement once per (product, source), so a row's unit leaves once and comes back once, however
  often a request is retried; a changed gift is a closed row and a new row with a key of its
  own, so A -> B -> A moves stock every time. Overselling is allowed as for any sale: a gift may
  take `available` below zero.
- A gift follows its win. When the win is cancelled or declined (`pipeline.set_sale_status`,
  the one place a sale closes) its open gifts close in the same transaction: before picking
  began they go back to stock; once the order is being picked, packed or shipped the unit may
  be in the box, so it stays out, the row is closed "after picking" and the "take it out of
  the package" note says so (`close_for_sale`). A gift is tied to its sale by `sale_id` alone,
  so a recording's re-pointing (show split / merge) moves it with the sale.
- Added, changed or taken off only while the buyer's order has not shipped, only for a sale
  that stands, and only by a person (`review.act`, audited); the AI never does (`ai/policy.py`).

One change at a time per sale: the order and the sale are locked in `sale_items._lock`'s
order, then the product (inside `inventory.move`), so two people adding gifts to one win
cannot lose each other's units. `request_id` is the form's own id for an attempt (unique per
shop): a retried add finds its row and moves nothing.
"""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from ..db import db
from ..models import MovementKind, Order, OrderStatus, Sale, SaleGift, SaleStatus, Sku
from ..models.orders import FULFILLMENT
from . import audit, inventory, sale_items
from .inventory import Actor

log = logging.getLogger(__name__)

SOURCE = "sale_gift"
# How a row was closed (`SaleGift.closed_why`).
REMOVED = "removed"
CHANGED = "changed"
SALE_CLOSED = "sale closed"
IN_THE_BOX = "sale closed after picking"  # the unit may be in the box: nothing went back
# Key in the "take it out" note's proposal when only the gift is in the box (not the win's unit).
GIFTS_ONLY = "giftsOnly"
# A win holds a handful of gifts at most (the same bound as the "Gift N" count).
MAX_PER_SALE = 20
REQUEST_ID_MAX = 64
# A declined card keeps its gifts held (Javier's call, 2026-12-07); nobody paid in this long:
# they go back on the shelf (`sweep_held`).
HELD_DAYS = 30
HELD_EXPIRED = "decline not paid in 30 days"
SWEEPER = Actor("system", None, "30-day gift sweep")


class GiftError(ValueError):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def _giftable(sale: Sale, *, adding: bool = True, row: SaleGift | None = None) -> None:
    """A gift goes with a win that stands and whose order has not shipped. A gift already held
    on a declined win can still be taken off or changed (`adding` False), never added to."""
    standing = (SaleStatus.detected, SaleStatus.reserved, SaleStatus.paid)
    if sale.status not in standing and (adding or sale.status is not SaleStatus.payment_failed):
        raise GiftError("Only a sale that stands and has not shipped can have a gift.")
    if sale.order is not None and sale.order.status is OrderStatus.shipped:
        # A held gift that never was in the box (the card was declined before picking) can
        # still be taken off after the buyer's other wins shipped: it stays out of stock
        # otherwise.
        if row is not None and row.held_since is not None and not row.held_in_box:
            return
        raise GiftError("This order has already shipped.")


def in_the_box(sale: Sale) -> bool:
    """The sale's gifts may already be in its buyer's box: the order is being picked, packed
    or shipped, or the sale itself shipped. Deliberately wider than a named product's rule
    (`pipeline._in_fulfilment`): a gift added after picking began is put in the box by hand
    (its note says so), so counting it back in on its own could count a unit twice."""
    order = sale.order
    return sale.status is SaleStatus.fulfilled or (
        order is not None and order.status in FULFILLMENT
    )


def boxed(sale: Sale, row: SaleGift) -> bool:
    """May this gift's unit be in the box? A HELD gift (declined card) is off the pick list and
    the slips, so it can only be there if picking had begun when the card was declined
    (`held_in_box`), whatever its buyer's other wins did since; any other gift: the order's
    state now (`in_the_box`)."""
    if row.held_since is not None:
        return bool(row.held_in_box)
    return in_the_box(sale)


def _usable(sale: Sale, sku: Sku) -> None:
    if sku.organization_id != sale.organization_id or not sku.active:
        raise GiftError("That product is not in use.", 400)


def _lock(sale: Sale) -> None:
    sale_items._lock(sale)  # the order first, then the sale: the order shipping takes them


def open_of(sale: Sale) -> list[SaleGift]:
    return list(
        db.session.scalars(
            select(SaleGift)
            .where(SaleGift.sale_id == sale.id, SaleGift.closed_at.is_(None))
            .order_by(SaleGift.id)
        )
    )


def _take_out(row: SaleGift, *, actor: Actor, why: str) -> None:
    for step in (inventory.reserve, inventory.commit):
        step(
            row.sku_id,
            row.quantity,
            source_type=SOURCE,
            source_id=str(row.id),
            actor=actor,
            reason=why,
        )


def _put_back(row: SaleGift, *, actor: Actor, why: str, closed_why: str, user_id: int | None):
    """The row's unit goes back on the shelf (once: the restock has the row's own key) and the
    row closes."""
    inventory.move(
        row.sku_id,
        MovementKind.restock,
        row.quantity,
        source_type=SOURCE,
        source_id=str(row.id),
        actor=actor,
        reason=why,
    )
    row.closed_at = datetime.now(UTC)
    row.closed_by_id = user_id
    row.closed_why = closed_why
    db.session.flush()


def _new(
    sale: Sale, sku: Sku, *, actor: Actor, user_id: int | None, request_id: str | None, why: str
) -> SaleGift:
    row = SaleGift(
        organization_id=sale.organization_id,
        sale_id=sale.id,
        sku_id=sku.id,
        quantity=1,
        request_id=request_id,
        created_by_id=user_id,
    )
    db.session.add(row)
    try:
        with db.session.begin_nested():
            db.session.flush()
    except IntegrityError:
        # The same request id on another request that won the race: its row is the answer.
        raise GiftError("That request was already used for another gift.") from None
    _take_out(row, actor=actor, why=why)
    return row


def _clean_request_id(request_id) -> str | None:
    if request_id is None or request_id == "":
        return None
    if not isinstance(request_id, str) or len(request_id) > REQUEST_ID_MAX:
        raise GiftError("That request id is not valid.", 400)
    return request_id


def add(
    sale: Sale,
    sku: Sku,
    *,
    actor: Actor,
    user_id: int | None = None,
    request_id: str | None = None,
) -> dict:
    """Give the sale's buyer one unit of a product as a gift. A retry with the same request id
    finds the gift it made and moves nothing (`replayed`)."""
    request_id = _clean_request_id(request_id)
    _lock(sale)
    _giftable(sale)
    _usable(sale, sku)
    if request_id is not None:
        same = db.session.scalar(
            select(SaleGift).where(
                SaleGift.organization_id == sale.organization_id,
                SaleGift.request_id == request_id,
            )
        )
        if same is not None:
            if same.sale_id != sale.id or same.sku_id != sku.id:
                raise GiftError("That request was already used for another gift.")
            return {"giftId": same.id, "skuId": same.sku_id, "picked": False, "replayed": True}
    if len(open_of(sale)) >= MAX_PER_SALE:
        raise GiftError(f"A sale holds at most {MAX_PER_SALE} gifts.", 400)
    row = _new(sale, sku, actor=actor, user_id=user_id, request_id=request_id, why="gift given")
    picked = in_the_box(sale)
    if picked:
        sale.flagged = True
    return {"giftId": row.id, "skuId": sku.id, "picked": picked, "replayed": False}


def _row(sale: Sale, gift_id: int) -> SaleGift:
    row = db.session.get(SaleGift, gift_id)
    if row is None or row.sale_id != sale.id or row.organization_id != sale.organization_id:
        raise GiftError("That gift is not on this sale.", 404)
    return row


def remove(sale: Sale, gift_id: int, *, actor: Actor, user_id: int | None = None) -> dict:
    """Take a gift off: its unit goes back on the shelf, once. Taking off one already taken off
    moves nothing."""
    _lock(sale)
    row = _row(sale, gift_id)
    if row.closed_at is not None:
        if row.closed_why == REMOVED:
            return {"changed": False, "skuId": row.sku_id, "picked": False}
        raise GiftError("That gift is not on this sale any more.", 404)
    _giftable(sale, adding=False, row=row)
    picked = boxed(sale, row)
    _put_back(row, actor=actor, why="gift removed", closed_why=REMOVED, user_id=user_id)
    if picked:
        sale.flagged = True
    return {"changed": True, "skuId": row.sku_id, "picked": picked}


def change(sale: Sale, gift_id: int, sku: Sku, *, actor: Actor, user_id: int | None = None) -> dict:
    """Give a different product as that gift: the old unit goes back, a new one leaves, each
    under the key of its own row."""
    _lock(sale)
    row = _row(sale, gift_id)
    if row.closed_at is not None:
        raise GiftError("That gift is not on this sale any more.", 404)
    _giftable(sale, adding=False, row=row)
    _usable(sale, sku)
    if row.sku_id == sku.id:
        return {
            "changed": False,
            "giftId": row.id,
            "from": sku.id,
            "to": sku.id,
            "picked": False,
        }
    before = row.sku_id
    _put_back(row, actor=actor, why="gift changed", closed_why=CHANGED, user_id=user_id)
    new = _new(sale, sku, actor=actor, user_id=user_id, request_id=None, why="gift changed")
    new.held_since = row.held_since  # a held gift stays held under its new product
    new.held_in_box = row.held_in_box
    picked = boxed(sale, row)
    if picked:
        sale.flagged = True
    return {"changed": True, "giftId": new.id, "from": before, "to": sku.id, "picked": picked}


def close_for_sale(
    sale: Sale, new_status: SaleStatus, *, actor: Actor, reason: str | None
) -> list[SaleGift]:
    """The win is closing (`pipeline.set_sale_status`, with the sale locked).

    A DECLINE keeps the gifts held: their rows stay open and their units stay out, stamped
    with when the card was declined (`held_since`), whether or not picking began. Paid after
    all, they simply stand again (`release_hold`); paid as another sale they move to it
    (`move_held`); nobody paid in 30 days, `sweep_held` gives them back.

    A CANCEL closes them: before picking began each unit goes back on the shelf; once the
    order is being picked or packed the unit may be in the box, so it stays out and the row
    closes "after picking". Returns the gifts left in the box, for the "take it out of the
    package" note."""
    rows = open_of(sale) if sale.id is not None else []
    if not rows:
        return []
    if new_status is SaleStatus.payment_failed:
        now = datetime.now(UTC)
        here = in_the_box(sale)
        for row in rows:
            if row.held_since is None:
                row.held_since = now
                row.held_in_box = here
        db.session.flush()
        return []
    left = [r for r in rows if boxed(sale, r)]
    for row in rows:
        in_box = row in left
        row.held_since = None
        row.held_in_box = None
        if in_box:
            row.closed_at = datetime.now(UTC)
            row.closed_why = IN_THE_BOX
        else:
            _put_back(
                row,
                actor=actor,
                why=reason or "sale closed",
                closed_why=SALE_CLOSED,
                user_id=None,
            )
    db.session.flush()
    return left


def release_hold(sale: Sale) -> None:
    """The declined win stands again (paid after all, or waiting for its product again): its
    gifts were never given back, so nothing moves; only the decline clock stops. Each row
    keeps its own ledger key, so nothing is reserved or committed a second time."""
    if sale.id is None:
        return
    db.session.execute(
        update(SaleGift)
        .where(
            SaleGift.sale_id == sale.id,
            SaleGift.closed_at.is_(None),
            SaleGift.held_since.is_not(None),
        )
        .values(held_since=None, held_in_box=None)
    )


def release(sale: Sale, *, actor: Actor, why: str) -> list[SaleGift]:
    """Let go of every open gift of a sale about to disappear (its recording's laptop data is
    deleted), ignoring the decline hold: a gift row must never be cascaded away with its unit
    still out of stock. Each unit goes back on the shelf once (the row's own restock key),
    unless the order is being picked, packed or shipped: then the unit may be in the box, the
    row closes "in the box" and a "take it out of the package" note says so. Returns the
    gifts left in the box."""
    rows = open_of(sale) if sale.id is not None else []
    if not rows:
        return []
    left = [r for r in rows if boxed(sale, r)]
    for row in rows:
        in_box = row in left
        row.held_since = None
        row.held_in_box = None
        if in_box:
            row.closed_at = datetime.now(UTC)
            row.closed_why = IN_THE_BOX
        else:
            _put_back(row, actor=actor, why=why, closed_why=SALE_CLOSED, user_id=None)
    db.session.flush()
    if left:
        from . import pipeline

        item = pipeline.open_review(
            sale.organization_id,
            "closed_after_picking",
            f"{sale.buyer_username}'s sale was deleted with its recording, but its order was "
            "already being picked or packed." + note(left),
            show_id=sale.show_id,
            sale_id=sale.id,
            proposal={GIFTS_ONLY: True},
        )
        if _name(left[0].sku) not in (item.summary or ""):
            item.summary = (item.summary or "") + note(left)  # an open note was deduped
    return left


def move_held(declined: Sale, paid: Sale) -> int:
    """The declined win was paid as a DIFFERENT sale (a payment recorded again, or a retry the
    buyer paid): its held gifts go with the payment. Only `sale_id` changes, never stock: the
    row's id is its ledger key, so nothing is reserved or committed again. Called where the
    pairing is written (`pipeline.settle_recorded_again`, `whatnot/orders._answer_paid_retries`),
    never on a read. Returns how many gifts moved."""
    if (
        declined.id is None
        or paid.id is None
        or declined.id == paid.id
        or declined.organization_id != paid.organization_id
        or declined.status is not SaleStatus.payment_failed
        or paid.status not in (SaleStatus.detected, SaleStatus.reserved, SaleStatus.paid)
        # The paying sale's box already left: the gifts would sit open on a parcel that went
        # without them, where nothing gives them back. They stay held on the declined sale,
        # and the 30-day sweep returns them.
        or (paid.order is not None and paid.order.status.value == "shipped")
    ):
        return 0
    rows = list(
        db.session.scalars(
            select(SaleGift)
            .where(SaleGift.sale_id == declined.id, SaleGift.closed_at.is_(None))
            .order_by(SaleGift.id)
            .with_for_update()
        )
    )
    if not rows:
        return 0
    for row in rows:
        row.sale_id = paid.id
        row.held_since = None
        row.held_in_box = None
    db.session.flush()
    audit.record(
        declined.organization_id,
        "sale.gifts_moved",
        actor_type="system",
        actor_label="payment recorded",
        target_type="sale",
        target_id=paid.id,
        details={
            "buyer": paid.buyer_username,
            "count": len(rows),
            "products": sorted({_name(r.sku) for r in rows}),
        },
    )
    return len(rows)


def sweep_held(now: datetime | None = None, *, limit: int = 200) -> int:
    """Housekeeping (the worker): a gift held for a declined card whose sale is STILL declined
    after `HELD_DAYS` goes back on the shelf, once (the row's own restock key). If the order
    was being picked or packed the unit may be in the box: the row closes "after picking" and a
    "take it out of the package" note says so instead. Each gift is looked at again under the
    gift code's own lock order (order, then sale, then the row), skipping whatever someone else
    holds, so a sale paid at that moment keeps its gifts. Returns how many were released."""
    cutoff = (now or datetime.now(UTC)) - timedelta(days=HELD_DAYS)
    due = db.session.execute(
        select(SaleGift.id, SaleGift.sale_id, Sale.order_id)
        .join(Sale, Sale.id == SaleGift.sale_id)
        .where(
            SaleGift.closed_at.is_(None),
            SaleGift.held_since < cutoff,
            Sale.status == SaleStatus.payment_failed,
        )
        .order_by(SaleGift.id)
        .limit(limit)
    ).all()
    db.session.rollback()  # the read above holds nothing: each gift is its own transaction
    released = 0
    for gift_id, sale_id, order_id in due:
        try:
            if _release_one(gift_id, sale_id, order_id, cutoff):
                released += 1
            db.session.commit()
        except Exception:
            db.session.rollback()
            log.exception("could not give back held gift %s", gift_id)
    return released


def _release_one(gift_id: int, sale_id: int, order_id: int | None, cutoff: datetime) -> bool:
    if order_id is not None:
        got = db.session.scalar(
            select(Order.id).where(Order.id == order_id).with_for_update(skip_locked=True)
        )
        if got is None:
            return False  # someone has the order: next sweep
    sale = db.session.execute(
        select(Sale)
        .where(Sale.id == sale_id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if sale is None or sale.status is not SaleStatus.payment_failed:
        return False  # paid after all (or cancelled) meanwhile: it keeps (or already lost) them
    row = db.session.execute(
        select(SaleGift)
        .where(SaleGift.id == gift_id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if (
        row is None
        or row.closed_at is not None
        or row.sale_id != sale.id
        or row.held_since is None
        or row.held_since >= cutoff
    ):
        return False
    if sale.order is not None:
        db.session.refresh(sale.order)
    in_box = boxed(sale, row)
    product = _name(row.sku)
    if in_box:
        from . import pipeline

        row.closed_at = datetime.now(UTC)
        row.closed_why = IN_THE_BOX
        sale.flagged = True
        state = sale.order.status.value if sale.order is not None else "picked"
        what = {"picking": "being picked"}.get(state, state)
        item = pipeline.open_review(
            sale.organization_id,
            "closed_after_picking",
            f"{sale.buyer_username}'s sale was declined and nobody paid in {HELD_DAYS} days, "
            f"but its order was already {what}." + note([row]),
            show_id=sale.show_id,
            sale_id=sale.id,
            proposal={GIFTS_ONLY: True},
        )
        if product not in (item.summary or ""):
            # The decline's own note was open already (deduped): add the gift to it.
            item.summary = (item.summary or "") + note([row])
    else:
        _put_back(row, actor=SWEEPER, why=HELD_EXPIRED, closed_why=HELD_EXPIRED, user_id=None)
    audit.record(
        sale.organization_id,
        "sale.gift_released",
        actor_type="system",
        actor_label=SWEEPER.label,
        target_type="sale",
        target_id=sale.id,
        details={"buyer": sale.buyer_username, "product": product, "boxed": in_box},
    )
    return True


def _name(sku: Sku) -> str:
    product, variant = sku.product.name.strip(), (sku.name or "").strip()
    if variant and variant.lower() not in (product.lower(), "default"):
        return f"{product} - {variant}"
    return product


def left_in_box(sale_ids) -> dict[int, list[str]]:
    """sale id → names of the gifts that stayed out when the sale closed after picking (one
    query), for the slip's "take it out" row."""
    ids = list(sale_ids)
    if not ids:
        return {}
    out: dict[int, list[str]] = {}
    for gift in db.session.scalars(
        select(SaleGift)
        .where(SaleGift.sale_id.in_(ids), SaleGift.closed_why == IN_THE_BOX)
        .order_by(SaleGift.id)
    ):
        out.setdefault(gift.sale_id, []).append(_name(gift.sku))
    return out


def note(rows: list[SaleGift]) -> str:
    """The "take it out of the package" words for gifts left in the box ("" for none)."""
    if not rows:
        return ""
    names = ", ".join(sorted({_name(r.sku) for r in rows}))
    if len(rows) == 1:
        return (
            f" Its gift, {names}, is in the package too: take it out and count it back "
            "in Inventory if it is not going out."
        )
    return (
        f" Its gifts, {names}, are in the package too: take them out and count them back "
        "in Inventory if they are not going out."
    )


def count_open(sale_ids) -> dict[int, int]:
    ids = list(sale_ids)
    if not ids:
        return {}
    return dict(
        db.session.execute(
            select(SaleGift.sale_id, func.count())
            .where(SaleGift.sale_id.in_(ids), SaleGift.closed_at.is_(None))
            .group_by(SaleGift.sale_id)
        ).all()
    )
