"""Whatnot's orders answer "is this a separate sale?" (Javier's call, 2026-12-04).

When a second laptop records the same show, every win it also sees is held back as a
"possible duplicate" question: record this line as a sale too, or not. Where Whatnot's
orders are applied as they arrive, the orders answer it: once every paid order of the
buyer that could be this win has its sale here, the line is not a sale of its own, and the
question closes with nobody asked. A real second win loses nothing: its own order makes its
sale when it is applied.

Left for a person: Compare only (nothing applies the next order), an order with no buyer
in the show (it may be this win's), a question about a sale (its answer is a cancel), and a
question a person is answering at that moment.

Every buyer and order here is made up; Whatnot is the in-memory fake.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select, text

from app.db import db
from app.models import AuditLog, Job, ReviewItem, ReviewStatus, Sale, SaleStatus, Show, WhatnotShow
from app.services import activity, pipeline
from app.services.reconcile import Plan, Row
from app.services.whatnot import orders as whatnot_orders
from tests import test_whatnot_orders as wo
from tests.test_order_slips import signed_in
from tests.test_pipeline import level, run
from tests.test_player_wins import _add
from tests.test_whatnot_decides import followed
from tests.test_whatnot_orders import apply, order, read, sale_rows, set_mode, win
from tests.test_whatnot_reads import nameless_order

shop = wo.shop  # a connected shop; its show is matched to Whatnot by the first read

BUYER = "ann_made_up"
TITLE = "Red bundle"  # no lot number: one buyer may win it twice at one price


def line(buyer=BUYER, title=TITLE, price="25.00"):
    return f"{buyer} won the auction for {title} for ${price}"


def second_laptop(app, shop):
    """Another laptop's recording of the same Whatnot show, started 5 s after the first."""
    with app.app_context():
        first = db.session.get(Show, shop["show"])
        ws = db.session.scalar(select(WhatnotShow).where(WhatnotShow.whatnot_id == shop["wshow"]))
        assert first.whatnot_show_id == ws.id  # the first read matched the first laptop
        other = Show(
            organization_id=shop["org"],
            show_key="2026-12-04T20:00:05.000Z",
            started_at=first.started_at + timedelta(seconds=5),
            show_date=first.show_date,
            whatnot_show_id=ws.id,
            whatnot_link=first.whatnot_link,
        )
        db.session.add(other)
        db.session.commit()
        return other.id


def questions(app, status=ReviewStatus.open):
    with app.app_context():
        return [
            (i.sale_id, i.resolution)
            for i in db.session.scalars(
                select(ReviewItem)
                .where(ReviewItem.reason == "possible_duplicate", ReviewItem.status == status)
                .order_by(ReviewItem.id)
            )
        ]


def two_laptops_one_win(app, shop, *, auto=True):
    """Laptop A records the win and makes the sale; laptop B's copy is held back."""
    if auto:
        followed(app, shop)
    else:
        read(app, shop)
    b = second_laptop(app, shop)
    shop["say"](app, [win(BUYER, TITLE)])
    run(app, shop["show"])
    _add(app, b, 1, line(), at=datetime.now(UTC) + timedelta(seconds=2))
    run(app, b)
    assert len(questions(app)) == 1 and len(sale_rows(app)) == 1
    return b


# ---------- answered by Whatnot ----------


def test_the_order_answers_the_second_laptops_question_and_moves_nothing(app, shop):
    two_laptops_one_win(app, shop)
    stock = level(app, shop["red"])
    order(shop, BUYER, TITLE)
    read(app, shop)
    summary = apply(app, shop)
    assert summary.get("duplicates_answered") == 1
    assert questions(app) == []
    # One sale, tied to the order; not a unit moved by the answer.
    ((buyer, _, status, _, order_id),) = sale_rows(app)
    assert (buyer, status) == (BUYER, "paid") and order_id is not None
    assert level(app, shop["red"]) == stock
    # The closed question says which order and which sale answered it.
    with app.app_context():
        sale_id = db.session.scalar(select(Sale.id))
    assert questions(app, ReviewStatus.resolved) == [
        (
            None,
            {"by": whatnot_orders.ANSWERED_BY_ORDERS, "orders": [order_id], "sales": [sale_id]},
        )
    ]


def test_a_discounted_order_answers_it_and_another_price_does_not(app, shop):
    """Worked example: the line read $25.00; the buyer used a $1.25 discount, so Whatnot's
    order states $23.75 for the item. Its discount explains the gap: the same win. An order
    of the same title at $20.00 with no discount is another win, and answers nothing."""
    two_laptops_one_win(app, shop)
    order(shop, BUYER, TITLE, 2000, created=datetime.now(UTC) - timedelta(seconds=40))
    read(app, shop)
    assert "duplicates_answered" not in apply(app, shop)
    assert len(questions(app)) == 1
    order(shop, BUYER, TITLE, 2500, discount_cents=125)
    read(app, shop)
    assert apply(app, shop).get("duplicates_answered") == 1
    assert questions(app) == []


def test_a_question_waits_while_no_order_could_be_its_win(app, shop):
    two_laptops_one_win(app, shop)
    order(shop, "bo_made_up", "Blue bundle", 900)  # another buyer's order only
    read(app, shop)
    assert "duplicates_answered" not in apply(app, shop)
    assert len(questions(app)) == 1


def test_a_real_second_win_is_recorded_by_its_own_order(app, shop):
    """Laptop A missed the buyer's second win of the same title at the same price; laptop B
    saw both. The first order answers both of B's questions; the second order, arriving
    later, records the second win as a sale of its own. Nothing is lost, nobody is asked."""
    followed(app, shop)
    b = second_laptop(app, shop)
    now = datetime.now(UTC)
    shop["say"](app, [win(BUYER, TITLE)])
    run(app, shop["show"])
    _add(app, b, 1, line(), at=now + timedelta(seconds=2))
    _add(app, b, 2, line(), at=now + timedelta(seconds=60))
    run(app, b)
    assert len(questions(app)) == 2 and len(sale_rows(app)) == 1
    order(shop, BUYER, TITLE)
    read(app, shop)
    assert apply(app, shop).get("duplicates_answered") == 2
    assert questions(app) == []
    order(shop, BUYER, TITLE, created=now + timedelta(seconds=58))
    read(app, shop)
    assert apply(app, shop).get("recorded") == 1
    rows = sale_rows(app)
    assert [(r[0], r[2]) for r in rows] == [(BUYER, "paid"), (BUYER, "paid")]
    assert len({r[4] for r in rows}) == 2  # each sale tied to its own order


# ---------- left for a person ----------


def test_compare_only_leaves_the_question_to_a_person(app, shop):
    two_laptops_one_win(app, shop, auto=False)
    order(shop, BUYER, TITLE)
    read(app, shop)
    assert "duplicates_answered" not in apply(app, shop)  # a person's Apply
    assert len(questions(app)) == 1


def test_an_order_with_no_buyer_in_the_show_keeps_the_question(app, shop):
    two_laptops_one_win(app, shop)
    order(shop, BUYER, TITLE)
    nameless_order(shop, "Green bundle", 700)  # might be anyone's, this win's included
    for i in range(5):  # one order in seven with no buyer: a closed account, not a blind token
        order(shop, f"buyer_{i}_made_up", f"Lot {i}")
    read(app, shop)
    assert "duplicates_answered" not in apply(app, shop)
    assert len(questions(app)) == 1


def _the_line_and_sale(app):
    with app.app_context():
        q = db.session.scalars(
            select(ReviewItem).where(ReviewItem.reason == "possible_duplicate")
        ).one()
        sale = db.session.scalars(select(Sale)).one()
        return q.id, q.event_id, q.show_id, sale.id


def answer(rows, shows):
    return whatnot_orders._answer_duplicates(Plan(rows=rows), shows)


def _row(sale_id, action, order_id="ord-made-up-1"):
    return Row(
        buyer=BUYER,
        item=TITLE,
        price_cents=2500,
        status="paid",
        external_id=order_id,
        action=action,
        sale_id=sale_id,
        ordered_at=datetime.now(UTC),
    )


def test_an_order_sent_to_review_is_no_record_of_the_win(app, shop):
    two_laptops_one_win(app, shop)
    _, _, b, sale_id = _the_line_and_sale(app)
    with app.app_context():
        db.session.get(Sale, sale_id).external_order_id = "ord-made-up-1"
        shows = [shop["show"], b]
        # The order's sale was closed here while Whatnot says paid: a person decides.
        assert answer([_row(sale_id, "unmatched")], shows) == 0
        # Tied to another order than the row's: not this order's record either.
        assert (
            whatnot_orders._answer_duplicates(
                Plan(rows=[_row(sale_id, "unchanged", order_id="ord-made-up-2")]), shows
            )
            == 0
        )
        assert answer([_row(sale_id, "unchanged")], shows) == 1
        db.session.rollback()


def test_a_sale_closed_here_records_nothing_even_with_the_orders_id(app, shop):
    """A pending order whose sale a person cancelled here stays "unchanged" in the plan (a
    pending row leaves its sale as it is): that dead sale does not answer the question."""
    two_laptops_one_win(app, shop)
    _, _, b, sale_id = _the_line_and_sale(app)
    with app.app_context():
        sale = db.session.get(Sale, sale_id)
        sale.external_order_id = "ord-made-up-1"
        shows = [shop["show"], b]
        pending = replace(_row(sale_id, "unchanged"), status="pending")
        sale.status = SaleStatus.cancelled
        assert answer([pending], shows) == 0
        sale.status = SaleStatus.paid
        assert answer([pending], shows) == 1  # a pending order is a win, once recorded
        db.session.rollback()


def test_every_order_that_could_be_the_win_must_have_its_sale(app, shop):
    two_laptops_one_win(app, shop)
    _, _, b, sale_id = _the_line_and_sale(app)
    with app.app_context():
        db.session.get(Sale, sale_id).external_order_id = "ord-made-up-1"
        shows = [shop["show"], b]
        # A second order of the same title and price nobody recorded: the line may be its
        # only trace, so the question stays.
        unrecorded = _row(None, "unmatched", order_id="ord-made-up-2")
        assert answer([_row(sale_id, "unchanged"), unrecorded], shows) == 0
        # A failed attempt is no win: alone it settles nothing, beside a recorded one it
        # takes nothing away.
        failed = replace(_row(None, "skip", order_id="ord-made-up-2"), status="failed")
        assert answer([failed], shows) == 0
        assert answer([_row(sale_id, "unchanged"), failed], shows) == 1
        db.session.rollback()


def test_a_question_about_a_sale_is_never_closed_by_the_orders(app, shop):
    two_laptops_one_win(app, shop)
    _, event_id, b, sale_id = _the_line_and_sale(app)
    with app.app_context():
        db.session.get(Sale, sale_id).external_order_id = "ord-made-up-1"
        pipeline.open_review(
            shop["org"],
            "possible_duplicate",
            "this chat line made a sale too — cancel it if it is the same win",
            show_id=b,
            event_id=event_id,
            sale_id=sale_id,
            dedupe=False,
        )
        shows = [shop["show"], b]
        assert answer([_row(sale_id, "unchanged")], shows) == 1
        left = db.session.scalars(
            select(ReviewItem).where(ReviewItem.status == ReviewStatus.open)
        ).all()
        assert [(i.reason, i.sale_id) for i in left] == [("possible_duplicate", sale_id)]
        db.session.rollback()


def test_a_question_a_person_is_answering_is_skipped_not_waited_for(app, shop):
    two_laptops_one_win(app, shop)
    item_id, _, b, sale_id = _the_line_and_sale(app)
    with app.app_context():
        with db.engine.connect() as person:  # a person's resolve holds the item's row
            person.execute(
                text("SELECT id FROM review_items WHERE id = :id FOR UPDATE"), {"id": item_id}
            )
            db.session.get(Sale, sale_id).external_order_id = "ord-made-up-1"
            shows = [shop["show"], b]
            plan = Plan(rows=[_row(sale_id, "unchanged")])
            assert whatnot_orders._answer_duplicates(plan, shows) == 0
            person.rollback()
        assert whatnot_orders._answer_duplicates(plan, shows) == 1
        db.session.rollback()


# ---------- said, and asked for ----------


def test_the_activity_log_says_how_many_were_answered():
    describe = activity.ACTIONS["whatnot.orders_applied"][1]
    assert describe({"mark_paid": 1, "duplicates_answered": 2}, "") == (
        "Applied Whatnot's orders to a show: 1 marked paid, 2 questions about a win seen "
        "twice answered by Whatnot's orders"
    )


def _applies(app):
    with app.app_context():
        return db.session.scalar(
            select(func.count()).select_from(Job).where(Job.kind == "whatnot_apply_show")
        )


def test_a_parse_that_holds_a_line_back_asks_for_the_orders_to_be_applied(app, shop):
    followed(app, shop)
    b = second_laptop(app, shop)
    shop["say"](app, [win(BUYER, TITLE)])
    run(app, shop["show"])
    _add(app, b, 1, line(), at=datetime.now(UTC) + timedelta(seconds=2))
    with app.app_context():
        db.session.execute(delete(Job))
        stats = pipeline.process_show(b)
        assert stats.held == 1
        pipeline.ask_orders(b, stats)
        db.session.commit()
    assert _applies(app) == 1


def test_in_compare_only_a_held_line_asks_for_nothing(app, shop):
    read(app, shop)
    set_mode(app, shop, "shadow")
    with app.app_context():
        db.session.execute(delete(Job))
        pipeline.ask_orders(shop["show"], pipeline.Stats(held=1))
        db.session.commit()
    assert _applies(app) == 0


def test_while_the_show_is_on_air_a_held_line_waits_for_the_next_order(app, shop):
    """On air, every new order queues the apply itself: a parse adds none."""
    followed(app, shop)
    with app.app_context():
        ws = db.session.scalar(select(WhatnotShow).where(WhatnotShow.whatnot_id == shop["wshow"]))
        ws.status, ws.ended_at = "live", None
        ws.started_at = datetime.now(UTC) - timedelta(hours=1)
        db.session.execute(delete(Job))
        pipeline.ask_orders(shop["show"], pipeline.Stats(held=1))
        db.session.commit()
    assert _applies(app) == 0


@pytest.mark.usefixtures("inline_jobs")
def test_parse_now_saves_its_own_line_before_the_orders_are_applied(app, client, shop):
    followed(app, shop)
    b = second_laptop(app, shop)
    shop["say"](app, [win(BUYER, TITLE)])
    run(app, shop["show"])
    order(shop, BUYER, TITLE)
    read(app, shop)
    _add(app, b, 1, line(), at=datetime.now(UTC) + timedelta(seconds=2))
    h = signed_in(app, client, shop["org"])
    with app.app_context():
        db.session.execute(delete(AuditLog))
        db.session.commit()
    assert client.post(f"/api/shows/{b}/parse", json={}, headers=h).status_code == 200
    with app.app_context():
        actions = list(db.session.scalars(select(AuditLog.action).order_by(AuditLog.id)))
    assert actions == ["show.parsed", "whatnot.orders_applied"]
    assert questions(app) == [] and len(sale_rows(app)) == 1
