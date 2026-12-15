"""Per-person permissions set by the owner (services/permissions.py) and the money a person
may not see never leaving the server (services/money_view.py).

Security: a person can never be handed an owner-only power, only an owner sets anyone's
permissions, a lost power takes its keys and invites with it, and money is stripped from
every JSON answer, not only from the pages that remember to hide it. Efficiency: none of it
costs a statement, and stripping is one linear walk only for someone who lacks money."""

import re
import time

import pytest
from sqlalchemy import select

from app.cli.seed_demo import DEMO_OWNER, DEMO_PASSWORD, DEMO_VIEWER
from app.db import db
from app.models import Device, Invite, Role, Sale, Show, User
from app.services import money_view
from app.services.permissions import (
    MONEY,
    OWNER_ONLY,
    PERMISSIONS,
    SECTIONS,
    SETTABLE,
    allowed,
    effective,
    invitable_roles,
    permissions_for,
)
from tests.test_query_counts import count_statements  # noqa: F401 (fixture)

PW = "correct-horse-battery"

# What each role could do before per-person permissions existed. The defaults must not move:
# nobody's access changes until the owner changes it.
BEFORE = {
    "team.view": {"owner", "manager"},
    "team.invite": {"owner", "manager"},
    "team.manage": {"owner"},
    "devices.manage": {"owner", "manager"},
    "audit.view": {"owner", "manager"},
    "settings.manage": {"owner"},
    "licence.accept": {"owner"},
    "whatnot.view": {"owner", "manager"},
    "whatnot.manage": {"owner"},
    "shows.view": {"owner", "manager", "fulfillment", "viewer"},
    "shows.delete": {"owner"},
    "shows.merge": {"owner"},
    "inventory.view": {"owner", "manager", "fulfillment", "viewer"},
    "inventory.write": {"owner", "manager"},
    "orders.view": {"owner", "manager", "fulfillment", "viewer"},
    "orders.fulfill": {"owner", "manager", "fulfillment"},
    "orders.reconcile": {"owner", "manager"},
    "orders.labels": {"owner", "manager"},
    "review.act": {"owner", "manager"},
    "buyers.view": {"owner", "manager", "fulfillment", "viewer"},
    "buyers.manage": {"owner", "manager", "fulfillment"},
}


# ---------- the matrix ----------


def test_role_defaults_are_what_each_role_could_do_before():
    for p, roles in BEFORE.items():
        assert {r.value for r in PERMISSIONS[p]} == roles, p
    # The new ones split what was one before, with the same holders.
    assert PERMISSIONS["dashboard.view"] == PERMISSIONS["shows.view"]
    assert PERMISSIONS["products.manage"] == PERMISSIONS["inventory.write"]
    # Money, and the reports that are all money, are the owner's until given (Soto, 2026-12-15).
    for p in (*MONEY, "reports.view"):
        assert PERMISSIONS[p] == {Role.owner}, p
        assert p not in OWNER_ONLY  # but the owner may give them to a person
    for role in (Role.manager, Role.fulfillment, Role.viewer):
        assert not (effective(role) & {*MONEY, "reports.view"}), role


def test_every_permission_is_owner_only_or_on_the_team_page_exactly_once():
    listed = [p for s in SECTIONS for p, _ in s["items"]]
    assert len(listed) == len(set(listed))
    assert set(listed) == set(PERMISSIONS) - OWNER_ONLY
    assert OWNER_ONLY == {
        "team.manage",
        "settings.manage",
        "licence.accept",
        "whatnot.manage",
        "shows.delete",
        "shows.merge",
    }


def test_owner_only_can_never_be_given_and_owners_cannot_be_narrowed():
    everything = {p: True for p in PERMISSIONS}
    for role in (Role.manager, Role.fulfillment, Role.viewer):
        assert not (effective(role, everything) & OWNER_ONLY), role
    assert effective(Role.owner, {p: False for p in PERMISSIONS}) == set(PERMISSIONS)


def test_junk_in_the_stored_settings_is_ignored():
    for junk in (None, [], "x", {"nope": True}, {"money.prices": "no"}, {"money.prices": 0}):
        assert effective(Role.viewer, junk) == effective(Role.viewer), junk


def test_a_person_starts_from_their_role_and_differs_only_where_set():
    u = User(
        role=Role.viewer, permission_overrides={"inventory.write": True, "money.totals": False}
    )
    assert allowed(u, "inventory.write") and not allowed(Role.viewer, "inventory.write")
    assert not allowed(u, "money.totals")
    assert set(permissions_for(u)) == (effective(Role.viewer) | {"inventory.write"}) - {
        "money.totals"
    }
    with pytest.raises(KeyError):
        allowed(u, "not.a.permission")


def test_who_may_invite_never_invites_someone_who_sees_more():
    m = User(role=Role.manager, permission_overrides=None)
    assert invitable_roles(m) == {Role.fulfillment, Role.viewer}
    m.permission_overrides = {"money.payouts": True}
    assert invitable_roles(m) == {Role.fulfillment, Role.viewer}
    m.permission_overrides = {"orders.fulfill": False}
    assert invitable_roles(m) == {Role.viewer}  # a packer packs, this manager does not
    m.permission_overrides = {"orders.view": False}
    assert invitable_roles(m) == frozenset()
    f = User(role=Role.fulfillment, permission_overrides={"team.invite": True})
    assert invitable_roles(f) == {Role.fulfillment, Role.viewer}
    v = User(role=Role.viewer, permission_overrides={"team.invite": True})
    assert invitable_roles(v) == {Role.viewer}  # never a packer, who may pack
    assert invitable_roles(User(role=Role.owner)) == frozenset(Role)


# ---------- the Team page: only the owner sets them ----------


def _join(app, client, owner_h, email, role):
    token = (
        client.post("/api/team/invites", json={"email": email, "role": role}, headers=owner_h)
        .get_json()["acceptUrl"]
        .rsplit("/", 1)[1]
    )
    them = app.test_client()
    h = {"X-CSRF-Token": them.get("/api/auth/csrf").get_json()["token"]}
    r = them.post(
        "/api/auth/invites/accept", json={"token": token, "name": email, "password": PW}, headers=h
    )
    assert r.status_code == 201, r.get_json()
    with app.app_context():
        uid = db.session.scalar(select(User.id).where(User.email == email))
    return them, h, uid


@pytest.fixture
def team(app, client):
    h = {"X-CSRF-Token": client.get("/api/auth/csrf").get_json()["token"]}
    r = client.post(
        "/api/auth/signup",
        json={
            "acceptLicence": True,
            "organization": "Shop",
            "name": "O",
            "email": "o@x.test",
            "password": PW,
        },
        headers=h,
    )
    assert r.status_code == 201, r.get_json()
    mgr, mh, mid = _join(app, client, h, "m@x.test", "manager")
    pack, ph, pid = _join(app, client, h, "p@x.test", "fulfillment")
    with app.app_context():
        oid = db.session.scalar(select(User.id).where(User.email == "o@x.test"))
    return {"h": h, "owner": oid, "mgr": (mgr, mh, mid), "pack": (pack, ph, pid)}


def _set(client, h, uid, **perms):
    return client.patch(f"/api/team/users/{uid}", json={"permissions": perms}, headers=h)


def test_the_owner_sets_a_person_and_only_the_differences_are_stored(app, client, team):
    _, _, mid = team["mgr"]
    r = client.patch(
        f"/api/team/users/{mid}",
        json={"permissions": {"money.payouts": True, "review.act": True, "orders.view": None}},
        headers=team["h"],
    )
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert "money.payouts" in body["permissions"] and "review.act" in body["permissions"]
    # review.act is a manager's anyway: nothing to keep for it.
    assert body["customPermissions"] == {"money.payouts": True}
    with app.app_context():
        assert db.session.get(User, mid).permission_overrides == {"money.payouts": True}
    sections = client.get("/api/team").get_json()["permissionSections"]
    assert {i["permission"] for s in sections for i in s["items"]} == SETTABLE
    # Back to the role.
    assert (
        _set(client, team["h"], mid, **{"money.payouts": None}).get_json()["customPermissions"]
        == {}
    )
    with app.app_context():
        assert db.session.get(User, mid).permission_overrides is None


def test_the_change_is_in_the_activity_log_in_words(app, client, team):
    _, _, mid = team["mgr"]
    _set(
        client,
        team["h"],
        mid,
        **{"money.prices": True, "money.totals": True, "orders.labels": False},
    )
    text = " ".join(e["summary"] for e in client.get("/api/audit").get_json()["entries"])
    text = text.lower()
    assert (
        "let " in text
        and "took from" in text
        and "print whatnot labels" in text
        and "sale prices" in text
        and "sales totals" in text
    )
    assert "money." not in text  # never the code


@pytest.mark.parametrize(
    "perms, status",
    [
        ({"team.manage": True}, 400),  # owner-only
        ({"settings.manage": True}, 400),
        ({"shows.delete": True}, 400),
        ({"nope.nope": True}, 400),
        ({"money.prices": "yes"}, 400),
        ({}, 400),
    ],
)
def test_what_cannot_be_set(app, client, team, perms, status):
    _, _, mid = team["mgr"]
    r = _set(client, team["h"], mid, **perms)
    assert r.status_code == status, r.get_json()
    with app.app_context():
        assert db.session.get(User, mid).permission_overrides is None
    assert (
        client.patch(
            f"/api/team/users/{mid}", json={"permissions": ["money.prices"]}, headers=team["h"]
        ).status_code
        == 400
    )


def test_an_owner_cannot_be_narrowed_and_only_an_owner_sets_anyone(app, client, team):
    assert _set(client, team["h"], team["owner"], **{"money.prices": False}).status_code == 409
    mgr, mh, mid = team["mgr"]
    _, _, pid = team["pack"]
    # A manager may see the team but not change anyone's permissions, not even their own.
    assert mgr.get("/api/team").status_code == 200
    assert _set(mgr, mh, pid, **{"orders.fulfill": False}).status_code == 403
    assert _set(mgr, mh, mid, **{"settings.manage": True}).status_code == 403
    # Even given every settable permission, a manager is never given the owner's.
    assert _set(client, team["h"], mid, **dict.fromkeys(SETTABLE, True)).status_code == 200
    assert _set(mgr, mh, pid, **{"orders.fulfill": False}).status_code == 403
    assert mgr.patch("/api/team/organization", json={"name": "Mine"}, headers=mh).status_code == 403


def test_another_shops_person_cannot_be_reached(app, client, team):
    with app.app_context():
        from app.models import Organization

        other = Organization(name="Other", slug="other")
        db.session.add(other)
        db.session.flush()
        u = User(
            organization_id=other.id,
            email="z@x.test",
            name="Z",
            role=Role.viewer,
            password_hash="x",
            session_token="t" * 32,
        )
        db.session.add(u)
        db.session.commit()
        zid = u.id
    assert _set(client, team["h"], zid, **{"money.prices": False}).status_code == 404
    with app.app_context():
        assert db.session.get(User, zid).permission_overrides is None


def test_a_role_change_starts_again_from_the_new_role(app, client, team):
    _, _, pid = team["pack"]
    _set(client, team["h"], pid, **{"money.prices": False})
    r = client.patch(f"/api/team/users/{pid}", json={"role": "viewer"}, headers=team["h"])
    assert r.status_code == 200 and r.get_json()["customPermissions"] == {}
    both = client.patch(
        f"/api/team/users/{pid}",
        json={"role": "manager", "permissions": {"money.prices": False}},
        headers=team["h"],
    )
    assert both.status_code == 409


# ---------- the change takes effect at once, both ways ----------


def test_taking_and_giving_takes_effect_on_the_next_request(app, client, team):
    mgr, mh, mid = team["mgr"]
    pack, ph, pid = team["pack"]
    assert mgr.get("/api/dashboard").status_code == 200
    _set(client, team["h"], mid, **{"dashboard.view": False, "products.manage": False})
    assert mgr.get("/api/dashboard").status_code == 403
    assert "dashboard.view" not in mgr.get("/api/auth/me").get_json()["permissions"]
    assert mgr.post("/api/products", json={"name": "X"}, headers=mh).status_code == 403
    # Stock is still theirs: a count, an alert level, but not a new product through Receive.
    created = client.post(
        "/api/products",
        json={"name": "Holo", "skus": [{"code": "H1", "priceCents": 1200}]},
        headers=team["h"],
    ).get_json()["product"]
    sku = created["skus"][0]["id"]
    assert mgr.patch(f"/api/skus/{sku}", json={"lowStockAt": 2}, headers=mh).status_code == 200
    assert mgr.patch(f"/api/skus/{sku}", json={"name": "Holo 2"}, headers=mh).status_code == 403
    assert (
        mgr.post(
            "/api/inventory/receive",
            json={"lines": [{"new": {"name": "Sneaky"}, "quantity": 1}]},
            headers=mh,
        ).status_code
        == 403
    )
    assert (
        mgr.post(
            "/api/inventory/receive",
            json={"lines": [{"skuId": sku, "quantity": 2}], "receiptId": "a" * 32},
            headers=mh,
        ).status_code
        == 201
    )
    assert mgr.post("/api/inventory/import", json={"csv": "a,b\n"}, headers=mh).status_code == 403
    # A packer given stock may count it.
    assert pack.post("/api/inventory/count", json={"counts": []}, headers=ph).status_code == 403
    _set(client, team["h"], pid, **{"inventory.write": True})
    assert (
        pack.post(
            "/api/inventory/receive",
            json={"lines": [{"skuId": sku, "quantity": 1}], "receiptId": "b" * 32},
            headers=ph,
        ).status_code
        == 201
    )


def test_losing_laptops_or_invites_takes_their_keys_and_invites(app, client, team):
    mgr, mh, mid = team["mgr"]
    r = mgr.post("/api/team/invites", json={"email": "v@x.test", "role": "viewer"}, headers=mh)
    assert r.status_code == 201, r.get_json()
    d = mgr.post("/api/devices", json={"name": "Laptop"}, headers=mh)
    assert d.status_code == 201, d.get_json()
    _set(client, team["h"], mid, **{"devices.manage": False})
    with app.app_context():
        assert (
            db.session.scalar(select(Device.revoked_at).where(Device.created_by_id == mid))
            is not None
        )
        assert not db.session.scalar(select(Invite).where(Invite.invited_by_id == mid)).pending
    assert mgr.get("/api/devices").status_code == 403


def test_a_harmless_change_keeps_their_keys(app, client, team):
    mgr, mh, mid = team["mgr"]
    assert mgr.post("/api/devices", json={"name": "Laptop"}, headers=mh).status_code == 201
    _set(client, team["h"], mid, **{"money.payouts": False})
    with app.app_context():
        assert (
            db.session.scalar(select(Device.revoked_at).where(Device.created_by_id == mid)) is None
        )


# ---------- money never leaves the server ----------


def test_strip_drops_each_kind_of_money_and_unknown_cents_fail_closed():
    data = {
        "priceCents": 100,
        "revenuePaidCents": 2,
        "ledger": {"netCents": 3},
        "brandNewThingCents": 9,
        "items": [{"priceCents": 1, "qty": 2, "summary": "won for $12.50, lot $1 PULLS"}],
        "reason": "says $1,234.00 vs $?",
        "title": "$5.00 mystery",  # a title someone typed: never touched
    }
    assert money_view.strip(data, frozenset()) is data  # nothing to hide: no copy, no walk
    out = money_view.strip(data, frozenset({"money.prices"}))
    assert "priceCents" not in out and "priceCents" not in out["items"][0]
    assert out["revenuePaidCents"] == 2 and out["ledger"] == {"netCents": 3}
    assert "brandNewThingCents" not in out  # unknown money: only for who sees all of it
    assert out["items"][0]["summary"] == "won for $•••, lot $1 PULLS"
    assert out["reason"] == "says $••• vs $•••" and out["title"] == "$5.00 mystery"
    out = money_view.strip(data, frozenset({"money.payouts"}))
    assert "ledger" not in out and out["priceCents"] == 100 and out["reason"] == data["reason"]
    out = money_view.strip(data, frozenset(MONEY))
    assert not [k for k in _keys(out) if k.endswith("Cents")]


def _keys(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from _keys(v)
    elif isinstance(node, list):
        for v in node:
            yield from _keys(v)


def _strings(node, key=None):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _strings(v, k)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v, key)
    elif isinstance(node, str):
        yield key, node


def _sweep_urls(app, ids):
    """Every GET under /api a signed-in person can open, with the demo's ids filled in."""
    skip = (
        "/api/auth/",
        "/api/health",
        "/api/extension",
        "/api/ingest",
        "/api/pair",
        "/api/webhooks",
        "/api/whatnot/fake",
    )
    urls = []
    for rule in app.url_map.iter_rules():
        if "GET" not in rule.methods or not rule.rule.startswith("/api/"):
            continue
        if rule.rule.startswith(skip) or rule.rule.endswith(".xlsx"):
            continue
        url = rule.rule
        for arg in rule.arguments:
            if arg not in ids:
                url = None
                break
            url = re.sub(rf"<(?:\w+:)?{arg}>", str(ids[arg]), url)
        if url:
            urls.append(url)
    return sorted(set(urls))


@pytest.fixture
def demo(app, client):
    assert app.test_cli_runner().invoke(args=["seed-demo"]).exit_code == 0
    h = {"X-CSRF-Token": client.get("/api/auth/csrf").get_json()["token"]}
    assert (
        client.post(
            "/api/auth/login", json={"email": DEMO_OWNER, "password": DEMO_PASSWORD}, headers=h
        ).status_code
        == 200
    )
    with app.app_context():
        viewer = db.session.scalar(select(User.id).where(User.email == DEMO_VIEWER))
        show = db.session.scalar(select(Show.id).order_by(Show.id))
        sale = db.session.scalar(select(Sale).where(Sale.order_id.is_not(None)).order_by(Sale.id))
        ids = {
            "show_id": show,
            "id": show,
            "showId": show,
            "order_id": sale.order_id,
            "sale_id": sale.id,
            "sku_id": sale.sku_id,
            "name": sale.buyer_username,
            "buyer": sale.buyer_username,
            "user_id": viewer,
        }
    return {"h": h, "viewer": viewer, "ids": ids}


def _viewer_client(app):
    them = app.test_client()
    h = {"X-CSRF-Token": them.get("/api/auth/csrf").get_json()["token"]}
    r = them.post(
        "/api/auth/login", json={"email": DEMO_VIEWER, "password": DEMO_PASSWORD}, headers=h
    )
    assert r.status_code == 200
    return them


def test_no_page_sends_money_to_someone_who_may_see_none(app, client, demo):
    """The sweep: every GET page the person may open, on a shop with sales, orders and Review
    questions. Not one *Cents key, ledger, or server-written amount reaches them."""
    every = dict.fromkeys(SETTABLE, True) | dict.fromkeys(MONEY, False)
    assert _set(client, demo["h"], demo["viewer"], **every).status_code == 200
    them = _viewer_client(app)
    urls = _sweep_urls(app, demo["ids"])
    assert len(urls) > 30, urls  # the sweep really covers the app
    opened = 0
    for url in urls:
        r = them.get(url)
        if r.status_code != 200 or not r.is_json:
            continue
        opened += 1
        body = r.get_json()
        hidden = [k for k in _keys(body) if k.endswith("Cents") or k in money_view.KEYS]
        assert not hidden, (url, hidden)
        for key, s in _strings(body):
            if key in money_view.SENTENCE_KEYS:
                assert not re.search(r"\$\d[\d,]*\.\d{2}\b", s), (url, key, s)
    assert opened > 25
    # The same person with every kind of money sees it again (the sweep is not vacuous).
    _set(client, demo["h"], demo["viewer"], **dict.fromkeys(MONEY, True))
    them = _viewer_client(app)
    seen = set()
    for url in urls:
        r = them.get(url)
        if r.status_code == 200 and r.is_json:
            seen |= {k for k in _keys(r.get_json()) if k.endswith("Cents")}
    assert {"priceCents", "revenuePaidCents"} <= seen


def test_prices_only_hide_prices_and_totals_only_totals(app, client, demo):
    # Given money and reports, then prices taken back.
    every_kind = {**dict.fromkeys(MONEY, True), "reports.view": True}
    _set(client, demo["h"], demo["viewer"], **(every_kind | {"money.prices": False}))
    them = _viewer_client(app)
    show = demo["ids"]["show_id"]
    sales = them.get(f"/api/shows/{show}/sales").get_json()
    assert not [k for k in _keys(sales) if k == "priceCents"]
    assert "revenuePaidCents" in set(_keys(them.get("/api/dashboard").get_json()))
    _set(client, demo["h"], demo["viewer"], **{"money.prices": True, "money.totals": False})
    them = _viewer_client(app)
    assert "priceCents" in set(_keys(them.get(f"/api/shows/{show}/sales").get_json()))
    assert not [k for k in _keys(them.get("/api/dashboard").get_json()) if k.startswith("revenue")]
    # The Whatnot sales card and the workbooks are refused outright: they are all money.
    assert them.get("/api/dashboard/whatnot").status_code == 403
    assert them.get(f"/api/reports/show/{show}.xlsx").status_code == 403
    assert them.get("/api/reports/overview.xlsx").status_code == 403
    assert them.get("/api/whatnot/ledger").status_code == 200  # payouts are still theirs
    # By default a viewer sees no money at all, and cannot open the ledger.
    _set(client, demo["h"], demo["viewer"], **dict.fromkeys([*MONEY, "reports.view"], None))
    them = _viewer_client(app)
    assert not [
        k for k in _keys(them.get(f"/api/shows/{show}/sales").get_json()) if k.endswith("Cents")
    ]
    assert them.get("/api/whatnot/ledger").status_code == 403


def test_a_price_cannot_be_set_by_someone_who_may_not_see_it(app, client, demo):
    _set(client, demo["h"], demo["viewer"], **{"products.manage": True})
    them = _viewer_client(app)
    h = {"X-CSRF-Token": them.get("/api/auth/csrf").get_json()["token"]}
    sku = demo["ids"]["sku_id"]
    assert them.patch(f"/api/skus/{sku}", json={"priceCents": 1}, headers=h).status_code == 403
    assert them.patch(f"/api/skus/{sku}", json={"weightOz": 3}, headers=h).status_code == 200


# ---------- efficiency ----------


def test_permissions_cost_no_statement(app, client, demo, count_statements):  # noqa: F811
    """A person's permissions ride on their user row: setting some apart adds no query to a
    page (the strip runs after the response is built, in memory)."""
    url = f"/api/shows/{demo['ids']['show_id']}/sales"
    _set(client, demo["h"], demo["viewer"], **dict.fromkeys(MONEY, True))
    them = _viewer_client(app)
    them.get(url)
    with count_statements() as plain:
        assert them.get(url).status_code == 200
    _set(client, demo["h"], demo["viewer"], **dict.fromkeys(MONEY, False))
    them = _viewer_client(app)
    them.get(url)
    with count_statements() as narrowed:
        assert them.get(url).status_code == 200
    assert narrowed.count <= plain.count


def test_stripping_a_big_answer_is_fast():
    rows = [
        {
            "id": i,
            "priceCents": i,
            "buyer": f"b{i}",
            "summary": f"won for ${i}.00",
            "items": [{"shareCents": 1, "sku": {"code": "X"}}],
        }
        for i in range(20_000)
    ]
    start = time.perf_counter()
    out = money_view.strip({"sales": rows, "totalCents": 5}, frozenset(MONEY))
    took = time.perf_counter() - start
    assert len(out["sales"]) == 20_000 and "priceCents" not in out["sales"][0]
    assert took < 1.0, took  # about 0.05 s here; a page holds a few hundred rows
