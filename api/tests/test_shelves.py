"""A show's shelf spots ("B4" = shelf B, spot 4), what picks read, and the product they suggest in
Review for a win waiting for its product. People lay out the shop's shelves, which every show on
now takes (tests/test_shelf_layouts.py); here a show is laid out from spot lines, as tests do.
Names here are made up."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.db import db
from app.models import AuditLog, Organization, Show
from app.services import activity, catalog, ingest, shelves
from tests.test_pick_chat import won
from tests.test_pipeline import run
from tests.test_sale_chat import say_at


def _layout(world, app):
    with app.app_context():
        catalog.create_product(world["org"], "Blue bundle", skus=[{"code": "BLU-1"}])
        db.session.commit()


def _lay(app, show, lines):
    with app.app_context():
        got = shelves.save(db.session.get(Show, show), lines)
        db.session.commit()
        return got


def test_spot_lines_lay_a_show_out_and_everyone_reads_them(app, client, world, sign_in):
    _layout(world, app)
    sign_in(world["org"], "fulfillment")
    url = f"/api/shows/{world['show']}/shelves"
    got = _lay(app, world["show"], [("a10", "red"), ("A02", "BLU-1")])
    spots = [(s["spot"], s["code"], s["name"]) for s in got]
    assert spots == [("A2", "BLU-1", "Blue bundle"), ("A10", "RED", "Red bundle")]
    # Laying out again replaces the layout; it never touches the show's last-chat time.
    with app.app_context():
        before = db.session.get(Show, world["show"]).updated_at
    _lay(app, world["show"], [("B4", "RED")])
    assert [s["spot"] for s in client.get(url).get_json()["shelves"]] == ["B4"]
    with app.app_context():
        assert db.session.get(Show, world["show"]).updated_at == before
    # Nobody lays out one show apart from the shop's shelves: no route writes a show's.
    h = sign_in(world["org"], "manager")
    body = {"shelves": [{"spot": "B4", "code": "RED"}]}
    assert client.post(url, json=body, headers=h).status_code == 405
    assert client.post(url + "/copy", headers=h).status_code == 405


def test_a_show_laid_out_before_still_reads_in_the_activity_log(app, world):
    with app.app_context():
        assert (
            activity.describe("show.shelves", {"spots": 1}) == "Laid out 1 shelf spots for a show"
        )
        assert activity.describe("show.shelves", {"spots": 2, "copied": True}) == (
            "Laid out 2 shelf spots for a show, copied from the last show"
        )
        assert (
            db.session.scalars(select(AuditLog).where(AuditLog.action == "show.shelves")).all()
            == []
        )


def test_spot_lines_are_all_or_nothing_and_say_what_is_wrong(app, client, world, sign_in):
    with app.app_context():
        old = catalog.create_product(world["org"], "Old bundle", skus=[{"code": "OLD"}]).skus[0]
        old.active = False
        other = Organization(name="Other", slug="other-shop")
        db.session.add(other)
        db.session.flush()
        catalog.create_product(other.id, "Their bundle", skus=[{"code": "THEIRS"}])
        db.session.commit()
    sign_in(world["org"], "manager")
    url = f"/api/shows/{world['show']}/shelves"
    _lay(app, world["show"], [("B4", "RED")])
    for lines, words in [
        ([("B", "RED")], "not a shelf spot"),
        ([("B4", "RED"), ("b4", "RED")], "B4 is listed twice"),
        ([("C1", "RED"), ("C2", "NOPE")], "No product in use has the code NOPE"),
        ([("C1", " ")], "C1 needs a product code"),
        ([("C1", "OLD")], "No product in use has the code OLD"),  # archived
        ([("C1", "THEIRS")], "No product in use has the code THEIRS"),
    ]:
        with app.app_context(), pytest.raises(shelves.ShelfError, match=words):
            shelves.save(db.session.get(Show, world["show"]), lines)
    assert [s["spot"] for s in client.get(url).get_json()["shelves"]] == ["B4"]


def test_review_suggests_the_product_on_the_spot_the_winner_typed(app, client, world, sign_in):
    _layout(world, app)
    sign_in(world["org"], "manager")
    show = world["show"]
    say_at(
        app,
        show,
        [
            (0, *won("lani808", 11)),
            (1, "lani808", "b4 please"),
            (2, *won("kat.c", 12)),
            (3, "kat.c", "A2 or B4"),  # two spots: no suggestion
            (4, "4x4_deals", "B4"),  # not a winner of either lot
            (5, *won("buyer77", 13)),
            (6, "buyer77", "b04"),
            (7, "buyer77", "actually C9"),  # a spot not laid out: no longer B4
            (8, *won("jess88", 14)),
            (9, "jess88", "B04 thanks"),
        ],
    )
    run(app, show)
    _lay(app, show, [("B4", "BLU-1"), ("A2", "RED")])
    items = client.get("/api/review").get_json()["items"]
    by_buyer = {i["sale"]["buyer"]: i for i in items if i["reason"] == "unmatched_item"}
    assert by_buyer["lani808"]["shelf"]["spot"] == "B4"
    assert by_buyer["lani808"]["shelf"]["name"] == "Blue bundle"
    assert by_buyer["kat.c"]["shelf"] is None
    assert by_buyer["buyer77"]["shelf"] is None
    assert by_buyer["jess88"]["shelf"]["spot"] == "B4"


# ---------- a winner's-pick show with no shelves ----------


def test_a_show_with_no_shelves_says_so_until_the_shops_shelves_reach_it(
    app, client, world, sign_in
):
    h = sign_in(world["org"], "manager")
    with app.app_context():
        new = ingest.get_or_create_show(
            world["org"], "on-now", datetime.now(UTC) - timedelta(minutes=1), None
        ).id
        db.session.commit()
    url = f"/api/shows/{new}/shelves"
    assert client.get(url).get_json() == {
        "shelves": [],
        "layout": {"version": 0, "units": []},
        "hasWins": False,
        "typedSpots": [],
    }
    # A winner's-pick show with no shelves says so on its page.
    assert client.get(f"/api/shows/{new}").get_json()["noShelves"] is True
    units = [{"letter": "A", "shelves": [[{"skuId": world["red"]}]]}]
    r = client.put("/api/shelves", json={"version": 0, "units": units}, headers=h)
    assert r.status_code == 200, r.get_json()
    assert [(s["spot"], s["code"]) for s in client.get(url).get_json()["shelves"]] == [
        ("A1", "RED")
    ]
    assert client.get(f"/api/shows/{new}").get_json()["noShelves"] is False


def test_a_show_that_sells_one_product_per_listing_is_not_told_it_has_no_shelves(
    app, client, world, sign_in
):
    h = sign_in(world["org"])
    assert client.get(f"/api/shows/{world['show']}").get_json()["noShelves"] is True
    client.patch("/api/team/organization", json={"saleMode": "listing"}, headers=h)
    assert client.get(f"/api/shows/{world['show']}").get_json()["noShelves"] is False
