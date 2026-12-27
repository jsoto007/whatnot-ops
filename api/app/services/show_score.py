"""How well the app read a show: of the wins that stand, how many it got right with nobody
correcting it. Derived on every read from what is already recorded (sales, Review decisions,
the audit log, Whatnot's orders); nothing is stored, nothing is changed, no money is in it.

Every standing win of a show is in exactly one group:

- `auto`: it has its product and no person ever decided anything about it;
- `confirmed`: a person only accepted the product the app had suggested;
- `byHand`: a person decided it (named or changed the product, answered a question about it);
- `waiting`: a question about it is still open, or it has no product yet;
- `leftUnnamed`: its parcel left and nobody ever named the product, so stock is not right.

`missed` is beside them: orders Whatnot holds as paid with no sale here. It is None (not known,
never 0) until every order of the show was read after it ended and the orders were applied.

The score is (auto + confirmed) of all of those, rounded down, so 100 means every one. A show
still on, or with no win, has none. Cancelled and declined wins are left out: a buyer backing
out says nothing about how the show was read.
"""

from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import String, cast, func, or_, select

from ..db import db
from ..models import (
    AuditLog,
    ChatMessage,
    InventoryMovement,
    MovementKind,
    ReviewItem,
    ReviewStatus,
    Sale,
    SaleItem,
    SaleStatus,
    Show,
    WhatnotOrder,
    WhatnotOrderItem,
    WhatnotShow,
)
from . import orders, refunds
from .orders import STANDING, WHATNOT_PAID

#: The Shows list scores this many shows, the newest that sold anything.
LISTED = 30
#: A show not matched to Whatnot is over once its chat has been quiet this long.
QUIET = timedelta(hours=1)

# Review items that are news for the packer or the seller's own refund, not a question about
# how the win was read.
_NOT_ABOUT_THE_READING = (
    refunds.REASON,
    "swapped_after_picking",
    "won_after_shipping",
    "closed_after_picking",
)
_CHANGES = ("sale.product_changed", "sale.product_added", "sale.product_removed")

AUTO, CONFIRMED, BY_HAND = "auto", "confirmed", "byHand"
WAITING, LEFT_UNNAMED = "waiting", "leftUnnamed"


def of_show(show: Show) -> dict | None:
    return of_shows([show])[show.id]


def latest(org_id: int) -> dict[int, dict]:
    """The scores of the shop's newest shows that sold anything (show id → score)."""
    shows = db.session.scalars(
        select(Show)
        .where(
            Show.organization_id == org_id,
            select(Sale.id).where(Sale.show_id == Show.id).exists(),
        )
        .order_by(Show.started_at.desc())
        .limit(LISTED)
    ).all()
    return {i: score for i, score in of_shows(list(shows)).items() if score is not None}


def of_shows(shows: list[Show]) -> dict[int, dict | None]:
    """Show id → its score, for many shows of ONE shop in a fixed number of queries. None: no
    win stands and none was missed."""
    ids = [s.id for s in shows]
    if not ids:
        return {}
    finished, ended = _ended(shows)
    wins = dict(
        db.session.execute(
            select(Sale.show_id, func.count())
            .where(Sale.show_id.in_(ids), Sale.status.in_(STANDING))
            .group_by(Sale.show_id)
        ).all()
    )
    groups, wrong = _groups(shows)
    missed = _missed(shows)
    unheard = _only_from_orders(ids)
    stock = _stock_off(shows, ended)
    out: dict[int, dict | None] = {}
    for show in shows:
        n, gone = int(wins.get(show.id, 0)), missed.get(show.id)
        if not n and not gone:
            out[show.id] = None
            continue
        g = groups[show.id]
        # Whatever nobody touched and nothing asks about is the app's own work.
        auto = n - sum(g.values())
        total = n + (gone or 0)
        over = show.id in finished
        out[show.id] = {
            "over": over,
            # Only of the wins recorded here while `missed` is None: the screens say so.
            "percent": 100 * (auto + g[CONFIRMED]) // total if over else None,
            # Nothing was, or still is, to put right by hand. Never said while Whatnot's own
            # list of the show's orders has not been held against the sales.
            "clean": over and gone == 0 and auto + g[CONFIRMED] == total,
            "wins": n,
            AUTO: auto,
            CONFIRMED: g[CONFIRMED],
            BY_HAND: g[BY_HAND],
            WAITING: g[WAITING],
            LEFT_UNNAMED: g[LEFT_UNNAMED],
            "missed": gone,
            # Of `byHand`: the app had suggested another product.
            "wrongSuggestion": wrong[show.id],
            # Wins the laptop's chat never showed; None for a show with no chat.
            "notInChat": unheard.get(show.id),
            # Products of the show that a later count corrected; None when none was.
            "stockOff": stock.get(show.id),
        }
    return out


def _ended(shows: list[Show]) -> tuple[set[int], dict[int, datetime]]:
    """The ids of the shows that are over, and show id → when it ended, once that moment is
    known and has passed (a show Whatnot calls ended with no end time is over before it).
    Whatnot's show decides (`showend`: one scheduled or cancelled there is never over); only a
    recording tied to none is over once its chat went quiet."""
    from .whatnot import showend

    now = datetime.now(UTC)
    ws_ids = {s.whatnot_show_id for s in shows if s.whatnot_show_id}
    linked = (
        {w.id: w for w in db.session.scalars(select(WhatnotShow).where(WhatnotShow.id.in_(ws_ids)))}
        if ws_ids
        else {}
    )
    found = showend.endings(linked.values(), now)
    over: set[int] = set()
    ended: dict[int, datetime] = {}
    for show in shows:
        ws = linked.get(show.whatnot_show_id)
        if ws is not None:
            ending = found[id(ws)]
            if ending.over:
                over.add(show.id)
            at = showend.passed(ending, now)
        else:
            at = show.updated_at if show.updated_at < now - QUIET else None
        if at is not None:
            over.add(show.id)
            ended[show.id] = at
    return over, ended


def _groups(shows: list[Show]) -> tuple[dict[int, Counter], Counter]:
    """Show id → how many of its standing wins are in each group but `auto`; and, per show,
    how many wins a person gave another product than the app had suggested."""
    ids = [s.id for s in shows]
    standing = (Sale.show_id.in_(ids), Sale.status.in_(STANDING))
    show_of: dict[int, int] = {}
    waiting: set[int] = set()
    decided: set[int] = set()
    accepted: set[int] = set()
    wrong_sales: set[int] = set()

    # A line a person recorded as a sale names it only in the decision: its item has no sale.
    tied = func.coalesce(
        cast(ReviewItem.sale_id, String), ReviewItem.resolution["saleId"].as_string()
    )
    r = ReviewItem
    for sale_id, show_id, status, did, chose, offer, offered, colour_open in db.session.execute(
        select(
            Sale.id,
            Sale.show_id,
            r.status,
            r.resolution["action"].as_string(),
            r.resolution["skuId"].as_string(),
            r.proposal["action"].as_string(),
            r.proposal["skuId"].as_string(),
            r.proposal[("pick", "colourOpen")].as_string(),
        )
        .join(Sale, cast(Sale.id, String) == tied)
        .where(
            *standing,
            r.organization_id == shows[0].organization_id,
            r.created_at >= min(s.started_at for s in shows),
            r.reason.not_in(_NOT_ABOUT_THE_READING),
            or_(r.status == ReviewStatus.open, r.resolved_by_id.is_not(None)),
        )
    ):
        show_of[sale_id] = show_id
        if status is ReviewStatus.open:
            waiting.add(sale_id)
            continue
        named = did == "assign_sku" and offer == "assign_sku" and offered is not None
        if named and chose == offered:
            accepted.add(sale_id)
            continue
        decided.add(sale_id)
        # A product suggested with its colour left open was never a full answer.
        if named and colour_open != "true":
            wrong_sales.add(sale_id)

    for sale_id, show_id in db.session.execute(
        select(Sale.id, Sale.show_id)
        .join(AuditLog, AuditLog.target_id == cast(Sale.id, String))
        .where(
            *standing,
            AuditLog.organization_id == shows[0].organization_id,
            AuditLog.created_at >= min(s.started_at for s in shows),
            AuditLog.action.in_(_CHANGES),
            AuditLog.target_type == "sale",
            AuditLog.actor_type == "user",
        )
        .distinct()
    ):
        show_of[sale_id] = show_id
        decided.add(sale_id)

    unnamed = db.session.scalars(
        select(Sale).where(
            Sale.show_id.in_(ids), Sale.status == SaleStatus.detected, Sale.sku_id.is_(None)
        )
    ).all()
    left = orders.left_unnamed_ids(unnamed)
    settled = orders.settled_unnamed_ids(unnamed)
    for sale in unnamed:
        show_of[sale.id] = sale.show_id
        if sale.id not in settled and sale.id not in left:
            waiting.add(sale.id)

    groups: dict[int, Counter] = defaultdict(Counter)
    wrong: Counter = Counter()
    for sale_id, show_id in show_of.items():
        if sale_id in left:
            group = LEFT_UNNAMED
        elif sale_id in waiting:
            group = WAITING
        elif sale_id in decided:
            group = BY_HAND
            wrong[show_id] += sale_id in wrong_sales
        elif sale_id in accepted:
            group = CONFIRMED
        else:
            continue  # settled by itself
        groups[show_id][group] += 1
    return groups, wrong


def _missed(shows: list[Show]) -> dict[int, int]:
    """Show id → the orders Whatnot holds as paid that have no sale here. Only for the first
    recording of a Whatnot show (the others would count them again: they say 0), only once
    every order was read after the end (`whatnot.orders._complete`) and the orders were tied to
    sales at least once: before that a missing sale means nothing."""
    from .whatnot import sync
    from .whatnot.orders import GIVEAWAY, _complete

    linked = {s.id: s.whatnot_show_id for s in shows if s.whatnot_show_id}
    if not linked:
        return {}
    tied = (
        select(WhatnotOrderItem.id)
        .where(WhatnotOrderItem.order_id == WhatnotOrder.id, WhatnotOrderItem.sale_id.is_not(None))
        .exists()
    )
    known = (
        select(Sale.id)
        .where(
            Sale.organization_id == WhatnotOrder.organization_id,
            Sale.show_id.in_(
                select(Show.id).where(Show.whatnot_show_id == WhatnotShow.id).correlate(WhatnotShow)
            ),
            Sale.external_order_id == WhatnotOrder.whatnot_id,
        )
        .exists()
    )
    found = {
        ws_id: (int(n), int(matched))
        for ws_id, n, matched in db.session.execute(
            select(
                WhatnotShow.id,
                func.count().filter(~tied, ~known),
                func.count().filter(tied),
            )
            .select_from(WhatnotOrder)
            .join(
                WhatnotShow,
                (WhatnotShow.organization_id == WhatnotOrder.organization_id)
                & (WhatnotShow.whatnot_id == WhatnotOrder.whatnot_show_id),
            )
            .where(
                WhatnotShow.id.in_(set(linked.values())),
                WhatnotOrder.transaction_type.is_distinct_from(GIVEAWAY),
                WhatnotOrder.status.in_(WHATNOT_PAID),
            )
            .group_by(WhatnotShow.id)
        )
    }
    first = sync.first_recordings(shows[0].organization_id, set(linked.values()))
    read = {
        ws.id
        for ws in db.session.scalars(
            select(WhatnotShow).where(WhatnotShow.id.in_(set(linked.values())))
        )
        if _complete(ws)
    }
    out = {}
    for show_id, ws_id in linked.items():
        n, matched = found.get(ws_id, (0, 0))
        if ws_id in read and matched:
            out[show_id] = n if first.get(ws_id) == show_id else 0
    return out


def _only_from_orders(ids: list[int]) -> dict[int, int]:
    """Show id → standing wins that came from Whatnot's order and that no chat or player line
    ever showed, for the shows a laptop recorded."""
    return {
        show_id: int(n)
        for show_id, n in db.session.execute(
            select(
                Sale.show_id,
                func.count().filter(Sale.event_id.is_(None), Sale.external_order_id.is_not(None)),
            )
            .where(
                Sale.show_id.in_(ids),
                Sale.status.in_(STANDING),
                select(ChatMessage.id).where(ChatMessage.show_id == Sale.show_id).exists(),
            )
            .group_by(Sale.show_id)
        )
    }


def _stock_off(shows: list[Show], ended: dict[int, datetime]) -> dict[int, dict]:
    """Show id → the products it sold that a count corrected after it ended and before the
    shop's next show began ({"products", "units"}). A count can be off for other reasons
    (breakage, an earlier show), so this is told beside the score and is no part of it."""
    if not ended:
        return {}
    org_id = shows[0].organization_id
    counts = db.session.execute(
        select(InventoryMovement.sku_id, InventoryMovement.quantity, InventoryMovement.created_at)
        .where(
            InventoryMovement.organization_id == org_id,
            InventoryMovement.kind == MovementKind.adjust,
            InventoryMovement.source_type == "count",
            InventoryMovement.created_at > min(ended.values()),
        )
        .order_by(InventoryMovement.created_at)
    ).all()
    if not counts:
        return {}
    sold: dict[int, set[int]] = defaultdict(set)
    for show_id, sku_id in db.session.execute(
        select(Sale.show_id, SaleItem.sku_id)
        .join(SaleItem, SaleItem.sale_id == Sale.id)
        .where(
            Sale.show_id.in_(ended),
            Sale.status.in_(STANDING),
            SaleItem.closed_at.is_(None),
        )
        .distinct()
    ):
        sold[show_id].add(sku_id)
    starts = sorted(
        db.session.scalars(
            select(Show.started_at).where(
                Show.organization_id == org_id, Show.started_at > min(ended.values())
            )
        )
    )
    out = {}
    for show_id, end in ended.items():
        i = bisect_right(starts, end)
        until = starts[i] if i < len(starts) else None
        net: Counter = Counter()
        for sku_id, quantity, at in counts:
            if sku_id in sold[show_id] and at > end and (until is None or at < until):
                net[sku_id] += quantity
        off = [abs(q) for q in net.values() if q]
        if off:
            out[show_id] = {"products": len(off), "units": sum(off)}
    return out
