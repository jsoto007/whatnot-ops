"""A cheap "did anything change?" read for the show page (`GET /api/shows/<id>/pulse`).

The page polls this while a show is on and refetches its own data only when `mark` moves, so
a long-lived connection is never held (production has 8 request threads in all). Read only:
it writes nothing and never touches `Show.updated_at` (that column means "chat last arrived").

`mark` covers what the page shows about winnings: the show's sales (new, changed, removed),
the products on them (a change opens a new row and closes the old one), the parsed lines, and
the questions waiting in Review. Chat lines themselves are left out on purpose: they arrive
every second and would refetch the page for nothing.
"""

import hashlib
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, true

from ..db import db
from ..models import ParsedEvent, ReviewItem, ReviewStatus, Sale, SaleItem, Show, WhatnotShow
from .whatnot import showend

#: Chat arrived this recently: the show is live (the same rule as the show page's Live pill).
CHAT_LIVE_FOR = timedelta(minutes=10)


def _sales_of(show_id: int):
    return Sale.show_id == show_id


def mark(show: Show) -> str:
    """One short string that changes whenever the show's winnings change. One statement."""
    sales = (
        select(func.count(), func.coalesce(func.max(Sale.id), 0), func.max(Sale.updated_at))
        .where(_sales_of(show.id))
        .subquery()
    )
    items = (
        select(
            func.count(),
            func.coalesce(func.max(SaleItem.id), 0),
            func.max(SaleItem.closed_at),
        )
        .join(Sale, Sale.id == SaleItem.sale_id)
        .where(_sales_of(show.id))
        .subquery()
    )
    events = (
        select(func.count(), func.coalesce(func.max(ParsedEvent.id), 0))
        .where(ParsedEvent.show_id == show.id)
        .subquery()
    )
    reviews = (
        select(
            func.count(),
            func.coalesce(func.max(ReviewItem.id), 0),
            func.max(ReviewItem.resolved_at),
            # A question reopened keeps its id and its old `resolved_at`: the open count moves.
            func.count().filter(ReviewItem.status == ReviewStatus.open),
        )
        .where(ReviewItem.show_id == show.id)
        .subquery()
    )
    one = true()  # four one-row aggregates side by side: a single statement
    row = db.session.execute(
        select(
            sales.c[0],
            sales.c[1],
            sales.c[2],
            items.c[0],
            items.c[1],
            items.c[2],
            events.c[0],
            events.c[1],
            reviews.c[0],
            reviews.c[1],
            reviews.c[2],
            reviews.c[3],
        )
        .select_from(sales)
        .join(items, one)
        .join(events, one)
        .join(reviews, one)
    ).one()
    raw = "|".join(
        "" if v is None else (v.isoformat() if isinstance(v, datetime) else str(v)) for v in row
    )
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def live(show: Show, now: datetime | None = None) -> bool:
    """On now: Whatnot says its show is on air (`showend.on_air`, never its status by
    hand), or chat arrived within `CHAT_LIVE_FOR` (what the Live pill reads)."""
    now = now or datetime.now(UTC)
    if show.whatnot_show_id:
        ws = db.session.get(WhatnotShow, show.whatnot_show_id)
        if ws is not None and showend.on_air([ws], now):
            return True
    return (now - show.updated_at) < CHAT_LIVE_FOR


def pulse(show: Show) -> dict:
    return {"live": live(show), "mark": mark(show)}
