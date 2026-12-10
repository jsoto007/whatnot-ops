import pytest
from sqlalchemy import select

from app.db import db
from app.models import Order, OrderStatus, ReviewItem, Sale, SaleStatus, Show, User
from app.services import orders, pipeline, reconcile
from app.services.inventory import Actor
from app.services.orders import OrderError
from tests.test_pipeline import level, open_reviews, run, sales


def order_of(app, buyer):
    with app.app_context():
        o = db.session.scalar(select(Order).where(Order.buyer_username == buyer))
        return (o.status.value, len(o.sales), orders.verified(o)) if o else None


def owner(app, org_id):
    u = User(
        organization_id=org_id,
        email="o@x.test",
        name="O",
        password_hash="x",
        role="owner",
        session_token="t",
    )
    db.session.add(u)
    db.session.flush()
    return u


CSV = """Order ID,Buyer,Product,Quantity,Sold Price,Status
W1,lani808,Red bundle,1,25.00,Paid
W2,lani808,Red bundle,2,50.00,Paid
W3,kat.c,Red bundle,1,25.00,Refunded
W4,stranger,Red bundle,1,25.00,Paid
"""


def test_sales_group_into_one_order_per_buyer_and_show(app, world):
    world["say"](
        app,
        [
            ("", "lani808 won Red bundle"),
            ("", "lani808 won Red bundle x2"),
            ("", "kat.c won Red bundle"),
        ],
    )
    run(app, world["show"])
    # Whatnot charges every win, so each order is paid (ready to pick) right away.
    assert order_of(app, "lani808") == ("paid", 2, True)
    assert order_of(app, "kat.c") == ("paid", 1, True)
    with app.app_context():
        assert db.session.scalar(select(db.func.count()).select_from(Order)) == 2


def test_order_follows_its_sales_until_fulfilment(app, world):
    world["say"](app, [("", "lani808 won Red bundle"), ("host_shop", "cancelled for lani808")])
    run(app, world["show"])
    assert order_of(app, "lani808") == ("cancelled", 1, False)


def test_order_with_an_unrecognised_item_cannot_be_picked(app, world):
    """A sale whose item matched no product stays detected (nothing reserved or paid), so
    its order stays open until a person assigns the item in Review."""
    world["say"](app, [("", "cardguy bought mystery box for $10")])
    run(app, world["show"])
    assert sales(app, world["show"]) == [("cardguy", "detected", None, 1)]
    with app.app_context():
        o = db.session.scalar(select(Order))
        assert o.status is OrderStatus.open
        with pytest.raises(OrderError, match="needs a decision in Review"):
            orders.advance(o, OrderStatus.picking, actor_label="o")


def test_reconcile_preview_then_apply_confirms_payments_and_restocks_refunds(app, world):
    world["say"](
        app,
        [
            ("", "lani808 won Red bundle"),
            ("", "lani808 won Red bundle x2"),
            ("", "kat.c won Red bundle"),
            ("", "dave-77 won Red bundle"),
        ],
    )
    run(app, world["show"])
    # 1 + 2 + 1 + 1 sold (paid at the win) against 3 on the shelf: oversold by 2, nothing
    # refused
    assert level(app, world["red"]) == (-2, 0)
    with app.app_context():
        show = db.session.get(Show, world["show"])
        p = reconcile.plan(show, reconcile.parse_csv(CSV))
        # lani808's sales are already paid: the file only confirms them
        assert [r.action for r in p.rows] == ["unchanged", "unchanged", "cancel", "unmatched"]
        assert p.summary == {"unchanged": 2, "cancel": 1, "unmatched": 1, "uncovered": 1}
        dave = db.session.scalar(select(Sale).where(Sale.buyer_username == "dave-77"))
        assert p.uncovered == [dave.id]
        db.session.rollback()
    assert level(app, world["red"]) == (-2, 0)  # preview changed nothing
    with app.app_context():
        show = db.session.get(Show, world["show"])
        u = owner(app, world["org"])
        p = reconcile.plan(show, reconcile.parse_csv(CSV))
        reconcile.apply(show, p, actor=Actor.user(u), user=u, import_id="imp1")
        db.session.commit()
    assert sorted(sales(app, world["show"])) == sorted(
        [
            ("lani808", "paid", "RED", 1),
            ("lani808", "paid", "RED", 2),
            ("kat.c", "cancelled", "RED", 1),
            ("dave-77", "paid", "RED", 1),
        ]
    )
    # 3 for lani808 and dave's 1 stay sold, kat.c's refund put hers back: 1 to buy
    assert level(app, world["red"]) == (-1, 0)
    assert order_of(app, "lani808") == ("paid", 2, True)
    assert order_of(app, "kat.c") == ("cancelled", 1, False)
    # dave: not in the file; stranger: in the file but no sale.
    assert sorted(r for r, _ in open_reviews(app)) == [
        "no_payment_record",
        "unmatched_payment",
    ]
    with app.app_context():
        s = db.session.scalar(select(Sale).where(Sale.buyer_username == "lani808"))
        assert s.external_order_id == "W1" and s.paid_at is not None
        # re-applying the same file is a no-op
        show = db.session.get(Show, world["show"])
        p = reconcile.plan(show, reconcile.parse_csv(CSV))
        assert [r.action for r in p.rows] == ["unchanged", "unchanged", "unchanged", "unmatched"]
        n = db.session.scalar(select(db.func.count()).select_from(ReviewItem))
        reconcile.apply(
            show,
            p,
            actor=Actor.user(
                owner(app, world["org"]) if False else db.session.scalar(select(User))
            ),
            import_id="imp2",
        )
        db.session.commit()
        assert db.session.scalar(select(db.func.count()).select_from(ReviewItem)) == n
    assert level(app, world["red"]) == (-1, 0)


def test_parse_csv_is_tolerant_about_headers_and_statuses():
    rows = reconcile.parse_csv(
        "username,listing title,status\n@lani808,Red bundle,completed\nkat.c,Red bundle,\n"
        "bob,Red bundle,weird\n,x,paid\n"
    )
    assert [(r.buyer, r.status, r.action) for r in rows] == [
        ("lani808", "paid", ""),
        ("kat.c", "paid", ""),
        ("bob", "unknown", "skip"),
        ("", "paid", "skip"),
    ]
    with pytest.raises(reconcile.ReconcileError, match="buyer column"):
        reconcile.parse_csv("a,b\n1,2\n")


def test_fulfilment_flow_pick_pack_ship_and_pick_list(app, world):
    world["say"](app, [("", "lani808 won Red bundle x2"), ("", "kat.c won Red bundle")])
    run(app, world["show"])
    with app.app_context():
        show = db.session.get(Show, world["show"])
        u = owner(app, world["org"])
        reconcile.apply(
            show,
            reconcile.plan(
                show,
                reconcile.parse_csv(
                    "Buyer,Product,Status\nlani808,Red bundle,paid\nkat.c,Red bundle,paid\n"
                ),
            ),
            actor=Actor.user(u),
            import_id="i",
        )
        db.session.commit()
        assert orders.pick_list(show) == [
            {
                "skuId": world["red"],
                "code": "RED",
                "product": "Red bundle",
                "variant": "",
                "quantity": 3,
                "orders": 2,
                "gifts": 0,
            }
        ]
        o = db.session.scalar(select(Order).where(Order.buyer_username == "lani808"))
        orders.advance(o, OrderStatus.picking, actor_label="o")
        with pytest.raises(OrderError):
            orders.advance(o, OrderStatus.shipped, actor_label="o")  # must pack first
        orders.advance(o, OrderStatus.packed, actor_label="o")
        orders.advance(o, OrderStatus.shipped, actor_label="o", tracking="1Z999")
        db.session.commit()
        assert o.tracking == "1Z999" and o.shipped_at is not None
        assert {s.status for s in o.sales} == {SaleStatus.fulfilled}
        assert orders.pick_list(show) == [
            {
                "skuId": world["red"],
                "code": "RED",
                "product": "Red bundle",
                "variant": "",
                "quantity": 1,
                "orders": 1,
                "gifts": 0,
            }
        ]
        # a cancel line after shipping flags, releases nothing
        pipeline.set_sale_status(o.sales[0], SaleStatus.cancelled, reason="late", actor=Actor())
        assert o.sales[0].flagged is True
        db.session.rollback()
    assert level(app, world["red"]) == (0, 0)


def test_order_routes_and_permissions(client, app, world):
    world["say"](app, [("", "lani808 won Red bundle")])
    run(app, world["show"])
    r = client.get("/api/auth/csrf")
    h = {"X-CSRF-Token": r.get_json()["token"]}
    client.post(
        "/api/auth/signup",
        json={
            "acceptLicence": True,
            "organization": "O",
            "name": "O",
            "email": "o@x.test",
            "password": "correct-horse-battery",
        },
        headers=h,
    )
    with app.app_context():
        u = db.session.scalar(select(User))
        u.organization_id = world["org"]
        db.session.commit()
    # paid at the win: the order is in the pick queue at once, nothing is open
    assert client.get("/api/orders?status=open").get_json()["orders"] == []
    queued = client.get("/api/orders?status=queue").get_json()["orders"]
    assert (
        queued[0]["buyer"] == "lani808"
        and queued[0]["status"] == "paid"
        and queued[0]["verified"] is True
        and queued[0]["totalCents"] == 2500
    )
    oid = queued[0]["id"]
    assert (
        client.post(f"/api/orders/{oid}/status", json={"status": "shipped"}, headers=h).status_code
        == 409
    )  # must pick and pack first
    r = client.post(
        f"/api/orders/shows/{world['show']}/reconcile",
        json={"csv": "Buyer,Product,Status\nlani808,Red bundle,paid\n", "apply": True},
        headers=h,
    )
    # the payment file confirms what the win already paid
    assert r.status_code == 200 and r.get_json()["summary"] == {"unchanged": 1}
    assert client.get("/api/orders?status=queue").get_json()["orders"][0]["status"] == "paid"
    assert (
        client.get(f"/api/orders/shows/{world['show']}/pick-list").get_json()["items"][0][
            "quantity"
        ]
        == 1
    )
    r = client.post(f"/api/orders/{oid}/status", json={"status": "picking"}, headers=h)
    assert r.get_json()["order"]["status"] == "picking"
    # the slip's "Packed by": initials typed in advance stay once the order is packed
    r = client.patch(f"/api/orders/{oid}", json={"packedBy": " JS "}, headers=h)
    assert r.get_json()["order"]["packedBy"] == "JS"
    assert client.get(f"/api/orders/{oid}").get_json()["order"]["gifts"] == []
    assert client.get("/api/orders/buyers/LANI808").get_json()["orders"][0]["id"] == oid
    # fulfillment can pick but not reconcile
    token = (
        client.post(
            "/api/team/invites", json={"email": "p@x.test", "role": "fulfillment"}, headers=h
        )
        .get_json()["acceptUrl"]
        .rsplit("/", 1)[1]
    )
    pat = app.test_client()
    hp = {"X-CSRF-Token": pat.get("/api/auth/csrf").get_json()["token"]}
    pat.post(
        "/api/auth/invites/accept",
        json={"token": token, "name": "P", "password": "correct-horse-battery"},
        headers=hp,
    )
    assert (
        pat.post(f"/api/orders/{oid}/status", json={"status": "packed"}, headers=hp).status_code
        == 200
    )
    assert client.get(f"/api/orders/{oid}").get_json()["order"]["packedBy"] == "JS"
    assert (
        pat.post(
            f"/api/orders/shows/{world['show']}/reconcile", json={"csv": "x"}, headers=hp
        ).status_code
        == 403
    )


def test_packing_slip_gets_packer_name_and_the_buyer_gift_lines(app, world):
    world["say"](
        app,
        [
            ("", "lani808 won Red bundle"),
            ("", "lani808 won the giveaway!"),
            ("host_shop", "gift to lani808 - sticker pack"),
            ("viewer", "gift to lani808 - a car"),  # a viewer's line never reaches the slip
            ("host_shop", "gift to kat.c - sticker pack"),
        ],
    )
    run(app, world["show"])
    with app.app_context():
        show = db.session.get(Show, world["show"])
        u = owner(app, world["org"])
        reconcile.apply(
            show,
            reconcile.plan(
                show, reconcile.parse_csv("Buyer,Product,Status\nlani808,Red bundle,paid\n")
            ),
            actor=Actor.user(u),
            import_id="i",
        )
        o = db.session.scalar(select(Order).where(Order.buyer_username == "lani808"))
        assert orders.gifts_for(o) == [
            {"item": "", "seq": 2},
            {"item": "sticker pack", "seq": 3},
        ]
        orders.advance(o, OrderStatus.picking, actor_label="o")
        orders.advance(o, OrderStatus.packed, actor_label="o", packed_by="Olive Owner")
        assert o.packed_by == "Olive Owner" and o.packed_at is not None
        # the first packer's name stays even if the order is packed again
        orders.advance(o, OrderStatus.picking, actor_label="o")
        orders.advance(o, OrderStatus.packed, actor_label="o", packed_by="Someone Else")
        assert o.packed_by == "Olive Owner"
        db.session.rollback()


def test_order_list_keeps_the_newest_and_says_when_it_is_cut(client, app, world, monkeypatch):
    """Past the cap the list drops the oldest orders, never the latest show, and says so
    (it used to take the 500 oldest in silence: the newest show vanished from Orders)."""
    from datetime import UTC, date, datetime

    from sqlalchemy import select

    from app.models import Order, OrderStatus, Show, User
    from app.routes import orders as orders_routes

    monkeypatch.setattr(orders_routes, "ORDER_LIST_LIMIT", 4)
    client.get("/api/auth/me")
    h = {"X-CSRF-Token": client.get("/api/auth/csrf").get_json()["token"]}
    client.post(
        "/api/auth/signup",
        json={
            "acceptLicence": True,
            "email": "cut@x.test",
            "name": "O",
            "organization": "Cut",
            "password": "correct-horse-battery",
        },
        headers=h,
    )
    with app.app_context():
        u = db.session.scalar(select(User).where(User.email == "cut@x.test"))
        u.organization_id = world["org"]
        shows = []
        for day in (1, 2, 3):
            show = Show(
                organization_id=world["org"],
                show_key=f"2026-11-0{day}T20:00:00.000Z",
                started_at=datetime(2026, 11, day, 20, tzinfo=UTC),
                show_date=date(2026, 11, day),
            )
            db.session.add(show)
            db.session.flush()
            shows.append(show.id)
            for n in range(2):
                db.session.add(
                    Order(
                        organization_id=world["org"],
                        show_id=show.id,
                        buyer_username=f"buyer{day}{n}",
                        status=OrderStatus.paid,
                    )
                )
        db.session.commit()
    body = client.get("/api/orders").get_json()
    assert body["truncated"] is True and len(body["orders"]) == 4
    assert {o["showId"] for o in body["orders"]} == set(shows[1:])  # the oldest show fell off
    one = client.get(f"/api/orders?show={shows[0]}").get_json()
    assert one["truncated"] is False and len(one["orders"]) == 2
