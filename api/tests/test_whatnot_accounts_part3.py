"""One shop on two Whatnot accounts (part 3 of the design): which account a show is on, and
the "same win" lookups that search the whole shop stay on that account. A buyer can win on
both accounts the same evening: a line on one account's show must never claim, decline or
copy a sale of the other's. Every name here is made up.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.db import db
from app.models import ChatMessage, Sale, SaleStatus, Show, WhatnotShow
from app.services import pipeline
from app.services.whatnot import accounts, sync
from tests.test_pipeline import run

LINE = "kat.c won the auction for Red bundle #4 for $25.00"


@pytest.fixture
def pair(app, two_sellers):
    """Two Whatnot shows live at the same time, A's and B's. The world's recording is A's;
    a show made from B's record holds B's sale of the same lot, to the same buyer, at the
    same price and moment."""
    two = two_sellers
    now = datetime.now(UTC)
    with app.app_context():
        wss = {}
        for key in ("a", "b"):
            ws = WhatnotShow(
                organization_id=two["org"],
                connection_id=two[f"conn_{key}"],
                whatnot_id=f"0000000{'1' if key == 'a' else '2'}-0000-4000-8000-000000000000",
                status="ended",
                started_at=now - timedelta(hours=2),
                ended_at=now + timedelta(hours=1),
            )
            db.session.add(ws)
            db.session.flush()
            wss[key] = ws.id
        show_a = db.session.get(Show, two["show"])
        show_a.whatnot_show_id, show_a.whatnot_link = wss["a"], "auto"
        show_a.channel = "host_shop"
        show_b = Show(
            organization_id=two["org"],
            show_key="wn:b",
            started_at=now - timedelta(hours=2),
            show_date=show_a.show_date,
            whatnot_show_id=wss["b"],
            whatnot_link="made",
        )
        db.session.add(show_b)
        db.session.flush()
        b_sale = Sale(
            organization_id=two["org"],
            show_id=show_b.id,
            buyer_username="kat.c",
            item_text="Red bundle #4",
            price_cents=2500,
            quantity=1,
            status=SaleStatus.paid,
            external_order_id="order-on-b",
            ordered_at=now,
        )
        db.session.add(b_sale)
        db.session.commit()
        out = {**two, "ws": wss, "show_b": show_b.id, "b_sale": b_sale.id, "now": now}
    return out


def _recording(org: int, **kw) -> int:
    show = Show(
        organization_id=org,
        show_key=kw.pop("key", "rec-" + str(len(kw))),
        started_at=datetime.now(UTC) - timedelta(hours=1),
        show_date=datetime.now(UTC).date(),
        **kw,
    )
    db.session.add(show)
    db.session.flush()
    return show.id


def test_a_shows_account_comes_from_its_whatnot_show_then_its_address_then_its_channel(app, pair):
    with app.app_context():
        org, a, b = pair["org"], pair["conn_a"], pair["conn_b"]
        assert accounts.account_of(db.session.get(Show, pair["show"])) == a
        assert accounts.account_of(db.session.get(Show, pair["show_b"])) == b
        b_id = db.session.get(WhatnotShow, pair["ws"]["b"]).whatnot_id
        cases = {
            _recording(org, key="by-address", source_url=f"https://www.whatnot.com/live/{b_id}"): b,
            _recording(org, key="by-channel", channel="@Second_Shop"): b,
            _recording(org, key="nothing-known"): None,
            _recording(org, key="stranger", channel="someone_else"): None,
        }
        for show_id, want in cases.items():
            assert accounts.account_of(db.session.get(Show, show_id)) == want, show_id


def test_a_one_account_shop_is_never_limited(app, world):
    with app.app_context():
        show = db.session.get(Show, world["show"])
        assert accounts.same_account(show, Sale.show_id) == []


def test_a_win_line_on_one_account_never_claims_the_sale_the_other_accounts_order_made(app, pair):
    """Same buyer, same lot title, same price, same moment, but on B's show: A's line is a
    sale of its own, and B's sale keeps no line of A's."""
    pair["say"](app, [("", LINE, "player")])
    run(app, pair["show"])
    with app.app_context():
        b_sale = db.session.get(Sale, pair["b_sale"])
        assert b_sale.event_id is None
        own = db.session.scalars(select(Sale).where(Sale.show_id == pair["show"])).all()
        assert [(s.buyer_username, s.price_cents) for s in own] == [("kat.c", 2500)]


def test_on_the_same_account_the_line_still_claims_the_orders_sale(app, pair):
    """The limit is only the account: B's sale moved onto A's show is claimed as before."""
    with app.app_context():
        ws_b = db.session.get(Show, pair["show_b"])
        ws_b.whatnot_show_id = pair["ws"]["a"]
        db.session.commit()
    pair["say"](app, [("", LINE, "player")])
    run(app, pair["show"])
    with app.app_context():
        assert db.session.get(Sale, pair["b_sale"]).event_id is not None
        assert db.session.scalars(select(Sale).where(Sale.show_id == pair["show"])).all() == []


def test_a_decline_on_one_account_never_lands_on_the_other_accounts_sale(app, pair):
    pair["say"](app, [("", "kat.c payment declined for Red bundle #4 for $25.00", "player")])
    run(app, pair["show"])
    with app.app_context():
        b_sale = db.session.get(Sale, pair["b_sale"])
        assert b_sale.status is SaleStatus.paid and not b_sale.flagged
        # Nothing here to decline: a person is asked, B's sale is not touched.
        assert db.session.scalars(select(Sale).where(Sale.show_id == pair["show"])).all() == []


def test_an_orders_unclaimed_win_is_looked_for_only_on_its_own_account(app, pair):
    """`_unclaimed_win`: a laptop sale on A's show, no order yet, is never taken by an order
    of B's show for the same buyer and lot."""
    from app.services.reconcile import Row
    from app.services.whatnot import orders

    pair["say"](app, [("", LINE, "player")])
    run(app, pair["show"])  # A's laptop sale, from its own win line
    with app.app_context():
        a_sale = db.session.scalar(select(Sale).where(Sale.show_id == pair["show"]))
        assert a_sale.event_id is not None and a_sale.external_order_id is None
        row = Row(
            ref=0,
            buyer="kat.c",
            item="Red bundle #4",
            price_cents=2500,
            quantity=1,
            status="paid",
            external_id="order-2-on-b",
            ordered_at=pair["now"],
        )
        show_b = db.session.get(Show, pair["show_b"])
        assert orders._unclaimed_win(show_b, [show_b.id], row, set()) is None
        show_a = db.session.get(Show, pair["show"])
        assert orders._unclaimed_win(show_a, [show_a.id], row, set()) is a_sale


def test_the_clock_ties_a_recording_only_to_a_show_of_its_own_account(app, pair):
    with app.app_context():
        org = pair["org"]
        for ws in db.session.scalars(select(WhatnotShow)):
            ws.status = "live"
            ws.ended_at = None
        # Two laptops, one on each seller's page; neither address names a stream.
        on_b = _recording(org, key="on-b", channel="second_shop")
        unknown = _recording(org, key="unknown")
        for show_id, seq in ((on_b, 1), (unknown, 2)):
            db.session.add(
                ChatMessage(
                    show_id=show_id,
                    client_id=f"{seq:016x}",
                    seq=seq,
                    username="viewer",
                    body="hi",
                    raw_text="viewer hi",
                    captured_at=datetime.now(UTC) - timedelta(minutes=30),
                )
            )
        db.session.commit()
        sync.link_recordings(org)
        db.session.commit()
        assert db.session.get(Show, on_b).whatnot_show_id == pair["ws"]["b"]
        # Both accounts were live while it recorded and it says whose page it was on: no tie.
        assert db.session.get(Show, unknown).whatnot_show_id is None


def test_the_shared_helpers_name_no_lookup_that_skips_the_account():
    """Every shop-wide "same win" lookup takes the show, so it can keep to its account."""
    import inspect

    assert "show" in inspect.signature(pipeline._player_sales_near).parameters
    from app.services.whatnot import orders

    assert "show" in inspect.signature(orders._unclaimed_win).parameters
