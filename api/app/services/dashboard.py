"""Numbers for the dashboard and the reports, in one place so tiles and spreadsheets agree."""

from collections import Counter
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import String, case, func, select
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by
from sqlalchemy.orm import selectinload

from ..db import db
from ..models import (
    BuyerName,
    ChatMessage,
    EventKind,
    Order,
    OrderStatus,
    ParsedEvent,
    Product,
    ReviewItem,
    ReviewStatus,
    Sale,
    SaleStatus,
    Show,
    Sku,
    WhatnotConnection,
    WhatnotOrder,
    WhatnotOrderItem,
)

STANDING = (SaleStatus.detected, SaleStatus.reserved, SaleStatus.paid, SaleStatus.fulfilled)
PAID = (SaleStatus.paid, SaleStatus.fulfilled)
LOST = (SaleStatus.cancelled, SaleStatus.payment_failed)
TYPES = ("red", "bundle", "ultra", "mega", "quick_hit")
LIVE_WINDOW = timedelta(minutes=10)


def _qty(status_filter):
    return func.coalesce(
        func.sum(case((Sale.status.in_(status_filter), Sale.quantity), else_=0)), 0
    )


def charged():
    """SQL, per sale: what Whatnot charged for the win, in cents. That is its line in its
    own Whatnot order (the order it is tied to, `external_order_id`, and the line tied to
    it, `WhatnotOrderItem.sale_id`): units × Whatnot's unit price, which is after any
    discount. Else, or when Whatnot gave the line no price, the win's own quantity × price.

    The owner's call (2026-11-19): the app's own money (the tiles, the Revenue and Customers
    sheets, the Buyers page, the top buyers) is what Whatnot charged, the same whichever
    arrived first, the win line ($25.00 on the player) or the order ($23.75 after $1.25
    off). The sale's stored price is never rewritten for it: a decline and a second
    laptop's copy of the win are looked up by the price the player showed. A declined
    attempt's line can name the sale too; only the order the sale is tied to counts.
    A correlated subquery on the sale's own lines (`ix_whatnot_order_items_sale`), so any
    query that sums sales takes it with no query of its own."""
    line = (
        select(
            case(
                (
                    func.count() == func.count(WhatnotOrderItem.unit_price_cents),
                    func.sum(WhatnotOrderItem.quantity * WhatnotOrderItem.unit_price_cents),
                ),
                else_=None,
            )
        )
        .select_from(WhatnotOrderItem)
        .join(WhatnotOrder, WhatnotOrder.id == WhatnotOrderItem.order_id)
        .where(
            WhatnotOrderItem.sale_id == Sale.id,
            WhatnotOrder.organization_id == Sale.organization_id,
            WhatnotOrder.whatnot_id == Sale.external_order_id,
        )
        .correlate(Sale)
        .scalar_subquery()
    )
    return func.coalesce(line, Sale.quantity * func.coalesce(Sale.price_cents, 0))


def charged_cents(sale_ids) -> dict[int, int]:
    """sale id → what Whatnot charged for it (`charged`), for sums made outside SQL. One
    query; none for no sales."""
    ids = list(sale_ids)
    if not ids:
        return {}
    return {
        sid: int(cents)
        for sid, cents in db.session.execute(select(Sale.id, charged()).where(Sale.id.in_(ids)))
    }


def paid_by_sale(sales: list[Sale]) -> dict[int, int]:
    """sale id → the money of it that counts as paid, for these sales: a paid one, and a
    win settled with no product (`_settled_charged`), each at what Whatnot charged
    (`charged`). What the tiles' "Paid revenue" adds up, for the workbook's per-buyer sheet.
    At most three queries."""
    paid = [s.id for s in sales if s.status in PAID]
    out = charged_cents(paid)
    waiting = [s.id for s in sales if s.status is SaleStatus.detected and s.sku_id is None]
    if waiting:
        out |= {s.id: cents for s, cents in _settled_charged(Sale.id.in_(waiting))}
    return out


def _rev(status_filter):
    return func.coalesce(
        func.sum(case((Sale.status.in_(status_filter), charged()), else_=0)),
        0,
    )


def _settled_charged(*where) -> list[tuple[Sale, int]]:
    """The wins settled with no product (`orders.settled_unnamed_sales`, narrowed by
    `where`), each with what Whatnot charged for it (`charged`: its line in Whatnot's paid
    order, units × the unit price after any discount, else the win's own price).

    The owner's call (2026-11-19): that money counts in "Paid revenue" (the tiles, the
    Revenue sheet, the Buyers page, the top buyers), though the win is never paid here,
    holds no stock and is no win to pick. Added only here. At most two queries."""
    from .orders import settled_unnamed_sales

    sales = settled_unnamed_sales(*where)
    if not sales:
        return []
    # A settled win's order is paid on Whatnot by its rule (`orders._paid_unnamed`).
    cents = charged_cents(s.id for s in sales)
    return [(s, cents[s.id]) for s in sales]


def show_tiles(show: Show) -> dict:
    """The sheet's tiles for one show, plus money and queue counts."""
    return tiles_for([show])[0]


def tiles_for(shows: list[Show]) -> list[dict]:
    """`show_tiles` for many shows in a fixed number of queries (grouped by show), in the
    order given."""
    ids = [s.id for s in shows]
    if not ids:
        return []
    from .orders import to_pick_sales

    # A win Whatnot says is paid whose product is still to pick (the winner picks in chat):
    # not paid here yet, but its money is in. Shown apart, never added to "paid" (every
    # screen, the sheet, the average per buyer and the Buyers page read that); only "sold"
    # counts it. One query for every show (`orders.to_pick_sales` holds the rule), and one
    # for what Whatnot charged for them (`charged`), so naming one moves it to "paid" at the
    # same money.
    to_pick_n: Counter = Counter()
    to_pick_cents: Counter = Counter()
    waiting = to_pick_sales(Sale.show_id.in_(ids))
    to_pick_charged = charged_cents(s.id for s in waiting)
    for sale in waiting:
        to_pick_n[sale.show_id] += 1
        to_pick_cents[sale.show_id] += to_pick_charged[sale.id]
    # A win settled with no product (paid on Whatnot, its listing "Not one of ours", its
    # question ignored): its money IS paid, at what Whatnot charged (`_settled_charged`).
    settled_cents: Counter = Counter()
    for sale, cents in _settled_charged(Sale.show_id.in_(ids)):
        settled_cents[sale.show_id] += cents
    sale_rows = {
        r.show_id: r
        for r in db.session.execute(
            select(
                Sale.show_id,
                _qty(STANDING).label("items"),
                func.count(
                    func.distinct(case((Sale.status.in_(STANDING), Sale.buyer_username)))
                ).label("buyers"),
                _rev(PAID).label("paid"),
                # Whatnot charges at the win, so only sales recorded before that wait for the
                # payment file; an unrecognised item (detected) waits in Review, not for money.
                _rev((SaleStatus.reserved,)).label("pending"),
                func.coalesce(func.sum(case((Sale.status.in_(LOST), 1), else_=0)), 0).label("lost"),
                *[
                    func.coalesce(
                        func.sum(
                            case(
                                (
                                    (Sale.status.in_(STANDING)) & (Sale.auction_type == t),
                                    Sale.quantity,
                                ),
                                else_=0,
                            )
                        ),
                        0,
                    ).label(t)
                    for t in TYPES
                ],
            )
            .where(Sale.show_id.in_(ids))
            .group_by(Sale.show_id)
        )
    }
    # Gifts and no-winner auctions are lines, not sales; only host/platform lines count,
    # or a viewer typing "won the giveaway!" would move the tile.
    events: dict[int, dict] = {i: {} for i in ids}
    for show_id, kind, n in db.session.execute(
        select(ParsedEvent.show_id, ParsedEvent.kind, func.count())
        .where(ParsedEvent.show_id.in_(ids), ParsedEvent.confidence >= 0.8)
        .group_by(ParsedEvent.show_id, ParsedEvent.kind)
    ):
        events[show_id][kind] = n
    # The sheet's "No-Picks": buyers who won and then picked nothing (the sale names no
    # item), not auctions that ended without a winner (that is `noWinner`).
    no_picks = dict(
        db.session.execute(
            select(Sale.show_id, func.count())
            .where(
                Sale.show_id.in_(ids),
                Sale.status.in_(STANDING),
                Sale.sku_id.is_(None),
                Sale.item_text == "",
            )
            .group_by(Sale.show_id)
        ).all()
    )
    orders: dict[int, dict] = {i: {} for i in ids}
    for show_id, status, n in db.session.execute(
        select(Order.show_id, Order.status, func.count())
        .where(Order.show_id.in_(ids))
        .group_by(Order.show_id, Order.status)
    ):
        orders[show_id][status] = n
    messages = dict(
        db.session.execute(
            select(ChatMessage.show_id, func.count())
            .where(ChatMessage.show_id.in_(ids))
            .group_by(ChatMessage.show_id)
        ).all()
    )
    open_reviews = dict(
        db.session.execute(
            select(ReviewItem.show_id, func.count())
            .where(ReviewItem.show_id.in_(ids), ReviewItem.status == ReviewStatus.open)
            .group_by(ReviewItem.show_id)
        ).all()
    )
    giveaways = _whatnot_giveaways_for(shows)
    out = []
    for show in shows:
        row = sale_rows.get(show.id)

        def n(name: str, row=row) -> int:
            return int(getattr(row, name)) if row is not None else 0

        ev, od = events[show.id], orders[show.id]
        paid = n("paid") + settled_cents[show.id]
        out.append(
            {
                "showId": show.id,
                "date": show.show_date.isoformat(),
                "startedAt": show.started_at.isoformat(),
                "updatedAt": show.updated_at.isoformat(),
                "live": (datetime.now(UTC) - show.updated_at) < timedelta(minutes=10),
                "messages": int(messages.get(show.id, 0)),
                "itemsSold": n("items"),
                "buyers": n("buyers"),
                "red": n("red"),
                "bundles": n("bundle"),
                "ultra": n("ultra"),
                "mega": n("mega"),
                "quickHit": n("quick_hit"),
                "gifts": (
                    giveaways[show.id] if show.id in giveaways else int(ev.get(EventKind.gift, 0))
                ),
                "noPicks": int(no_picks.get(show.id, 0)),
                "noWinner": int(ev.get(EventKind.no_pick, 0)),
                "cancelled": n("lost"),
                "revenuePaidCents": paid,
                "revenuePendingCents": n("pending"),
                # Paid on Whatnot, product to pick: how many such wins, and their money.
                "toPick": to_pick_n[show.id],
                "revenueToPickCents": to_pick_cents[show.id],
                # Everything sold so far (the live band): paid, awaiting the payment file,
                # and paid on Whatnot with a product to pick. Added here, never on a screen.
                "revenueSoldCents": paid + n("pending") + to_pick_cents[show.id],
                "orders": {k.value: int(v) for k, v in od.items()},
                "toFulfil": int(
                    sum(
                        v
                        for k, v in od.items()
                        if k in (OrderStatus.paid, OrderStatus.picking, OrderStatus.packed)
                    )
                ),
                "openReviews": int(open_reviews.get(show.id, 0)),
            }
        )
    return out


# Why a winner has nothing to pack, in the order the team cares about.
WALKAWAY = {
    "no_item": "Won, nothing picked",
    "cancelled": "Cancelled",
    "payment_failed": "Payment failed",
    "unpaid": "Not in the payment file",
    "unconfirmed": "Win not confirmed (in Review)",
}


def _whatnot_giveaways_for(shows: list[Show]) -> dict[int, int]:
    """show id → giveaways Whatnot's own orders list for it (missing: none read yet, so the
    chat's count is used). The chat names a giveaway winner only when the host or Whatnot
    types it; on 2026-11-13 nobody did (0 here against Whatnot's 8). Like the order slips,
    Whatnot's count replaces the chat's when it has one, and it belongs to the first of the
    Whatnot show's app shows only: a second laptop's recording of the same show counts
    none (0, not its chat's), so the show's giveaways are never counted twice.

    A show whose orders were all read after it ended (`whatnot.orders._complete`, the rule
    that lets a sale with no order mean something) and that lists no giveaway has 0, not
    its chat's count: "read, none" is Whatnot's answer, unlike "not read yet"."""
    from ..models import WhatnotOrder, WhatnotShow
    from .whatnot import sync
    from .whatnot.orders import GIVEAWAY, _complete

    linked = {s.id: s.whatnot_show_id for s in shows if s.whatnot_show_id}
    if not linked:
        return {}
    per_ws = dict(
        db.session.execute(
            select(WhatnotShow.id, func.count())
            .select_from(WhatnotOrder)
            .join(
                WhatnotShow,
                (WhatnotShow.organization_id == WhatnotOrder.organization_id)
                & (WhatnotShow.whatnot_id == WhatnotOrder.whatnot_show_id),
            )
            .where(
                WhatnotShow.id.in_(set(linked.values())),
                WhatnotOrder.transaction_type == GIVEAWAY,
                WhatnotOrder.status.not_in(("cancelled", "failed")),
            )
            .group_by(WhatnotShow.id)
        ).all()
    )
    read_in_full = {
        ws.id
        for ws in db.session.scalars(
            select(WhatnotShow).where(WhatnotShow.id.in_(set(linked.values())))
        )
        if _complete(ws)
    }
    first: dict[int, int] = {}
    for org_id in {s.organization_id for s in shows if s.id in linked}:
        first |= sync.first_recordings(org_id, set(linked.values()))
    out = {}
    for sid, ws in linked.items():
        n = int(per_ws.get(ws, 0))
        if n or ws in read_in_full:
            out[sid] = n if first.get(ws) == sid else 0
    return out


def winners_without_purchase(show: Show) -> list[dict]:
    """Every buyer who won something in the show and has nothing to pack for it: a win with
    no item picked, a cancelled or failed sale, a sale the payment file did not cover, or a
    win the rules could not trust (a viewer-shaped line waiting in Review). One row per
    sale (or per unconfirmed line), chat line number included so it can be checked."""
    unpaid = set(
        db.session.scalars(
            select(ReviewItem.sale_id).where(
                ReviewItem.show_id == show.id,
                ReviewItem.reason == "no_payment_record",
                ReviewItem.status == ReviewStatus.open,
            )
        )
    )
    rows: list[dict] = []
    sales = db.session.scalars(
        select(Sale)
        .where(Sale.show_id == show.id)
        .options(
            selectinload(Sale.sku).selectinload(Sku.product),
            selectinload(Sale.event).selectinload(ParsedEvent.message),
        )
        .order_by(Sale.id)
    ).all()
    for s in sales:
        if s.status in LOST:
            outcome = s.status.value
        elif s.sku_id is None and not s.item_text and s.status in STANDING:
            outcome = "no_item"  # also absent from the payment file, but this says why
        elif s.id in unpaid:
            outcome = "unpaid"
        else:
            continue
        rows.append(
            {
                "buyer": s.buyer_username,
                "outcome": outcome,
                "label": WALKAWAY[outcome],
                "item": s.sku.product.name if s.sku else s.item_text,
                "quantity": s.quantity,
                "seq": s.event.message.seq if s.event else None,
                "saleId": s.id,
                "note": s.status_reason or "",
            }
        )
    confirmed = select(Sale.event_id).where(Sale.show_id == show.id, Sale.event_id.is_not(None))
    pending = db.session.scalars(
        select(ParsedEvent)
        .where(
            ParsedEvent.show_id == show.id,
            ParsedEvent.kind == EventKind.sale,
            ParsedEvent.confidence < 0.8,
            ParsedEvent.id.not_in(confirmed),
        )
        .options(selectinload(ParsedEvent.message))
        .order_by(ParsedEvent.id)
    ).all()
    # A chat line about a win, for a buyer the video player already recorded winning, is the
    # same win told twice (it waits in Review as a possible duplicate), not a walk-away.
    player_buyers = {
        s.buyer_username.lower()
        for s in sales
        if s.event is not None and s.event.rule == "player_win" and s.status in STANDING
    }
    for ev in pending:
        if ev.message.source == "chat" and ev.buyer_username.lower() in player_buyers:
            continue
        rows.append(
            {
                "buyer": ev.buyer_username,
                "outcome": "unconfirmed",
                "label": WALKAWAY["unconfirmed"],
                "item": ev.item_text,
                "quantity": ev.quantity,
                "seq": ev.message.seq,
                "saleId": None,
                "note": ev.message.raw_text,
            }
        )
    order = list(WALKAWAY)
    rows.sort(key=lambda r: (order.index(r["outcome"]), r["seq"] or 0))
    return rows


def top_buyers(org_id: int, *, show_id: int | None = None, limit: int = 10) -> list[dict]:
    q = (
        select(
            Sale.buyer_username,
            func.sum(Sale.quantity),
            _rev(PAID),
            func.count(func.distinct(Sale.show_id)),
        )
        .where(Sale.organization_id == org_id, Sale.status.in_(STANDING))
        .group_by(Sale.buyer_username)
        .order_by(func.sum(Sale.quantity).desc(), Sale.buyer_username)
        .limit(limit)
    )
    if show_id:
        q = q.where(Sale.show_id == show_id)
    out = [
        {"buyer": b, "items": int(n), "paidCents": int(r), "shows": int(s)}
        for b, n, r, s in db.session.execute(q).all()
    ]
    # A win settled with no product is paid, at what Whatnot charged (`_settled_charged`).
    rows = {r["buyer"]: r for r in out}
    if rows:
        for sale, cents in _settled_charged(
            Sale.organization_id == org_id,
            Sale.buyer_username.in_(list(rows)),
            *([Sale.show_id == show_id] if show_id else []),
        ):
            if sale.buyer_username in rows:
                rows[sale.buyer_username]["paidCents"] += cents
    return out


def held_since(org_id: int, name_col, date_col):
    """True for a row that belongs to whoever holds its buyer name now. A name that came
    to its holder from a different Whatnot account (`BuyerName.since_date`) leaves what
    was won under it before that show date out: those wins were the earlier account's."""
    return ~(
        select(BuyerName.id)
        .where(
            BuyerName.organization_id == org_id,
            BuyerName.name_lower == func.lower(name_col),
            BuyerName.since_date.is_not(None),
            date_col < BuyerName.since_date,
        )
        .exists()
    )


def buyer_figures(
    org_id: int, names: list[str] | None = None, *, before: date | None = None
) -> dict[str, dict]:
    """What each buyer name won, paid for and lost, keyed by the name in lower case (a
    buyer who changed their name is two keys; `services/buyers.py` adds them up).

    Items are what still stands (as on the dashboard), spend is what was paid, and a
    "show" is a show date: two recordings of one evening count once. `before` keeps only
    shows dated earlier than it ("had they bought before tonight?")."""
    name = func.lower(Sale.buyer_username)
    standing = Sale.status.in_(STANDING)
    q = (
        select(
            name,
            func.max(Sale.buyer_username),
            _qty(STANDING),
            _rev(PAID),
            func.array_agg(func.distinct(Show.show_date)).filter(standing),
            func.count().filter(Sale.status == SaleStatus.cancelled),
            func.count().filter(Sale.status == SaleStatus.payment_failed),
        )
        .join(Show, Show.id == Sale.show_id)
        .where(
            Sale.organization_id == org_id,
            Sale.buyer_username != "",
            held_since(org_id, Sale.buyer_username, Show.show_date),
        )
        .group_by(name)
    )
    if names is not None:
        q = q.where(name.in_(names))
    if before is not None:
        q = q.where(Show.show_date < before)
    out = {
        key: {
            "username": written,
            "items": int(items),
            "paidCents": int(paid),
            "dates": set(dates or ()),
            "cancelled": int(cancelled),
            "failed": int(failed),
        }
        for key, written, items, paid, dates, cancelled, failed in db.session.execute(q).all()
    }
    # A win settled with no product is paid, at what Whatnot charged (`_settled_charged`),
    # under the same rules as the rest: whoever holds the name now, shows before `before`.
    if out:
        kept = (
            select(Show.id)
            .where(
                Show.id == Sale.show_id,
                held_since(org_id, Sale.buyer_username, Show.show_date),
                *([Show.show_date < before] if before is not None else []),
            )
            .exists()
        )
        for sale, cents in _settled_charged(
            Sale.organization_id == org_id,
            Sale.buyer_username != "",
            kept,
            *([name.in_(names)] if names is not None else []),
        ):
            row = out.get(sale.buyer_username.lower())
            if row is not None:
                row["paidCents"] += cents
    return out


def buyer_gifts(org_id: int, names: list[str]) -> int:
    """Giveaways these names won. Only what the host or the platform said, like the
    dashboard's tile: a viewer typing "won the giveaway!" is not a win."""
    if not names:
        return 0
    return int(
        db.session.scalar(
            select(func.count())
            .select_from(ParsedEvent)
            # By show, which the (show, kind) index covers; never the whole table.
            .join(Show, Show.id == ParsedEvent.show_id)
            .where(
                Show.organization_id == org_id,
                ParsedEvent.kind == EventKind.gift,
                ParsedEvent.confidence >= 0.8,
                func.lower(ParsedEvent.buyer_username).in_(names),
                held_since(org_id, ParsedEvent.buyer_username, Show.show_date),
            )
        )
        or 0
    )


def top_skus(org_id: int, *, show_id: int | None = None, limit: int = 10) -> list[dict]:
    from . import sale_items

    # Per product of each sale: a win with two products counts under both, its price
    # split between them (sale_items.split), so the products add up to the show's total.
    line = sale_items.lines()
    paid = func.coalesce(func.sum(case((Sale.status.in_(PAID), line.c.share), else_=0)), 0)
    q = (
        select(Sku, Product.name, func.sum(line.c.quantity), paid)
        .join(line, line.c.sku_id == Sku.id)
        .join(Sale, Sale.id == line.c.sale_id)
        .join(Product, Product.id == Sku.product_id)
        .where(Sale.organization_id == org_id, Sale.status.in_(STANDING))
        .group_by(Sku.id, Product.name)
        .order_by(func.sum(line.c.quantity).desc(), Sku.code)
        .limit(limit)
    )
    if show_id:
        q = q.where(Sale.show_id == show_id)
    out = []
    for sku, pname, n, r in db.session.execute(q).all():
        sold = int(n)
        left = max(0, sku.available)  # an oversold SKU is 100% sold through, not >100%
        out.append(
            {
                "skuId": sku.id,
                "code": sku.code,
                "product": pname,
                "variant": sku.name,
                "sold": sold,
                "paidCents": int(r),
                "available": sku.available,
                "short": sku.short,
                "sellThrough": round(sold / (sold + left), 3) if sold + left else None,
            }
        )
    return out


def shows_table(
    org_id: int, *, limit: int = 30, since: date | None = None, until: date | None = None
) -> list[dict]:
    q = select(Show).where(Show.organization_id == org_id)
    if since:
        q = q.where(Show.show_date >= since)
    if until:
        q = q.where(Show.show_date <= until)
    shows = db.session.scalars(q.order_by(Show.started_at.desc()).limit(limit)).all()
    return tiles_for(list(shows))


def totals(rows: list[dict]) -> dict:
    keys = (
        "messages",
        "itemsSold",
        "buyers",
        "red",
        "bundles",
        "ultra",
        "mega",
        "quickHit",
        "gifts",
        "noPicks",
        "noWinner",
        "cancelled",
        "revenuePaidCents",
        "revenuePendingCents",
        "toPick",
        "revenueToPickCents",
        "revenueSoldCents",
        "toFulfil",
        "openReviews",
    )
    return {k: sum(r[k] for r in rows) for k in keys} | {"shows": len(rows)}


FULFIL = (OrderStatus.paid, OrderStatus.picking, OrderStatus.packed)


def overview(org_id: int) -> dict:
    rows = shows_table(org_id)
    low = _low_stock(org_id)
    # Shows with money still on the table: older sales still reserved, no payment file applied.
    unreconciled = [
        {
            "showId": r["showId"],
            "date": r["date"],
            "pendingCents": r["revenuePendingCents"],
            "openSales": r["orders"].get("open", 0),
        }
        for r in rows
        if r["revenuePendingCents"] > 0 and not r["live"]
    ]
    live = next((r for r in rows if r["live"]), None)
    if live is not None:
        live = {**live, "pace": chat_pace(live["showId"])}
    fulfil_items, fulfil_oldest = fulfil_summary(org_id)
    from .whatnot import watch

    return {
        "shows": rows,
        "totals": totals(rows),
        "topBuyers": top_buyers(org_id),
        "topSkus": top_skus(org_id),
        "lowStock": low,
        "attention": {
            "openReviews": sum(r["openReviews"] for r in rows),
            "reviewReasons": review_reasons(org_id),
            "toFulfil": sum(r["toFulfil"] for r in rows),
            "fulfilItems": fulfil_items,
            "fulfilOldestShow": fulfil_oldest,
            "lowStock": len(low),
            "oversold": [s for s in low if s["short"]],
            "unreconciledShows": unreconciled,
            "live": live,
            # Whatnot says a show is live and no laptop is recording it (well).
            "liveGaps": watch.live_gaps(org_id),
        },
    }


def counts(org_id: int) -> dict:
    """Cheap numbers for the sidebar badges (every page loads them)."""
    reviews = db.session.scalar(
        select(func.count())
        .select_from(ReviewItem)
        .where(ReviewItem.organization_id == org_id, ReviewItem.status == ReviewStatus.open)
    )
    to_fulfil = db.session.scalar(
        select(func.count())
        .select_from(Order)
        .where(Order.organization_id == org_id, Order.status.in_(FULFIL))
    )
    cutoff = datetime.now(UTC) - LIVE_WINDOW
    live = db.session.scalar(
        select(func.count())
        .select_from(Show)
        .where(Show.organization_id == org_id, Show.updated_at >= cutoff)
    )
    # The Whatnot connection stopped working (a rejected token, a missing permission):
    # every page says so, because sales and shipments then stop arriving on their own.
    from .whatnot.orders import BLIND

    whatnot_problem = db.session.scalar(
        select(func.count())
        .select_from(WhatnotConnection)
        .where(
            WhatnotConnection.organization_id == org_id,
            WhatnotConnection.disconnected_at.is_(None),
            WhatnotConnection.problem.in_(BLIND),
        )
    )
    from .whatnot import watch

    return {
        "openReviews": reviews or 0,
        "toFulfil": to_fulfil or 0,
        "live": bool(live),
        "whatnotProblem": bool(whatnot_problem),
        # Reads that keep failing, or orders behind a show (`whatnot.watch.notice`): words
        # on every page, for every role.
        "whatnotNotice": watch.notice(org_id),
    }


def review_reasons(org_id: int) -> dict[str, int]:
    rows = db.session.execute(
        select(ReviewItem.reason, func.count())
        .where(ReviewItem.organization_id == org_id, ReviewItem.status == ReviewStatus.open)
        .group_by(ReviewItem.reason)
    ).all()
    return {reason: int(n) for reason, n in rows}


def fulfil_summary(org_id: int) -> tuple[int, str | None]:
    """Items in paid-but-unshipped orders, and the date of the oldest show they come from."""
    items, oldest = db.session.execute(
        select(func.coalesce(func.sum(Sale.quantity), 0), func.min(Show.show_date))
        .join(Order, Order.id == Sale.order_id)
        .join(Show, Show.id == Sale.show_id)
        .where(Order.organization_id == org_id, Order.status.in_(FULFIL), Sale.status.in_(PAID))
    ).one()
    return int(items), oldest.isoformat() if oldest else None


def chat_pace(show_id: int, minutes: int = 30) -> list[int]:
    """Messages per minute over the last `minutes` of the show's chat, oldest first."""
    last = db.session.scalar(
        select(func.max(ChatMessage.captured_at)).where(ChatMessage.show_id == show_id)
    )
    buckets = [0] * minutes
    if last is None:
        return buckets
    start = last - timedelta(minutes=minutes)
    stamps = db.session.scalars(
        select(ChatMessage.captured_at).where(
            ChatMessage.show_id == show_id, ChatMessage.captured_at > start
        )
    ).all()
    for ts in stamps:
        i = min(minutes - 1, int((ts - start).total_seconds() // 60))
        buckets[i] += 1
    return buckets


def _low_stock(org_id: int) -> list[dict]:
    """SKUs at or under their low line, most short first (oversold SKUs have available < 0)."""
    skus = db.session.scalars(
        select(Sku)
        .where(
            Sku.organization_id == org_id,
            Sku.active.is_(True),
            Sku.on_hand - Sku.reserved <= Sku.low_stock_at,
        )
        .options(selectinload(Sku.product))
        .order_by(Sku.on_hand - Sku.reserved, Sku.code)
        .limit(20)
    ).all()
    from . import sale_items

    line = sale_items.lines()
    sold = dict(
        db.session.execute(
            select(line.c.sku_id, func.sum(line.c.quantity))
            .join(Sale, Sale.id == line.c.sale_id)
            .where(line.c.sku_id.in_([s.id for s in skus] or [0]), Sale.status.in_(STANDING))
            .group_by(line.c.sku_id)
        ).all()
    )
    return [
        {
            "skuId": s.id,
            "code": s.code,
            "product": s.product.name,
            "available": s.available,
            "short": s.short,
            "lowAt": s.low_stock_at,
            "sold": int(sold.get(s.id, 0)),
        }
        for s in skus
    ]


# ---------- Whatnot's own numbers (services/whatnot/results.py reads them) ----------


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(w.title() for w in rest)


def whatnot_show(show: Show) -> dict | None:
    """What Whatnot itself says about the show: its results (viewers, reach, buyers, sales)
    and its ledger (earnings, fees, refunds, tips). None when the show is not matched to a
    show on Whatnot. Shown as Whatnot states them; nothing here is worked out by the app
    except sums of Whatnot's own lines."""
    from ..models import WhatnotShow
    from .whatnot import connection, results

    ws = db.session.get(WhatnotShow, show.whatnot_show_id) if show.whatnot_show_id else None
    if ws is None:
        return None
    # The show's own account's reading: the other account's token may read reports or not.
    state = connection.sync_state(show.organization_id, "analytics", ws.connection_id)
    return {
        "title": ws.title,
        # The access token may not read reports: the page says so instead of "not yet".
        "resultsNotAllowed": (state.last_error or "").startswith("Forbidden"),
        "resultsStatus": ws.analytics_status,
        "resultsAt": ws.analytics_at.isoformat() if ws.analytics_at else None,
        "results": {_camel(k): v for k, v in (ws.analytics or {}).items()} or None,
        "ledger": results.figures(show.organization_id, whatnot_show_id=ws.whatnot_id),
    }


def whatnot_ledger(org_id: int, *, days: int = 30, shows: int = 12) -> dict:
    """Reports → Whatnot's ledger: the last `days` days as Whatnot states them, and the
    net of each recent show."""
    from ..models import WhatnotLedgerEntry, WhatnotShow
    from .whatnot import results

    since = datetime.now(UTC) - timedelta(days=days)
    start = func.coalesce(WhatnotShow.started_at, WhatnotShow.scheduled_start_at)
    rows = db.session.execute(
        select(WhatnotShow.id, WhatnotShow.whatnot_id, WhatnotShow.title, start)
        .where(
            WhatnotShow.organization_id == org_id,
            select(WhatnotLedgerEntry.id)
            .where(
                WhatnotLedgerEntry.organization_id == org_id,
                WhatnotLedgerEntry.whatnot_show_id == WhatnotShow.whatnot_id,
            )
            .exists(),
        )
        .order_by(start.desc().nulls_last(), WhatnotShow.id.desc())
        .limit(shows)
    ).all()
    # Each show's figures exactly as its own page shows them (results.figures), so the
    # list and the page can never disagree.
    nets = {ws_id: results.figures(org_id, whatnot_show_id=wid) for ws_id, wid, _, _ in rows}
    # The app's own page for each (its first recording), when there is one.
    local = dict(
        db.session.execute(
            select(Show.whatnot_show_id, func.min(Show.id))
            .where(Show.organization_id == org_id, Show.whatnot_show_id.in_([r[0] for r in rows]))
            .group_by(Show.whatnot_show_id)
        ).all()
    )
    return {
        **results.status(org_id),
        "days": days,
        "recent": results.figures(org_id, since=since),
        "shows": [
            {
                "showId": local.get(ws_id),
                "title": title,
                "startedAt": began.isoformat() if began else None,
                "netCents": nets[ws_id]["netCents"],
                "lines": sum(k["lines"] for k in nets[ws_id]["kinds"]),
            }
            for ws_id, _, title, began in rows
            if nets[ws_id] is not None
        ],
    }


# ---------- the dashboard's money, as Whatnot states it ----------

PERIODS = (7, 30, 90)  # days the dashboard can show
WHATNOT_FEES = ("commission", "commission_tax", "processing_fee", "processing_fee_tax")
RECENT_SHOWS = 30  # shows_table's default: the dashboard's Shows card


def _round_div(total: int, n: int) -> int:
    """total / n in whole cents, half up, without a float (total is never negative)."""
    return (2 * total + n) // (2 * n) if n else 0


def whatnot_money(org_id: int, *, days: int = 30) -> dict:
    """The dashboard's money for those who may read reports, as Whatnot states it: what
    its orders of the last `days` days sold (paid, and payment still being taken), how much
    of it came from new and from returning customers, who spent most, each recent show's
    sales, and its ledger's net and fees for the same days.

    Whatnot decides what was sold and whether it was paid, so nothing here is the app's
    own count of sales. Sales are the orders' item subtotals (no shipping, no tax);
    the shipping buyers paid on those same orders is said beside them, with the two
    together (what Whatnot's own screens read: sales plus shipping), never added into Sales;
    giveaways are counted, never added in. Failed payments are left out (Javier's call,
    2026-11-14): a failed order is not a sale. Only the shop's currency is added up: orders
    in any other are counted and said. The net is the ledger's (`results.figures`), never
    worked out from the fee columns. {"connected": False} without a working connection:
    the page then shows the app's own numbers."""
    from ..models import WhatnotOrder, WhatnotOrderItem, WhatnotShow, WhatnotSyncState
    from .whatnot import backfill, connection, results
    from .whatnot.orders import GIVEAWAY, PAYMENT

    conn = connection.active(org_id)
    if conn is None:
        return {"connected": False}
    o = WhatnotOrder
    currency = conn.currency or "USD"
    since = datetime.now(UTC) - timedelta(days=days)
    paid = tuple(s for s, meaning in PAYMENT.items() if meaning == "paid")
    void = ("cancelled",)
    mine = o.currency.is_(None) | (o.currency == currency)
    sale = func.coalesce(o.transaction_type, "") != GIVEAWAY
    in_period = (o.organization_id == org_id, o.ordered_at >= since)

    def bucket(statuses):
        cond = mine & sale & o.status.in_(statuses)
        return func.count().filter(cond), func.coalesce(func.sum(o.subtotal_cents).filter(cond), 0)

    (
        paid_n, paid_cents, priced_n, pending_n, pending_cents,
        cancelled_n, cancelled_cents, giveaways, other,
        paid_discount, cancelled_discount, shipping,
    ) = db.session.execute(
        select(
            *bucket(paid),
            # An order Whatnot gave no amount for adds nothing: it must not lower the average.
            func.count().filter(mine & sale & o.status.in_(paid) & o.subtotal_cents.is_not(None)),
            *bucket(("pending",)),
            *bucket(void),
            func.count().filter(~sale & o.status.not_in(("cancelled", "failed"))),
            func.count().filter(~mine),
            # What Whatnot took off before it stated these prices (`applied_discount`): the
            # item subtotals are already after it, its "Gross Sales" is before it.
            func.coalesce(func.sum(o.discount_cents).filter(mine & sale & o.status.in_(paid)), 0),
            func.coalesce(func.sum(o.discount_cents).filter(mine & sale & o.status.in_(void)), 0),
            # The shipping the same paid orders charged their buyers (an order Whatnot gave
            # none for adds nothing): beside the sales, never in them.
            func.coalesce(func.sum(o.shipping_cents).filter(mine & sale & o.status.in_(paid)), 0),
        ).where(*in_period)
    ).one()  # fmt: skip
    items = db.session.scalar(
        select(func.coalesce(func.sum(WhatnotOrderItem.quantity), 0))
        .join(o, o.id == WhatnotOrderItem.order_id)
        .where(*in_period, mine, sale, o.status.in_(paid))
    )
    # When Whatnot's orders were last read (the timer's read, or a show's own read), and
    # which days the app has proved it holds every order of (the older-orders backfill; None
    # until it has run to its end once).
    states = {
        resource: (ok, counts)
        for resource, ok, counts in db.session.execute(
            select(
                WhatnotSyncState.resource, WhatnotSyncState.last_ok_at, WhatnotSyncState.counts
            ).where(
                WhatnotSyncState.organization_id == org_id,
                WhatnotSyncState.resource.in_(("orders", backfill.RESOURCE)),
            )
        )
    }
    complete_since, complete_until = backfill.claim(states.get(backfill.RESOURCE, (None, None))[1])
    customers, returning = _customers(org_id, in_period, mine, sale, paid, since, complete_since)
    ledger = results.figures(org_id, since=since)
    reads = [
        states.get("orders", (None, None))[0],
        db.session.scalar(
            select(func.max(WhatnotShow.orders_synced_at)).where(
                WhatnotShow.organization_id == org_id
            )
        ),
    ]
    orders_read = max((t for t in reads if t is not None), default=None)
    return {
        "connected": True,
        "days": days,
        "currency": currency,
        "ordersReadAt": orders_read.isoformat() if orders_read else None,
        # The days the app has proved it holds every order Whatnot has for the shop, from the
        # first to the second (the daily top-up moves the second forward); both None while
        # the older-orders backfill has not finished, when the earlier days may be short.
        "ordersCompleteSince": complete_since,
        "ordersCompleteUntil": complete_until,
        "sales": {
            "paidCents": int(paid_cents),
            "orders": int(paid_n),
            "items": int(items or 0),
            "buyers": customers["new"]["buyers"] + customers["returning"]["buyers"],
            "averageOrderCents": _round_div(int(paid_cents), int(priced_n)),
            "pendingCents": int(pending_cents),
            "pendingOrders": int(pending_n),
            "cancelledCents": int(cancelled_cents),
            "cancelledOrders": int(cancelled_n),
            # Discounts Whatnot took off the paid orders: Sales is after them.
            "discountCents": int(paid_discount),
            # What Whatnot took off the cancelled orders: they are part of the gross, and the
            # words say a cancelled order at the price it had before its discount.
            "cancelledDiscountCents": int(cancelled_discount),
            # Sales before discounts and before cancellations, the way Whatnot's own
            # "Gross Sales" reads: paid + its discounts + cancelled (+ its discounts). Pending
            # and failed orders are not in it, and no failed payment is said anywhere (Javier's
            # call 2026-11-14).
            "grossCents": int(paid_cents)
            + int(paid_discount)
            + int(cancelled_cents)
            + int(cancelled_discount),
            "giveaways": int(giveaways),
            "otherCurrencyOrders": int(other),
            # What Whatnot's own screens add to the item prices: the shipping buyers paid on
            # the same paid orders (no giveaway's, no other currency's), and the two together,
            # so the client can find the figure he reads there. Sales itself stays the items.
            "shippingCents": int(shipping),
            "withShippingCents": int(paid_cents) + int(shipping),
        },
        "customers": customers,
        "ledger": ledger,
        # Whatnot's fees on the orders, as its ledger lists them (the net already has them).
        "feesCents": sum(ledger["fees"][k] for k in WHATNOT_FEES) if ledger else None,
        "ledgerStatus": results.status(org_id),
        "topBuyers": _whatnot_top_buyers(in_period, mine & sale, paid, returning),
        "shows": _whatnot_shows(org_id, mine & sale, paid),
    }


def _customers(
    org_id: int, in_period, mine, sale, paid, since, complete_since: str | None = None
) -> tuple[dict, set[str]]:
    """The period's paid sales split by customer, and the buyers who are returning ones.

    A customer is RETURNING when their Whatnot account has a paid order with the shop from
    before the period, NEW when the first paid order the app holds from them is in it. The
    app holds every Whatnot order only back to `knownSince` (where the older-orders backfill
    read to; until it has finished, the oldest order stored), so a customer whose earlier
    orders are older than that counts as new: once the backfill has finished, an order from
    before that day is not looked at at all, so the sentence on screen stays true. A
    giveaway is not a purchase and makes nobody a customer; an earlier order in another
    currency still does."""
    from ..models import WhatnotOrder as o

    who = _whatnot_buyer()
    is_paid = o.status.in_(paid)
    rows = db.session.execute(
        select(who, func.coalesce(func.sum(o.subtotal_cents), 0), func.count())
        .where(*in_period, mine, sale, is_paid, who.is_not(None))
        .group_by(who)
    ).all()
    from_day = [o.ordered_at >= datetime.fromisoformat(complete_since)] if complete_since else []
    earlier = set(
        db.session.scalars(
            select(who)
            .where(
                o.organization_id == org_id,
                o.ordered_at < since,
                *from_day,
                sale,
                is_paid,
                who.is_not(None),
            )
            .distinct()
        )
    )
    split = {side: {"buyers": 0, "orders": 0, "paidCents": 0} for side in ("new", "returning")}
    returning: set[str] = set()
    for key, cents, n in rows:
        side = "returning" if key in earlier else "new"
        if side == "returning":
            returning.add(key)
        split[side]["buyers"] += 1
        split[side]["orders"] += int(n)
        split[side]["paidCents"] += int(cents)
    # How far back "returning" can see. Once the older-orders backfill has finished, that is
    # where the orders are complete: the oldest stored order says nothing (a stray old row
    # made it Oct 21 while three weeks after it were missing). Until then it is the oldest
    # order the app holds, of any kind.
    if complete_since:
        return {**split, "knownSince": complete_since}, returning
    known = db.session.scalar(select(func.min(o.ordered_at)).where(o.organization_id == org_id))
    return {**split, "knownSince": known.isoformat() if known else None}, returning


def _whatnot_buyer():
    """Who placed a Whatnot order: their Whatnot account, which stays the same when they
    change their username; by name only when an order carries no account."""
    from ..models import WhatnotOrder as o

    return case(
        (o.buyer_id.is_not(None), o.buyer_id),
        (o.buyer_username.is_not(None), func.concat("@", func.lower(o.buyer_username))),
        else_=None,
    )


def _whatnot_top_buyers(
    in_period, counted, paid, returning: set[str], limit: int = 8
) -> list[dict]:
    """The buyers who paid most in the period, each under the name they use now, and
    whether they are returning customers (`_customers`). Whatnot's own account ids stay
    here; the page gets names."""
    from ..models import WhatnotOrder as o

    who = _whatnot_buyer()
    spent = func.coalesce(func.sum(o.subtotal_cents), 0)
    # The name on the buyer's latest order in the period: the name they use now, read in
    # the same pass (an account changes its name rarely, and never mid-period here).
    latest_name = func.array_agg(
        aggregate_order_by(o.buyer_username, o.ordered_at.desc(), o.id.desc()),
        type_=ARRAY(String),
    ).filter(o.buyer_username.is_not(None))[1]
    rows = db.session.execute(
        select(
            who,
            latest_name,
            spent,
            func.count(),
            func.count(func.distinct(o.whatnot_show_id)),
        )
        .where(*in_period, counted, o.status.in_(paid), who.is_not(None))
        .group_by(who)
        .order_by(spent.desc(), who)
        .limit(limit)
    ).all()
    return [
        {
            "buyer": name or "",
            "paidCents": int(cents),
            "orders": int(n),
            "shows": int(shows),
            "returning": key in returning,
        }
        for key, name, cents, n, shows in rows
    ]


def _whatnot_shows(org_id: int, counted, paid) -> list[dict]:
    """Whatnot's sales and the ledger's net for each of the dashboard's recent shows that
    is matched to a show on Whatnot (all its orders, not only the period's)."""
    from ..models import WhatnotOrder as o
    from ..models import WhatnotOrderItem, WhatnotShow
    from .whatnot import results

    recent = db.session.execute(
        select(Show.id, WhatnotShow.whatnot_id)
        .join(WhatnotShow, WhatnotShow.id == Show.whatnot_show_id)
        .where(
            Show.id.in_(
                select(Show.id)
                .where(Show.organization_id == org_id)
                .order_by(Show.started_at.desc())
                .limit(RECENT_SHOWS)
            )
        )
    ).all()
    wids = sorted({wid for _, wid in recent})
    if not wids:
        return []
    of_shows = (o.organization_id == org_id, o.whatnot_show_id.in_(wids), counted)
    is_paid = o.status.in_(paid)
    sold = {
        r.wid: r
        for r in db.session.execute(
            select(
                o.whatnot_show_id.label("wid"),
                func.coalesce(func.sum(o.subtotal_cents).filter(is_paid), 0).label("paid"),
                func.coalesce(func.sum(o.subtotal_cents).filter(o.status == "pending"), 0).label(
                    "pending"
                ),
                func.count().filter(is_paid).label("orders"),
                func.count(func.distinct(_whatnot_buyer())).filter(is_paid).label("buyers"),
            )
            .where(*of_shows)
            .group_by(o.whatnot_show_id)
        )
    }
    items = dict(
        db.session.execute(
            select(o.whatnot_show_id, func.sum(WhatnotOrderItem.quantity))
            .join(o, o.id == WhatnotOrderItem.order_id)
            .where(*of_shows, is_paid)
            .group_by(o.whatnot_show_id)
        ).all()
    )
    nets = results.nets_by_show(org_id, wids)
    # Two laptops can record one Whatnot show: its figures go to its first recording (as on
    # Reports), and the other says which one, so the card never counts a show twice.
    first: dict[str, int] = {}
    for show_id, wid in sorted(recent):
        first.setdefault(wid, show_id)
    out = []
    for show_id, wid in recent:
        if first[wid] != show_id:
            out.append({"showId": show_id, "sameAsShowId": first[wid]})
            continue
        r = sold.get(wid)
        out.append(
            {
                "showId": show_id,
                "paidCents": int(r.paid) if r else 0,
                "pendingCents": int(r.pending) if r else 0,
                "orders": int(r.orders) if r else 0,
                "items": int(items.get(wid) or 0),
                "buyers": int(r.buyers) if r else 0,
                "netCents": nets.get(wid),
            }
        )
    return out
