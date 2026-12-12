"""Settings → Whatnot: an owner connects the shop's second Whatnot account (design part 4).
The server holds a token for it; the page offers its handle (never a token, a setting's name
or Whatnot's seller id), the account starts in "compare only", and it is read with its own
token. Every name here is made up."""

import pytest
from sqlalchemy import delete, select

from app.db import db
from app.models import AuditLog, Job, WhatnotConnection
from app.services import activity


@pytest.fixture
def one_of_two(app, two_sellers):
    """The shop has connected its first account; the server also holds the second's token."""
    with app.app_context():
        db.session.execute(
            delete(WhatnotConnection).where(WhatnotConnection.id == two_sellers["conn_b"])
        )
        db.session.commit()
    return two_sellers


def _offered(client):
    r = client.get("/api/whatnot/accounts/available")
    assert r.status_code == 200, r.get_json()
    return r.get_json()["accounts"]


def test_the_owner_adds_the_second_account_and_it_starts_in_compare_only(
    app, client, one_of_two, sign_in
):
    h = sign_in(one_of_two["org"])
    offered = _offered(client)
    assert [a["username"] for a in offered] == ["second_shop"]
    body = client.get("/api/whatnot/accounts/available").get_data(as_text=True)
    assert "2345678" not in body and "wn_pat" not in body and "SECOND" not in body
    r = client.post("/api/whatnot/accounts", json={"key": offered[0]["key"]}, headers=h)
    assert r.status_code == 200, r.get_json()
    s = r.get_json()
    assert [(a["username"], a["main"], a["connected"], a["ordersMode"]) for a in s["accounts"]] == [
        ("host_shop", True, True, "shadow"),
        ("second_shop", False, True, "shadow"),
    ]
    assert "2345678" not in r.get_data(as_text=True)
    with app.app_context():
        conn = db.session.scalar(
            select(WhatnotConnection).where(WhatnotConnection.username == "second_shop")
        )
        assert conn.seller_id == "2345678" and conn.active and conn.orders_mode == "shadow"
        assert db.session.scalar(
            select(Job).where(
                Job.kind == "whatnot_sync", Job.payload["connection_id"].as_integer() == conn.id
            )
        )
        entry = db.session.scalar(
            select(AuditLog).where(AuditLog.action == "whatnot.account_added")
        )
        assert activity.describe(entry.action, entry.details) == (
            "Connected another Whatnot account to the shop: @second_shop"
        )
    # Nothing left to offer; adding again changes nothing.
    assert _offered(client) == []
    r = client.post("/api/whatnot/accounts", json={"key": offered[0]["key"]}, headers=h)
    assert r.status_code == 409


def test_each_account_has_its_own_way_with_orders(app, client, one_of_two, sign_in):
    h = sign_in(one_of_two["org"])
    key = _offered(client)[0]["key"]
    s = client.post("/api/whatnot/accounts", json={"key": key}, headers=h).get_json()
    second = next(a["id"] for a in s["accounts"] if not a["main"])
    r = client.patch(
        "/api/whatnot/settings", json={"connectionId": second, "ordersMode": "auto"}, headers=h
    )
    assert r.status_code == 200
    modes = {a["username"]: a["ordersMode"] for a in r.get_json()["accounts"]}
    assert modes == {"host_shop": "shadow", "second_shop": "auto"}
    assert r.get_json()["ordersMode"] == "shadow"  # the main account's, as before


def test_the_owner_removes_the_second_account_but_not_the_main_one_this_way(
    app, client, one_of_two, sign_in
):
    h = sign_in(one_of_two["org"])
    key = _offered(client)[0]["key"]
    s = client.post("/api/whatnot/accounts", json={"key": key}, headers=h).get_json()
    main = next(a["id"] for a in s["accounts"] if a["main"])
    second = next(a["id"] for a in s["accounts"] if not a["main"])
    assert client.delete(f"/api/whatnot/accounts/{main}", headers=h).status_code == 409
    r = client.delete(f"/api/whatnot/accounts/{second}", headers=h)
    assert r.status_code == 200
    assert [a["username"] for a in r.get_json()["accounts"]] == ["host_shop"]
    with app.app_context():
        assert not db.session.get(WhatnotConnection, second).active
    # Offered again, and adding it back reconnects the same row.
    assert [a["username"] for a in _offered(client)] == ["second_shop"]
    client.post("/api/whatnot/accounts", json={"key": key}, headers=h)
    with app.app_context():
        assert db.session.get(WhatnotConnection, second).active


def test_only_the_owner_adds_an_account(app, client, one_of_two, sign_in):
    h = sign_in(one_of_two["org"], role="manager", email="m@x.test")
    assert client.get("/api/whatnot/accounts/available").status_code == 403
    assert client.post("/api/whatnot/accounts", json={"key": "x"}, headers=h).status_code == 403


def test_an_unknown_key_connects_nothing(app, client, one_of_two, sign_in):
    h = sign_in(one_of_two["org"])
    r = client.post("/api/whatnot/accounts", json={"key": "not-an-account"}, headers=h)
    assert r.status_code == 409 and "TOKEN" not in r.get_json()["error"]
    with app.app_context():
        assert db.session.scalar(select(db.func.count()).select_from(WhatnotConnection)) == 1


def test_a_shop_must_connect_its_main_account_first(app, client, one_of_two, sign_in):
    h = sign_in(one_of_two["org"])
    with app.app_context():
        db.session.execute(delete(WhatnotConnection))
        db.session.commit()
    r = client.post("/api/whatnot/accounts", json={"key": "anything"}, headers=h)
    assert r.status_code == 409 and "main Whatnot account first" in r.get_json()["error"]
