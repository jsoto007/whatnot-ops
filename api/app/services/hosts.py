"""Whose chat lines count as the host's: the shop's host handle (Settings) and the handle of
every Whatnot account the shop has connected. One shop can sell on several Whatnot accounts
(services/whatnot/connection.py), and each account's own handle hosts its shows, so a line
from any of them carries the host's weight in every show (design Q5: one shop, one team).

Compared lower case, without "@". A viewer can never be a host: only Settings and Whatnot's
own answer to "who is this token" put a name here."""

from collections.abc import Iterable

from sqlalchemy import select

from ..db import db
from ..models import Organization, WhatnotConnection


def handle(name: str | None) -> str:
    return (name or "").strip().lstrip("@").strip().lower()


def as_set(host: str | Iterable[str] | None) -> frozenset[str]:
    """One handle, several, or none, as the set the classifier compares with."""
    if host is None:
        return frozenset()
    names = [host] if isinstance(host, str) else list(host)
    return frozenset(h for h in map(handle, names) if h)


def of_org(org: Organization) -> frozenset[str]:
    """The shop's host handle and every connected Whatnot account's handle."""
    names = set(
        db.session.scalars(
            select(WhatnotConnection.username).where(
                WhatnotConnection.organization_id == org.id,
                WhatnotConnection.disconnected_at.is_(None),
            )
        )
    )
    names.add(org.host_username or "")
    return as_set(names)


def words(hosts: Iterable[str]) -> str:
    """For an AI prompt: "think_a or think_b", or "unknown"."""
    names = sorted(hosts)
    return " or ".join(names) if names else "unknown"
