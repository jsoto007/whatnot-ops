"""The one place roles and people map to what they may do. Routes declare a permission,
never a role.

A person's permissions start from their role (`PERMISSIONS`, the defaults) and the owner may
turn any of them on or off for that one person (`User.permission_overrides`, Team page).
Only what differs from the role is stored, so a default changed here reaches everyone who
was not set apart. Owners always hold every permission, and the owner-only ones
(`OWNER_ONLY`) can never be handed to anyone else, whatever is stored.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..models import Role

if TYPE_CHECKING:
    from ..models import User

ALL = frozenset(Role)
OWNER = frozenset({Role.owner})
MANAGERS = frozenset({Role.owner, Role.manager})

PERMISSIONS: dict[str, frozenset[Role]] = {
    "team.view": MANAGERS,
    "team.invite": MANAGERS,  # non-owners may only invite fulfillment/viewer (invitable_roles)
    "team.manage": OWNER,
    "devices.manage": MANAGERS,
    "audit.view": MANAGERS,
    "settings.manage": OWNER,
    # Accept the licence for the shop (services/licence.py; never the support account).
    "licence.accept": OWNER,
    "whatnot.view": MANAGERS,  # connection health; nothing secret is ever shown
    "whatnot.manage": OWNER,  # connect / disconnect the shop's Whatnot seller account
    # The overview page (`GET /api/dashboard`). Without it the app opens on Shows.
    "dashboard.view": ALL,
    "shows.view": ALL,
    # Delete what a laptop recorded for a show (services/recordings.py); cannot be undone.
    "shows.delete": OWNER,
    # Merge the shows here of one Whatnot show into one (services/show_merge.py).
    "shows.merge": OWNER,
    "inventory.view": ALL,
    # Products: add, rename, add colours/aliases, take out of use (routes/catalog.py).
    "products.manage": MANAGERS,
    # Stock: receive, count, adjust, import the sheet, link Whatnot listings.
    "inventory.write": MANAGERS,
    "orders.view": ALL,
    "orders.fulfill": frozenset({Role.owner, Role.manager, Role.fulfillment}),
    "orders.reconcile": MANAGERS,  # importing payment records changes stock (commit)
    # Asking Whatnot to make labels closes each buyer's bundle and cannot be undone.
    "orders.labels": MANAGERS,
    "review.act": MANAGERS,
    # Every role sees who a buyer is (the packing table needs the flag); a viewer only reads.
    "buyers.view": ALL,
    "buyers.manage": frozenset({Role.owner, Role.manager, Role.fulfillment}),
    # The Reports page, Whatnot's sales card and the Excel sheets. Each is money too: the card
    # also needs money.totals, a download money.prices and money.totals (routes/reports.py).
    # Money is the owner's unless the owner gives it to a person (Soto's call, 2026-12-15:
    # "only owner can see money by default; packers don't need to see a price").
    "reports.view": OWNER,
    # Money, field by field (services/money_view.py strips what a person may not see from
    # every JSON answer).
    "money.prices": OWNER,  # the price of each win, order and refund
    "money.totals": OWNER,  # revenue tiles, averages, buyers' spend, Whatnot's sales card
    "money.payouts": OWNER,  # Whatnot's ledger: net, fees, cost of goods
}

#: Never handed to anyone but an owner, whatever is stored for a person: they change who
#: may do what, the shop's settings and Whatnot connection, or cannot be undone.
OWNER_ONLY = frozenset(
    {
        "team.manage",
        "settings.manage",
        "licence.accept",
        "whatnot.manage",
        "shows.delete",
        "shows.merge",
    }
)

MONEY = ("money.prices", "money.totals", "money.payouts")

#: How the Team page groups and words the permissions an owner may set per person. Every
#: permission that is not owner-only is here exactly once (tests/test_permissions.py).
SECTIONS: list[dict] = [
    {"key": "dashboard", "label": "Dashboard", "items": [("dashboard.view", "See the dashboard")]},
    {"key": "shows", "label": "Shows", "items": [("shows.view", "See shows")]},
    {
        "key": "inventory",
        "label": "Inventory",
        "items": [
            ("inventory.view", "See products and stock"),
            ("products.manage", "Add, edit or remove products"),
            ("inventory.write", "Receive, count and adjust stock"),
        ],
    },
    {
        "key": "orders",
        "label": "Orders",
        "items": [
            ("orders.view", "See orders"),
            ("orders.fulfill", "Pick, pack and ship"),
            ("orders.reconcile", "Import payment records"),
            ("orders.labels", "Print Whatnot labels"),
        ],
    },
    {"key": "review", "label": "Review", "items": [("review.act", "Answer Review questions")]},
    {
        "key": "buyers",
        "label": "Buyers",
        "items": [
            ("buyers.view", "See buyers"),
            ("buyers.manage", "Edit buyer notes and flags"),
        ],
    },
    {
        "key": "money",
        "label": "Money",
        "items": [
            ("money.prices", "Sale prices (each win, order and refund)"),
            ("money.totals", "Sales totals (revenue, averages, what buyers spent)"),
            ("money.payouts", "Whatnot payouts and fees (net, fees, cost of goods)"),
            ("reports.view", "Reports: Whatnot's figures and Excel downloads"),
        ],
    },
    {
        "key": "team",
        "label": "Team and laptops",
        "items": [
            ("team.view", "See the team"),
            ("team.invite", "Invite people"),
            ("audit.view", "See the activity log"),
            ("devices.manage", "Manage laptops"),
            ("whatnot.view", "See the Whatnot connection"),
        ],
    },
]

SETTABLE = frozenset(p for s in SECTIONS for p, _ in s["items"])
_LABELS = {p: label for s in SECTIONS for p, label in s["items"]}


def permission_label(permission: str) -> str:
    """A permission in the shop's words, never its code."""
    label = _LABELS.get(permission, "another permission")
    return label[:1].lower() + label[1:]


def sections_for_page() -> list[dict]:
    """What the Team page draws: each section's switches in words, and which roles have
    each one by default (so the page shows "as the role" without knowing the matrix)."""
    return [
        {
            "key": s["key"],
            "label": s["label"],
            "items": [
                {
                    "permission": p,
                    "label": label,
                    "defaultFor": sorted(r.value for r in PERMISSIONS[p]),
                }
                for p, label in s["items"]
            ],
        }
        for s in SECTIONS
    ]


ROLE_LABELS = {
    Role.owner: "Owner",
    Role.manager: "Manager",
    Role.fulfillment: "Fulfillment",
    Role.viewer: "Viewer",
}


def role_label(role: Role | str | None) -> str:
    """A role as the shop reads it ("Owner"), for messages and the activity log."""
    try:
        return ROLE_LABELS[Role(role)]
    except ValueError:
        return "team member"


def clean_overrides(overrides) -> dict[str, bool]:
    """Only settable permissions with a yes/no; anything else stored is ignored."""
    if not isinstance(overrides, dict):
        return {}
    return {p: v for p, v in overrides.items() if p in SETTABLE and isinstance(v, bool)}


def effective(role: Role, overrides=None) -> frozenset[str]:
    """Everything a person with this role and these per-person settings may do."""
    if role is Role.owner:
        return frozenset(PERMISSIONS)
    have = {p for p, roles in PERMISSIONS.items() if role in roles}
    for p, on in clean_overrides(overrides).items():
        if on:
            have.add(p)
        else:
            have.discard(p)
    return frozenset(have - OWNER_ONLY)


def _of(who) -> frozenset[str]:
    from ..models import User

    if isinstance(who, User):
        # Per request the same user is asked many times: keep the answer on the object,
        # keyed by what it was worked out from, so a change in the same request is seen.
        key = (who.role, repr(sorted((who.permission_overrides or {}).items())))
        cached = who.__dict__.get("_perm_cache")
        if cached is None or cached[0] != key:
            cached = (key, effective(who.role, who.permission_overrides))
            who.__dict__["_perm_cache"] = cached
        return cached[1]
    return effective(Role(who))


def allowed(who: User | Role, permission: str) -> bool:
    """`who` is a person (role plus their own settings) or a bare role (its defaults)."""
    if permission not in PERMISSIONS:
        raise KeyError(permission)
    return permission in _of(who)


def permissions_for(who: User | Role) -> list[str]:
    return sorted(_of(who))


def role_defaults(role: Role) -> frozenset[str]:
    return effective(role)


def invitable_roles(who: User | Role) -> frozenset[Role]:
    """Owners invite anyone. Anyone else who may invite only fulfillment or viewer, and
    only a role that would not see more than they do themselves: a manager who may not see
    payouts cannot invite a viewer, who would."""
    role = who.role if not isinstance(who, Role) else who
    if role is Role.owner:
        return ALL
    if not allowed(who, "team.invite"):
        return frozenset()
    mine = _of(who)
    return frozenset(r for r in (Role.fulfillment, Role.viewer) if role_defaults(r) <= mine)
