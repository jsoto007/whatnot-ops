"""Money a person may not see never leaves the server.

The owner decides per person which money they see (services/permissions.py: `money.prices`,
`money.totals`, `money.payouts`). Rather than trust every page and serializer to remember
that, every JSON answer to a signed-in person passes through `strip()` once on its way out
(create_app's after_request): a key that carries money is dropped when its permission is
missing. Money keys end in "Cents" by the codebase's own rule ("money is integer cents");
one this table does not name is hidden from anyone who lacks ANY money permission, so a new
money field is hidden by default until it is placed here. A few keys carry money under
another name (Whatnot's ledger, its fee list); they are named in `KEYS` too.

Sentences the server wrote with a price in them (Review questions, the activity log) have
their amounts replaced with "$•••" for someone without `money.prices`: only amounts in the
server's own format ("$12.00", "$?"), in the keys the server writes those sentences into.
What a person or a viewer typed (a listing title "$1 PULLS", a chat line) is left as is.

Cost: nothing at all for someone who may see every kind of money (the common case); else
one walk over the answer, linear in its size.
"""

from __future__ import annotations

import re

PRICES = "money.prices"
TOTALS = "money.totals"
PAYOUTS = "money.payouts"

#: Money keys and the permission that shows them.
KEYS: dict[str, str] = {
    # One win, order line or refund.
    "priceCents": PRICES,
    "shareCents": PRICES,
    "totalCents": PRICES,
    "discountCents": PRICES,
    "cents": PRICES,  # a refund on a Review item (services/refunds.py)
    "refunds": PRICES,
    # Sums over a show, a buyer or a period.
    "paidCents": TOTALS,
    "pendingCents": TOTALS,
    "revenuePaidCents": TOTALS,
    "revenuePendingCents": TOTALS,
    "revenueToPickCents": TOTALS,
    "revenueSoldCents": TOTALS,
    "grossCents": TOTALS,
    "averageOrderCents": TOTALS,
    "shippingCents": TOTALS,
    "withShippingCents": TOTALS,
    "cancelledCents": TOTALS,
    "cancelledDiscountCents": TOTALS,
    "salesCents": TOTALS,  # Whatnot's show results
    "averageOrderValueCents": TOTALS,
    "giveawaySpendCents": TOTALS,
    # Whatnot's ledger: what the shop was paid, and what it paid.
    "ledger": PAYOUTS,
    "nets": PAYOUTS,
    "netCents": PAYOUTS,
    "feesCents": PAYOUTS,
    "fees": PAYOUTS,
    "kinds": PAYOUTS,
    "itemPricesCents": PAYOUTS,
    "costOfGoodsCents": PAYOUTS,
    "estimatedEarningsCents": PAYOUTS,
}

#: Keys whose text the server writes and may put a price in.
SENTENCE_KEYS = frozenset({"summary", "reason", "detail", "question", "why"})
#: Only the server's own formats: pipeline.money ("$12.05", "$?") and activity._money
#: ("$1,234.50"). A typed "$1" or "$5 off" is not touched.
_AMOUNT = re.compile(r"\$(?:\d[\d,]*\.\d{2}\b|\?)")
HIDDEN = "$•••"


def lacking(perms) -> frozenset[str]:
    """The money permissions a person does not hold (empty: they see everything)."""
    return frozenset(p for p in (PRICES, TOTALS, PAYOUTS) if p not in perms)


def strip(data, missing: frozenset[str]):
    """`data` (decoded JSON) without what `missing` hides. Returns a new structure."""
    if not missing:
        return data
    return _walk(data, missing, False)


def _hidden(key: str, missing: frozenset[str]) -> bool:
    need = KEYS.get(key)
    if need is not None:
        return need in missing
    # Unknown money key: only someone who sees every kind of money sees it.
    return key.endswith("Cents")


def _walk(node, missing, sentence: bool):
    if isinstance(node, dict):
        return {
            k: _walk(v, missing, k in SENTENCE_KEYS)
            for k, v in node.items()
            if not _hidden(k, missing)
        }
    if isinstance(node, list):
        return [_walk(v, missing, sentence) for v in node]
    if sentence and isinstance(node, str) and PRICES in missing and "$" in node:
        return _AMOUNT.sub(HIDDEN, node)
    return node
