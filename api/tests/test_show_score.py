"""The show score (services/show_score.py): of the wins that stand, how many the app read right
with nobody correcting it. Each test makes one kind of win through the real parser, pick worker,
Review or Whatnot's orders (the in-memory fake) and checks the group it lands in."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.db import db
from app.models import (
    MovementKind,
    Order,
    OrderStatus,
    Organization,
    ReviewItem,
    ReviewStatus,
    Sale,
    SaleStatus,
    Show,
    WhatnotShow,
)
from app.services import inventory, pipeline, show_score
from app.services import orders as order_service
from tests import test_pick_worker as pw
from tests import test_query_counts as qc
from tests import test_whatnot_orders as wo
from tests.test_pipeline import run

shop = wo.shop
stage = pw.stage
count_statements = qc.count_statements

GROUPS = ("auto", "confirmed", "byHand", "waiting", "leftUnnamed")


def score(app, show_id):
    with app.app_context():
        out = show_score.of_show(db.session.get(Show, show_id))
        assert not db.session.new and not db.session.dirty  # a score never writes
        return out


def groups(s):
    assert sum(s[g] for g in GROUPS) == s["wins"]  # every win is in exactly one group
    return {g: s[g] for g in GROUPS if s[g]}


def over(app, show_id, hours=3):
    """The chat of a recording tied to no Whatnot show went quiet that long ago."""
    at = datetime.now(UTC) - timedelta(hours=hours)
    with app.app_context():
        db.session.execute(
            update(Show)
            .where(Show.id == show_id)
            .values(started_at=at - timedelta(hours=2), updated_at=at)
        )
        db.session.commit()


def wins(app, world, *titles):
    world["say"](
        app,
        [
            ("", f"buyer{i} won the auction for {title} for $25.00", "player")
            for i, title in enumerate(titles)
        ],
    )
    run(app, world["show"])


def question(app, client, headers, body, reason="unmatched_item"):
    """A person answers the oldest open question."""
    with app.app_context():
        item_id = db.session.scalar(
            select(ReviewItem.id)
            .where(ReviewItem.status == ReviewStatus.open, ReviewItem.reason == reason)
            .order_by(ReviewItem.id)
        )
    r = client.post(f"/api/review/{item_id}/resolve", json=body, headers=headers)
    assert r.status_code == 200, r.get_json()


# ---------- a recording on its own ----------


def test_a_show_with_no_win_has_no_score(app, world):
    over(app, world["show"])
    assert score(app, world["show"]) is None


def test_wins_nobody_touched_are_the_apps_own_and_an_unknown_product_waits(app, world):
    wins(app, world, "Red bundle", "Red bundle", "Mystery widget")
    over(app, world["show"])
    s = score(app, world["show"])
    assert groups(s) == {"auto": 2, "waiting": 1}
    assert s["percent"] == 66  # rounded down: only every win right reads 100
    # Not matched to Whatnot: what was missed is not known, and never said to be nothing.
    assert (s["missed"], s["clean"]) == (None, False)


def test_a_show_still_on_has_its_counts_and_no_score_yet(app, world):
    wins(app, world, "Red bundle")
    s = score(app, world["show"])
    assert (s["over"], s["percent"], s["wins"]) == (False, None, 1)


def test_a_product_named_by_a_person_with_nothing_suggested_is_by_hand(app, client, world, sign_in):
    h = sign_in(world["org"])
    wins(app, world, "Red bundle", "Mystery widget")
    question(app, client, h, {"action": "assign_sku", "skuId": world["red"]})
    over(app, world["show"])
    s = score(app, world["show"])
    assert groups(s) == {"auto": 1, "byHand": 1}
    assert (s["percent"], s["wrongSuggestion"]) == (50, 0)


def test_a_product_changed_later_is_by_hand_even_when_the_app_had_named_it(
    app, client, world, sign_in
):
    h = sign_in(world["org"])
    with app.app_context():
        from app.services import catalog

        blue = catalog.create_product(world["org"], "Blue", skus=[{"code": "BLUE"}]).skus[0].id
        db.session.commit()
    wins(app, world, "Red bundle", "Red bundle")
    with app.app_context():
        sale_id = db.session.scalar(select(Sale.id).order_by(Sale.id))
    r = client.patch(f"/api/orders/sales/{sale_id}/product", json={"skuId": blue}, headers=h)
    assert r.status_code == 200, r.get_json()
    over(app, world["show"])
    assert groups(score(app, world["show"])) == {"auto": 1, "byHand": 1}


def test_cancelled_wins_are_left_out(app, world):
    wins(app, world, "Red bundle", "Red bundle")
    with app.app_context():
        sale = db.session.scalar(select(Sale).order_by(Sale.id))
        pipeline.set_sale_status(
            sale, SaleStatus.cancelled, reason="backed out", actor=inventory.SYSTEM
        )
        db.session.commit()
    over(app, world["show"])
    s = score(app, world["show"])
    assert (s["wins"], groups(s), s["percent"]) == (1, {"auto": 1}, 100)


# ---------- winners' picks ----------


def test_picks_assigned_by_the_worker_are_the_apps_own(app, stage):
    stage["win"]("made_up_ann", 12, 10)
    stage["say"]("made_up_ann", "B4", 11)
    stage["go"]()
    s = score(app, stage["show"])
    assert groups(s) == {"auto": 1}
    assert (s["percent"], s["missed"], s["clean"]) == (100, 0, True)
    assert s["notInChat"] == 1  # the sale came from Whatnot's order: the chat showed no win


def test_a_suggested_pick_accepted_is_confirmed_and_another_product_is_a_wrong_one(
    app, client, stage, sign_in
):
    with app.app_context():
        db.session.get(Organization, stage["org"]).auto_pick = False
        db.session.commit()
    for buyer, lot, minute in (("made_up_ann", 12, 10), ("made_up_bo", 13, 15)):
        stage["win"](buyer, lot, minute)
        stage["say"](buyer, "B4", minute + 1)
    stage["go"]()
    h = sign_in(stage["org"])
    question(app, client, h, {"action": "apply_proposal"})
    question(app, client, h, {"action": "assign_sku", "skuId": stage["blue"]})
    s = score(app, stage["show"])
    assert groups(s) == {"confirmed": 1, "byHand": 1}
    assert (s["percent"], s["wrongSuggestion"], s["clean"]) == (50, 1, False)


def test_the_suggested_product_chosen_from_the_list_is_confirmed_too(app, client, stage, sign_in):
    with app.app_context():
        db.session.get(Organization, stage["org"]).auto_pick = False
        db.session.commit()
    stage["win"]("made_up_ann", 12, 10)
    stage["say"]("made_up_ann", "B4", 11)
    stage["go"]()
    question(app, client, sign_in(stage["org"]), {"action": "assign_sku", "skuId": stage["red"]})
    s = score(app, stage["show"])
    assert (groups(s), s["percent"], s["clean"]) == ({"confirmed": 1}, 100, True)


def test_a_win_that_left_with_no_product_named_is_its_own_group(app, stage):
    stage["win"]("made_up_ann", 12, 10)  # typed no spot
    stage["go"]()
    assert groups(score(app, stage["show"])) == {"waiting": 1}
    with app.app_context():
        order = db.session.scalar(select(Order))
        order_service._left_unnamed(db.session.scalar(select(Sale)))
        order.status, order.shipped_at = OrderStatus.shipped, datetime.now(UTC)
        db.session.commit()
    s = score(app, stage["show"])
    assert (groups(s), s["percent"], s["clean"]) == ({"leftUnnamed": 1}, 0, False)


# ---------- what Whatnot lists ----------


def test_a_paid_order_with_no_sale_here_is_missed_and_pulls_the_score_down(app, shop):
    wo.order(shop, "made_up_ann", "Red bundle")
    wo.read(app, shop)
    wo.apply(app, shop)
    assert score(app, shop["show"])["missed"] == 0
    wo.order(shop, "made_up_bo", "Red bundle")
    wo.read(app, shop)  # read, and not applied: nothing recorded the win here
    s = score(app, shop["show"])
    assert (s["wins"], s["missed"], s["percent"], s["clean"]) == (1, 1, 50, False)


def test_declined_orders_and_giveaways_are_not_missed(app, shop):
    wo.order(shop, "made_up_ann", "Red bundle")
    wo.read(app, shop)
    wo.apply(app, shop)
    failed = wo.order(shop, "made_up_bo", "Red bundle")
    shop["fake"].set_order_status(failed["id"], "failed")
    wo.order(shop, "made_up_cy", "Giveaway", 0, transaction_type="giveaway")
    wo.read(app, shop)
    assert score(app, shop["show"])["missed"] == 0


def test_orders_never_applied_or_not_read_in_full_say_nothing_about_what_was_missed(app, shop):
    wins(app, shop, "Red bundle")
    wo.order(shop, "buyer0", "Red bundle")
    wo.read(app, shop, orders=False)
    assert score(app, shop["show"])["missed"] is None
    wo.read(app, shop)  # read in full, and only compared: no order is tied to a sale yet
    assert score(app, shop["show"])["missed"] is None


def whatnot_says(app, shop, **values):
    wo.read(app, shop, orders=False)  # matches the recording to its Whatnot show
    with app.app_context():
        db.session.execute(
            update(WhatnotShow).where(WhatnotShow.whatnot_id == shop["wshow"]).values(**values)
        )
        db.session.commit()


def test_a_show_whatnot_calls_ended_with_no_end_time_is_over_at_once(app, shop):
    wins(app, shop, "Red bundle")
    whatnot_says(app, shop, status="ended", ended_at=None)
    s = score(app, shop["show"])
    # Over before its 12-hour end came; what was missed waits for that end.
    assert (s["over"], s["percent"], s["missed"], s["clean"]) == (True, 100, None, False)


@pytest.mark.parametrize("status", ["scheduled", "cancelled"])
def test_a_show_that_never_aired_on_whatnot_is_never_over(app, shop, status):
    wins(app, shop, "Red bundle")
    whatnot_says(app, shop, status=status, ended_at=None)
    over(app, shop["show"])
    s = score(app, shop["show"])
    assert (s["over"], s["percent"]) == (False, None)


# ---------- stock ----------


def count_red(app, world, by, at):
    with app.app_context():
        m = inventory.move(
            world["red"], MovementKind.adjust, by, source_type="count", source_id=f"c{at}:{by}"
        )
        db.session.flush()
        m.created_at = at
        db.session.commit()


def test_a_count_after_the_show_says_which_products_were_off_until_the_next_show(app, world):
    wins(app, world, "Red bundle")
    over(app, world["show"], hours=30)
    now = datetime.now(UTC)
    before = score(app, world["show"])
    assert before["stockOff"] is None
    count_red(app, world, -1, now - timedelta(hours=31))  # during the show: not after it
    assert score(app, world["show"])["stockOff"] is None
    count_red(app, world, 2, now - timedelta(hours=20))
    with app.app_context():
        db.session.add(
            Show(
                organization_id=world["org"],
                show_key="next",
                started_at=now - timedelta(hours=10),
                show_date=now.date(),
            )
        )
        db.session.commit()
    count_red(app, world, 5, now - timedelta(hours=2))  # after the next show: not this one's
    after = score(app, world["show"])
    assert after["stockOff"] == {"products": 1, "units": 2}
    assert after["percent"] == before["percent"]  # told beside the score, no part of it


# ---------- the routes ----------


def test_the_routes_answer_for_the_shops_own_shows_only(app, client, world, sign_in):
    wins(app, world, "Red bundle")
    over(app, world["show"])
    with app.app_context():
        other = Organization(name="Other", slug="other")
        db.session.add(other)
        db.session.commit()
        other_id = other.id
    h = sign_in(world["org"], role="fulfillment")
    one = client.get(f"/api/shows/{world['show']}/score", headers=h).get_json()["score"]
    assert one["percent"] == 100
    listed = client.get("/api/shows/scores", headers=h).get_json()["scores"]
    assert listed == {str(world["show"]): one}
    sign_in(other_id, email="p@x.test")
    assert client.get(f"/api/shows/{world['show']}/score").status_code == 404
    assert client.get("/api/shows/scores").get_json()["scores"] == {}


@pytest.mark.parametrize("url", ["/api/shows/scores", "/api/shows/{show}/score"])
def test_a_score_costs_the_same_for_many_wins(app, world, client, sign_in, count_statements, url):
    sign_in(world["org"])
    url = url.format(show=world["show"])
    qc.grow(app, world, 0, 5)
    few = qc.measure(client, count_statements, url)
    qc.grow(app, world, 5, 40)
    assert qc.measure(client, count_statements, url) <= few + qc.SLACK


def test_the_list_costs_the_same_for_many_shows(app, world, client, sign_in, count_statements):
    sign_in(world["org"])
    qc.grow(app, world, 0, 5)
    few = qc.measure(client, count_statements, "/api/shows/scores")
    with app.app_context():
        base = db.session.get(Show, world["show"])
        for i in range(10):
            show = Show(
                organization_id=world["org"],
                show_key=f"extra-{i}",
                started_at=base.started_at - timedelta(days=i + 1),
                show_date=base.show_date - timedelta(days=i + 1),
            )
            db.session.add(show)
            db.session.flush()
            db.session.add(
                Sale(organization_id=world["org"], show_id=show.id, buyer_username=f"b{i}")
            )
        db.session.commit()
    assert qc.measure(client, count_statements, "/api/shows/scores") <= few + qc.SLACK
