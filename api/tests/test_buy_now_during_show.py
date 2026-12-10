"""A "Buy it now" bought during the live show is a sale of that show, on its buyer's Order.

Whatnot's order carries `show_id` and `transaction_type` buy_it_now. Every buyer and title here
is made up. Nothing has run against the live Seller API: these run on the in-memory fake.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.db import db
from app.models import (
    Sale,
    SaleStatus,
    Show,
    WhatnotConnection,
    WhatnotOrder,
    WhatnotShow,
)
from app.services.whatnot import client_for, sync
from tests.test_pipeline import level, run
from tests.test_whatnot_orders import apply

TITLE = "Red bundle"  # the world's one product


@pytest.fixture
def live(app, world, fake_whatnot):
    """The shop connected in "auto", its show recorded since an hour ago and matched to a
    show that is on air on Whatnot right now."""
    now = datetime.now(UTC)
    wshow = fake_whatnot.add_show(
        title="Friday night", status="live", start=now - timedelta(hours=1)
    )
    with app.app_context():
        db.session.add(
            WhatnotConnection(
                organization_id=world["org"],
                seller_id="1234567",
                connected_at=now - timedelta(days=1),
                orders_mode="auto",
            )
        )
        db.session.get(Show, world["show"]).started_at = now - timedelta(hours=1)
        db.session.commit()
    world["say"](app, [("host_shop", "welcome everyone")])
    return {**world, "fake": fake_whatnot, "wshow": wshow["id"], "now": now}


def read(app, live):
    with app.app_context():
        client = client_for(live["org"])
        sync.sync_shows(live["org"], client)
        ws = db.session.scalar(select(WhatnotShow).where(WhatnotShow.whatnot_id == live["wshow"]))
        sync.sync_show_orders(live["org"], client, ws)
        db.session.commit()


def buy(live, buyer, show_id, kind="buy_it_now", title=TITLE, ago=20, **kw):
    kw.setdefault("created", datetime.now(UTC) - timedelta(seconds=ago))
    return live["fake"].add_order(
        show_id=show_id,
        buyer=buyer,
        items=[{"title": title, "price_cents": 1200}],
        transaction_type=kind,
        **kw,
    )


def sales(app):
    with app.app_context():
        return [
            (s.buyer_username, s.item_text, s.status.value, s.price_cents, s.external_order_id)
            for s in db.session.scalars(select(Sale).order_by(Sale.id))
        ]


def stored(app):
    with app.app_context():
        return [
            (o.whatnot_id, o.whatnot_show_id)
            for o in db.session.scalars(select(WhatnotOrder).order_by(WhatnotOrder.id))
        ]


def test_a_buy_it_now_with_the_shows_id_is_a_sale_of_the_show(app, live):
    o = buy(live, "ann_made_up", live["wshow"])
    read(app, live)
    apply(app, live)
    assert sales(app) == [("ann_made_up", TITLE, "paid", 1200, o["id"])]
    assert level(app, live["red"]) == (2, 0)  # the unit left the shelf once


def test_it_is_on_the_shows_sales_list(app, client, live, sign_in):
    o = buy(live, "ann_made_up", live["wshow"])
    read(app, live)
    apply(app, live)
    sign_in(live["org"])
    rows = client.get(f"/api/shows/{live['show']}/sales").get_json()["sales"]
    assert [(r["buyer"], r["status"]) for r in rows] == [("ann_made_up", "paid")]
    with app.app_context():
        assert db.session.scalar(select(Sale.external_order_id)) == o["id"]


def test_the_same_buyer_twice_and_two_buyers_are_each_a_sale(app, live):
    buy(live, "ann_made_up", live["wshow"], ago=30)
    buy(live, "ann_made_up", live["wshow"], ago=20)
    buy(live, "bob_made_up", live["wshow"], ago=10)
    read(app, live)
    apply(app, live)
    assert [(b, st) for b, _, st, _, _ in sales(app)] == [
        ("ann_made_up", "paid"),
        ("ann_made_up", "paid"),
        ("bob_made_up", "paid"),
    ]
    assert level(app, live["red"]) == (0, 0)


def test_a_listing_that_names_no_product_is_a_sale_waiting_in_review(app, live):
    buy(live, "ann_made_up", live["wshow"], title="Sticker pack nobody stocks")
    read(app, live)
    apply(app, live)
    with app.app_context():
        sale = db.session.scalar(select(Sale))
        assert sale.status is SaleStatus.detected and sale.flagged


def test_a_viewer_typing_it_never_makes_a_sale_and_the_platform_line_and_order_make_one(app, live):
    live["say"](app, [("viewer1", "ann_made_up purchased Red bundle for $12.00")])
    run(app, live["show"])
    assert [s for s in sales(app) if s[2] in ("paid", "reserved")] == []
    buy(live, "ann_made_up", live["wshow"])
    read(app, live)
    apply(app, live)
    assert [(s[0], s[2]) for s in sales(app) if s[2] == "paid"] == [("ann_made_up", "paid")]


def test_the_platform_line_and_its_order_are_one_sale(app, live):
    live["say"](app, [("", "ann_made_up purchased Red bundle for $12.00")])
    run(app, live["show"])
    assert len(sales(app)) == 1
    buy(live, "ann_made_up", live["wshow"])
    read(app, live)
    apply(app, live)
    assert len(sales(app)) == 1
    assert sales(app)[0][4] is not None
    assert level(app, live["red"]) == (2, 0)


def test_a_two_unit_and_a_pending_buy_it_now_are_sales_too(app, live):
    live["fake"].add_order(
        show_id=live["wshow"],
        buyer="cy_made_up",
        transaction_type="buy_it_now",
        created=datetime.now(UTC) - timedelta(seconds=10),
        items=[{"title": TITLE, "price_cents": 1200, "quantity": 2}],
    )
    buy(live, "di_made_up", live["wshow"], status="pending")
    read(app, live)
    apply(app, live)
    with app.app_context():
        got = {
            s.buyer_username: (s.quantity, s.status.value) for s in db.session.scalars(select(Sale))
        }
    assert got == {"cy_made_up": (2, "paid"), "di_made_up": (1, "paid")}


def test_the_sale_is_on_the_buyers_order_and_in_the_order_board(app, live):
    from app.services import order_board

    o = buy(live, "ann_made_up", live["wshow"])
    read(app, live)
    apply(app, live)
    with app.app_context():
        sale = db.session.scalar(select(Sale))
        assert sale.order is not None and sale.order.buyer_username == "ann_made_up"
        board = order_board.board(db.session.get(Show, live["show"]))
        assert [(b["username"], b["orderId"] == sale.order.id) for b in board["buyers"]] == [
            ("ann_made_up", True)
        ]
        assert sale.external_order_id == o["id"]


def test_screens_get_the_buy_it_now_word_from_the_order_not_the_chat(app, client, live, sign_in):
    buy(live, "ann_made_up", live["wshow"])
    buy(live, "bob_made_up", live["wshow"], kind="auction", ago=10)
    read(app, live)
    apply(app, live)
    sign_in(live["org"])
    rows = client.get(f"/api/shows/{live['show']}/sales").get_json()["sales"]
    assert {r["buyer"]: r["saleType"] for r in rows} == {
        "ann_made_up": "buy_it_now",
        "bob_made_up": None,
    }
    listed = client.get("/api/orders").get_json()["orders"]
    got = {o["buyer"]: [s["saleType"] for s in o["sales"]] for o in listed}
    assert got == {"ann_made_up": ["buy_it_now"], "bob_made_up": [None]}
