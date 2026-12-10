"""The show's "Order Slips": the per-show packing document staff used to build by hand from
Whatnot's shipments tab (first seen for the 10-31-2026 show).

A cover with the auction date, Total Buyers / Items / Gifts and a Username · Total Items ·
Total Gifts table (A-Z), then one slip per buyer (most items first): a row per item to pack
with Auction Date, Auction Number, Username, Product Checklist, Gift and Notes (the price).

- Every unit is its own row; a lot's price is on its first row and "-" on the others, as on
  the sheet for two-pick Ultras and Bundles.
- A giveaway the buyer won is a "Gift" row and counts as an item: it ships in the box.
- "Gift N" on a row is how many free gifts go in with that lot (`Sale.gift_count`, set by a
  person); a buyer's Total Gifts is their sum.
- Cancelled and declined sales do not ship and are left out.
- Once the scraper has read Whatnot's Shipments table for the show with its lots
  (services/shipments.py), the slips are the final pick list: one row per Whatnot lot (its
  title, order number and price), with the product from the matching sale: its SKU, else
  "No Pick" plus what the winner said in chat after the win, for the packer to pick (see
  `_said` and services/sale_chat.py). A lot the app never recorded is still a row
  (flagged), with the lines that name its number; a sale Whatnot does not list stays too,
  flagged "not on Whatnot". Matching never changes a sale: it is read-only.
- Without a lot read (or from an older scraper) the slips come from the app's sales, as
  before, with Whatnot's per-buyer counts beside them, and the same chat on "No Pick" rows.
- `only="ready"` keeps the buyers whose order is Ready to pick (every item paid and named,
  picking not started) and whose slip has nothing waiting for a person: no "No Pick" row (a
  lot the app never recorded has no product), and no sale Whatnot does not list. A win
  settled with no product (`orders.settled_unnamed_sales`: paid on Whatnot, its listing "Not
  one of ours", its question ignored) waits for nobody: its row prints as it always did
  (its title, or "No Pick") and does not hold the slip back. It is the
  Orders page's "Print ready slips". The cover's totals follow; the Whatnot check stays
  show-wide, and `leftOut` says how many buyers were skipped.
"""

import re
from collections import defaultdict

from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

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
    SaleItem,
    SaleStatus,
    Show,
    Sku,
    WhatnotLot,
    WhatnotShipment,
    WhatnotShow,
)
from . import (
    giveaways,
    order_board,
    refunds,
    rules,
    sale_chat,
    sale_gifts,
    sale_items,
    shipments,
)
from .orders import STANDING, settled_unnamed_ids
from .whatnot import connection, watch
from .whatnot.shipping import _ships

NO_PICK = "No Pick"
# The Review reason `pipeline.set_sale_status` opens when a paid win is cancelled or declined
# after its order was picked or packed.
CLOSED_AFTER_PICKING = "closed_after_picking"
CLOSED = {SaleStatus.cancelled: "cancelled", SaleStatus.payment_failed: "declined"}
# `only=`: which buyers to keep. "ready" = the order is Ready to pick (picking not begun);
# "pack" = the buyers the Orders page puts in Ready to pack (`order_board`), gift-only
# buyers whose giveaway has its product included.
READY = "ready"
PACK = "pack"
FILTERS = frozenset({READY, PACK})
# One printed line per unit of a lot, up to this many; past it the buyer is flagged.
MAX_UNIT_ROWS = 50


def _sku_name(sku: Sku) -> str:
    product, variant = sku.product.name.strip(), (sku.name or "").strip()
    if variant and variant.lower() not in (product.lower(), "default"):
        return f"{product} - {variant}"
    return product


def product_label(sale: Sale) -> str:
    """The Product Checklist text: the matched product (and variant), "No Pick" when the
    title only names the lot, else what the line said."""
    if sale.sku is not None:
        # A win with several products ("two for one") lists them all in one text.
        return sale_items.label(sale, _sku_name)
    item = (sale.item_text or "").strip()
    return NO_PICK if not item or rules.is_lot_title(item) else item


def _lines(sale: Sale | None, product: str, units: int) -> list[str]:
    """The Product Checklist lines of one win, as the paper sheet has them: a line per unit
    of its product, or, when the win holds several products (or a count its own quantity
    does not say), a line per product with its count. The price goes on the first line."""
    if sale is not None and sale.sku is not None and sale_items.spelled(sale):
        return [
            _sku_name(p["sku"]) + (f" ×{p['quantity']}" if p["quantity"] > 1 else "")
            for p in sale_items.products(sale)
        ]
    return [product] * min(max(1, units), MAX_UNIT_ROWS)


def _won_at(sale: Sale):
    return sale.event.message.captured_at if sale.event else (sale.ordered_at or sale.created_at)


_SPACES = re.compile(r"\s+")
SAID_LINES = 4


def _same_title(a: str, b: str) -> bool:
    return (
        _SPACES.sub(" ", (a or "").strip()).lower() == _SPACES.sub(" ", (b or "").strip()).lower()
    )


def lot_product(sale: Sale | None, lot: WhatnotLot) -> str:
    """The Product Checklist text for a Whatnot lot: what the matching sale names, "No Pick"
    when nothing does (no sale, or its text is only the listing title)."""
    if sale is None:
        return NO_PICK
    if sale.sku is None and _same_title(sale.item_text, lot.title):
        return NO_PICK
    return product_label(sale)


def _order_of(lot: WhatnotLot) -> tuple[str, int]:
    """(Whatnot's order number, which item of that order) of a lot. The API stores the first
    item of an order under the order number and the later ones as "<order>-2", "<order>-3"
    (shipping._store_lots); an order number itself never holds a dash."""
    base, dash, tail = (lot.whatnot_order_id or "").rpartition("-")
    if dash and base and tail.isdigit():
        return base, int(tail)
    return lot.whatnot_order_id, 1


def match_lots(lots: list[WhatnotLot], sales: list[Sale]) -> dict[int, Sale]:
    """Whatnot lot id → the app's sale for it, each sale used once. Tried in order: Whatnot's
    order number on the sale (from the payment file), then the same buyer and lot number
    with the same price, then the same buyer and lot number.

    An order with several items is several sales with one order number and several lots
    ("<order>", "<order>-2"…): within the order each lot takes the sale with its own title
    first, then the remaining ones in order, so two items never share, or swap, a sale."""
    free = {s.id: s for s in sales}
    out: dict[int, Sale] = {}
    by_order: dict[str, list[Sale]] = defaultdict(list)
    for s in sorted(sales, key=lambda s: s.id):
        if s.external_order_id:
            by_order[s.external_order_id].append(s)
    ordered = sorted(lots, key=lambda lot: (_order_of(lot), lot.id))
    for lot in ordered:  # the sale with this very title
        for s in by_order.get(_order_of(lot)[0], ()):
            if s.id in free and _same_title(s.item_text, lot.title):
                out[lot.id] = free.pop(s.id)
                break
    for lot in ordered:  # the lots left take the order's remaining sales, in order
        if lot.id in out:
            continue
        for s in by_order.get(_order_of(lot)[0], ()):
            if s.id in free:
                out[lot.id] = free.pop(s.id)
                break
    # Indexes keyed by exactly what a match compares, each list in `sales` order, so the
    # first free entry is the one a front-to-back scan would have found.
    by_buyer_lot: dict[tuple[str, int], list[Sale]] = defaultdict(list)
    by_buyer_lot_price: dict[tuple[str, int, int], list[Sale]] = defaultdict(list)
    for s in sales:
        n = sale_chat.lot_of(s)
        if n is None:
            continue
        buyer = (s.buyer_username or "").lower()
        by_buyer_lot[(buyer, n)].append(s)
        if s.price_cents is not None:
            by_buyer_lot_price[(buyer, n, s.price_cents)].append(s)

    def take(lot: WhatnotLot, same_price: bool) -> None:
        buyer = (lot.recipient or "").lower()
        if same_price:
            found = by_buyer_lot_price.get((buyer, lot.lot_number, lot.price_cents), ())
        else:
            found = by_buyer_lot.get((buyer, lot.lot_number), ())
        for s in found:
            if s.id in free:
                out[lot.id] = free.pop(s.id)
                return

    for same_price in (True, False):
        for lot in lots:
            if lot.id not in out and lot.lot_number is not None:
                take(lot, same_price)
    return out


def _said(lines: list[dict]) -> tuple[list[str], int]:
    """Where the pick is: what the winner (or the host, about them) said after the win, and
    before it only when naming the lot. At most SAID_LINES are printed: with more, the
    first one (the answer to the win) and the last ones (a changed mind comes last), plus
    how many were left out between them."""
    said = [
        c["body"] for c in lines if c["role"] in ("buyer", "host") and (c["after"] or c["namesLot"])
    ]
    if len(said) <= SAID_LINES:
        return said, 0
    kept = said[:1] + said[-(SAID_LINES - 1) :]
    return kept, len(said) - len(kept)


BOX_SIZE = 4


def slip_boxes(rows: list, packages: list | None = None) -> list[list]:
    """A buyer's rows grouped into boxes. The owner's rule: follow Whatnot when it split the
    buyer, else every `BOX_SIZE`. `packages` holds each row's Whatnot package (parcel id; None
    when the row is in none that ships, or nothing is known). With two or more distinct
    packages, one box per package in package (shipment id) order, each with its rows in win
    order, the rows in no package together in a last box. Otherwise one box up to `BOX_SIZE`
    rows, else consecutive chunks of `BOX_SIZE`. The one place to change how boxes are cut.

    A gift given with a win (a `kind == "gift"` row with `giftOf`) is a row like any item and
    goes in its win's box, never cut away from it; a giveaway row belongs to no win and is an
    item of its own. In the every-`BOX_SIZE` cut Javier chose "Fill to 4, allow 5"
    (2026-12-07): a win and its gifts form one unit that joins the current box while that box
    holds fewer than `BOX_SIZE` rows, so a box may end with 5 (or more for a win with several
    gifts); a new box starts only once the current one holds `BOX_SIZE` or more. In package
    mode a gift carries its win's package (set where the gift row is made), so it lands in the
    win's box and no extra box appears for it."""
    keys = packages if packages is not None and len(packages) == len(rows) else [None] * len(rows)
    named = sorted({k for k in keys if k is not None})
    if len(named) >= 2:
        boxes = [[r for r, k in zip(rows, keys, strict=True) if k == n] for n in named]
        rest = [r for r, k in zip(rows, keys, strict=True) if k is None]
        return boxes + ([rest] if rest else [])
    if len(rows) <= BOX_SIZE:
        return [list(rows)]
    units: list[list] = []
    for r in rows:
        # Only a gift given WITH a win (`giftOf`, `sale_gifts`) joins its win's unit. A
        # giveaway row (Whatnot's, or one read from chat) belongs to no win: an item of its own.
        if isinstance(r, dict) and r.get("giftOf") is not None and units:
            units[-1].append(r)
        else:
            units.append([r])
    boxes: list[list] = []
    for unit in units:
        if boxes and len(boxes[-1]) < BOX_SIZE:
            boxes[-1].extend(unit)
        else:
            boxes.append(list(unit))
    return boxes


_GIVEAWAY = re.compile(r"give\s*-?\s*away|gift", re.I)


def _ready(b: dict) -> bool:
    """A slip that can be printed and picked as it is: the buyer's order is Ready to pick,
    every row has its product, and every sale on it is one Whatnot lists (when its lots were
    read). A gift row never holds a slip back. A slip in doubt is not ready: the stream
    showed a card declined, or a lot won by two buyers, and Whatnot's order has not said yet
    (`orders.advance` refuses to pick that order for the same reason)."""
    return (
        b["orderStatus"] == OrderStatus.paid.value
        and not b["needsReview"]
        and not b.get("cardInDoubt")
        and not b.get("refunded")
        and all(r["onWhatnot"] for r in b["rows"] if r["kind"] == "sale")
    )


def _packable(b: dict) -> bool:
    """`_ready` without the order's own step: a slip that can be packed as it is, whether its
    picking has begun or not (and a giveaway alone, whose order is None)."""
    return (
        not b["needsReview"]
        and not b.get("cardInDoubt")
        and not b.get("refunded")
        and all(r["onWhatnot"] for r in b["rows"] if r["kind"] == "sale")
    )


def build(show: Show, *, only: str | None = None, one: str | None = None) -> dict:
    """`one`: just that buyer's slip (any spelling of the name), inside `only`."""
    if only is not None and only not in FILTERS:
        raise ValueError("unknown filter")
    sales = db.session.scalars(
        select(Sale)
        .where(Sale.show_id == show.id, Sale.status.in_(STANDING))
        .options(
            selectinload(Sale.sku).selectinload(Sku.product),
            selectinload(Sale.open_items).selectinload(SaleItem.sku).selectinload(Sku.product),
            selectinload(Sale.event).selectinload(ParsedEvent.message),
        )
    ).all()
    # Wins settled with no product: they hold no slip back (one query, none when no sale
    # could be one).
    settled = settled_unnamed_ids(sales)
    # A win closed after picking began (the order was already being picked or packed): its
    # unit may be in a box and the packer may hold an older slip with it. It is no item to
    # pack, but a reprint says so until a person has dealt with it in Review.
    closed_after_picking = (
        db.session.scalars(
            select(Sale)
            .join(ReviewItem, ReviewItem.sale_id == Sale.id)
            .where(
                Sale.show_id == show.id,
                Sale.status.in_(CLOSED),
                ReviewItem.status == ReviewStatus.open,
                ReviewItem.reason == CLOSED_AFTER_PICKING,
            )
            .options(
                selectinload(Sale.sku).selectinload(Sku.product),
                selectinload(Sale.open_items).selectinload(SaleItem.sku).selectinload(Sku.product),
            )
            .order_by(Sale.id)
        )
        .unique()
        .all()
    )
    gifts = db.session.execute(
        select(ParsedEvent.buyer_username, ParsedEvent.item_text, ChatMessage.captured_at)
        .join(ChatMessage, ChatMessage.id == ParsedEvent.message_id)
        .where(
            ParsedEvent.show_id == show.id,
            ParsedEvent.kind == EventKind.gift,
            ParsedEvent.confidence >= 0.8,
            ParsedEvent.buyer_username != "",
        )
        .order_by(ChatMessage.captured_at, ParsedEvent.id)
    ).all()
    orders = {
        name.lower(): (oid, status)
        for oid, name, status in db.session.execute(
            select(Order.id, Order.buyer_username, Order.status).where(Order.show_id == show.id)
        ).all()
    }

    by_buyer: dict[str, dict] = {}

    def buyer(name: str) -> dict:
        key = name.lower()
        if key not in by_buyer:
            oid, status = orders.get(key, (None, None))
            by_buyer[key] = {
                "username": name,
                "orderId": oid,
                "orderStatus": status.value if status else None,
                "needsReview": False,
                "rows": [],
            }
        return by_buyer[key]

    whatnot = shipments.for_show(show)
    lots = whatnot["lots"] if whatnot else []
    unit_priced = whatnot["unitPriced"] if whatnot else set()
    # Which of Whatnot's packages each lot is in: only a parcel that ships is a package (a
    # cancelled one is none). One query for the show.
    parcel_ids = {lot.shipment_id for lot in lots}
    ships = (
        {
            sid
            for sid, status in db.session.execute(
                select(WhatnotShipment.id, WhatnotShipment.api_status).where(
                    WhatnotShipment.id.in_(parcel_ids)
                )
            )
            if _ships(status)
        }
        if parcel_ids
        else set()
    )
    matched = match_lots(lots, list(sales)) if lots else {}
    used = {s.id for s in matched.values()}
    # Whatnot's order for a win the host declined or cancelled after picking began still
    # stands: its lot is the one the "take it out" row below speaks of, not one to pick. Only
    # by the order's own number: a retried card is a new order, and its lot is still to pick.
    closed_orders = {s.external_order_id for s in closed_after_picking if s.external_order_id}
    candidates = [
        lot for lot in lots if lot.id not in matched and _order_of(lot)[0] in closed_orders
    ]
    by_id = {lot.id: lot for lot in candidates}
    taken_out = {
        lot_id
        for lot_id, s in match_lots(candidates, closed_after_picking).items()
        if s.external_order_id == _order_of(by_id[lot_id])[0]
    }
    # Every standing sale: which win a line goes to depends on the buyer's other wins.
    chat = sale_chat.around(list(sales), limit=None)
    no_win = [lot for lot in lots if lot.id not in matched and lot.id not in taken_out]
    lot_chat = sale_chat.about_lots(show, no_win) if no_win else {}

    def pick_chat(lines: list[dict], product: str, first: bool) -> dict:
        kept, more = _said(lines) if first and product == NO_PICK else ([], 0)
        return {"said": kept, "saidMore": more}

    # Whatnot's own giveaways (its orders), each with the product a person chose for it.
    given = giveaways.for_show(show)
    named = {gv["order"]: gv["product"] for gv in given if gv["product"]}
    whatnot_gifts = False
    for lot in lots:
        if lot.id in taken_out:
            continue
        s = matched.get(lot.id)
        b = buyer(lot.recipient)
        gift = bool(_GIVEAWAY.search(lot.sale_type))
        whatnot_gifts |= gift
        product = lot_product(s, lot)
        chosen = named.get(lot.whatnot_order_id) if gift else None
        if gift and product == NO_PICK:
            product = chosen or "Gift"
        # A settled win's row waits for nobody (even as "No Pick"): it goes in the box as sold.
        waits = product == NO_PICK or (s is not None and s.status is SaleStatus.detected)
        b["needsReview"] |= (
            (waits and not (s is not None and s.id in settled))
            # More units than a box holds is a misread Qty column, not 999 lines to print.
            or lot.quantity > MAX_UNIT_ROWS
        )
        for unit, line in enumerate(_lines(s, product, lot.quantity)):
            first = unit == 0
            b["rows"].append(
                {
                    "kind": "gift" if gift else "sale",
                    "saleId": s.id if s else None,
                    "auction": "Gift"
                    if gift
                    else rules.lot_label(lot.title, rules.auction_type(lot.title)),
                    "product": line,
                    "matched": bool(s and s.sku_id is not None) or bool(chosen),
                    "giftCount": s.gift_count if s and first else 0,
                    # The whole lot's price once, as the sale path prints it. A lot from
                    # Whatnot's API holds one unit's price; a scraped one the line's.
                    "priceCents": (
                        lot.price_cents * (max(1, lot.quantity) if lot.id in unit_priced else 1)
                        if first and lot.price_cents is not None
                        else None
                    ),
                    "continued": not first,
                    "whatnotOrder": lot.whatnot_order_id,
                    "package": lot.shipment_id if lot.shipment_id in ships else None,
                    "inApp": s is not None,
                    "onWhatnot": True,
                    **pick_chat(
                        chat.get(s.id, []) if s else lot_chat.get(lot.id, []), product, first
                    ),
                }
            )

    for s in sorted(sales, key=lambda s: (_won_at(s), s.id)):
        if s.id in used:
            continue
        b = buyer(s.buyer_username)
        b["needsReview"] |= (
            s.status is SaleStatus.detected and s.id not in settled
        ) or s.quantity > MAX_UNIT_ROWS
        auction = rules.lot_label(s.item_text, s.auction_type)
        product = product_label(s)
        for unit, line in enumerate(_lines(s, product, s.quantity)):
            first = unit == 0
            b["rows"].append(
                {
                    "kind": "sale",
                    "saleId": s.id,
                    "auction": auction,
                    "product": line,
                    "matched": s.sku_id is not None,
                    "giftCount": s.gift_count if first else 0,
                    # The lot's price once, on its first row; the sheet shows "-" after.
                    "priceCents": (
                        s.price_cents * s.quantity if first and s.price_cents is not None else None
                    ),
                    "continued": not first,
                    "whatnotOrder": None,
                    "inApp": True,
                    # With a lot read, a sale Whatnot does not list is flagged on the slip.
                    "onWhatnot": not lots,
                    **pick_chat(chat.get(s.id, []), product, first),
                }
            )
    # The gifts a person gave with a win (services/sale_gifts.py): a product from stock, a
    # "Gift" row right under its win, counted as an item like a giveaway row; never a price.
    by_id = {s.id: s for s in sales}
    for gift in db.session.scalars(
        select(SaleGift)
        .join(Sale, Sale.id == SaleGift.sale_id)
        .where(
            Sale.show_id == show.id,
            Sale.status.in_(STANDING),
            SaleGift.closed_at.is_(None),
        )
        .options(selectinload(SaleGift.sku).selectinload(Sku.product))
        .order_by(SaleGift.id)
    ):
        sale = by_id.get(gift.sale_id)
        if sale is None:
            continue
        rows = buyer(sale.buyer_username)["rows"]
        at = next(
            (
                i
                for i in range(len(rows) - 1, -1, -1)
                if sale.id in (rows[i].get("saleId"), rows[i].get("giftOf"))
            ),
            None,
        )
        rows.insert(
            len(rows) if at is None else at + 1,
            {
                "kind": "gift",
                "saleId": None,
                "giftOf": sale.id,  # the win it goes with: the next gift goes under this one
                # Same parcel as its win, so it is in that box and never makes a box of its own.
                "package": None if at is None else rows[at].get("package"),
                "auction": "Gift",
                "product": _sku_name(gift.sku),
                "matched": True,
                "giftCount": 0,
                "priceCents": None,
                "continued": False,
                "whatnotOrder": None,
                "inApp": True,
                "onWhatnot": True,
                "said": [],
                "saidMore": 0,
            },
        )
    taken_out_gifts = sale_gifts.left_in_box([s.id for s in closed_after_picking])
    # A win whose own unit never was in the box: only its gift is to be taken out.
    gift_only = (
        set(
            db.session.scalars(
                select(ReviewItem.sale_id).where(
                    ReviewItem.sale_id.in_([s.id for s in closed_after_picking]),
                    ReviewItem.status == ReviewStatus.open,
                    ReviewItem.reason == CLOSED_AFTER_PICKING,
                    ReviewItem.proposal[sale_gifts.GIFTS_ONLY].as_boolean().is_(True),
                )
            )
        )
        if closed_after_picking
        else set()
    )
    for s in closed_after_picking:
        word = CLOSED[s.status]
        left = taken_out_gifts.get(s.id)
        buyer(s.buyer_username)["rows"].append(
            {
                "kind": "sale",
                "saleId": None,  # nothing to edit: a closed win has no gifts to set
                "auction": rules.lot_label(s.item_text, s.auction_type),
                "product": (
                    f"{word.upper()}, take its gift out: {', '.join(left or [])}"
                    if s.id in gift_only
                    else f"{word.upper()}, take it out: {product_label(s)}"
                    + (f" (and its gift: {', '.join(left)})" if left else "")
                ),
                "matched": True,
                "giftCount": 0,
                "priceCents": None,
                "continued": False,
                "whatnotOrder": None,
                "inApp": True,
                "onWhatnot": True,
                "closed": word,
                "said": [],
                "saidMore": 0,
            }
        )
    # Whatnot's own giveaways replace the ones read from chat: its lots (the Shipments table)
    # when that lists any, else its orders. A row per unit, with the product once chosen.
    for gv in [] if whatnot_gifts else given:
        for unit in range(min(gv["quantity"], MAX_UNIT_ROWS)):
            buyer(gv["buyer"])["rows"].append(
                {
                    "kind": "gift",
                    "saleId": None,
                    "auction": "Gift",
                    "product": gv["product"] or "Gift",
                    "matched": gv["product"] is not None,
                    "giftCount": 0,
                    "priceCents": None,
                    "continued": unit > 0,
                    "whatnotOrder": gv["order"],
                    "inApp": True,
                    "onWhatnot": True,
                    "said": [],
                    "saidMore": 0,
                }
            )
    # Chat-read gifts only where Whatnot lists none for the show: when it does, they print
    # with its first recording (`giveaways.for_show`), never again from a second laptop.
    chat_gifts = not (whatnot_gifts or given) and not (gifts and giveaways.on_another_show(show))
    for name, item, _ in gifts if chat_gifts else []:
        buyer(name)["rows"].append(
            {
                "kind": "gift",
                "saleId": None,
                "auction": "Gift",
                "product": (item or "").strip() or "Gift",
                "matched": False,
                "giftCount": 0,
                "priceCents": None,
                "continued": False,
                "whatnotOrder": None,
                "inApp": True,
                "onWhatnot": not lots,
                "said": [],
                "saidMore": 0,
            }
        )

    seen = whatnot["buyers"] if whatnot else {}
    from .pipeline import DECLINE_SEEN, LOT_WON_TWICE

    in_doubt: set[int] = set()
    refunded_orders: set[int] = set()  # Whatnot refunded a win of these orders (`refunds`)
    refunded_sales: set[int] = set()
    for order_id, sale_id, reason in db.session.execute(
        select(Sale.order_id, Sale.id, ReviewItem.reason)
        .join(ReviewItem, ReviewItem.sale_id == Sale.id)
        .where(
            Sale.show_id == show.id,
            Sale.status.in_(STANDING),
            ReviewItem.status == ReviewStatus.open,
            ReviewItem.reason.in_((DECLINE_SEEN, LOT_WON_TWICE, refunds.REASON)),
            or_(ReviewItem.reason != refunds.REASON, Sale.status.in_(refunds.HOLDING)),
        )
    ):
        if reason == refunds.REASON:
            refunded_sales.add(sale_id)
            refunded_orders.add(order_id)
        else:
            in_doubt.add(order_id)
    slips = []
    for key, b in by_buyer.items():
        b["cardInDoubt"] = b["orderId"] in in_doubt
        b["refunded"] = b["orderId"] in refunded_orders
        for r in b["rows"]:
            r["refunded"] = r.get("saleId") in refunded_sales
        # A row that says "take it out" is no item to pack.
        b["items"] = sum(1 for r in b["rows"] if not r.get("closed"))
        b["gifts"] = sum(r["giftCount"] for r in b["rows"])
        # Which rows go in which box: [first, end) row positions, so the page slices `rows`.
        cut = slip_boxes(b["rows"], [r.pop("package", None) for r in b["rows"]])
        b["rows"] = [r for box in cut for r in box]
        at = 0
        b["boxes"] = []
        for n, box in enumerate(cut, 1):
            b["boxes"].append({"n": n, "of": len(cut), "from": at, "to": at + len(box)})
            at += len(box)
        w = seen.get(key)
        # Whatnot's Shipments table for this buyer: None = not read yet, or not listed there.
        b["whatnot"] = (
            {"items": None if w["unknownItems"] else w["items"], "statuses": w["statuses"]}
            if w
            else None
        )
        slips.append(b)
    slips.sort(key=lambda b: (-b["items"], b["username"].lower()))
    ready = sum(1 for b in slips if _ready(b))
    kept = slips
    if only == READY:
        kept = [b for b in slips if _ready(b)]
    elif only == PACK:
        # The Orders page's Ready to pack tab, as it places each buyer. A box nobody marked must
        # also pass the slip's own checks (every row named, every sale one Whatnot lists, no card
        # in doubt), so the printout never carries a unit the old "ready" slips held back; a box a
        # manager marked prints as it is (their call, recorded).
        names = order_board.names_in(show, order_board.PACK)
        kept = [
            b
            for b in slips
            if (k := order_board.key(b["username"])) in names and (names[k] or _packable(b))
        ]
    if one is not None:
        kept = [b for b in kept if order_board.key(b["username"]) == order_board.key(one)]
    left_out = len(slips) - len(kept)
    slips = kept
    return {
        "only": only,
        # Buyers of the show the filter skipped (in progress, shipped, in Review, gift only,
        # or with a row that still needs a person).
        "leftOut": left_out,
        # How many of the show's slips are ready to pick, whichever buyers this document holds.
        "ready": ready,
        "whatnot": (
            {
                "readAt": whatnot["readAt"],
                "shipments": whatnot["shipments"],
                "lots": len(lots),
                # Lots with no sale in the app (a win chat never showed) and the reverse.
                "lotsNotInApp": sum(1 for lot in lots if lot.id not in matched),
                "salesNotOnWhatnot": (sum(1 for s in sales if s.id not in used) if lots else 0),
                # On Whatnot's list but without a slip here: a win the app never recorded.
                "missingHere": sorted(
                    (w["username"] for k, w in seen.items() if k not in by_buyer), key=str.lower
                ),
                # A slip here that Whatnot does not list: cancelled there, or misread here.
                "notOnWhatnot": sorted(
                    (b["username"] for k, b in by_buyer.items() if k not in seen), key=str.lower
                ),
            }
            if whatnot
            else None
        ),
        # When Whatnot's orders for this show were last read, and whether that was the
        # final read after it ended: why a list may be missing orders, for every role.
        "ordersRead": watch.show_read(
            db.session.get(WhatnotShow, show.whatnot_show_id) if show.whatnot_show_id else None
        ),
        "showId": show.id,
        "showDate": show.show_date.isoformat(),
        # The app reads the show's parcels from Whatnot itself (the shop is connected), so
        # nobody has to send them from the laptop.
        "parcelsFromWhatnot": connection.active(show.organization_id) is not None,
        "totals": {
            # A slip that only says "take it out" is no buyer to pack for.
            "buyers": sum(1 for b in slips if b["items"]),
            "items": sum(b["items"] for b in slips),
            "gifts": sum(b["gifts"] for b in slips),
        },
        "summary": [
            {"username": b["username"], "items": b["items"], "gifts": b["gifts"]}
            for b in sorted(slips, key=lambda b: b["username"].lower())
            if b["items"]
        ],
        "slips": slips,
    }


MAX_GIFTS = 20


def set_gift_count(sale: Sale, count: int) -> int:
    """How many free gifts go in with this lot. Returns the previous count."""
    if not isinstance(count, int) or isinstance(count, bool) or not 0 <= count <= MAX_GIFTS:
        raise ValueError(f"gifts must be a whole number from 0 to {MAX_GIFTS}")
    before = sale.gift_count
    sale.gift_count = count
    return before
