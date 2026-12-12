"""Which Whatnot seller a shop is, and whether calls to Whatnot are working.

The access token is the server's (`WHATNOT_API_TOKEN`, environment only). Connecting asks
Whatnot who that token belongs to and remembers the answer for the shop: from then on
webhooks for that seller reach this shop and the syncs run. Nothing here stores the token.

A shop can sell on several Whatnot accounts: one `WhatnotConnection` row each, each read with
its own token (`tokens.py`). Code asks for "the account of this row / this job" (`of_row`,
`for_payload`, `all_active`), never "the shop's"; every row read from Whatnot carries the
`connection_id` it was read with (`adopt_orphans` fills in what an older release wrote
without it), and each account keeps its own bookkeeping (`sync_state`). Connecting a second
account is still refused (`connect`): chat, recordings and sales are not yet kept apart by
account.
"""

import logging
from datetime import UTC, datetime

from flask import current_app
from sqlalchemy import or_, select, update
from sqlalchemy import text as sql
from sqlalchemy.dialects.postgresql import insert

from ...db import db
from ...models import Organization, User, WhatnotConnection, WhatnotEvent, WhatnotSyncState
from .. import audit, text
from .client import (
    Forbidden,
    NotConfigured,
    Unauthorized,
    Unavailable,
    WhatnotError,
    make_client,
)
from .throttle import acquire, budget_key
from .tokens import TokenMissing

log = logging.getLogger(__name__)


class ConnectionError(Exception):  # noqa: A001 - a route error, in the shop's words
    status = 409


def configured() -> bool:
    cfg = current_app.config
    return bool(cfg.get("WHATNOT_API_TOKEN") or cfg.get("WHATNOT_API_TOKENS"))


def webhooks_configured() -> bool:
    cfg = current_app.config
    return bool(cfg.get("WHATNOT_WEBHOOK_SECRET") or cfg.get("WHATNOT_WEBHOOK_SECRETS"))


def get(org_id: int) -> WhatnotConnection | None:
    """The shop's first account, connected or not (the oldest row)."""
    return db.session.scalar(
        select(WhatnotConnection)
        .where(WhatnotConnection.organization_id == org_id)
        .order_by(WhatnotConnection.id)
        .limit(1)
    )


def active(org_id: int) -> WhatnotConnection | None:
    """The shop's first connected account. Only where a shop-wide answer is meant ("is
    any account connected?") or as the fallback for a row or job that names none."""
    return db.session.scalar(
        select(WhatnotConnection)
        .where(
            WhatnotConnection.organization_id == org_id,
            WhatnotConnection.disconnected_at.is_(None),
        )
        .order_by(WhatnotConnection.id)
        .limit(1)
    )


def is_first(conn: WhatnotConnection) -> bool:
    """Whether this is its shop's first account (the one connected with the server's plain
    token): connected or not, the oldest row."""
    return standing(conn)[0]


def standing(conn: WhatnotConnection) -> tuple[bool, bool]:
    """(whether it is its shop's first account, whether the shop holds more than one),
    connected or not, in one statement."""
    low, held = db.session.execute(
        select(db.func.min(WhatnotConnection.id), db.func.count()).where(
            WhatnotConnection.organization_id == conn.organization_id
        )
    ).one()
    return low == conn.id, held > 1


def all_active(org_id: int) -> list[WhatnotConnection]:
    """Every connected account of the shop, oldest first."""
    return list(
        db.session.scalars(
            select(WhatnotConnection)
            .where(
                WhatnotConnection.organization_id == org_id,
                WhatnotConnection.disconnected_at.is_(None),
            )
            .order_by(WhatnotConnection.id)
        )
    )


def of_id(org_id: int, connection_id: int | None) -> WhatnotConnection | None:
    """The connected account `connection_id` of this shop; with no id (a row or job from
    before accounts were recorded), the shop's first. Never another account in place of a
    named one that is disconnected or belongs elsewhere: its token would read the other
    seller's objects as missing."""
    if connection_id is None:
        return active(org_id)
    # Read afresh, as `active` always did: a job wants the row as it is now (its
    # `last_event_at`, whether it was disconnected meanwhile).
    conn = db.session.get(WhatnotConnection, connection_id, populate_existing=True)
    if conn is None or conn.organization_id != org_id or not conn.active:
        return None
    return conn


def of_row(row) -> WhatnotConnection | None:
    """The account a stored row (a Whatnot show, order, shipment, event…) was read with."""
    return of_id(row.organization_id, row.connection_id)


def for_payload(payload: dict) -> WhatnotConnection | None:
    """The account a job is for: its `connection_id`, or the shop's first for a job queued
    before jobs named one."""
    return of_id(payload["org_id"], payload.get("connection_id"))


# Each table a token reads into, and which of its rows were read with one (scraper
# shipments were not). One statement: it runs at every timer pass. It takes only rows nobody
# holds (SKIP LOCKED): it never waits on a row, so it can never be half of a deadlock with a
# read in progress; a held row is given its account at a later sweep.
_ADOPTED = (
    ("whatnot_shows", ""),
    ("whatnot_orders", ""),
    ("whatnot_shipments", " AND whatnot_id IS NOT NULL"),
    ("whatnot_variants", ""),
    ("whatnot_reports", ""),
    ("whatnot_ledger", ""),
    # A bookkeeping row whose account already has its own for that reading stays as it is,
    # and so do two left with no account for the same reading (an older release's race
    # during a deploy): stamping both would break the per-account key and, with it, this
    # whole statement at every sweep. `sync_state` takes one of them when it is next used.
    (
        "whatnot_sync_state",
        " AND NOT EXISTS (SELECT 1 FROM whatnot_sync_state o"
        " WHERE o.organization_id = whatnot_sync_state.organization_id"
        " AND o.resource = whatnot_sync_state.resource"
        " AND (o.connection_id = :cid"
        " OR (o.connection_id IS NULL AND o.id <> whatnot_sync_state.id)))",
    ),
    ("whatnot_events", ""),
)
_ADOPT_SQL = sql(
    "WITH "
    + ", ".join(
        f"a{i} AS (UPDATE {table} SET connection_id = :cid WHERE id IN ("  # noqa: S608 - fixed names
        f"SELECT id FROM {table} WHERE organization_id = :org AND connection_id IS NULL{extra} "
        "FOR UPDATE SKIP LOCKED) RETURNING 1)"
        for i, (table, extra) in enumerate(_ADOPTED)
    )
    + " SELECT "
    + " + ".join(f"(SELECT count(*) FROM a{i})" for i in range(len(_ADOPTED)))
)


ADOPT_LOCK_TIMEOUT = "2s"


def adopt_orphans(org_id: int) -> int:
    """Give rows an older release stored with no account to the shop's first account (while
    a shop can have only one, that is the account that read them). Raw SQL: it leaves
    `whatnot_shipments.updated_at` alone. Returns how many rows it gave.

    Its own short transaction, so nothing of the caller's is rolled back with it. Rows someone
    holds (during a deploy the old worker may hold one) are skipped, never waited on, and
    given their account at a later sweep. `ADOPT_LOCK_TIMEOUT` bounds the one wait left, for a
    table lock (a migration running); it raises then, and the caller goes on without it."""
    conn = get(org_id)
    if conn is None:
        return 0
    cid = conn.id
    with db.engine.begin() as c:
        c.execute(sql(f"SET LOCAL lock_timeout = '{ADOPT_LOCK_TIMEOUT}'"))
        return c.execute(_ADOPT_SQL, {"cid": cid, "org": org_id}).scalar_one()


def by_seller(seller_id: str) -> WhatnotConnection | None:
    conn = db.session.scalar(
        select(WhatnotConnection).where(WhatnotConnection.seller_id == seller_id)
    )
    return conn if conn is not None and conn.active else None


def _problem_code(e: WhatnotError) -> str:
    if isinstance(e, TokenMissing):
        return TOKEN_MISSING
    if isinstance(e, Unauthorized):
        return "token_rejected"
    if isinstance(e, Forbidden):
        return "no_permission"
    return "unreachable"


# The token works, but for another Whatnot account than the shop's. No read can end this
# (the reads of that other account succeed): only a check that finds the right account does.
WRONG_ACCOUNT = "wrong_account"
# The server has no token for this account (its variable is not set on this process).
TOKEN_MISSING = "token_missing"


def flag_missing(org_id: int, connection_id: int | None) -> None:
    """The server has no token for this account (`TOKEN_MISSING`): say so on it."""
    conn = of_id(org_id, connection_id)
    if conn is not None:
        log.warning("whatnot: no access token on this server for account %s", conn.id)
        note_problem(conn, code=TOKEN_MISSING)


def client_or_flag(conn: WhatnotConnection):
    """The account's client, or None after flagging the account when the server has no token
    for it (`TOKEN_MISSING`) or Whatnot refused the one that may be its own: a job for it
    returns quietly instead of failing and retrying until the token is fixed. The other
    accounts' jobs go on."""
    from .client import client_for

    try:
        return client_for(conn)
    except TokenMissing:
        log.warning("whatnot: no access token on this server for account %s", conn.id)
        note_problem(conn, code=TOKEN_MISSING)
        db.session.commit()
        return None
    except Unauthorized as e:
        # Finding the account's token, Whatnot refused one of the server's tokens: noted on
        # the account like a refused read (the timer tries again at its next pass).
        note_failure(conn.organization_id, e, None, conn.id)
        db.session.commit()
        return None


def _forget_rejections(org_id: int, connection_id: int | None = None) -> None:
    """The token was just accepted: a read that failed because it was not is over too, and
    must not keep saying "cannot read Whatnot" until that kind of read happens to run (the
    daily ledger would hold it all night). Only that account's reads: another account's
    token is another token (a row with no account yet is the first account's)."""
    from .sync import _of_account

    db.session.execute(
        update(WhatnotSyncState)
        .where(
            WhatnotSyncState.organization_id == org_id,
            WhatnotSyncState.last_error.startswith("Unauthorized"),
            _of_account(WhatnotSyncState, connection_id),
        )
        .values(last_error=None)
    )


def note_ok(conn: WhatnotConnection) -> None:
    now = datetime.now(UTC)
    conn.last_checked_at = conn.last_ok_at = now
    conn.problem = conn.problem_at = None
    _forget_rejections(conn.organization_id, conn.id)


def note_problem(
    conn: WhatnotConnection, e: WhatnotError | None = None, *, code: str | None = None
):
    """Remember why a check failed. A wrong account is never swapped for another problem:
    reads that work (for the other account) would then clear it."""
    now = datetime.now(UTC)
    conn.last_checked_at = now
    if conn.problem == WRONG_ACCOUNT:
        return
    code = code or _problem_code(e)
    if conn.problem != code:
        conn.problem, conn.problem_at = code, now


def note_failure(
    org_id: int, e: WhatnotError, resource: str | None = None, connection_id: int | None = None
) -> None:
    """A sync hit an error that people must act on (a rejected token, a missing
    permission): remember it so every page can say so. Its own small transaction, because
    the caller is about to roll its work back. `resource` (a kind of reading, as in
    `WhatnotSyncState`) is the one that failed: it is what later clears the problem, when a
    read of that kind works again (`settle`). Only the reading account (`connection_id`;
    none named: the shop's first) is flagged: another account's token is another token."""
    if not isinstance(e, Unauthorized | Forbidden):
        return
    if isinstance(e, Unauthorized) and _token_still_works(org_id, connection_id):
        # One refused call is not a rejected token: Whatnot answered "who am I" for the same
        # token just now. Flagging it would put "make a new access token" on every page in
        # the middle of a show and stop orders deciding (`orders.BLIND`) for a blip. The
        # failed read is still noted on its own row, and the next pass reads again.
        log.warning(
            "whatnot: one call was refused but the token still works (account %s)", connection_id
        )
        if resource:
            with db.engine.begin() as c:
                cid = connection_id if connection_id is not None else _first_id_sql(c, org_id)
                _note_sync_error(c, org_id, resource, cid, f"{type(e).__name__} {e.problem}")
        return
    with db.engine.begin() as c:
        cid = connection_id
        if cid is None:
            cid = c.scalar(
                select(WhatnotConnection.id)
                .where(WhatnotConnection.organization_id == org_id)
                .order_by(WhatnotConnection.id)
                .limit(1)
            )
        c.execute(
            update(WhatnotConnection)
            .where(WhatnotConnection.organization_id == org_id, WhatnotConnection.id == cid)
            .where(WhatnotConnection.problem.is_distinct_from(_problem_code(e)))
            .where(WhatnotConnection.problem.is_distinct_from(WRONG_ACCOUNT))
            .values(problem=_problem_code(e), problem_at=datetime.now(UTC))
        )
        if resource:
            _note_sync_error(c, org_id, resource, cid, f"{type(e).__name__} {e.problem}")


def _first_id_sql(c, org_id: int):
    return c.scalar(
        select(WhatnotConnection.id)
        .where(WhatnotConnection.organization_id == org_id)
        .order_by(WhatnotConnection.id)
        .limit(1)
    )


def _token_still_works(org_id: int, connection_id: int | None) -> bool:
    """Ask Whatnot once, with the account's own token, who it belongs to. True only when it
    answers with this account's seller: anything else (refused, unreachable, another seller,
    no token) is left to be flagged as before."""
    try:
        conn = of_id(org_id, connection_id)
        if conn is None:
            return False
        return _who(org_id, conn)["seller_id"] == conn.seller_id
    except Exception:  # noqa: BLE001 - any doubt keeps the old answer: flag it
        return False


def _note_sync_error(c, org_id: int, resource: str, cid: int | None, why: str) -> None:
    """The account's bookkeeping row for `resource` says why it failed: its own row, else
    one an older release wrote with no account (it becomes this account's), else a new one.
    Names no unique key (a release that still runs during a deploy may have another one); an
    insert that loses a race to another updates the winner."""
    why = why.strip()[:240]
    mine = (
        update(WhatnotSyncState)
        .where(
            WhatnotSyncState.organization_id == org_id,
            WhatnotSyncState.resource == resource,
            WhatnotSyncState.connection_id.is_not_distinct_from(cid),
        )
        .values(last_error=why)
    )
    if c.execute(mine).rowcount:
        return
    if (
        cid is not None
        and c.execute(
            update(WhatnotSyncState)
            .where(
                WhatnotSyncState.organization_id == org_id,
                WhatnotSyncState.resource == resource,
                WhatnotSyncState.connection_id.is_(None),
                _first_id(org_id) == cid,  # a row with no account is the first account's
            )
            .values(last_error=why, connection_id=cid)
        ).rowcount
    ):
        return
    made = c.execute(
        insert(WhatnotSyncState)
        .values(organization_id=org_id, resource=resource, last_error=why, connection_id=cid)
        .on_conflict_do_nothing()
    ).rowcount
    if not made:
        c.execute(mine)


# The readings whose missing permission flags the connection (a show's results, the fee
# ledger and the catalog swallow one), and the error a permission problem comes from.
FLAGGING = ("shows", "orders", "open_orders", "shipments")
_ERROR_OF = {"no_permission": "Forbidden"}


def settle(
    org_id: int,
    resource: str,
    previous_error: str | None,
    *,
    worked: bool = False,
    connection_id: int | None = None,
) -> None:
    """A read of `resource` just worked. Only when it really had an answer from Whatnot
    (`worked`: some reads, say the refresh of open orders with none open, make no call at
    all and so show nothing). A rejected token is the whole token's, so any read
    that works shows it is not rejected: clear the problem and every old rejection the other
    readings still hold (a rarely run one would keep it for hours), so the banner goes and the
    orders Whatnot sends decide again. The same for "could not be reached". A missing
    permission is one kind of read's: it ends when a read of the kind that hit it works and no
    other flagging reading still hits it. A token that belongs to another account stays until a
    check finds the right one. Only the reading account (`connection_id`; none: the shop's
    first) and its own readings."""
    conn = of_id(org_id, connection_id)
    if not worked or conn is None or conn.problem is None or conn.problem == WRONG_ACCOUNT:
        return
    if conn.problem in ("token_rejected", "unreachable", TOKEN_MISSING):
        conn.problem = conn.problem_at = None
        _forget_rejections(org_id, conn.id)
        return
    kind = _ERROR_OF.get(conn.problem)
    if kind is None or not (previous_error or "").startswith(kind):
        return
    if resource not in FLAGGING:
        return  # a reading that never flags says nothing about one that did
    from .sync import _of_account

    elsewhere = db.session.scalar(
        select(db.func.count())
        .select_from(WhatnotSyncState)
        .where(
            WhatnotSyncState.organization_id == org_id,
            _of_account(WhatnotSyncState, conn.id),
            WhatnotSyncState.resource != resource,
            WhatnotSyncState.last_error.startswith(kind),
            WhatnotSyncState.resource.in_(FLAGGING),
        )
    )
    if not elsewhere:
        conn.problem = conn.problem_at = None


def _who(org_id: int, conn: WhatnotConnection | None = None) -> dict:
    """Ask Whatnot who a token belongs to: this account's (`tokens.token_for`), or with no
    account named the server's plain token (connecting the shop's first account)."""
    from .tokens import token_for

    if conn is None:
        conn = get(org_id)
        token = None
    else:
        first, shared = standing(conn)
        token = token_for(conn.seller_id, first=lambda: first, shared=lambda: shared)
    key = budget_key(conn if conn is not None else org_id)
    client = make_client(token=token, throttle=lambda: acquire(key))
    me = client.me()
    seller_id = me.get("id")
    if not isinstance(seller_id, str | int) or not str(seller_id).strip():
        raise Unavailable("Whatnot answered /users/me without an id")
    return {
        "seller_id": str(seller_id).strip()[:32],
        "username": (text.clean(str(me.get("username") or "")) or "")[:80],
        "currency": (str(me.get("seller_currency") or "USD"))[:3].upper(),
    }


def connect(org: Organization, user: User) -> WhatnotConnection:
    """Bind the shop to the seller the server's token belongs to."""
    if not configured():
        raise NotConfigured()
    who = _who(org.id)
    conn = get(org.id)
    taken = db.session.scalar(
        select(WhatnotConnection).where(
            WhatnotConnection.seller_id == who["seller_id"],
            WhatnotConnection.organization_id != org.id,
        )
    )
    if taken is not None:
        raise ConnectionError("That Whatnot account is already connected to another shop here.")
    if conn is not None and conn.seller_id != who["seller_id"]:
        # Orders and shipments already read belong to the first account; mixing two
        # sellers' numbers in one shop is never what anyone wants.
        raise ConnectionError(
            f"This shop was connected to @{conn.username} before, and the access token now "
            f"belongs to @{who['username']}. Ask your developer to switch accounts."
        )
    now = datetime.now(UTC)
    if conn is None:
        conn = WhatnotConnection(organization_id=org.id, seller_id=who["seller_id"])
        db.session.add(conn)
    conn.username, conn.currency = who["username"], who["currency"]
    conn.connected_by_id, conn.connected_at, conn.disconnected_at = user.id, now, None
    note_ok(conn)
    filled_host = False
    if not org.host_username and who["username"]:
        # The seller's own handle: their chat lines are the host's confirmations.
        org.host_username = who["username"]
        filled_host = True
    audit.record(
        org.id,
        "whatnot.connected",
        user=user,
        target_type="organization",
        target_id=org.id,
        details={"username": who["username"], "hostUsernameSet": filled_host},
    )
    db.session.flush()
    # The first read (shows, any unsettled orders) right away rather than at the next timer.
    from .. import jobs

    jobs.enqueue(
        "whatnot_sync",
        {"org_id": org.id, "connection_id": conn.id},
        org_id=org.id,
        dedupe_key=f"whatnot_sync:{org.id}:{conn.id}",
    )
    return conn


def _who_slot(name: str, token: str) -> dict | None:
    """Who one of the server's tokens belongs to (asked of Whatnot), or None when Whatnot
    refuses it or cannot answer now. Only the slot's name is ever logged."""
    budget = f"whatnot-out:slot:{name}"
    client = make_client(token=token, throttle=lambda: acquire(budget))
    try:
        me = client.me()
    except WhatnotError as e:
        log.warning("whatnot: could not tell whose token slot %s is: %s", name, e.problem)
        return None
    seller_id = me.get("id")
    if not isinstance(seller_id, str | int) or not str(seller_id).strip():
        return None
    return {
        "seller_id": str(seller_id).strip()[:32],
        "username": (text.clean(str(me.get("username") or "")) or "")[:80],
        "currency": (str(me.get("seller_currency") or "USD"))[:3].upper(),
    }


def _held_elsewhere(org_id: int, seller_id: str) -> bool:
    return (
        db.session.scalar(
            select(WhatnotConnection.id).where(
                WhatnotConnection.seller_id == seller_id,
                WhatnotConnection.organization_id != org_id,
            )
        )
        is not None
    )


def _offer_key(org_id: int, seller_id: str) -> str:
    """What the page sends back to name an offered account: not Whatnot's seller id."""
    import hashlib

    return hashlib.sha256(f"account:{org_id}:{seller_id}".encode()).hexdigest()[:20]


def available(org_id: int) -> list[dict]:
    """The Whatnot accounts the server holds a token for that this shop has not connected:
    what "Add another Whatnot account" offers (design Q3: owners add accounts). One call to
    Whatnot per token. Only the account's handle and id leave here, never a token or the
    name of a setting."""
    from .tokens import slots

    held = {c.seller_id for c in all_active(org_id)}
    out: dict[str, dict] = {}
    for name, token in slots().items():
        who = _who_slot(name, token)
        if who is None or who["seller_id"] in held or who["seller_id"] in out:
            continue
        if _held_elsewhere(org_id, who["seller_id"]):
            continue
        out[who["seller_id"]] = {
            "key": _offer_key(org_id, who["seller_id"]),
            "username": who["username"],
        }
    return sorted(out.values(), key=lambda a: a["username"].lower())


def add_account(org: Organization, user: User, key: str) -> WhatnotConnection:
    """Connect another of the shop's Whatnot accounts, read with its own token. It starts in
    "compare only" (design Q2): its orders are applied only once an owner chooses so for
    that account. The shop's first account is connected with `connect`."""
    from .tokens import slots

    if not configured():
        raise NotConfigured()
    if active(org.id) is None:
        raise ConnectionError("Connect the shop's main Whatnot account first.")
    who = None
    for name, token in slots().items():
        found = _who_slot(name, token)
        if found is not None and _offer_key(org.id, found["seller_id"]) == key:
            who = found
            break
    if who is None:
        raise ConnectionError(
            "The server has no working access token for that Whatnot account. Ask your developer."
        )
    seller_id = who["seller_id"]
    if _held_elsewhere(org.id, seller_id):
        raise ConnectionError("That Whatnot account is already connected to another shop here.")
    conn = db.session.scalar(
        select(WhatnotConnection)
        .where(
            WhatnotConnection.organization_id == org.id,
            WhatnotConnection.seller_id == seller_id,
        )
        .with_for_update()
    )
    if conn is not None and conn.active:
        raise ConnectionError(f"@{conn.username} is already connected to this shop.")
    now = datetime.now(UTC)
    if conn is None:
        conn = WhatnotConnection(organization_id=org.id, seller_id=seller_id)
        db.session.add(conn)
    conn.username, conn.currency = who["username"], who["currency"]
    conn.connected_by_id, conn.connected_at, conn.disconnected_at = user.id, now, None
    if conn.orders_mode is None:
        conn.orders_mode = "shadow"
    note_ok(conn)
    audit.record(
        org.id,
        "whatnot.account_added",
        user=user,
        target_type="organization",
        target_id=org.id,
        details={"username": who["username"]},
    )
    db.session.flush()
    from .. import jobs

    jobs.enqueue(
        "whatnot_sync",
        {"org_id": org.id, "connection_id": conn.id},
        org_id=org.id,
        dedupe_key=f"whatnot_sync:{org.id}:{conn.id}",
    )
    return conn


def remove_account(org: Organization, user: User, connection_id: int) -> None:
    """Disconnect one of the shop's further accounts (the first is disconnected with
    `disconnect`). What it read stays: its shows, orders and parcels are the shop's
    record."""
    conn = of_id(org.id, connection_id)
    if conn is None:
        return
    if is_first(conn):
        raise ConnectionError("Disconnect the shop's main Whatnot account from above.")
    conn.disconnected_at = datetime.now(UTC)
    audit.record(
        org.id,
        "whatnot.account_removed",
        user=user,
        target_type="organization",
        target_id=org.id,
        details={"username": conn.username},
    )


def disconnect(org: Organization, user: User) -> None:
    conn = active(org.id)
    if conn is None:
        return
    conn.disconnected_at = datetime.now(UTC)
    audit.record(
        org.id,
        "whatnot.disconnected",
        user=user,
        target_type="organization",
        target_id=org.id,
        details={"username": conn.username},
    )


def check(org_id: int, connection_id: int | None = None) -> WhatnotConnection | None:
    """Call Whatnot once with this account's token (none named: the shop's first) and
    record whether it worked."""
    conn = of_id(org_id, connection_id)
    if conn is None:
        return None
    try:
        who = _who(org_id, conn)
    except TokenMissing:
        note_problem(conn, code=TOKEN_MISSING)
        return conn
    except NotConfigured:
        raise
    except WhatnotError as e:
        note_problem(conn, e)
        return conn
    if who["seller_id"] != conn.seller_id:
        # The token was replaced with another account's: its reads would work, for the wrong
        # seller. Blind for this shop until a check finds the right account.
        note_problem(conn, code=WRONG_ACCOUNT)
        return conn
    conn.username, conn.currency = who["username"] or conn.username, who["currency"]
    note_ok(conn)
    return conn


def webhook_url() -> str | None:
    """Where Whatnot should deliver events: what the owner pastes in the developer
    dashboard. None when the server does not know its own public address."""
    import os

    base = os.environ.get("APP_URL") or os.environ.get("RENDER_EXTERNAL_URL")
    return f"{base.rstrip('/')}/api/webhooks/whatnot" if base else None


def _first_id(org_id: int):
    """The shop's first account's id, as a SQL value."""
    return (
        select(db.func.min(WhatnotConnection.id))
        .where(WhatnotConnection.organization_id == org_id)
        .scalar_subquery()
    )


def sync_state(org_id: int, resource: str, connection_id: int | None = None) -> WhatnotSyncState:
    """One account's bookkeeping row for one kind of reading, made on first use. Every
    account keeps its own (a second account's reads say nothing about the first's). No
    account named means the shop's first: the shop-wide bookkeeping (`buyers:names`) lives
    there, and so does a one-account shop's. A row an older release wrote with no account
    becomes this account's."""
    cid = connection_id if connection_id is not None else _first_id(org_id)
    row = db.session.scalar(
        select(WhatnotSyncState)
        .where(
            WhatnotSyncState.organization_id == org_id,
            WhatnotSyncState.resource == resource,
            or_(
                WhatnotSyncState.connection_id == cid,
                # One an older release wrote with no account: the shop's first account's
                # (and a shop with no account yet keeps its own rows that way: NULL = NULL).
                WhatnotSyncState.connection_id.is_(None)
                & _first_id(org_id).is_not_distinct_from(cid),
            ),
        )
        .order_by(WhatnotSyncState.connection_id.nulls_last(), WhatnotSyncState.id)
        .limit(1)
    )
    if row is None:
        if connection_id is None:
            connection_id = db.session.scalar(select(cid))
        row = WhatnotSyncState(
            organization_id=org_id, resource=resource, connection_id=connection_id
        )
        db.session.add(row)
        db.session.flush()
    elif row.connection_id is None:
        row.connection_id = (
            connection_id if connection_id is not None else db.session.scalar(select(cid))
        )
    return row


def status(org_id: int) -> dict:
    """What Settings shows. No secret, no setting name, no vendor text."""
    conn = get(org_id)
    connected = conn is not None and conn.active
    out = {
        "configured": configured(),
        "connected": connected,
        "username": conn.username if conn is not None else None,
        "connectedAt": conn.connected_at.isoformat() if connected else None,
        "lastCheckedAt": conn.last_checked_at.isoformat()
        if connected and conn.last_checked_at
        else None,
        "problem": conn.problem if connected else None,
        "ordersMode": conn.orders_mode if connected else "shadow",
        "webhooks": {
            "configured": webhooks_configured(),
            "url": webhook_url(),
            "lastEventAt": conn.last_event_at.isoformat()
            if connected and conn.last_event_at
            else None,
        },
        "sync": [],
        # Every account of the shop (design part 4): the first is the one above; the others
        # were added with `add_account`. A disconnected further account is left out.
        "accounts": [
            {
                "id": c.id,
                "username": c.username,
                "main": i == 0,
                "connected": c.active,
                "problem": c.problem if c.active else None,
                "ordersMode": c.orders_mode,
                "lastCheckedAt": c.last_checked_at.isoformat() if c.last_checked_at else None,
            }
            for i, c in enumerate(
                db.session.scalars(
                    select(WhatnotConnection)
                    .where(WhatnotConnection.organization_id == org_id)
                    .order_by(WhatnotConnection.id)
                )
            )
            if i == 0 or c.active
        ],
    }
    if connected:
        rows = db.session.scalars(
            select(WhatnotSyncState)
            # "shipments:<show>" rows are per-show bookkeeping, not a kind of reading.
            .where(
                WhatnotSyncState.organization_id == org_id, ~WhatnotSyncState.resource.contains(":")
            )
            .order_by(WhatnotSyncState.resource)
        ).all()
        out["sync"] = [
            {
                "resource": r.resource,
                "lastOkAt": r.last_ok_at.isoformat() if r.last_ok_at else None,
                "failing": bool(r.last_error),
            }
            for r in rows
        ]
        waiting = db.session.scalar(
            select(db.func.count())
            .select_from(WhatnotEvent)
            .where(WhatnotEvent.organization_id == org_id, WhatnotEvent.status == "queued")
        )
        out["webhooks"]["waiting"] = waiting or 0
        from . import sync

        # Recent recordings of shows another Whatnot account than this one went live on.
        out["otherAccountRecordings"] = len(sync.other_accounts(org_id))
    return out
