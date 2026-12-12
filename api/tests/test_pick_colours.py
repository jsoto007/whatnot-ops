"""A product in several colours (services/shelves.py, "colours"): a spot holds the product,
the colour is chosen per win. The winner may name it on their pick line ("B4 pink");
otherwise a person picks it in Review. A colour is never guessed. Everything is made up."""

import pytest
from sqlalchemy import select

from app.db import db
from app.models import Organization, ReviewItem, ReviewStatus, Show, Sku
from app.services import catalog, picks, pipeline, shelves
from tests import test_whatnot_orders as wo
from tests.test_pick_worker import found, sales, stage  # noqa: F401 (fixtures)

shop = wo.shop


@pytest.fixture
def headphones(app, stage):  # noqa: F811
    """Wireless headphones in pink, black and light blue, laid out on D2 (the black ones)."""
    with app.app_context():
        org = db.session.get(Organization, stage["org"])
        catalog.create_product(
            org.id,
            "Wireless headphone",
            skus=[
                {"code": "WH-PINK", "name": "Pink", "priceCents": 2000},
                {"code": "WH-BLACK", "name": "Black", "priceCents": 2000},
                {"code": "WH-LBLUE", "name": "Light blue", "priceCents": 2000},
            ],
        )
        show = db.session.get(Show, stage["show"])
        shelves.save(show, [("B4", "RED"), ("C3", "BLUE"), ("D2", "WH-BLACK")])
        db.session.commit()
        ids = {code: i for code, i in db.session.execute(select(Sku.code, Sku.id))}
    return ids


def test_the_colour_on_the_pick_line_names_that_colour(app, stage, headphones):  # noqa: F811
    stage["win"]("ann_made_up", 1, minute=10)
    stage["say"]("ann_made_up", "D2 pink please", 10.5)
    assert stage["go"]() == {"assigned": 1}
    assert sales(app) == [("ann_made_up", "paid", "WH-PINK")]


def test_a_colour_of_two_words_is_read_whole(app, stage, headphones):  # noqa: F811
    stage["win"]("ann_made_up", 1, minute=10)
    stage["say"]("ann_made_up", "d2 light blue", 10.5)
    assert stage["go"]() == {"assigned": 1}
    assert sales(app) == [("ann_made_up", "paid", "WH-LBLUE")]


def test_no_colour_said_is_left_to_a_person_with_the_colours(app, stage, headphones):  # noqa: F811
    stage["win"]("ann_made_up", 1, minute=10)
    stage["say"]("ann_made_up", "D2", 10.5)
    assert stage["go"]() == {"suggested": 1, "changed": 1}
    assert sales(app) == [("ann_made_up", "detected", None)]
    [pick] = found(app)
    assert pick["held"] == ["colour"] and pick["colourOpen"] is True
    assert [c["colour"] for c in pick["colours"]] == ["Black", "Light blue", "Pink"]
    with app.app_context():
        item = db.session.scalar(select(ReviewItem).where(ReviewItem.status == ReviewStatus.open))
        # One press would apply the black ones the spot holds: refused, a person picks.
        with pytest.raises(pipeline.ReviewError, match="colour"):
            pipeline.resolve(item, "apply_proposal", {}, user=None, actor=pipeline.RULE_ACTOR)
        db.session.rollback()
        item = db.session.scalar(select(ReviewItem).where(ReviewItem.status == ReviewStatus.open))
        pipeline.resolve(
            item,
            "assign_sku",
            {"skuId": headphones["WH-PINK"], "remember": False},
            user=None,
            actor=pipeline.RULE_ACTOR,
        )
        db.session.commit()
    assert sales(app) == [("ann_made_up", "paid", "WH-PINK")]


def test_two_colours_on_one_line_are_not_guessed(app, stage, headphones):  # noqa: F811
    stage["win"]("ann_made_up", 1, minute=10)
    stage["say"]("ann_made_up", "D2 pink black", 10.5)
    stage["go"]()
    assert sales(app) == [("ann_made_up", "detected", None)]
    [pick] = found(app)
    assert "colour" in pick["held"]


def test_a_colour_with_two_spots_is_not_given_to_either(app, stage, headphones):  # noqa: F811
    with app.app_context():
        db.session.get(Organization, stage["org"]).auto_pick = True
        db.session.commit()
    stage["win"]("ann_made_up", 1, minute=10)
    stage["say"]("ann_made_up", "D2 pink", 10.5)
    stage["say"]("ann_made_up", "C3", 11)  # the next line changes the pick: no colour needed
    assert stage["go"]() == {"assigned": 1}
    assert sales(app) == [("ann_made_up", "paid", "BLUE")]


def test_review_suggests_the_spot_with_its_colours(app, stage, headphones):  # noqa: F811
    stage["win"]("ann_made_up", 1, minute=10)
    stage["say"]("ann_made_up", "D2", 10.5)
    stage["win"]("bo_made_up", 2, minute=12)
    stage["say"]("bo_made_up", "D2 Pink", 12.5)
    with app.app_context():
        from app.models import Sale

        by_buyer = {s.buyer_username: s for s in db.session.scalars(select(Sale))}
        got = shelves.suggest(list(by_buyer.values()))
        ann, bo = got[by_buyer["ann_made_up"].id], got[by_buyer["bo_made_up"].id]
    assert ann["colourOpen"] is True and ann["skuId"] == headphones["WH-BLACK"]
    assert bo["skuId"] == headphones["WH-PINK"] and "colourOpen" not in bo
    assert bo["name"] == "Wireless headphone Pink"


@pytest.mark.parametrize(
    ("line", "colour"),
    [
        ("pink", "Pink"),
        ("B4 PINK please", "Pink"),
        ("light blue", "Light blue"),
        ("blue", None),  # not a colour of this product
        ("pinkish", None),
        ("pink or black", None),
        ("", None),
    ],
)
def test_a_colour_is_a_whole_word_and_only_one(line, colour):
    options = [
        {"skuId": 1, "colour": "Black", "name": "H Black"},
        {"skuId": 2, "colour": "Light blue", "name": "H Light blue"},
        {"skuId": 3, "colour": "Pink", "name": "H Pink"},
    ]
    got = shelves.colour_said(line, options)
    assert (got["colour"] if got else None) == colour


def test_a_pick_line_may_hold_the_colour_words():
    assert picks._reads_as_pick("B4 light blue please", ["B4"], {"light", "blue"})
    assert not picks._reads_as_pick("B4 light blue please", ["B4"])
