"""ChatMessage → ParsedEvent → Sale (+ inventory reserve) → ReviewItem when a person must decide.

Idempotent by construction: one event per message, one sale per event, one
reserve per sale. Running process_show twice changes nothing. Re-parsing
re-evaluates only messages whose event led nowhere (chatter / claims /
unresolved listings); sales that exist are never rewritten by rules.
"""

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import aliased, selectinload

from ..db import db
from ..models import (
    ChatMessage,
    EventKind,
    MovementKind,
    ParsedEvent,
    ReviewItem,
    ReviewStatus,
    Sale,
    SaleStatus,
    Show,
    Sku,
)
from . import catalog, hosts, inventory, refunds, rules, sale_gifts
from .inventory import Actor
from .jobs import enqueue, handler, inline

log = logging.getLogger(__name__)
RULE_ACTOR = Actor("rule", None, "rules")
# Whatnot charges the winner's card when the auction ends; a decline arrives as its own line.
AUTOPAY_ACTOR = Actor("rule", None, "whatnot autopay")
AUTOPAY_REASON = "paid at the win (Whatnot charges the winner automatically)"
OPEN = (SaleStatus.detected, SaleStatus.reserved)
# What a cancel or payment-declined line may close: a sale still in the shop. Paid sales count,
# because every win is paid at once; a decline turns that payment back.
CLOSABLE = OPEN + (SaleStatus.paid,)
# The ledger's source type for a sale's second payment (a declined card that went through
# after all): its own source keeps the reserve / commit / restock of each round idempotent.
REPAID = "sale_repaid"
DEAD_END = (EventKind.chatter, EventKind.claim, EventKind.listing)
# The same player win seen in another show this close in time is a second laptop or a
# restarted recording of one auction, not a second sale.
PLAYER_DUPLICATE_WINDOW = timedelta(minutes=10)
# A chat line about a win this long before the player recorded it is probably the same win.
CHAT_DUPLICATE_WINDOW = timedelta(minutes=3)
# Two laptops can read one win's title differently (the next lot's title is already up on
# one of them): the same buyer at the same price this close in another show is that win.
PLAYER_NEAR_WINDOW = timedelta(minutes=2)
# The extension records a chat row again when Whatnot re-renders it (a new DOM node, a new
# id): the identical sale line this close is that copy, not a second sale.
CHAT_LINE_DUPLICATE_WINDOW = timedelta(minutes=10)


def money(cents: int | None) -> str:
    return "$?" if cents is None else f"${cents // 100}.{cents % 100:02d}"


@dataclass
class Stats:
    parsed: int = 0
    sales: int = 0
    reviews: int = 0
    # Win lines held back as "is this a separate sale?": Whatnot's orders may answer them
    # (`whatnot/orders._answer_duplicates`), so the job asks for an apply.
    held: int = 0


# ---------- review helpers ----------


def open_review(
    org_id: int,
    reason: str,
    summary: str,
    *,
    show_id: int | None = None,
    message_id: int | None = None,
    event_id: int | None = None,
    sale_id: int | None = None,
    proposal: dict | None = None,
    source: str = "rule",
    dedupe: bool = True,
) -> ReviewItem:
    """One open item per (reason, message/sale); re-processing does not pile up duplicates.

    An item with neither a message nor a sale would match *every* such open item of the
    reason ("sale_id IS NULL"), so callers that key on something else (reconcile: buyer +
    item) pass dedupe=False and check for duplicates themselves."""
    if not dedupe and not message_id and not sale_id:
        return _new_review(
            org_id, reason, summary, show_id, message_id, event_id, sale_id, proposal, source
        )
    q = select(ReviewItem).where(
        ReviewItem.organization_id == org_id,
        ReviewItem.reason == reason,
        ReviewItem.status == ReviewStatus.open,
    )
    q = (
        q.where(ReviewItem.message_id == message_id)
        if message_id
        else q.where(ReviewItem.sale_id == sale_id)
    )
    existing = db.session.scalar(q)
    if existing is not None:
        return existing
    return _new_review(
        org_id, reason, summary, show_id, message_id, event_id, sale_id, proposal, source
    )


def _new_review(org_id, reason, summary, show_id, message_id, event_id, sale_id, proposal, source):
    item = ReviewItem(
        organization_id=org_id,
        show_id=show_id,
        message_id=message_id,
        event_id=event_id,
        sale_id=sale_id,
        reason=reason,
        summary=summary,
        proposal=proposal,
        source=source,
    )
    db.session.add(item)
    db.session.flush()
    if reason in ("low_confidence", "unmatched_item"):
        from .supervisor import schedule_review

        schedule_review(item)
    return item


# ---------- item resolution ----------


def match_sku(org_id: int, item_text: str) -> Sku | None:
    """Exact alias/code first, then the longest alias contained in the text (word-bounded).

    A title that says the winner chooses ("CHOOSE ANY PRODUCT YOU WANT #73") names no
    product, whatever names were saved: the winner says which in chat."""
    if rules.is_choice_title(item_text):
        return None
    sku = catalog.resolve_alias(org_id, item_text)
    if sku is not None:
        return sku
    key = catalog.norm_alias(item_text)
    if not key:
        return None
    from ..models import ProductAlias

    # The longest alias contained in the text, word-bounded: decided in the database so a
    # miss does not load every alias of the shop. Ties: the alias first in alphabetical
    # order, as the old scan met them through the (shop, alias) index.
    padded = f" {key} "
    best = db.session.scalar(
        select(ProductAlias)
        .where(
            ProductAlias.organization_id == org_id,
            func.strpos(padded, func.concat(" ", ProductAlias.alias, " ")) > 0,
        )
        .order_by(func.length(ProductAlias.alias).desc(), ProductAlias.alias)
        .limit(1)
    )
    return best.sku if best is not None else None


# ---------- applying events ----------


def _rows(sale: Sale) -> list:
    """The sale's products, as its open rows (services/sale_items.py): one for almost every
    sale, more when a win holds several products. Stock is held row by row."""
    from . import sale_items

    return sale_items.rows(sale)


def _key(row) -> str:
    """The row's key in the stock ledger: the sale's own id for its first row, as always;
    "<sale id>:<row id>" for a row opened later."""
    from . import sale_items

    return sale_items.key(row)


def _reserve(sale: Sale) -> bool:
    """Hold stock for the sale. Never refused for lack of stock: an oversell leaves the
    SKU's `available` negative, and Inventory / the dashboard say how many to buy."""
    for row in _rows(sale):
        inventory.reserve(
            row.sku_id, row.quantity, source_type="sale", source_id=_key(row), actor=RULE_ACTOR
        )
    sale.status = SaleStatus.reserved
    sale.status_reason = None
    return True


def autopay(sale: Sale, *, at=None) -> Sale:
    """Whatnot charges the winner as the auction ends: a reserved sale is paid at once
    (stock committed). A decline that follows closes it again (set_sale_status)."""
    if sale.status is not SaleStatus.reserved:
        return sale
    set_sale_status(sale, SaleStatus.paid, reason=AUTOPAY_REASON, actor=AUTOPAY_ACTOR)
    sale.paid_at = sale.paid_at or at or datetime.now(UTC)
    return sale


def _won_at(ev: ParsedEvent):
    return ev.message.captured_at if ev.message is not None else None


def create_sale(show: Show, ev: ParsedEvent, *, sku: Sku | None) -> Sale:
    sale = Sale(
        organization_id=show.organization_id,
        show_id=show.id,
        event_id=ev.id,
        buyer_username=ev.buyer_username,
        sku=sku,
        item_text=ev.item_text,
        quantity=ev.quantity,
        price_cents=ev.price_cents
        if ev.price_cents is not None
        else (sku.price_cents if sku else None),
        auction_type=ev.auction_type,
        status=SaleStatus.detected,
    )
    db.session.add(sale)
    db.session.flush()
    from . import orders

    orders.attach(sale)
    if sku is None:
        sale.flagged = True
        sale.status_reason = "item not recognised"
        open_review(
            show.organization_id,
            "unmatched_item",
            f'{ev.buyer_username} bought "{ev.item_text or "(no item named)"}"'
            " — which product is that?",
            show_id=show.id,
            message_id=ev.message_id,
            event_id=ev.id,
            sale_id=sale.id,
        )
    else:
        _reserve(sale)
        autopay(sale, at=_won_at(ev))
    return sale


WHATNOT_ACTOR = Actor("whatnot", None, "Whatnot")
ORDER_PAID_REASON = "paid on Whatnot"


# A win line and Whatnot's order for the same win are seconds apart; half an hour allows
# for a laptop's clock and a line captured late. Further apart, they are different wins.
SAME_WIN_WINDOW = timedelta(minutes=30)


def _titles_match(a: str | None, b: str | None) -> bool:
    """Two listing titles for the same lot: equal once case, spacing and punctuation are
    set aside. An empty title matches nothing."""
    return same_listing(a, b) == 0


def _same_lot(a: str | None, b: str | None) -> bool:
    """`_titles_match`, or the same title once Whatnot's trailing lot number is set aside
    ("Red bundle" / "Red bundle #752"). Two different lot numbers are never the same lot."""
    return same_listing(a, b) in (0, 1)


def same_listing(a: str | None, b: str | None) -> int | None:
    """How surely two titles name the same lot: 0 the same text (case, spacing and
    punctuation aside), 1 the same once Whatnot's trailing lot number is set aside ("Red
    bundle" / "Red bundle #752"), 2 one contains the other. None: not the same lot, which
    always includes two different lot numbers ("… #7" and "… #8" are two wins)."""
    ka, kb = catalog.norm_alias(a or ""), catalog.norm_alias(b or "")
    if not ka or not kb:
        return None
    if ka == kb:
        return 0
    lot_a, lot_b = rules.lot_number(a or ""), rules.lot_number(b or "")
    if lot_a is not None and lot_b is not None and lot_a != lot_b:
        return None
    base_a = catalog.norm_alias(rules.item_title(a or ""))
    base_b = catalog.norm_alias(rules.item_title(b or ""))
    if base_a and base_a == base_b:
        return 1
    if base_a and base_b and (base_a in base_b or base_b in base_a):
        return 2
    return None


def paid_price(sale: Sale) -> int | None:
    """What the buyer paid, when the sale knows it: the price a win line or an order
    stated. A sale whose line named no price carries the product's list price instead,
    which says nothing about what was paid: None."""
    if sale.event is not None and sale.event.price_cents is None:
        return None
    return sale.price_cents


def won_when(sale: Sale):
    """When the lot was won: its win line's time, else when Whatnot says it was ordered."""
    if sale.event is not None and sale.event.message is not None:
        return sale.event.message.captured_at
    return sale.ordered_at


def prices_agree(
    price_a, price_b, discount_a: tuple[int, int] | None = None, discount_b=None
) -> bool:
    """Whether two stated prices of one win agree. Equal always does. Whatnot states an
    order's price AFTER the discount the buyer used, while the video player or a chat line
    read the price before it. A side that carries a discount (`discount_*`, the (least,
    most) the order took off one unit, see `unit_discount`; None for a line or an order
    with none) may be lower than the other by an amount inside that band: never higher
    (a discount cannot raise a price), never by an amount its discount does not explain,
    and a side with no discount never explains a gap."""
    if price_a == price_b:
        return True
    if discount_a is not None and discount_a[0] <= price_b - price_a <= discount_a[1]:
        return price_b > price_a
    return (
        discount_b is not None
        and discount_b[0] <= price_a - price_b <= discount_b[1]
        and (price_a > price_b)
    )


def same_win(
    title_a,
    price_a,
    at_a,
    title_b,
    price_b,
    at_b,
    *,
    window: timedelta = SAME_WIN_WINDOW,
    discount_a: tuple[int, int] | None = None,
    discount_b: tuple[int, int] | None = None,
) -> tuple | None:
    """Whether a sale and a win line / order are one and the same win, as a sort key (the
    smaller, the surer) or None. Same lot by title, the same price when both are known
    (`prices_agree`: an order's price is after its discount, so a gap its discount
    explains is no gap), and close in time when both times are known. Used both ways round
    (a win line meeting the sale an order made; an order meeting the sale a win line made),
    so the two paths cannot disagree and make two sales of one win. The key is (title
    rank, 1 when only a discount made the prices agree else 0, seconds apart): an exact
    price is surer than a discounted one."""
    rank = same_listing(title_a, title_b)
    if rank is None:
        return None
    discounted = 0
    if None not in (price_a, price_b) and price_a != price_b:
        if not prices_agree(price_a, price_b, discount_a, discount_b):
            return None
        discounted = 1
    apart = abs((at_a - at_b).total_seconds()) if None not in (at_a, at_b) else None
    if apart is not None and apart > window.total_seconds():
        return None
    return (rank, discounted, apart if apart is not None else window.total_seconds())


def _recordings_of_the_same_show(show: Show) -> list[int]:
    """This show and every other recording of the same Whatnot show."""
    if show.whatnot_show_id is None:
        return [show.id]
    return list(
        db.session.scalars(
            select(Show.id).where(
                Show.organization_id == show.organization_id,
                Show.whatnot_show_id == show.whatnot_show_id,
            )
        )
    ) or [show.id]


def auction_of(title: str | None) -> str | None:
    """The auction a listing title names within one show, or None. Whatnot numbers every
    lot it auctions ("$1 BEAUTY PULLS #520", "CHOOSE ANY PRODUCT YOU WANT #6"), and **an
    auction has one win** (Javier's rule, 2026-11-13): the same buyer on the same lot again
    is the same win, and a different buyer on it has taken the win. A title with no lot
    number names no auction: the same listing may be won many times in a show."""
    if not title or rules.lot_number(title) is None:
        return None
    return catalog.norm_alias(title) or None


def holders(show: Show, title: str | None, at: datetime | None) -> list[Sale]:
    """The sales that hold this auction now: standing and not shipped, in every recording
    of the show, won within `SAME_WIN_WINDOW` of `at`, oldest first. Empty for a title that
    names no auction.

    The window matters: lot numbers start again in every show, and one recording can run
    through two shows, so "#6" three hours ago is another auction. A sale whose win time is
    not known is left out for the same reason."""
    key = auction_of(title)
    if key is None or at is None:
        return []
    rows = db.session.scalars(
        select(Sale)
        .where(
            Sale.show_id.in_(_recordings_of_the_same_show(show)),
            Sale.status.in_(CLOSABLE),
            func.lower(Sale.item_text) == (title or "").lower(),
        )
        .order_by(Sale.id)
    ).all()
    return [
        s
        for s in rows
        if auction_of(s.item_text) == key
        and (won := won_when(s)) is not None
        and abs(won - at) <= SAME_WIN_WINDOW
    ]


TAKEN_OVER = "the auction went to another buyer"


def give_way(sale: Sale, *, winner: str, actor: Actor, where: str = "") -> Sale:
    """Another win of the same auction is this sale's end: a different buyer has the win
    now, or it is the same buyer's win recorded a second time. Cancelled like any sale
    (stock released or returned; picked already: a person takes it out). Only Whatnot's
    own orders decide this (`whatnot/orders._one_win`); the stream only asks."""
    same = sale.buyer_username.lower() == winner.lower()
    reason = (
        f"the same win, recorded twice{where}"
        if same
        else f"the auction was won by {winner}{where}"
    )
    set_sale_status(sale, SaleStatus.cancelled, reason=reason[:240], actor=actor)
    settle_lot_question(sale)
    return sale


# The review item for one lot that the banner showed won by two buyers.
LOT_WON_TWICE = "lot_won_twice"
# How a sale that gave way says so (`give_way`); Whatnot's later paid order for the buyer
# then records the win again instead of meeting a cancelled sale.
GAVE_WAY = ("the auction was won by ", "the same win, recorded twice")


def gave_way(sale: Sale) -> bool:
    return sale.status is SaleStatus.cancelled and (sale.status_reason or "").startswith(GAVE_WAY)


def ask_which_win(show: Show, earlier: Sale, later: Sale) -> list[ReviewItem]:
    """Whatnot's banner showed the same lot won by two buyers. An auction has one win, and
    the banner alone cannot say which stands: the lot may have been run again after a
    declined card (the later buyer has it), or the earlier win's banner may have reached
    the app late. A person is asked, on each of the two sales Whatnot has not confirmed, so
    neither buyer's order is picked meanwhile (`orders.in_doubt`). Left alone, Whatnot's
    orders settle it (`whatnot/orders._one_win`), and a paid order for a doubted sale
    answers its question."""
    asked = []
    for doubted, other in ((earlier, later), (later, earlier)):
        if doubted.external_order_id:
            continue  # Whatnot has this one's order: it is not the one in doubt
        asked.append(
            open_review(
                show.organization_id,
                LOT_WON_TWICE,
                f"{doubted.item_text} was won by {earlier.buyer_username} and then by "
                f"{later.buyer_username}. An auction has one winner: if "
                f"{other.buyer_username} has it, cancel {doubted.buyer_username}'s sale. Or "
                "leave it: Whatnot's orders settle it by themselves when they are applied.",
                show_id=doubted.show_id,
                sale_id=doubted.id,
            )
        )
    return asked


def settle_lot_question(closed: Sale) -> None:
    """One of the two sales of a lot that was asked about is closed: the question on the
    other one ("if the other buyer has it, cancel this sale") is answered."""
    if auction_of(closed.item_text) is None:
        return
    show = db.session.get(Show, closed.show_id)
    for item in db.session.scalars(
        select(ReviewItem)
        .join(Sale, ReviewItem.sale_id == Sale.id)
        .where(
            Sale.show_id.in_(_recordings_of_the_same_show(show)),
            Sale.id != closed.id,
            func.lower(Sale.item_text) == (closed.item_text or "").lower(),
            ReviewItem.status == ReviewStatus.open,
            ReviewItem.reason == LOT_WON_TWICE,
        )
    ):
        item.status = ReviewStatus.resolved
        item.resolution = {"by": "the other sale of the lot was closed"}
        item.resolved_at = datetime.now(UTC)


def answer_declines_of(show_ids: list[int], title: str | None, *, winner: str, at) -> None:
    """Whatnot says the auction went to `winner` and was paid: what was open about ANOTHER
    buyer's declined payment for that lot (won within `SAME_WIN_WINDOW` of `at`) is
    answered. Their sale stays declined; nobody has to chase it."""
    key = auction_of(title)
    if key is None or at is None:
        return
    for item, sale in db.session.execute(
        select(ReviewItem, Sale)
        .join(Sale, ReviewItem.sale_id == Sale.id)
        .where(
            Sale.show_id.in_(show_ids),
            Sale.status == SaleStatus.payment_failed,
            func.lower(Sale.buyer_username) != winner.lower(),
            func.lower(Sale.item_text) == (title or "").lower(),
            ReviewItem.status == ReviewStatus.open,
            ReviewItem.reason == "payment_declined",
        )
    ).all():
        won = won_when(sale)
        if won is None or abs(won - at) > SAME_WIN_WINDOW:
            continue
        item.status = ReviewStatus.resolved
        item.resolution = {"by": TAKEN_OVER}
        item.resolved_at = datetime.now(UTC)


def listed_sku(org_id: int, sku_id: int | None) -> Sku | None:
    """The product a Whatnot listing is linked to, if it is (still) one of this shop's."""
    if sku_id is None:
        return None
    sku = db.session.get(Sku, sku_id)
    return sku if sku is not None and sku.organization_id == org_id and sku.active else None


def name_from_listing(sale: Sale, sku_id: int | None, *, price_cents: int | None = None) -> bool:
    """A win nobody has named a product for, whose Whatnot order is for a listing linked
    to a product here: the listing names it. Done through the same decision a person
    makes in Review (assign_sku: reserve, paid at the win, the order follows), with
    Whatnot as the actor. False when there is nothing to do, no open decision to take,
    or a person settled it a moment ago.

    `price_cents` is what the order says was paid per item. A win whose line carried no
    price takes it, not the product's list price: Whatnot knows what it charged.

    Never a win whose title says the winner chooses ("CHOOSE ANY…", Javier's call,
    2026-11-19): a link of that listing names nothing, in either way of selling; the win
    waits in Review for the winner's pick."""
    if rules.is_choice_title(sale.item_text or ""):
        return False
    sku = listed_sku(sale.organization_id, sku_id)
    if sku is None or sale.sku_id is not None or sale.status is not SaleStatus.detected:
        return False
    item = db.session.scalar(
        select(ReviewItem)
        .where(
            ReviewItem.sale_id == sale.id,
            ReviewItem.status == ReviewStatus.open,
            ReviewItem.reason == "unmatched_item",
        )
        .order_by(ReviewItem.id)
        .limit(1)
    )
    if item is None:
        return False
    if sale.price_cents is None and price_cents is not None:
        sale.price_cents = price_cents
    try:
        resolve(item, "assign_sku", {"skuId": sku.id}, user=None, actor=WHATNOT_ACTOR)
    except ReviewError:
        return False  # a person decided this very item while the orders were being applied
    return True


def create_sale_from_order(
    show: Show,
    *,
    buyer: str,
    item_text: str,
    quantity: int,
    price_cents: int | None,
    external_order_id: str,
    ordered_at: datetime | None,
    settled: bool,
    sku_id: int | None = None,
    by_text: bool = True,
    won_at: datetime | None = None,
    named: Sku | None = None,
) -> Sale:
    """A sale the app learnt of from Whatnot's own order record, not from a chat line or
    the video player (nobody was recording, or the win was missed). Whatnot vouches that
    it was sold: the same path as a win (SKU match, reserve, paid at the win), or an
    unmatched_item review when the listing does not name a product the shop knows.

    The caller holds the buyer's lock (`_lock_buyer`) and has checked that no sale stands
    for this order already. `settled` says Whatnot has taken the payment; otherwise the
    sale is paid "at the win" like any other and a later decline closes it."""
    # A listing linked to a product names it; otherwise its text may, unless a person
    # said the listing is none of the shop's products (`by_text` False). Neither for a title
    # that says the winner chooses ("CHOOSE ANY…"): the winner's pick names it in Review.
    # `named`: the product a person already named for this very win (its declined sale,
    # recorded again: `whatnot/orders.RECORDED_AGAIN`); it stands over everything else.
    sku = named or (
        None
        if rules.is_choice_title(item_text or "")
        else listed_sku(show.organization_id, sku_id)
        or (match_sku(show.organization_id, item_text) if item_text and by_text else None)
    )
    sale = Sale(
        organization_id=show.organization_id,
        show_id=show.id,
        event_id=None,
        buyer_username=buyer,
        sku=sku,
        item_text=item_text[:240],
        quantity=quantity,
        price_cents=price_cents if price_cents is not None else (sku.price_cents if sku else None),
        auction_type=rules.auction_type(item_text or ""),
        status=SaleStatus.detected,
        external_order_id=external_order_id,
        # When the lot was won: for a card declined and then paid, the declined attempt's
        # time (`won_at`), not when the retry went through (`ordered_at`, kept for paid_at).
        ordered_at=won_at or ordered_at,
    )
    db.session.add(sale)
    db.session.flush()
    from . import orders

    orders.attach(sale)
    if sku is None:
        sale.flagged = True
        sale.status_reason = "item not recognised"
        open_review(
            show.organization_id,
            "unmatched_item",
            f'{buyer} bought "{item_text or "(no item named)"}" — which product is that?',
            show_id=show.id,
            sale_id=sale.id,
        )
        return sale
    _reserve(sale)
    if settled:
        set_sale_status(sale, SaleStatus.paid, reason=ORDER_PAID_REASON, actor=WHATNOT_ACTOR)
        sale.paid_at = sale.paid_at or ordered_at or datetime.now(UTC)
    else:
        autopay(sale, at=ordered_at)
    return sale


def order_discounts(org_id: int, order_ids: list[str | None]) -> dict[str, tuple[int, int]]:
    """Whatnot order id -> (what the order took off in discounts, how many items it has), for
    the orders that took something off: for matching a price Whatnot stated after it."""
    from ..models import WhatnotOrder, WhatnotOrderItem

    ids = {i for i in order_ids if i}
    if not ids:
        return {}
    lines = func.count(WhatnotOrderItem.id)
    return {
        whatnot_id: (int(cents), int(n))
        for whatnot_id, cents, n in db.session.execute(
            select(WhatnotOrder.whatnot_id, WhatnotOrder.discount_cents, lines)
            .outerjoin(WhatnotOrderItem, WhatnotOrderItem.order_id == WhatnotOrder.id)
            .where(
                WhatnotOrder.organization_id == org_id,
                WhatnotOrder.whatnot_id.in_(ids),
                WhatnotOrder.discount_cents > 0,
            )
            .group_by(WhatnotOrder.id)
        )
    }


def unit_discount(
    order_discount: int | None, quantity: int | None, lines: int | None = 1
) -> tuple[int, int] | None:
    """The (least, most) one unit of an order can have had taken off, or None when it took
    nothing off. An order of one item that took D off took it off that item: per unit D over
    its quantity, rounded down and up (the rounding Whatnot's own cents may carry). How
    Whatnot spreads a discount over an order of several items is not known, so there one
    item can have had anything from a cent up to all of it."""
    if not order_discount or order_discount <= 0:
        return None
    if lines is not None and lines > 1:
        return (1, int(order_discount))
    q = max(int(quantity or 1), 1)
    return (order_discount // q, -(-order_discount // q))


def priced_before_discount(sales: list[Sale], price_cents: int | None) -> list[Sale]:
    """The sales whose order's price is after a discount that explains `price_cents`, the price
    the video player showed for the win: a sale an order made carries what Whatnot charged
    ($23.70), the stream's banner (a second laptop's copy of the win, a declined card) shows
    the price before ($25.00). Only an order of ONE item says so, as in reconcile: with several
    its discount cannot be placed on one of them."""
    took = order_discounts(
        sales[0].organization_id if sales else 0, [s.external_order_id for s in sales]
    )
    out = []
    for sale in sales:
        off = took.get(sale.external_order_id or "")
        if off is None or off[1] != 1 or sale.price_cents is None or price_cents is None:
            continue
        if prices_agree(
            sale.price_cents, price_cents, discount_a=unit_discount(off[0], sale.quantity, 1)
        ):
            out.append(sale)
    return out


def claim_order_sale(show: Show, ev: ParsedEvent) -> Sale | None:
    """The win a chat or video-player line is about, when Whatnot's order for it already
    made the sale (create_sale_from_order): the same buyer and the same win (`same_win`:
    lot, price, and close in time), with no line tied to it yet. The line becomes that
    sale's evidence instead of a second sale. Looked for across the whole shop, not only
    this recording: one laptop can record through two shows, and the order's sale then
    lives in another show here. The surest match wins, then the oldest, so three wins of
    one listing claim three sales. The order's quantity stands (it is Whatnot's record).
    Caller holds the buyer's lock."""
    if not ev.buyer_username:
        return None
    at = _won_at(ev)
    same_show = set(_recordings_of_the_same_show(show))
    candidates = db.session.scalars(
        select(Sale)
        .where(
            Sale.organization_id == show.organization_id,
            *_same_account(show),
            Sale.event_id.is_(None),
            Sale.external_order_id.is_not(None),
            Sale.status.in_(OPEN + (SaleStatus.paid, SaleStatus.fulfilled)),
            func.lower(Sale.buyer_username) == ev.buyer_username.lower(),
        )
        .order_by(Sale.id)
        .with_for_update()
    ).all()
    # The order's price is after the discount the buyer used; the line read the full price.
    discounts = order_discounts(show.organization_id, [s.external_order_id for s in candidates])
    best: tuple | None = None
    for sale in candidates:
        if sale.ordered_at is None and sale.show_id not in same_show:
            continue  # nothing says when it was won: only this show's own
        took_off = discounts.get(sale.external_order_id)
        key = same_win(
            sale.item_text,
            sale.price_cents,
            sale.ordered_at,
            ev.item_text,
            ev.price_cents,
            at,
            discount_a=unit_discount(*took_off[:1], sale.quantity, took_off[1])
            if took_off
            else None,
        )
        if key is not None and (best is None or key < best[0]):
            best = (key, sale)
    if best is None:
        return None
    sale = best[1]
    sale.event_id = ev.id
    if sale.price_cents is None:
        sale.price_cents = ev.price_cents
    return sale


def close_sale(
    show: Show, ev: ParsedEvent, new_status: SaleStatus, *, flag_only: bool = False
) -> Sale | None:
    """A cancel / payment-failed line: close the buyer's matching sale (release or restock).

    `flag_only` is for a declined payment in a show where Whatnot's own order says whether
    the win was paid (`whatnot/orders.decides`): the sale is left standing and flagged for
    a person (`flag_decline`); the order closes it, or clears the flag."""
    q = select(Sale).where(Sale.show_id == show.id, Sale.status.in_(CLOSABLE))
    if ev.buyer_username:
        q = q.where(func.lower(Sale.buyer_username) == ev.buyer_username.lower())
    candidates = list(db.session.scalars(q.order_by(Sale.id.desc())))
    if ev.rule == "player_payment_declined":
        found = _declined_win(show, ev, quiet=flag_only)
        if found is None or isinstance(found, Sale):
            return found
        candidates = found
    if ev.item_text and len(candidates) > 1:
        sku = match_sku(show.organization_id, ev.item_text)
        narrowed = [
            s
            for s in candidates
            if (sku and s.sku_id == sku.id)
            or catalog.norm_alias(s.item_text) == catalog.norm_alias(ev.item_text)
        ]
        if narrowed:
            candidates = narrowed
    if not candidates:
        if flag_only:
            # Nothing recorded for the win: Whatnot's failed order is what gets flagged
            # (whatnot/orders.py), and a paid one records the sale.
            return None
        open_review(
            show.organization_id,
            "no_open_sale",
            f"{ev.kind.value.replace('_', ' ')} for {ev.buyer_username or 'someone'} "
            "but no open sale was found in this show",
            show_id=show.id,
            message_id=ev.message_id,
            event_id=ev.id,
        )
        return None
    if len(candidates) > 1:
        open_review(
            show.organization_id,
            "ambiguous_sale",
            f"{ev.kind.value.replace('_', ' ')} for {ev.buyer_username}: "
            f"which of their {len(candidates)} open sales?",
            show_id=show.id,
            message_id=ev.message_id,
            event_id=ev.id,
            proposal={
                "status": new_status.value,
                "candidates": [
                    {
                        "saleId": s.id,
                        "label": f"#{s.id} {s.quantity} × {s.item_text or (s.sku.code if s.sku else '?')}",  # noqa: E501
                    }
                    for s in candidates
                ],
            },
        )
        return None
    if flag_only:
        flag_decline(candidates[0], ev)
        return candidates[0]
    sale = set_sale_status(
        candidates[0], new_status, reason=f"chat line #{ev.message.seq}", actor=RULE_ACTOR
    )
    if new_status is SaleStatus.payment_failed:
        review_decline(sale, message_id=ev.message_id, event_id=ev.id)
    return sale


# Flags that say "the stream showed this win's card declined" while the sale still stands.
# Whatnot's paid order for the win clears them (whatnot/orders.apply).
DECLINE_SEEN = "decline_seen"
# The packer's note when a sale's product was changed after its order was being picked: the
# old unit may be in the box. It went back in stock at the change (services/sale_items.change),
# so the packer swaps it and puts it back on the shelf, without counting it in again. Also the
# note when a product was added to, or taken off, a sale that was being picked.
SWAPPED_AFTER_PICKING = "swapped_after_picking"


def flag_decline(sale: Sale, ev: ParsedEvent) -> ReviewItem:
    """The stream showed this win's card declined, in a show where Whatnot's order says
    whether it was paid. The sale stands; a person is told, and may close the sale
    themself; nothing of the buyer's order is picked meanwhile (`orders.card_in_doubt`).
    The order then settles it: paid clears the flag, failed closes the sale (and leaves its
    own "payment declined" item).

    Once per sale, ever: the Sold tab shows again what the player showed, and a flag a
    person answered, or that the paid order cleared, does not come back."""
    existing = db.session.scalar(
        select(ReviewItem)
        .where(ReviewItem.sale_id == sale.id, ReviewItem.reason == DECLINE_SEEN)
        .order_by(ReviewItem.id)
        .limit(1)
    )
    if existing is not None:
        return existing
    return open_review(
        sale.organization_id,
        DECLINE_SEEN,
        f"Whatnot showed {sale.buyer_username}'s card declined for {sale.quantity} × "
        f"{sale.item_text or (sale.sku.code if sale.sku else '?')} ({money(sale.price_cents)}). "
        "The sale stands until Whatnot's order says whether it was paid: if it was, this "
        "clears by itself; if not, the order closes the sale. Close it now only if you are "
        "sure they will not pay.",
        show_id=sale.show_id,
        message_id=ev.message_id,
        event_id=ev.id,
        sale_id=sale.id,
    )


def paid_on_whatnot(sales: list[Sale]) -> set[int]:
    """The ids of these sales whose own Whatnot order (`external_order_id`) Whatnot says is
    paid. Whatnot's word on its own order stands over anything the stream showed about it: a
    card declined at the win and paid a moment later is paid. A sale with no Whatnot order
    held here (none, or a payment file's id) is in none."""
    from ..models import WhatnotOrder
    from .whatnot.orders import PAYMENT

    ids = {s.external_order_id for s in sales if s.external_order_id}
    if not ids:
        return set()
    paid = set(
        db.session.scalars(
            select(WhatnotOrder.whatnot_id).where(
                WhatnotOrder.organization_id == sales[0].organization_id,
                WhatnotOrder.whatnot_id.in_(ids),
                WhatnotOrder.status.in_([k for k, v in PAYMENT.items() if v == "paid"]),
            )
        )
    )
    return {s.id for s in sales if s.external_order_id in paid}


def _declined_win(show: Show, ev: ParsedEvent, *, quiet: bool = False):
    """The win a decline read from Whatnot's own UI is about: the same buyer and the same lot
    (`_titles_match`: case, spacing and punctuation aside), at exactly that price, on that
    show day (another laptop's recording may hold it). Failing the price, a sale an order
    made at the price after its discount, won within `SAME_WIN_WINDOW` of the decline. Never
    a sale of another lot or at another price, and never one whose own Whatnot order Whatnot
    says is paid (`paid_on_whatnot`: found, and left standing). When every such sale is paid
    on Whatnot, there is nothing to do; when one is and another is not, a person picks
    (nothing closes or is flagged: the decline may be the paid win's card seen late). Returns
    the sale the decline is already settled for (declined already, or paid on Whatnot:
    nothing to do), None after opening a review, or the candidates to close.
    `quiet`: no review when no such sale exists (see `close_sale`'s `flag_only`)."""
    rows = [
        s
        for s in db.session.scalars(
            select(Sale)
            .join(Show, Sale.show_id == Show.id)
            .where(
                Sale.organization_id == show.organization_id,
                *_same_account(show),
                Show.show_date == show.show_date,
                func.lower(Sale.buyer_username) == ev.buyer_username.lower(),
                Sale.price_cents == ev.price_cents,
                Sale.status.in_(CLOSABLE + (SaleStatus.payment_failed,)),
            )
            .order_by(Sale.show_id != show.id, Sale.id)
        )
        if _same_lot(s.item_text, ev.item_text)
    ]
    if not rows:
        # A sale an order made carries the discounted price; the stream shows the full one.
        # The same lot, and won close to the decline: lot titles repeat through a show.
        at = _won_at(ev)
        rows = priced_before_discount(
            [
                s
                for s in db.session.scalars(
                    select(Sale)
                    .join(Show, Sale.show_id == Show.id)
                    .where(
                        Sale.organization_id == show.organization_id,
                        *_same_account(show),
                        Show.show_date == show.show_date,
                        func.lower(Sale.buyer_username) == ev.buyer_username.lower(),
                        Sale.external_order_id.is_not(None),
                        Sale.price_cents < ev.price_cents,
                        Sale.status.in_(CLOSABLE + (SaleStatus.payment_failed,)),
                    )
                    .order_by(Sale.show_id != show.id, Sale.id)
                )
                if _same_lot(s.item_text, ev.item_text)
                and at is not None
                and (won := won_when(s)) is not None
                and abs(won - at) <= SAME_WIN_WINDOW
            ],
            ev.price_cents,
        )
    settled = paid_on_whatnot(rows)
    open_ = [s for s in rows if s.status in CLOSABLE and s.id not in settled]
    done = [s for s in rows if s.status is SaleStatus.payment_failed]
    if not open_ and settled:
        # Whatnot says that win was paid: the decline is history (a retried card).
        return next(s for s in rows if s.id in settled)
    if open_ and settled:
        # The same lot at that price twice: one Whatnot says is paid, one it has not. The
        # decline may be the paid one's retried card seen late, or the other's: a person
        # picks. Nothing closes or is flagged meanwhile (as for several open candidates).
        open_review(
            show.organization_id,
            "ambiguous_sale",
            f"Whatnot showed {ev.buyer_username}'s payment declined for {ev.item_text} "
            f"({money(ev.price_cents)}), but they won that lot at that price more than once "
            "and Whatnot's own order says one of those wins is paid on Whatnot. Which one was "
            "declined, if any?",
            show_id=show.id,
            message_id=ev.message_id,
            event_id=ev.id,
            proposal={
                "status": SaleStatus.payment_failed.value,
                # Never a win Whatnot says is paid: its own order answers for it.
                "candidates": [
                    {"saleId": s.id, "label": f"#{s.id} {s.item_text} ({s.status.value})"}
                    for s in open_
                ],
            },
        )
        return None
    if done and not open_:
        return done[0]
    if open_ and not done:
        here = [s for s in open_ if s.show_id == show.id]
        return here or open_[:1]  # another laptop's copy of this win: close the one sale
    if quiet and not rows:
        return None
    summary = (
        f"Whatnot showed {ev.buyer_username}'s payment declined for {ev.item_text} "
        f"({money(ev.price_cents)}), but "
        + (
            "no sale of that lot at that price was found"
            if not rows
            else "one such sale is already declined and another is not — which one was it?"
        )
    )
    open_review(
        show.organization_id,
        "no_open_sale" if not rows else "ambiguous_sale",
        summary,
        show_id=show.id,
        message_id=ev.message_id,
        event_id=ev.id,
        proposal=None
        if not rows
        else {
            "status": SaleStatus.payment_failed.value,
            "candidates": [
                {"saleId": s.id, "label": f"#{s.id} {s.item_text} ({s.status.value})"}
                for s in open_
            ],
        },
    )
    return None


def review_decline(
    sale: Sale,
    *,
    message_id: int | None = None,
    event_id: int | None = None,
    by_itself: bool = False,
):
    """Whatnot gives a declined buyer until the end of the show to pay another way. The
    decline stands, and this item lets a person put the sale back if the payment went through.
    `by_itself`: Whatnot's orders are applied as they arrive, so a payment that goes through
    puts the sale back with nobody stepping in; the item is then for the person to know of
    the decline and to chase it."""
    back = sale.sku_id is not None and units_out(sale) == 0  # every product of it
    return open_review(
        sale.organization_id,
        "payment_declined",
        f"{sale.buyer_username}'s payment was declined for {sale.quantity} × "
        f"{sale.item_text or (sale.sku.code if sale.sku else '?')} ({money(sale.price_cents)}). "
        + ("The item is back in stock. " if back else "")
        + (
            "If they pay another way, the sale comes back by itself when Whatnot's order says so."
            if by_itself
            else "If they pay another way before the show ends, mark it paid."
        ),
        show_id=sale.show_id,
        message_id=message_id,
        event_id=event_id,
        sale_id=sale.id,
    )


def set_sale_status(
    sale: Sale, new_status: SaleStatus, *, reason: str | None, actor: Actor
) -> Sale:
    """The one place a sale changes state; moves inventory accordingly."""
    if sale.id is not None:
        # One change at a time per sale, decided on its committed state (a decline racing the
        # payment file or a person must not both act on a stale status).
        db.session.flush()
        db.session.refresh(sale, with_for_update=True)
    if sale.status == new_status:
        return sale
    if new_status in (SaleStatus.detected, SaleStatus.reserved):
        # Going backwards would need a fresh reservation; the ledger keys reserves by sale
        # id, so re-reserving would silently move nothing. Refuse rather than drift.
        raise ReviewError(
            f"sale {sale.id} is {sale.status.value}; it cannot be moved back to "
            f"{new_status.value}. Record a new sale instead.",
            409,
        )
    picked = None
    # A win with no product that may be in its buyer's box (settled with no product when
    # picking began): closed now, a person is told to take it out, as for a named item.
    unnamed_in_box = new_status in (
        SaleStatus.cancelled,
        SaleStatus.payment_failed,
    ) and _unnamed_in_box(sale)
    gifts_in_box: list = []
    if new_status in (SaleStatus.cancelled, SaleStatus.payment_failed):
        # Its gifts (services/sale_gifts.py) close with it: back on the shelf before picking
        # began, left in the box (and said so in the note below) once it did.
        gifts_in_box = sale_gifts.close_for_sale(sale, new_status, actor=actor, reason=reason)
        rows = _rows(sale) if sale.status in (SaleStatus.reserved, SaleStatus.paid) else []
        # Paid at the win and still on the shelf: the products not put back yet.
        on_shelf = (
            [r for r in rows if not _row_moved(r, MovementKind.restock, _row_round(r))]
            if sale.status is SaleStatus.paid and not _in_fulfilment(sale)
            else []
        )
        if sale.status is SaleStatus.reserved:
            for row in rows:
                inventory.release(
                    row.sku_id,
                    row.quantity,
                    source_type=_row_round(row),
                    source_id=_key(row),
                    actor=actor,
                    reason=reason,
                )
        elif on_shelf:
            for row in on_shelf:
                inventory.move(
                    row.sku_id,
                    MovementKind.restock,
                    row.quantity,
                    source_type=_row_round(row),
                    source_id=_key(row),
                    actor=actor,
                    reason=reason,
                )
        elif sale.status in (SaleStatus.paid, SaleStatus.fulfilled):
            # Picked, packed or shipped: whether it goes back on the shelf is a person's call.
            sale.flagged = True
            picked = sale.status
    elif new_status is SaleStatus.paid:
        if sale.status is SaleStatus.payment_failed:
            _repay(sale, actor=actor, reason=reason)
        elif sale.status is not SaleStatus.reserved:
            raise ReviewError(
                f"sale {sale.id} is {sale.status.value}; only a reserved sale, or a declined "
                "one with a product, can be marked paid",
                409,
            )
        else:
            for row in _rows(sale):
                inventory.commit(
                    row.sku_id,
                    row.quantity,
                    source_type="sale",
                    source_id=_key(row),
                    actor=actor,
                    reason=reason,
                )
    elif new_status is SaleStatus.fulfilled:
        if sale.status is not SaleStatus.paid:
            # Said in the shop's words (a 409 in Review, never a 500): no status codes.
            raise ReviewError(
                "Only a paid sale can be marked shipped, and this one is not paid here yet.",
                409,
            )
    if new_status is SaleStatus.paid:
        sale_gifts.release_hold(sale)  # paid after all: its held gifts stand again, unmoved
    sale.status = new_status
    sale.status_reason = reason
    if sale.order is not None:
        from . import orders

        orders.refresh(sale.order)
    for item in db.session.scalars(
        select(ReviewItem).where(
            ReviewItem.sale_id == sale.id, ReviewItem.status == ReviewStatus.open
        )
    ):
        if item.reason == SWAPPED_AFTER_PICKING:
            # A note about a unit that may be in a box: it stands until a person has dealt
            # with that unit, whatever happens to the sale.
            continue
        if new_status in (SaleStatus.cancelled, SaleStatus.payment_failed):
            if item.reason == "closed_after_picking":
                # Declined, then cancelled: the unit may still be in a box, and the note (and
                # the reprinted slip's marker) stands until a person has dealt with it.
                continue
            if item.reason == refunds.REASON and new_status is SaleStatus.payment_failed:
                # A declined win can be paid again, and Whatnot's refund still stands then:
                # only a person's "pack anyway" or "cancel it" (or the sale's cancel) closes it.
                continue
            item.status = ReviewStatus.dismissed
            item.resolution = {"by": "sale closed"}
        elif new_status is SaleStatus.paid and item.reason in (
            "payment_declined",
            "closed_after_picking",
        ):
            item.status = ReviewStatus.resolved
            item.resolution = {"by": "sale paid"}
    if picked is not None:
        stage = "shipped" if picked is SaleStatus.fulfilled else sale.order.status.value
        what = {"picking": "being picked"}.get(stage, stage)
        open_review(
            sale.organization_id,
            "closed_after_picking",
            f"{sale.buyer_username}'s {sale.quantity} × "
            f"{sale.item_text or (sale.sku.code if sale.sku else '?')} is "
            f"{new_status.value.replace('_', ' ')} but its order was already {what}. Take it "
            "out of the package and count it back in Inventory if it is not going out."
            + sale_gifts.note(gifts_in_box),
            show_id=sale.show_id,
            sale_id=sale.id,
        )
    elif unnamed_in_box:
        sale.flagged = True
        stage = sale.order.status.value
        what = {"picking": "being picked"}.get(stage, stage)
        open_review(
            sale.organization_id,
            "closed_after_picking",
            f"{sale.buyer_username}'s {sale.quantity} × {sale.item_text or 'win'} is "
            f"{new_status.value.replace('_', ' ')} but its order was already {what}. Take it "
            "out of the package if it is not going out. It is none of the shop's products: "
            "nothing goes back on the shelf." + sale_gifts.note(gifts_in_box),
            show_id=sale.show_id,
            sale_id=sale.id,
        )
    elif gifts_in_box:
        # Only a gift is in the box (the win itself was never picked, or has no product).
        sale.flagged = True
        stage = sale.order.status.value if sale.order is not None else "picking"
        what = {"picking": "being picked"}.get(stage, stage)
        open_review(
            sale.organization_id,
            "closed_after_picking",
            f"{sale.buyer_username}'s sale is {new_status.value.replace('_', ' ')} but its "
            f"order was already {what}." + sale_gifts.note(gifts_in_box),
            show_id=sale.show_id,
            sale_id=sale.id,
            # Only the gift is in the box: the win's own unit was never pulled and went back
            # on the shelf above. The reprinted slip names the gift alone.
            proposal={sale_gifts.GIFTS_ONLY: True},
        )
    return sale


def _unnamed_in_box(sale: Sale) -> bool:
    """A win with no product that may be in its buyer's box: still standing with none
    (`detected`), its order being picked, packed or shipped, and recorded before picking
    began. Such an order goes into fulfilment only once the win is settled with no product
    (`orders.settled_unnamed_sales`), so the packer may have put it in. Read before the
    sale closes: by then Whatnot's order no longer says it is paid. A win recorded after
    picking began never was in the box."""
    from .orders import FULFILLMENT

    order = sale.order
    if sale.status is not SaleStatus.detected or sale.sku_id is not None:
        return False
    if order is None or order.status not in FULFILLMENT:
        return False
    return order.picked_at is None or sale.created_at is None or sale.created_at <= order.picked_at


def await_product(sale: Sale) -> bool:
    """A win that was declined before anyone named its product, and paid after all: it
    waits for its product again, exactly as it did before the decline, with its "which
    product is that?" decision open again.

    `set_sale_status` refuses every step back, because a named sale's stock is keyed by the
    sale in the ledger and a second reservation would move nothing. A win with no product
    never held or released anything, so this one step back is safe; a declined sale WITH a
    product is paid again through `set_sale_status` (`_repay`) instead. False, having
    changed nothing, when the sale is no longer such a win (named or closed meanwhile) or
    its buyer's order has already shipped."""
    from .orders import OrderStatus

    db.session.flush()
    db.session.refresh(sale, with_for_update=True)
    if sale.status is not SaleStatus.payment_failed or sale.sku_id is not None:
        return False
    if sale.order is not None and sale.order.status is OrderStatus.shipped:
        return False  # the buyer's package left without it: a person decides (as `_repay`)
    sale_gifts.release_hold(sale)  # its held gifts stand again, unmoved
    sale.status = SaleStatus.detected
    sale.flagged = True
    sale.status_reason = "item not recognised"
    # Paid after all: the decline's note, and a "take it out of the package" note of a win
    # declined while its order was being picked, are settled, as when a named sale is paid.
    for item in db.session.scalars(
        select(ReviewItem).where(
            ReviewItem.sale_id == sale.id,
            ReviewItem.status == ReviewStatus.open,
            ReviewItem.reason.in_(("payment_declined", "closed_after_picking")),
        )
    ):
        item.status = ReviewStatus.resolved
        item.resolution = {"by": "sale paid"}
    open_review(
        sale.organization_id,
        "unmatched_item",
        f'{sale.buyer_username} bought "{sale.item_text or "(no item named)"}"'
        " — which product is that?",
        show_id=sale.show_id,
        message_id=sale.event.message_id if sale.event is not None else None,
        event_id=sale.event_id,
        sale_id=sale.id,
    )
    # After the question is open again: an ignored question of this win, from before its
    # decline, must not count as settled (`orders.settled_unnamed_sales`).
    refresh_order(sale)
    return True


def _in_fulfilment(sale: Sale) -> bool:
    """The sale's unit may already be in a box: its order is being picked or later, and the
    sale was won before picking started (a later win on the same order was never pulled)."""
    from .orders import FULFILLMENT

    order = sale.order
    if order is None or order.status not in FULFILLMENT:
        return False
    return order.picked_at is None or sale.paid_at is None or sale.paid_at <= order.picked_at


def _row_moved(row, kind: MovementKind, source_type: str) -> bool:
    from ..models import InventoryMovement

    return (
        db.session.scalar(
            select(InventoryMovement.id)
            .where(
                InventoryMovement.sku_id == row.sku_id,
                InventoryMovement.kind == kind,
                InventoryMovement.source_type == source_type,
                InventoryMovement.source_id == _key(row),
            )
            .limit(1)
        )
        is not None
    )


def _row_out(row) -> int:
    """How many of the row's units the ledger counts as gone from the shelf: committed by
    any payment round, minus what a decline, a cancel or a change of product put back."""
    from ..models import InventoryMovement

    got = db.session.execute(
        select(InventoryMovement.kind, func.sum(InventoryMovement.quantity))
        .where(
            InventoryMovement.sku_id == row.sku_id,
            InventoryMovement.source_type.in_(("sale", REPAID)),
            InventoryMovement.source_id == _key(row),
            InventoryMovement.kind.in_((MovementKind.commit, MovementKind.restock)),
        )
        .group_by(InventoryMovement.kind)
    ).all()
    n = {k: int(q or 0) for k, q in got}
    return n.get(MovementKind.commit, 0) - n.get(MovementKind.restock, 0)


def units_out(sale: Sale) -> int:
    """How many of the sale's units the ledger counts as gone from the shelf, over all its
    products."""
    if sale.sku_id is None:
        return 0
    return sum(_row_out(row) for row in _rows(sale))


def _repay(sale: Sale, *, actor: Actor, reason: str | None) -> None:
    """A declined buyer paid another way. Each product's unit leaves the shelf again only if
    the decline had put it back; one such round per product row (a ledger source holds each
    kind once). All or nothing: a product that cannot go round again stops the whole sale."""
    from .orders import OrderStatus

    if sale.sku_id is None:
        raise ReviewError(
            f"sale {sale.id} has no product yet; choose one in Review, then mark it paid", 409
        )
    if sale.order is not None and sale.order.status is OrderStatus.shipped:
        raise ReviewError(
            f"sale {sale.id}'s order already shipped without it; record a new sale to send "
            "it separately",
            409,
        )
    back = [row for row in _rows(sale) if _row_out(row) < row.quantity]
    if any(_row_moved(row, MovementKind.commit, REPAID) for row in back):
        raise ReviewError(
            f"sale {sale.id} was already paid again after a decline once; "
            "record a new sale instead",
            409,
        )
    for row in back:
        for kind in (MovementKind.reserve, MovementKind.commit):
            inventory.move(
                row.sku_id,
                kind,
                row.quantity,
                source_type=REPAID,
                source_id=_key(row),
                actor=actor,
                reason=reason,
            )
    if back:
        sale.paid_at = datetime.now(UTC)


def settle_recorded_again(declined: Sale, paid: Sale) -> None:
    """The declined sale's open questions about its payment are answered: Whatnot's paid
    order for the win was recorded as `paid` (`whatnot/orders._plan`, RECORDED_AGAIN). The
    declined sale's held gifts go with the payment (`sale_gifts.move_held`)."""
    sale_gifts.move_held(declined, paid)
    for item in db.session.scalars(
        select(ReviewItem).where(
            ReviewItem.sale_id == declined.id,
            ReviewItem.status == ReviewStatus.open,
            ReviewItem.reason.in_(("payment_declined", "unmatched_payment")),
        )
    ):
        item.status = ReviewStatus.resolved
        item.resolution = {"by": "paid on Whatnot", "saleId": paid.id}


def shipped_without(sale: Sale) -> bool:
    """The declined sale's buyer's order already left: paying it again here is a person's
    call (`_repay` refuses it), never a payment row's."""
    from .orders import OrderStatus

    return sale.order is not None and sale.order.status is OrderStatus.shipped


def may_record_again(sale: Sale) -> bool:
    """Whatnot's paid order may be recorded as a new sale for this declined one
    (`whatnot/orders.RECORDED_AGAIN`) only when the new sale is the same win in full and
    lands where nobody has started packing: one product (a second product of the win would
    not follow it, and stay on the shelf), and its buyer's order not being picked, packed
    or shipped (the new sale would join that order unseen). Anything else: a person."""
    from .orders import FULFILLMENT

    if len(_rows(sale)) != 1:
        return False
    return sale.order is None or sale.order.status not in FULFILLMENT


def needs_round(sale: Sale) -> bool:
    """Paying this declined sale again would move stock: one of its products is back on the
    shelf (`_repay` moves only those). A sale declined after picking began kept its units
    out, so paying it again moves nothing and needs no new ledger round."""
    return any(_row_out(row) < row.quantity for row in _rows(sale))


def _row_round(row) -> str:
    """The ledger source of the row's current payment: "sale", or REPAID once a declined
    payment went through after all."""
    return REPAID if _row_moved(row, MovementKind.commit, REPAID) else "sale"


def _round(sale: Sale) -> str:
    """REPAID once any product of the sale was paid again after a decline, else "sale"."""
    return REPAID if any(_row_round(row) == REPAID for row in _rows(sale)) else "sale"


# ---------- the pass over a show ----------


class ParseBusy(Exception):
    """Another transaction is parsing this show right now (the worker, a person's "Parse
    now", or a second worker while a deploy overlaps the old one)."""


# The class half of the (class, show id) advisory lock: the two-int key space never meets
# `_lock_buyer`'s single 64-bit keys.
PARSE_LOCK = 0x5061_7273  # "Pars"


def _lock_show(show_id: int, *, wait: bool = False) -> bool:
    """Take this show's parse lock for the transaction; without `wait`, only if it is free.
    Two parses of one show at once would both read the same unparsed lines; the second then
    waited for the first's whole transaction and died on uq_parsed_events_message (a 500 for
    "Parse now")."""
    if wait:
        db.session.execute(
            text("SELECT pg_advisory_xact_lock(:cls, :show)"), {"cls": PARSE_LOCK, "show": show_id}
        )
        return True
    return bool(
        db.session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:cls, :show)"),
            {"cls": PARSE_LOCK, "show": show_id},
        )
    )


def process_show(show_id: int, *, reparse: bool = False, host=None, wait: bool = False) -> Stats:
    """Parse the show's unparsed lines in the caller's transaction. When another transaction
    is parsing the same show: raises ParseBusy having changed nothing, or with `wait` waits
    for it to finish (inline jobs, which have no queue to come back through)."""
    show = db.session.get(Show, show_id)
    if show is None:
        raise ValueError(f"show {show_id} not found")
    if not _lock_show(show.id, wait=wait):
        raise ParseBusy(f"show {show_id} is being parsed")
    stats = Stats()
    host = host or hosts.of_org(show.organization)
    if reparse:
        dead = db.session.scalars(
            select(ParsedEvent).where(
                ParsedEvent.show_id == show.id, ParsedEvent.kind.in_(DEAD_END)
            )
        ).all()
        for ev in dead:
            db.session.delete(ev)
        db.session.flush()
    parsed_ids = select(ParsedEvent.message_id).where(ParsedEvent.show_id == show.id)
    messages = db.session.scalars(
        select(ChatMessage)
        .where(ChatMessage.show_id == show.id, ChatMessage.id.not_in(parsed_ids))
        .order_by(ChatMessage.seq)
    ).all()
    current_listing: str = ""
    decided: bool | None = None  # asked once, and only if a decline turns up

    def left_to_whatnot() -> bool:
        """Whether Whatnot's own order for a win says, with nobody applying it, that the
        payment failed. A decline read from the stream (the player, the Sold tab, a host's
        line) then closes nothing: half the cards declined at the win are paid a minute
        later, and the order is what knows. It is flagged for a person all the same."""
        nonlocal decided
        if decided is None:
            from .whatnot import orders as whatnot_orders

            decided = whatnot_orders.decides(show)
        return decided

    # Once the video player is recording wins for this show, a chat line about a win is at
    # best the same win again (the host typing "sold to X"): it waits for a person.
    has_player = (
        db.session.scalar(
            select(ChatMessage.id)
            .where(ChatMessage.show_id == show.id, ChatMessage.source == "player")
            .limit(1)
        )
        is not None
    )
    for m in messages:
        c = rules.classify(m.username, m.body, m.raw_text, host=host, source=m.source)
        ev = ParsedEvent(
            organization_id=show.organization_id,
            show_id=show.id,
            message_id=m.id,
            kind=c.kind,
            buyer_username=c.buyer,
            item_text=c.item,
            quantity=c.quantity,
            price_cents=c.price_cents,
            auction_type=c.auction_type,
            rule=c.rule,
            confidence=c.confidence,
            details=c.details or None,
        )
        db.session.add(ev)
        if c.kind in (EventKind.sale, EventKind.cancel, EventKind.payment_failed) or (
            c.rule.startswith("player_")
        ):
            # These branches read ev.id (or look the line up). Plain chatter, listings, gifts
            # and the like never do: their INSERTs wait for the next flush (autoflush at the
            # next query, or the count below) and go out in one batch, in the same order.
            db.session.flush()
        stats.parsed += 1
        if c.rule == "player_unreadable":
            open_review(
                show.organization_id,
                "player_unreadable",
                f'A win from the video player could not be read: "{(m.raw_text or "")[:200]}"',
                show_id=show.id,
                message_id=m.id,  # not the event: a reparse deletes chatter events
            )
            continue
        if c.rule == "player_decline_untied":
            _review_untied_decline(show, m, (c.details or {}).get("text", ""))
            continue
        if c.kind is EventKind.listing:
            # Only the host or the platform announces what is up next; a viewer typing
            # "Now selling - <expensive item>" must not decide what the next win was.
            if c.confidence >= 0.8:
                current_listing = c.item
        elif c.kind is EventKind.sale:
            from_player = m.source == "player"
            if not from_player and not ev.item_text and current_listing:
                ev.item_text = current_listing
                ev.auction_type = rules.auction_type(current_listing)
            if not from_player and has_player:
                open_review(
                    show.organization_id,
                    "possible_duplicate",
                    f'"{m.raw_text}" says {c.buyer} won, but this show\'s wins come from the '
                    "video player — record it only if it is a separate sale",
                    show_id=show.id,
                    message_id=m.id,
                    event_id=ev.id,
                )
                stats.reviews += 1
                stats.held += 1
                continue
            if c.confidence < 0.8:
                # A copy of a line a person already recorded must say so, or confirming
                # this "Not sure" item would sell the same win twice.
                if not from_player and (copy := _same_chat_line_near(show, m, ev)) is not None:
                    _review_chat_copy(show, m, ev, *copy)
                    stats.reviews += 1
                    stats.held += 1
                    continue
                if c.rule == "player_win_price_check":
                    summary = (
                        f"The video player says {c.buyer} won {ev.item_text} for "
                        f"{money(c.price_cents)}, more than $100,000 — check the price "
                        "before recording it"
                    )
                elif c.rule.endswith("_split"):
                    summary = (
                        f'"{m.raw_text}" reads like the platform\'s winner line for '
                        f"{c.buyer}, but the name arrived as the sender — confirm it is "
                        "the platform, not a viewer"
                    )
                else:
                    summary = (
                        f'"{m.raw_text}" looks like a sale but was not said by the '
                        "host or the platform"
                    )
                open_review(
                    show.organization_id,
                    "low_confidence",
                    summary,
                    show_id=show.id,
                    message_id=m.id,
                    event_id=ev.id,
                )
                stats.reviews += 1
                continue
            # Two parses (the worker and "Parse now", or two laptops' shows) must not both
            # miss each other's sale for the same buyer: one at a time per buyer.
            _lock_buyer(show.organization_id, c.buyer)
            if not from_player and (win := _player_win_near(show, c.buyer, m)) is not None:
                open_review(
                    show.organization_id,
                    "possible_duplicate",
                    f'"{m.raw_text}" says {c.buyer} won, but the video player already recorded '
                    f"{c.buyer} winning (sale #{win.id}) — record it only if it is a separate sale",
                    show_id=show.id,
                    message_id=m.id,
                    event_id=ev.id,
                )
                stats.reviews += 1
                stats.held += 1
                continue
            if not from_player and (copy := _same_chat_line_near(show, m, ev)) is not None:
                _review_chat_copy(show, m, ev, *copy)
                stats.reviews += 1
                stats.held += 1
                continue
            if from_player and (other := _same_win_elsewhere(show, ev, m)) is not None:
                read_as = (
                    ""
                    if (other.item_text or "").lower() == (ev.item_text or "").lower()
                    else f' (read there as "{other.item_text}")'
                )
                open_review(
                    show.organization_id,
                    "possible_duplicate",
                    f"{c.buyer} won {ev.item_text} for {money(c.price_cents)} — the same win "
                    f"is already sale #{other.id}{read_as} in another recording of this show "
                    "(a second laptop, or recording restarted); record it only if it is a "
                    "separate sale",
                    show_id=show.id,
                    message_id=m.id,
                    event_id=ev.id,
                )
                stats.reviews += 1
                stats.held += 1
                continue
            if claim_order_sale(show, ev) is not None:
                continue  # Whatnot's order already made this sale; the line is its evidence
            # One win per auction. Only Whatnot's own "won the auction" banner counts: a
            # typed line names a lot too loosely.
            held = holders(show, ev.item_text, m.captured_at) if c.rule == "player_win" else []
            if any(s.buyer_username.lower() == c.buyer.lower() for s in held):
                continue  # this buyer's win of the lot is already recorded
            sku = match_sku(show.organization_id, ev.item_text) if ev.item_text else None
            sale = create_sale(show, ev, sku=sku)
            stats.sales += 1
            if held:
                # Other buyers hold the lot. The banner cannot say which win stands, so
                # nothing is cancelled here: a person is asked, and Whatnot's order decides.
                # The question sits on every sale in doubt, so neither order is picked.
                for earlier in held:
                    ask_which_win(show, earlier, sale)
                stats.reviews += 1
            if from_player:
                _flag_chat_sale_for_the_same_win(show, sale, m)
        elif c.kind in (EventKind.cancel, EventKind.payment_failed):
            if c.confidence >= 0.8:
                declined = c.kind is EventKind.payment_failed
                close_sale(
                    show,
                    ev,
                    SaleStatus.payment_failed if declined else SaleStatus.cancelled,
                    flag_only=declined and left_to_whatnot(),
                )
    stats.reviews = (
        db.session.scalar(
            select(func.count())
            .select_from(ReviewItem)
            .where(ReviewItem.show_id == show.id, ReviewItem.status == ReviewStatus.open)
        )
        or 0
    )
    show.updated_at = func.now()
    if stats.parsed:
        from .supervisor import schedule_audit

        schedule_audit(show)
    return stats


# Untied declines open at once per show; more is noise (or someone typing variations).
MAX_UNTIED_REVIEWS = 10


def _review_untied_decline(show: Show, m: ChatMessage, text: str) -> None:
    """A decline the extension saw but could not tie to a win changes nothing: a person picks
    the sale. The sales whose buyer the text names come first as choices."""
    open_now = db.session.scalar(
        select(func.count())
        .select_from(ReviewItem)
        .where(
            ReviewItem.show_id == show.id,
            ReviewItem.reason == "decline_untied",
            ReviewItem.status == ReviewStatus.open,
        )
    )
    if (open_now or 0) >= MAX_UNTIED_REVIEWS:
        return
    words = {w.lstrip("@").lower() for w in text.split()}
    sales = list(
        db.session.scalars(
            select(Sale)
            .where(Sale.show_id == show.id, Sale.status.in_(CLOSABLE))
            .order_by(Sale.id.desc())
        )
    )
    named = [s for s in sales if s.buyer_username.lower() in words]
    choices = (named or sales)[:8]
    open_review(
        show.organization_id,
        "decline_untied",
        "Whatnot showed a declined payment the extension could not tie to a win: "
        f'"{text[:200]}" — pick the sale it is about, or ignore it',
        show_id=show.id,
        message_id=m.id,
        proposal={
            "status": SaleStatus.payment_failed.value,
            "candidates": [
                {
                    "saleId": s.id,
                    "label": f"#{s.id} {s.buyer_username}: {s.item_text or '?'} "
                    f"{money(s.price_cents)}",
                }
                for s in choices
            ],
        },
    )


def _lock_buyer(org_id: int, buyer: str) -> None:
    """Transaction-scoped lock on (shop, buyer) around the duplicate checks and the sale
    insert, so the check and the insert are one step (the atomic-gate rule)."""
    digest = hashlib.sha256(f"win:{org_id}:{(buyer or '').lower()}".encode()).digest()
    db.session.execute(
        text("SELECT pg_advisory_xact_lock(:k)"),
        {"k": int.from_bytes(digest[:8], "big", signed=True)},
    )


def _same_account(show: Show) -> list:
    """Keeps a shop-wide "same win" lookup on the Whatnot account `show` is on: a buyer may
    win on both of the shop's accounts the same evening (whatnot/accounts.py)."""
    from .whatnot import accounts

    return accounts.same_account(show, Sale.show_id)


def _player_sales_near(show: Show, buyer: str, at, window):
    """Sales made from a laptop line of this buyer close in time, in any show of the shop
    on the same Whatnot account as `show`."""
    return (
        select(Sale, ChatMessage)
        .join(ParsedEvent, Sale.event_id == ParsedEvent.id)
        .join(ChatMessage, ParsedEvent.message_id == ChatMessage.id)
        .where(
            Sale.organization_id == show.organization_id,
            *_same_account(show),
            Sale.status.in_(OPEN + (SaleStatus.paid, SaleStatus.fulfilled)),
            func.lower(Sale.buyer_username) == (buyer or "").lower(),
            ChatMessage.captured_at.between(at - window, at + window),
        )
    )


def _player_win_near(show: Show, buyer: str, m: ChatMessage) -> Sale | None:
    """A player-win sale for this buyer, in any show of the shop, close in time: a chat line
    in a recording without player rows (another laptop) is then the same win again."""
    q = _player_sales_near(show, buyer, m.captured_at, CHAT_DUPLICATE_WINDOW)
    q = q.where(ParsedEvent.rule == "player_win").order_by(Sale.id).limit(1)
    found = db.session.execute(q).first()
    return found[0] if found else None


def _same_win_elsewhere(show: Show, ev: ParsedEvent, m: ChatMessage) -> Sale | None:
    """A player-win sale in another show of the shop that is this win: two laptops (each
    laptop's show key is its own start time) or a restarted recording saw one auction.

    Same buyer, item and price within PLAYER_DUPLICATE_WINDOW; failing that, same buyer and
    price within PLAYER_NEAR_WINDOW whatever the item, because each laptop takes the title
    from its own first "won!" frame and one may already show the next lot's. The near match
    skips a sale this show already has its exact twin of (the other laptop missed a lot,
    and this is that second lot), and the same laptop's earlier recording (one laptop reads
    one display the same way; a restart never re-records the win on screen)."""
    twin = aliased(ParsedEvent)
    twin_line = aliased(ChatMessage)
    claimed = (
        select(twin.id)
        .join(twin_line, twin.message_id == twin_line.id)
        .where(
            twin.show_id == show.id,
            # Only a twin of that same auction: titles without a lot number repeat all show.
            twin_line.captured_at.between(
                ChatMessage.captured_at - PLAYER_DUPLICATE_WINDOW,
                ChatMessage.captured_at + PLAYER_DUPLICATE_WINDOW,
            ),
            twin.id != ev.id,
            twin.rule == "player_win",
            func.lower(twin.buyer_username) == func.lower(Sale.buyer_username),
            func.lower(twin.item_text) == func.lower(Sale.item_text),
            twin.price_cents == Sale.price_cents,
        )
        .exists()
    )
    near = [~claimed]
    account = _same_account(show)
    if m.device_id is not None:
        near.append(or_(ChatMessage.device_id.is_(None), ChatMessage.device_id != m.device_id))

    def find(window, *same, discounted=False):
        price = (
            (Sale.price_cents < ev.price_cents, Sale.external_order_id.is_not(None))
            if discounted
            else (Sale.price_cents == ev.price_cents,)
        )
        q = (
            select(Sale)
            .join(ParsedEvent, Sale.event_id == ParsedEvent.id)
            .join(ChatMessage, ParsedEvent.message_id == ChatMessage.id)
            .where(
                Sale.organization_id == show.organization_id,
                *account,
                Sale.show_id != show.id,
                ParsedEvent.rule == "player_win",
                func.lower(Sale.buyer_username) == ev.buyer_username.lower(),
                *price,
                ChatMessage.captured_at.between(m.captured_at - window, m.captured_at + window),
                *same,
            )
            .order_by(
                func.abs(func.extract("epoch", ChatMessage.captured_at - m.captured_at)), Sale.id
            )
        )
        if not discounted:
            return db.session.scalar(q.limit(1))
        # A sale an order made carries the discounted price; this laptop read the full one.
        got = priced_before_discount(list(db.session.scalars(q.limit(20))), ev.price_cents)
        return got[0] if got else None

    exact = find(
        PLAYER_DUPLICATE_WINDOW, func.lower(Sale.item_text) == (ev.item_text or "").lower()
    )
    if exact is None:
        exact = find(
            PLAYER_DUPLICATE_WINDOW,
            func.lower(Sale.item_text) == (ev.item_text or "").lower(),
            discounted=True,
        )
    return exact if exact is not None else find(PLAYER_NEAR_WINDOW, *near)


def _same_chat_line_near(show: Show, m: ChatMessage, ev: ParsedEvent):
    """(sale, its line's captured_at) for a sale made from the same chat line (sender and
    text, ignoring case) within CHAT_LINE_DUPLICATE_WINDOW, in this show or another
    laptop's: the extension recorded the line again (a re-render gives the row a new id).
    Any status counts, or a re-rendered sale line would bring a cancelled sale back.

    The same text names the same item and price. A line that names no item takes it from
    the listing on screen, which does not tell a copy from a second win: a re-rendered row
    comes back after newer rows, under the next listing. So a copy under another listing
    is still asked about, and the summary shows both items."""
    conds = [
        Sale.organization_id == show.organization_id,
        ChatMessage.id != m.id,
        ChatMessage.source == "chat",
        ChatMessage.username == m.username,
        func.lower(ChatMessage.raw_text) == (m.raw_text or "").lower(),
        ChatMessage.captured_at.between(
            m.captured_at - CHAT_LINE_DUPLICATE_WINDOW,
            m.captured_at + CHAT_LINE_DUPLICATE_WINDOW,
        ),
    ]
    row = db.session.execute(
        select(Sale, ChatMessage.captured_at)
        .join(ParsedEvent, Sale.event_id == ParsedEvent.id)
        .join(ChatMessage, ParsedEvent.message_id == ChatMessage.id)
        .where(*conds)
        .order_by(Sale.id)
        .limit(1)
    ).first()
    return tuple(row) if row else None


def _review_chat_copy(show: Show, m: ChatMessage, ev: ParsedEvent, prev: Sale, prev_at) -> None:
    """Ask about a chat line that reads like an earlier sale's line, showing both, so a
    person can tell a re-captured line from a second win by the same buyer."""
    secs = int(abs((m.captured_at - prev_at).total_seconds()))
    when = "earlier" if prev_at <= m.captured_at else "later"
    this = f"{ev.item_text or 'no item named'}, {money(ev.price_cents)}"
    that = f"{prev.item_text or 'no item named'}, {money(prev.price_cents)}"
    other_listing = (
        " It came under another listing."
        if ev.item_text and prev.item_text and ev.item_text.lower() != prev.item_text.lower()
        else ""
    )
    open_review(
        show.organization_id,
        "possible_duplicate",
        f'"{m.raw_text}" ({this}) reads the same as the line that made sale #{prev.id} '
        f"({that}, {prev.status.value}) {secs} s {when}: either a copy (the chat re-rendered, "
        f"or a second laptop) or a second win by the same buyer.{other_listing} Record it "
        "if it is a separate sale",
        show_id=show.id,
        message_id=m.id,
        event_id=ev.id,
    )


def _flag_chat_sale_for_the_same_win(show: Show, sale: Sale, m: ChatMessage) -> None:
    """A sale the rules made from a chat line close in time to this player win, in this show
    or another laptop's, is probably the same win: ask, never cancel."""
    q = _player_sales_near(show, sale.buyer_username, m.captured_at, CHAT_DUPLICATE_WINDOW)
    q = q.where(Sale.id != sale.id, ChatMessage.source == "chat", Sale.status.in_(CLOSABLE))
    for chat_sale, chat_line in db.session.execute(q).all():
        if chat_sale.show_id == show.id and chat_line.seq > m.seq:
            continue  # after the win in this show: that line was routed to Review already
        open_review(
            show.organization_id,
            "possible_duplicate",
            f"The video player recorded {sale.buyer_username} winning {sale.item_text} for "
            f"{money(sale.price_cents)} (sale #{sale.id}); this chat line made sale "
            f"#{chat_sale.id} too — cancel it if it is the same win",
            show_id=chat_sale.show_id,
            message_id=chat_line.id,
            sale_id=chat_sale.id,
        )


@handler("parse_show")
def _parse_show_job(payload: dict) -> None:
    show_id, reparse = int(payload["show_id"]), bool(payload.get("reparse"))
    try:
        # Inline (dev, e2e) there is no queue to come back through: wait for the holder.
        stats = process_show(show_id, reparse=reparse, wait=inline())
    except ParseBusy:
        # Someone else holds the show: come back shortly rather than spend an attempt. The
        # holder may not see lines committed after it started, so this run is still needed.
        db.session.rollback()
        show = db.session.get(Show, show_id)
        if show is not None:
            schedule_parse(show, reparse=reparse, delay_s=BUSY_RETRY_S)
        return
    ask_orders(show_id, stats)


def ask_orders(show_id: int, stats: Stats) -> None:
    """After a parse that held win lines back as "is this a separate sale?": queue the apply
    of the show's Whatnot orders, which may answer them (`whatnot/orders._answer_duplicates`).
    Without it, a line held back after the show's last order was applied waits for the next
    order: after the last win, the hour-later read. Only once the show is off the air, only
    in "auto" (`sync.queue_apply`), once per show however many parses ask (its dedupe key)."""
    if not stats.held:
        return
    show = db.session.get(Show, show_id)
    if show is None or show.whatnot_show_id is None:
        return
    from ..models import WhatnotShow
    from .whatnot import showend, sync

    ws = db.session.get(WhatnotShow, show.whatnot_show_id)
    # On air, every order Whatnot makes queues the apply already (`sync.queue_apply`): one
    # more per parse would only re-plan the whole show again and again.
    if ws is not None and not showend.on_air([ws]):
        sync.queue_apply(show.organization_id, [ws.whatnot_id])


BUSY_RETRY_S = 5


def schedule_parse(show: Show, *, reparse: bool = False, delay_s: int = 3):
    return enqueue(
        "parse_show",
        {"show_id": show.id, "reparse": reparse},
        org_id=show.organization_id,
        dedupe_key=f"parse_show:{show.id}" if not reparse else None,
        delay_s=delay_s,
    )


# ---------- review resolution ----------


class ReviewError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _id(value) -> int:
    """An id from a request body: a whole number, or a 400 (never a 500)."""
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise ReviewError("expected a numeric id")
    try:
        return int(value)
    except ValueError:
        raise ReviewError("expected a numeric id") from None


def _status(value) -> SaleStatus:
    try:
        return SaleStatus(value)
    except ValueError:
        raise ReviewError(f"unknown sale status {str(value)[:40]!r}") from None


def record_sale_from_event(item: ReviewItem) -> Sale:
    """Turn the sale-shaped line behind a review item into a real sale: the same
    create_sale() the rules use (SKU match, reserve, or an unmatched_item review).
    Idempotent: a line that already has a sale is refused, never duplicated, and so is one
    whose win Whatnot's orders already tie to a sale here (`_refuse_recording_twice`): one
    win, one sale. Every refusal comes before anything is written: the AI's caller swallows
    it without a rollback.

    Never `claim_order_sale` here: a held-back line is mostly a copy of a win that already
    has its line, and claiming it would hand it to ANOTHER win's order sale (its win time,
    so the chat its pick is read from, and, for a line with no price, its paid price)."""
    ev = db.session.get(ParsedEvent, item.event_id) if item.event_id else None
    show = db.session.get(Show, item.show_id) if item.show_id else None
    if ev is None or show is None or ev.kind is not EventKind.sale:
        raise ReviewError("this line is not a sale line; nothing to record")
    if not ev.buyer_username:
        raise ReviewError("the line names no buyer; nothing to record")
    # The buyer's order is looked up case-blind and made if missing: under the buyer's lock,
    # like the parser and the order sync, or two spellings could each make one.
    _lock_buyer(show.organization_id, ev.buyer_username)
    # Under the lock: a person and the AI recording the same line one after the other must
    # see each other's sale (the unique event id would otherwise fail the second with a 500).
    existing = db.session.scalar(select(Sale.id).where(Sale.event_id == ev.id))
    if existing is not None:
        raise ReviewError(f"this line is already sale #{existing}", 409)
    _refuse_recording_twice(show, ev)
    sku = match_sku(show.organization_id, ev.item_text) if ev.item_text else None
    return create_sale(show, ev, sku=sku)


def _refuse_recording_twice(show: Show, ev: ParsedEvent) -> None:
    """Refuse a line whose win Whatnot's orders already tie to a sale here
    (`whatnot/orders.recorded_already`): recording it would sell one win twice and hold its
    stock again. Only where Whatnot decides; in Compare only the person's word stands (no
    order would record a real second win by itself there).

    Whatnot's apply ties orders to sales under the show's parse lock, not the buyer's: it is
    held here too, or an apply in flight could tie this win a moment after the check found
    it untied. Never waited for: the buyer's lock is already held, and the parser and the
    apply take the show's lock first, then the buyer's. A busy show answers "try again"."""
    from .whatnot import orders as whatnot_orders

    if not whatnot_orders.decides(show):
        return
    if not _lock_show(show.id):
        raise ReviewError(
            "This show's chat or Whatnot's orders are being read right now. "
            "Try again in a few seconds.",
            409,
        )
    held = whatnot_orders.recorded_already(show, ev)
    if held:
        sales = " and ".join(f"sale #{i}" for i in held)
        raise ReviewError(
            f"Whatnot's order for this win is already recorded here as {sales}, so it was "
            "not recorded again. Choose Ignore. If it really was a second win, its own order "
            "on Whatnot will record it.",
            409,
        )


def must_name(sale: Sale | None) -> bool:
    """Whatnot says this win is paid and nobody has named its product yet
    (`orders.to_pick_sales`: never on a listing a person marked "Not one of ours", unless its
    title says the winner chooses). Its "which product is that?" item (reason
    unmatched_item) is the only way it gets named, so that item must stay open. A win read
    from chat alone, which Whatnot's order has not claimed (Compare only, not connected, or
    not applied yet), is not one: it may still be ignored."""
    from .orders import to_pick_ids

    return sale is not None and bool(to_pick_ids([sale.id]))


def refuse_ignoring(item: ReviewItem) -> None:
    """Raise when this item may not be ignored (`must_name`): a person's "Ignore" and an AI's
    "dismiss" suggestion alike."""
    if item.reason != "unmatched_item" or not must_name(item.sale):
        return
    # Paid on Whatnot, no product yet: this item is the only way anyone names it, so
    # ignoring it left the order open for good (nothing reopened it).
    _refuse_leaving_unnamed(item.sale)


REFUND_ANSWERS = "A refund Whatnot made is answered by a person: cancel the win, or pack it anyway."


def refuse_refund_answer(item: ReviewItem, action: str, body: dict, actor) -> None:
    """Only two answers close an `order_refunded` question, and only a person gives them:
    "Cancel this win" (set_status cancelled) or "Pack it anyway" (pack_anyway). Not "Ignore"
    (it would release the box without anyone saying why), not a product, not the AI."""
    if actor.type != "user":
        raise ReviewError(REFUND_ANSWERS, 403)
    if action == "pack_anyway" or (action == "set_status" and body.get("status") == "cancelled"):
        return
    raise ReviewError(REFUND_ANSWERS, 409)


def refuse_cancelling(sale: Sale | None) -> None:
    """Raise when a person's "set status: cancelled" in Review, or an AI's cancel suggestion
    applied by a person or by the AI (`supervisor.apply_proposal`), would cancel a win Whatnot
    says is paid and whose product is still to be named (`must_name`). Cancelling is not its
    way out any more than "Ignore" is: Whatnot has the buyer's money and the winner's pick
    waits. The ways out are naming the product, or marking the listing "Not one of ours".
    Whatnot's own cancel and a lot that went to another buyer (`give_way`) still close it:
    they do not come through here."""
    if must_name(sale):
        _refuse_leaving_unnamed(sale)


def whatnot_failed_order(sale: Sale | None, plans: dict | None = None) -> str | None:
    """The Whatnot order that says this declined sale's payment failed, or None. Javier's
    call (2026-11-20): Whatnot decides whether a win was paid, so neither a person ("They paid
    after all") nor a payment file restores a sale Whatnot's order says failed; Whatnot's
    paid order restores it (applying its orders).

    Whatnot's word is read two ways, and both count:
    - the orders tied to the sale: its own (`external_order_id`) and any whose items name it
      (`WhatnotOrderItem.sale_id`);
    - Whatnot's stored orders as applying them would match them to this sale
      (`whatnot.orders.compare`), so a failed order that was read but not applied yet (a
      shop that compares first) counts too: restored now, applying it would decline the
      sale again, and the paid order after that could no longer restore it.
    Any of them paid, or still taking payment, says nothing failed. `plans` caches the
    comparison per show for a caller asking about many sales (a payment file)."""
    from ..models import WhatnotOrder, WhatnotOrderItem
    from .whatnot import orders as whatnot_orders
    from .whatnot.orders import PAYMENT

    if sale is None or sale.status is not SaleStatus.payment_failed:
        return None
    tied = select(WhatnotOrderItem.order_id).where(
        WhatnotOrderItem.organization_id == sale.organization_id,
        WhatnotOrderItem.sale_id == sale.id,
    )
    mine = WhatnotOrder.id.in_(tied)
    if sale.external_order_id:
        mine = or_(mine, WhatnotOrder.whatnot_id == sale.external_order_id)
    said: list[tuple[str | None, str | None]] = [
        (whatnot_id, PAYMENT.get(status or ""))
        for whatnot_id, status in db.session.execute(
            select(WhatnotOrder.whatnot_id, WhatnotOrder.status)
            .where(WhatnotOrder.organization_id == sale.organization_id, mine)
            .order_by(WhatnotOrder.id)
        )
    ]
    plans = {} if plans is None else plans
    if sale.show_id not in plans:
        try:
            plans[sale.show_id] = whatnot_orders.compare(sale.show)["plan"]
        except whatnot_orders.OrdersError:
            plans[sale.show_id] = None  # nothing of Whatnot's to read for this show
    plan = plans[sale.show_id]
    if plan is not None:
        said += [(row.external_id, row.status) for row in plan.rows if row.sale_id == sale.id]
    if any(payment in ("paid", "pending") for _, payment in said):
        return None
    return next((order or "?" for order, payment in said if payment == "failed"), None)


def refuse_restoring(sale: Sale | None) -> None:
    """Raise when a person's "They paid after all" would restore a declined win Whatnot's
    order says failed (`whatnot_failed_order`). A win declined by the stream or by a
    payment file, with no failed Whatnot order for it, is still restored by hand.

    Nor a declined sale whose win the buyer paid in a later Whatnot order that already stands
    as its own sale here (`orders.paid_on_retry`): marking it paid would count the win twice."""
    from . import orders

    if sale is not None and sale.id in orders.paid_on_retry([sale]):
        raise ReviewError(
            "The buyer paid for this win in a later order on Whatnot, which is already its own "
            "sale here. Marking this one paid too would count the win twice.",
            409,
        )
    number = whatnot_failed_order(sale)
    if number is None:
        return
    raise ReviewError(
        f"Whatnot's order #{number} says this payment failed, so the sale stays declined "
        "here. If the buyer paid another way, Whatnot's order will say so, and applying "
        "Whatnot's orders then marks the sale paid.",
        409,
    )


def _refuse_leaving_unnamed(sale: Sale) -> None:
    message = (
        "This win is paid on Whatnot and still waiting for its product. Name the product "
        "the winner picked."
    )
    if not rules.is_choice_title(sale.item_text or ""):
        message += (
            " If its Whatnot listing is none of the shop's products, mark that listing \"Not "
            'one of ours" under Inventory, Whatnot listings.'
        )
    raise ReviewError(message, 409)


def _refuse_naming_what_left(sale: Sale) -> None:
    """Raise when the sale went out in its buyer's parcel with no product named
    (`orders.left_unnamed_ids`): naming it now, from any Review item or from its listing,
    would take a unit out of stock for one that already left. The count is fixed by hand
    in Inventory (Javier's call, 2026-11-21)."""
    from .orders import left_unnamed_ids

    if sale.id is not None and left_unnamed_ids([sale]):
        raise ReviewError(
            "This item already shipped with no product named. Fix the count in Inventory "
            "instead of naming it here.",
            409,
        )


def ask_for_product(sale: Sale) -> ReviewItem | None:
    """Open the sale's "which product is that?" question again when it must be named
    (`must_name`) and has no open one (an "Ignore" before that was refused left such wins
    with no way to be named). Once per sale: `open_review` keeps one open item per sale and
    reason."""
    if not must_name(sale):
        return None
    item = _ask_which_product(sale)
    refresh_order(sale)  # a question open again: its order waits for it (unless in a box)
    return item


def ask_for_products(sales: list[Sale]) -> list[Sale]:
    """`ask_for_product` for many wins at once: one query says which must be named. Returns
    the wins asked; the caller derives their orders again (`orders.refresh`)."""
    from .orders import to_pick_ids

    must = to_pick_ids(s.id for s in sales)
    asked = [s for s in sales if s.id in must]
    for sale in asked:
        _ask_which_product(sale)
    return asked


def _ask_which_product(sale: Sale) -> ReviewItem:
    return open_review(
        sale.organization_id,
        "unmatched_item",
        f'{sale.buyer_username} bought "{sale.item_text or "(no item named)"}" — '
        "which product is that?",
        show_id=sale.show_id,
        sale_id=sale.id,
    )


def refresh_order(sale: Sale | None) -> None:
    """Derive the sale's order again (`orders.refresh`) once a review item about the sale was
    opened or closed: whether a win is settled with no product
    (`orders.settled_unnamed_sales`) reads the review items, so the order changes with them.
    An order already being picked, packed or shipped is never touched."""
    if sale is None or sale.order is None:
        return
    from . import orders

    db.session.flush()  # the rule reads the review items from the database
    orders.refresh(sale.order)


def resolve(item: ReviewItem, action: str, body: dict, *, user, actor=None) -> ReviewItem:
    """A decision on a review item. `actor` is given only when it is not a person's:
    Whatnot's own listing naming a product (`name_from_listing`); `user` is then None."""
    # One decision at a time per item, taken on its committed state: two people settling the
    # same lot with different products must not both move stock. The item and its sale are
    # locked before anything is checked, so the second person gets a 409 and moves nothing.
    if action == "confirm_sale" and item.event_id:
        # The buyer's lock comes BEFORE the row locks, as in the parser and the order sync
        # (they take it first and may then touch rows): the opposite order could deadlock.
        # Taken again inside `record_sale_from_event`, which the AI's confirm reaches alone.
        line = db.session.get(ParsedEvent, item.event_id)
        if line is not None and line.buyer_username:
            _lock_buyer(item.organization_id, line.buyer_username)
    db.session.refresh(item, with_for_update=True)
    if item.status is not ReviewStatus.open:
        raise ReviewError("already resolved", 409)
    if item.sale is not None:
        db.session.refresh(item.sale, with_for_update=True)
    actor = actor or Actor.user(user)
    if item.reason == refunds.REASON:
        refuse_refund_answer(item, action, body, actor)
    if action == "pack_anyway":
        # The refund was only for shipping or a discount: the box may go. A person's word,
        # kept on the item (and audited by the route); nothing else changes.
        item.status = ReviewStatus.resolved
        item.resolution = {"action": "pack_anyway"}
    elif action == "dismiss":
        refuse_ignoring(item)
        item.status = ReviewStatus.dismissed
        item.resolution = {"action": "dismiss"}
    elif action == "confirm_sale":
        # A person vouches for a sale-shaped line the rules could not trust (a viewer-shaped
        # line, or the platform's winner line that arrived with the winner as the sender).
        sale = record_sale_from_event(item)
        item.status = ReviewStatus.resolved
        item.resolution = {
            "action": "confirm_sale",
            "saleId": sale.id,
            "skuId": sale.sku_id,
            "reserved": sale.status in (SaleStatus.reserved, SaleStatus.paid),
        }
    elif action == "assign_sku":
        sale = item.sale
        if sale is None:
            raise ReviewError("this item has no sale to assign")
        if sale.status not in OPEN:
            raise ReviewError(f"sale {sale.id} is already {sale.status.value}", 409)
        _refuse_naming_what_left(sale)
        sku = catalog.get_sku(item.organization_id, _id(body.get("skuId")))
        if sale.status is SaleStatus.reserved and sale.sku_id and sale.sku_id != sku.id:
            from . import sale_items

            for row in _rows(sale):
                inventory.release(
                    row.sku_id,
                    row.quantity,
                    source_type=_row_round(row),
                    source_id=_key(row),
                    actor=actor,
                    reason="reassigned",
                )
            sale_items.close_all(sale)  # the next product gets a row, and keys, of its own
        sale.sku = sku
        sale.sku_id = sku.id  # _reserve reads the FK before the relationship is flushed
        sale.flagged = False
        if sale.price_cents is None:
            sale.price_cents = sku.price_cents
        # A title that names one lot of one show is never learned: lot numbers start again
        # in every show, so the next show's #520 would get this product with nobody looking.
        if body.get("remember") and sale.item_text and not rules.names_a_lot(sale.item_text):
            catalog.add_alias(item.organization_id, sku, sale.item_text, quiet=True)
        ok = _reserve(sale)
        autopay(sale, at=_won_at(sale.event) if sale.event else None)
        item.status = ReviewStatus.resolved
        item.resolution = {"action": "assign_sku", "skuId": sku.id, "reserved": ok}
    elif action == "pick_sale":
        # Only one of the sales this item offered: the choice is the item's, not any sale's.
        offered = {
            c.get("saleId")
            for c in (item.proposal or {}).get("candidates", [])
            if isinstance(c, dict)
        }
        sale_id = _id(body.get("saleId"))
        if item.reason not in ("ambiguous_sale", "decline_untied") or sale_id not in offered:
            raise ReviewError("that sale is not one of this item's choices", 400)
        sale = db.session.get(Sale, sale_id)
        if sale is None or sale.organization_id != item.organization_id:
            raise ReviewError("sale not found", 404)
        status = SaleStatus((item.proposal or {}).get("status", "cancelled"))
        set_sale_status(sale, status, reason=f"review #{item.id}", actor=actor)
        if status is SaleStatus.payment_failed:
            review_decline(sale)
        item.status = ReviewStatus.resolved
        item.resolution = {"action": "pick_sale", "saleId": sale.id, "status": status.value}
    elif action == "apply_proposal":
        from .supervisor import apply_proposal

        pick = (item.proposal or {}).get("pick")
        pick = pick if isinstance(pick, dict) else {}
        from . import picks

        if picks.colour_open(pick):
            # The winner named the product, not its colour: a person picks the colour.
            raise ReviewError("Pick the colour first: the winner did not say which one.")
        if pick.get("extra") and item.sale is not None:
            if not picks.extras_usable(item.sale, pick):
                # Before anything is applied: half a "two for one" is not what was shown.
                raise ReviewError(
                    "One of the products the winner picked is no longer in use. "
                    "Name the products by hand."
                )
        apply_proposal(item, actor=actor, user=user)
        if pick.get("extra") and item.sale is not None:
            # A win that may hold several products: the winner's other picks go on it too.
            picks.add_extras(item.sale, pick, actor=actor)
    elif action == "set_status":
        sale = item.sale
        if sale is None:
            raise ReviewError("this item has no sale")
        status = _status(body.get("status"))
        if status is SaleStatus.cancelled:
            refuse_cancelling(sale)  # a paid win still to name: named, never cancelled here
        if status is SaleStatus.paid:
            refuse_restoring(sale)  # Whatnot's order says failed: Whatnot decides
        if body.get("skuId") and sale.sku_id is None and sale.status is SaleStatus.payment_failed:
            # A declined win whose item was never recognised: say what it was, then restore it.
            sku = catalog.get_sku(item.organization_id, _id(body["skuId"]))
            sale.sku = sku
            sale.sku_id = sku.id
            sale.flagged = False
            if sale.price_cents is None:
                sale.price_cents = sku.price_cents
        set_sale_status(sale, status, reason=f"review #{item.id}", actor=actor)
        item.status = ReviewStatus.resolved
        item.resolution = {"action": "set_status", "status": sale.status.value}
        if item.reason == LOT_WON_TWICE and sale.status not in CLOSABLE:
            settle_lot_question(sale)
    else:
        raise ReviewError(f"unknown action {action!r}")
    item.resolved_by_id = user.id if user is not None else None
    item.resolved_at = datetime.now(UTC)
    # Every decision closes a question about the sale; "Ignore" on a paid win whose listing
    # is "Not one of ours" settles it (`orders.settled_unnamed_sales`), and no sale status
    # changes to refresh the order on the way.
    refresh_order(item.sale)
    return item


def similar_open_items(item: ReviewItem) -> list[ReviewItem]:
    """The other open "item not recognised" decisions in the same show whose lot title is this
    one's without the lot number ("$1 BEAUTY PULLS #521" next to "#520"). Only a person may
    treat them as one product; the rules never assume it (lot #761 may be another bottle).
    None for a title that says the winner chooses ("CHOOSE ANY…"): each winner picks their
    own product (the review route refuses "name it once" for it, too)."""
    sale = item.sale
    if sale is None or item.show_id is None or not sale.item_text:
        return []
    if rules.is_choice_title(sale.item_text):
        return []
    key = rules.item_title(sale.item_text).lower()
    if not key:
        return []
    others = db.session.scalars(
        select(ReviewItem)
        .where(
            ReviewItem.organization_id == item.organization_id,
            ReviewItem.show_id == item.show_id,
            ReviewItem.status == ReviewStatus.open,
            ReviewItem.reason == "unmatched_item",
            ReviewItem.id != item.id,
        )
        .options(selectinload(ReviewItem.sale))
        .order_by(ReviewItem.id)
    ).all()
    return [
        o
        for o in others
        if o.sale is not None
        and o.sale.sku_id is None
        and o.sale.status in OPEN
        and rules.item_title(o.sale.item_text or "").lower() == key
    ]


# One request names at most this many extra lots: each one is a reserve, a payment and an
# order refresh inside a single transaction that holds the SKU row.
SIMILAR_LIMIT = 300
# The class half of the (class, show id) advisory lock for "name it once" runs.
SIMILAR_LOCK = 0x5369_6D69  # "Simi"


def lock_similar(show_id: int) -> None:
    """One "name it once" run per show at a time (taken before the first lot is resolved, so a
    second run waits and then finds its lots already settled instead of deadlocking)."""
    db.session.execute(
        text("SELECT pg_advisory_xact_lock(:cls, :show)"), {"cls": SIMILAR_LOCK, "show": show_id}
    )


def resolve_similar(
    item: ReviewItem, sku_id: int, *, remember: bool, user, only: set[int] | None = None
) -> list[ReviewItem]:
    """After `item` got its SKU: give the same SKU to the similar open lots of the show, each
    through resolve(), so stock, payment and the order move exactly as for a single pick.
    `only` narrows that to the review items the person was shown (a lot that appeared in
    the meantime is left alone); a lot in `only` that is not similar any more is skipped."""
    similar = similar_open_items(item)
    if only is not None:
        similar = [o for o in similar if o.id in only]
    if len(similar) > SIMILAR_LIMIT:
        raise ReviewError(f"name up to {SIMILAR_LIMIT} other lots at a time", 400)
    done = []
    for other in similar:
        done.append(
            resolve(other, "assign_sku", {"skuId": sku_id, "remember": remember}, user=user)
        )
    return done
