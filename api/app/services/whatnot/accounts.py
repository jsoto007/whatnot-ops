"""Which of the shop's Whatnot accounts a show here belongs to, and which of the shop's
shows belong to the same account (design: claude-reports/Whatnot-Multi-Account, part 3).

One shop can sell on several Whatnot accounts. A buyer may win on both in the same evening,
so a lookup that looks for "the same win" across the shop (a laptop line claiming the sale
an order made, a decline finding its sale, a second laptop's copy of a win) must stay
inside the account the show is on: a win on one account is never the other's.

A show's account, surest first:
  1. the Whatnot show it is tied to (that show was read with one account's token);
  2. the Whatnot show its own page address names (`/live/<id>`), when the app holds it;
  3. the seller's name the laptop read off the page (`Show.channel`), when it is one of the
     shop's connected accounts;
  4. the shop's only account, when it has one;
  5. otherwise not known.

A shop with one account (or none) is unchanged: every helper here answers "no limit".
A show whose account is not known is only matched with itself and the other recordings of
the same Whatnot show: never guessed into one account.

A Whatnot show row stored before accounts were recorded (`connection_id` NULL) is the
shop's first account's (`connection.adopt_orphans` gives it that id at the next sweep)."""

from __future__ import annotations

from sqlalchemy import ColumnElement, and_, false, func, or_, select

from ...db import db
from ...models import Show, WhatnotConnection, WhatnotShow


def _accounts(org_id: int) -> list[WhatnotConnection]:
    """Every account of the shop that ever connected, oldest first. A disconnected account
    still owns the shows it read."""
    return list(
        db.session.scalars(
            select(WhatnotConnection)
            .where(WhatnotConnection.organization_id == org_id)
            .order_by(WhatnotConnection.id)
        )
    )


def several(org_id: int) -> bool:
    return len(_accounts(org_id)) > 1


def _of_whatnot_show(ws: WhatnotShow, first: int) -> int:
    return ws.connection_id if ws.connection_id is not None else first


def account_of(show: Show) -> int | None:
    """The id of the account `show` is on, or None when that cannot be told."""
    accounts = _accounts(show.organization_id)
    if not accounts:
        return None
    first = accounts[0].id
    if show.whatnot_show_id is not None:
        ws = db.session.get(WhatnotShow, show.whatnot_show_id)
        if ws is not None:
            return _of_whatnot_show(ws, first)
    from .sync import _stream_of

    stream = _stream_of(show.source_url)
    if stream is not None:
        ws = db.session.scalar(
            select(WhatnotShow).where(
                WhatnotShow.organization_id == show.organization_id,
                func.lower(WhatnotShow.whatnot_id) == stream,
            )
        )
        if ws is not None:
            return _of_whatnot_show(ws, first)
    channel = (show.channel or "").strip().lstrip("@").lower()
    if channel:
        named = [a.id for a in accounts if (a.username or "").lower() == channel]
        if len(named) == 1:
            return named[0]
    if len(accounts) == 1:
        return first
    return None


def account_of_channel(org_id: int, channel: str | None) -> int | None:
    """The account whose handle a laptop read off the page, when it is one of the shop's."""
    channel = (channel or "").strip().lstrip("@").lower()
    if not channel:
        return None
    named = [a.id for a in _accounts(org_id) if (a.username or "").lower() == channel]
    return named[0] if len(named) == 1 else None


def shows_of(org_id: int, account: int) -> ColumnElement[bool]:
    """A condition on `Show`: the show is on `account` (rules 1 and 3 above; an untied
    recording's address is matched by `link_recordings` before any lookup needs it)."""
    accounts = _accounts(org_id)
    first = accounts[0].id if accounts else None
    on_account = WhatnotShow.connection_id == account
    if account == first:
        on_account = or_(on_account, WhatnotShow.connection_id.is_(None))
    tied = Show.whatnot_show_id.in_(
        select(WhatnotShow.id).where(WhatnotShow.organization_id == org_id, on_account)
    )
    handle = next((a.username for a in accounts if a.id == account), None)
    by_channel = (
        and_(
            Show.whatnot_show_id.is_(None),
            func.lower(func.ltrim(func.trim(Show.channel), "@")) == handle.lower(),
        )
        if handle
        else false()
    )
    return or_(tied, by_channel)


def same_account(show: Show, show_id_column) -> list[ColumnElement[bool]]:
    """Conditions (for `.where(*…)`) that keep a shop-wide lookup to shows on the same
    Whatnot account as `show`. Empty for a shop with one account. For a show whose account
    is not known: only itself and the other recordings of its Whatnot show."""
    if not several(show.organization_id):
        return []
    account = account_of(show)
    if account is None:
        own = [show.id]
        if show.whatnot_show_id is not None:
            own += list(
                db.session.scalars(
                    select(Show.id).where(Show.whatnot_show_id == show.whatnot_show_id)
                )
            )
        return [show_id_column.in_(own)]
    return [
        show_id_column.in_(
            select(Show.id).where(
                Show.organization_id == show.organization_id,
                or_(Show.id == show.id, shows_of(show.organization_id, account)),
            )
        )
    ]
