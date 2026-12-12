"""Which of the server's access tokens reads which Whatnot account.

A Seller API token reads only its own seller, so a shop that sells on several accounts has a
token per account: `WHATNOT_API_TOKEN` (the slot named `MAIN`) and `WHATNOT_API_TOKEN_<NAME>`
for each further one (config.py). The name is a label the developer picks; the account a
token belongs to is asked of Whatnot (`/users/me`, its seller id) and kept in this process's
memory for a few minutes, never stored. Only a slot's NAME is ever logged, never a token.

With one token there is nothing to look up: it is the shop's FIRST account's, as it always
was (`connection.check` notices when it belongs to another seller: `wrong_account`), and any
other account has none (`TokenMissing`, flagged on that account; never the first's token).
When none of several tokens is an account's, it is `TokenMissing` too, or `Unauthorized` when
Whatnot refused one of them (that one may be the account's own, revoked).
"""

import hashlib
import logging
import time
from collections.abc import Callable

from flask import current_app

from ...config import MAIN_SLOT
from .client import NotConfigured, Unauthorized, WhatnotError

log = logging.getLogger(__name__)

KNOWN_FOR = 600  # seconds a token's seller is trusted without asking again
REFUSED_FOR = 60  # seconds a token Whatnot refused is not asked again


class TokenMissing(NotConfigured):
    """No token on the server belongs to this Whatnot account (its variable is not set on
    this process, or its token was replaced or revoked)."""

    code = "token_missing"
    words = "The server has no working access token for this Whatnot account. Ask your developer."


def slots() -> dict[str, str]:
    """The server's tokens by slot name: `MAIN` first, then the others by name."""
    cfg = current_app.config
    out: dict[str, str] = {}
    if cfg.get("WHATNOT_API_TOKEN"):
        out[MAIN_SLOT] = cfg["WHATNOT_API_TOKEN"]
    for name, token in sorted((cfg.get("WHATNOT_API_TOKENS") or {}).items()):
        if name != MAIN_SLOT and token:
            out[name] = token
    return out


# (slot, token fingerprint) -> (seller id or None when refused, when asked)
_known: dict[tuple[str, str], tuple[str | None, float]] = {}


def forget() -> None:
    """Drop what is known (tests; a token Whatnot refuses is dropped on its own)."""
    _known.clear()


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:16]


def seller_of(name: str, token: str) -> str | None:
    """The seller id a slot's token belongs to (asked of Whatnot, kept a few minutes), or
    None when Whatnot refuses the token. Whatnot being unreachable is raised: it says
    nothing about whose token it is."""
    from . import throttle
    from .client import make_client

    key = (name, _fingerprint(token))
    now = time.monotonic()
    held = _known.get(key)
    if held is not None:
        seller, at = held
        if now - at < (KNOWN_FOR if seller is not None else REFUSED_FOR):
            return seller
    budget = f"whatnot-out:slot:{name}"
    client = make_client(token=token, throttle=lambda: throttle.acquire(budget))
    try:
        me = client.me()
    except Unauthorized:
        log.warning("whatnot: Whatnot refused the access token of account slot %s", name)
        _known[key] = (None, now)
        return None
    seller_id = me.get("id")
    seller = str(seller_id).strip()[:32] if isinstance(seller_id, str | int) else None
    _known[key] = (seller or None, now)
    return seller or None


def token_for(
    seller_id: str, *, first: Callable[[], bool], shared: Callable[[], bool] = lambda: False
) -> str:
    """The token that reads this seller. NotConfigured with no token at all; TokenMissing
    when no token on this server belongs to that seller (Unauthorized when one of them was
    refused by Whatnot: it may be this seller's).

    With only the plain `WHATNOT_API_TOKEN` on the server nothing is asked: it is the token
    the shop's first account was connected with (`first()` says whether this is that
    account), as it always was. Any other account gets TokenMissing, never that token: a
    process without the second account's variable (a worker set up before it) would
    otherwise read the second seller with the first one's token, and every object it asked
    for would look gone. Once the shop holds more than one account (`shared()`), the plain
    token too is given only to the seller Whatnot says it is: set to the second account's
    token by mistake, it would read that seller's orders as the first's, and those rows
    would stay the first's for good. Any NAMED token is only ever given to the seller
    Whatnot says it is, even when it is the only one.

    One token Whatnot cannot answer for right now (busy, down) does not stop the others:
    an account whose token was found is read; one that cannot be told gets that error (the
    job tries again)."""
    tokens = slots()
    if not tokens:
        raise NotConfigured()
    if list(tokens) == [MAIN_SLOT]:
        if not first():
            raise TokenMissing()
        if not shared():
            return tokens[MAIN_SLOT]
    seller_id = str(seller_id)
    found: tuple[str, str] | None = None
    refused = False
    failed: WhatnotError | None = None
    for name, token in tokens.items():
        try:
            seller = seller_of(name, token)
        except WhatnotError as e:
            log.warning(
                "whatnot: could not tell whose token slot %s is: %s",
                name,
                e.problem or type(e).__name__,
            )
            failed = failed or e
            continue
        refused = refused or seller is None
        if seller != seller_id:
            continue
        if found is None:
            found = (name, token)
        else:
            log.warning(
                "whatnot: account slots %s and %s read the same seller; %s is used",
                found[0],
                name,
                found[0],
            )
    if found is None:
        if failed is not None:
            raise failed  # cannot be told now: the job tries again, nothing is flagged
        # A token Whatnot refuses may well be this account's (revoked or replaced): said as
        # that, the owner's to fix, rather than as a token the server does not have.
        raise Unauthorized(problem="unauthenticated") if refused else TokenMissing()
    return found[1]
