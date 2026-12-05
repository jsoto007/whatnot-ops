"""Shelving units (services/shelf_layouts.py): the shop's one layout, which every show on now
uses, copying units into it, a show laid out from spot lines, and a show on now with wins taking
every save. Names here are made up."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.db import db
from app.models import AuditLog, Organization, Show, ShowShelf, Sku
from app.services import activity, catalog, ingest, shelf_layouts, shelves
from tests.test_pick_chat import won
from tests.test_pipeline import run
from tests.test_query_counts import count_statements, measure  # noqa: F401 (a fixture)
from tests.test_sale_chat import say_at


def _products(app, world, *codes):
    """code → SKU id; RED is the world's."""
    ids = {"RED": world["red"]}
    with app.app_context():
        for code in codes:
            product = catalog.create_product(
                world["org"], f"{code.title()} bundle", skus=[{"code": code}]
            )
            ids[code] = product.skus[0].id
        db.session.commit()
    return ids


def _grid(layout):
    """letter → shelves of (spot, product code, count)."""
    return {
        u["letter"]: [[(s["spot"], s["code"], s["quantity"]) for s in row] for row in u["shelves"]]
        for u in layout["units"]
    }


def _put_shop(client, h, units, version):
    return client.put("/api/shelves", json={"version": version, "units": units}, headers=h)


def _lay(app, show, units):
    """Lay one show out as it stands (a show over, or before units): only the shop's save and
    a merge or split write a show's layout in the app."""
    with app.app_context():
        shelf_layouts.save_show(
            db.session.get(Show, show), shelf_layouts.parse(units), version=None, user_id=None
        )
        db.session.commit()


def _show_layout(client, show):
    return client.get(f"/api/shows/{show}/shelves").get_json()["layout"]


def _last_words(app, action):
    with app.app_context():
        entry = db.session.scalars(
            select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id.desc())
        ).first()
        return activity.describe(entry.action, entry.details)


# ---------- the shop's own layout ----------


def test_the_shop_lays_out_its_units_and_numbers_run_down_the_shelves(app, client, world, sign_in):
    p = _products(app, world, "BLU")
    h = sign_in(world["org"], "manager")
    assert client.get("/api/shelves").get_json() == {
        "layout": {"version": 0, "units": []},
        "hasWins": False,
        "liveWithWins": [],
        "typedSpots": [],
    }
    units = [
        {
            "letter": "b",
            "shelves": [
                [{"skuId": p["RED"], "quantity": 3}, None, {"skuId": p["BLU"]}],
                [{"quantity": 4}, {"skuId": p["BLU"], "quantity": 0}],
            ],
        },
        {"letter": "A", "shelves": [[None]]},
    ]
    r = _put_shop(client, h, units, 0)
    assert r.status_code == 200, r.get_json()
    layout = r.get_json()["layout"]
    assert layout["version"] == 1
    # Left to right as laid out; the letter is the unit's name, whatever its place.
    assert [u["letter"] for u in layout["units"]] == ["B", "A"]
    assert _grid(layout) == {
        "B": [
            [("B1", "RED", 3), ("B2", None, None), ("B3", "BLU", None)],
            # A count with no product means nothing: it is not kept.
            [("B4", None, None), ("B5", "BLU", 0)],
        ],
        "A": [[("A1", None, None)]],
    }
    first = layout["units"][0]["shelves"][0][0]
    assert (first["name"], first["inUse"], first["number"]) == ("Red bundle", True, 1)
    assert client.get("/api/shelves").get_json()["layout"] == layout
    # A save made from an older reading is refused, never lost.
    r = _put_shop(client, h, [], 0)
    assert r.status_code == 409 and "Reload" in r.get_json()["error"]
    assert client.get("/api/shelves").get_json()["layout"]["version"] == 1
    # The shop's layout is no show's: picks read nothing from it.
    with app.app_context():
        assert db.session.scalar(select(db.func.count()).select_from(ShowShelf)) == 0
    assert _last_words(app, "shelves.saved") == (
        "Laid out the shop's shelves: 2 shelving units, 3 spots with a product"
    )


def test_only_people_who_settle_review_change_shelves_and_everyone_reads_them(
    app, client, world, sign_in
):
    h = sign_in(world["org"], "fulfillment")
    assert client.get("/api/shelves").status_code == 200
    assert client.get("/api/shelves/sources").status_code == 200
    assert _put_shop(client, h, [], 0).status_code == 403
    body = {"from": "shop", "to": "shop", "products": True}
    assert client.post("/api/shelves/copy", json=body, headers=h).status_code == 403


def test_a_layout_is_all_or_nothing_and_says_what_is_wrong(app, client, world, sign_in):
    p = _products(app, world, "OLD")
    with app.app_context():
        db.session.get(Sku, p["OLD"]).active = False
        other = Organization(name="Other", slug="other-shop")
        db.session.add(other)
        db.session.flush()
        theirs = catalog.create_product(other.id, "Their bundle", skus=[{"code": "T1"}])
        theirs_id = theirs.skus[0].id
        db.session.commit()
    h = sign_in(world["org"], "manager")
    good = [{"letter": "A", "shelves": [[{"skuId": p["RED"]}]]}]
    assert _put_shop(client, h, good, 0).status_code == 200

    def unit(letter="C", rows=None):
        return {"letter": letter, "shelves": rows if rows is not None else [[None]]}

    for units, words in [
        ({"letter": "A"}, "as a list"),
        ([unit("AB")], "not a unit letter"),
        ([unit("4")], "not a unit letter"),
        ([unit("C"), unit("c")], "two units C"),
        ([unit(rows=[])], "Unit C needs at least one shelf"),
        ([unit(rows=[[None], []])], "Every shelf of unit C needs at least one spot"),
        ([unit(rows=[[None] * 100])], "Unit C has more than 99 spots"),
        ([unit(rows=[[None]] * 21)], "Unit C has more than 20 shelves"),
        ([unit(rows=[["x"]])], "C1 is not a spot"),
        ([unit(rows=[[{"skuId": "RED"}]])], "C1 names no product"),
        ([unit(rows=[[{"skuId": p["RED"], "quantity": -1}]])], "whole number"),
        ([unit(rows=[[{"skuId": theirs_id}]])], "product on C1 is not one in use"),
        ([unit(rows=[[None, {"skuId": p["OLD"]}]])], "product on C2 is not one in use"),
        ([unit(x, [[None] * 99]) for x in "CDEF"], "at most 300 spots"),
    ]:
        r = _put_shop(client, h, units, 1)
        assert r.status_code == 400 and words in r.get_json()["error"], (units, r.get_json())
    r = client.put("/api/shelves", json={"units": good}, headers=h)
    assert r.status_code == 400 and "version" in r.get_json()["error"]
    assert client.get("/api/shelves").get_json()["layout"]["version"] == 1


def test_a_product_archived_after_it_was_placed_may_stay(app, client, world, sign_in):
    p = _products(app, world, "BLU")
    h = sign_in(world["org"], "manager")
    units = [{"letter": "A", "shelves": [[{"skuId": p["BLU"]}, {"skuId": p["RED"]}]]}]
    assert _put_shop(client, h, units, 0).status_code == 200
    with app.app_context():
        db.session.get(Sku, p["BLU"]).active = False
        db.session.commit()
    units[0]["shelves"][0][1]["quantity"] = 5
    r = _put_shop(client, h, units, 1)
    assert r.status_code == 200, r.get_json()
    blu = r.get_json()["layout"]["units"][0]["shelves"][0][0]
    assert (blu["code"], blu["inUse"]) == ("BLU", False)


# ---------- every show on now uses the shop's ----------


def _new_recording(app, world, key, *, began_ago=timedelta(minutes=1)):
    with app.app_context():
        show = ingest.get_or_create_show(world["org"], key, datetime.now(UTC) - began_ago, None)
        db.session.commit()
        return show.id


def _over(app, show):
    """The show is over: a recording tied to no Whatnot show counts as on air 12 hours."""
    with app.app_context():
        db.session.get(Show, show).started_at = datetime.now(UTC) - timedelta(hours=13)
        db.session.commit()


def test_every_show_on_now_uses_the_shops_units_until_it_is_over(app, client, world, sign_in):
    p = _products(app, world, "BLU", "OLD")
    h = sign_in(world["org"], "manager")
    units = [
        {
            "letter": "A",
            "shelves": [
                [{"skuId": p["RED"], "quantity": 2}, {"skuId": p["OLD"]}],
                [{"skuId": p["BLU"]}],
            ],
        }
    ]
    assert _put_shop(client, h, units, 0).status_code == 200
    with app.app_context():
        db.session.get(Sku, p["OLD"]).active = False  # archived since: an empty spot
        db.session.commit()
    show = _new_recording(app, world, "laptop-one")
    expected = {"A": [[("A1", "RED", 2), ("A2", None, None)], [("A3", "BLU", None)]]}
    assert _grid(_show_layout(client, show)) == expected
    with app.app_context():
        # What picks read.
        assert shelves.spots(db.session.get(Show, show)) == {
            "A1": (p["RED"], "Red bundle"),
            "A3": (p["BLU"], "Blu bundle"),
        }
    assert client.get(f"/api/shows/{show}/shelves").get_json()["shelves"] == [
        {"spot": "A1", "skuId": p["RED"], "code": "RED", "name": "Red bundle"},
        {"spot": "A3", "skuId": p["BLU"], "code": "BLU", "name": "Blu bundle"},
    ]
    # The shop's next save reaches the show on now: the same shelves until a person changes them.
    units[0]["shelves"][1].append({"skuId": p["RED"], "quantity": 5})
    assert _put_shop(client, h, units, 1).status_code == 200
    expected["A"][1].append(("A4", "RED", 5))
    assert _grid(_show_layout(client, show)) == expected
    # The same recording's next upload copies nothing again.
    _new_recording(app, world, "laptop-one")
    assert _grid(_show_layout(client, show)) == expected
    # A show that is over keeps the shelves it ended with, so what its winners typed names
    # what it named; a show from before keeps its own too.
    _over(app, show)
    _lay(app, world["show"], [{"letter": "Q", "shelves": [[{"skuId": p["BLU"]}]]}])
    assert _put_shop(client, h, [{"letter": "Z", "shelves": [[None]]}], 2).status_code == 200
    assert _grid(_show_layout(client, show)) == expected
    assert _grid(_show_layout(client, world["show"])) == {"Q": [[("Q1", "BLU", None)]]}


def test_no_copy_for_a_listing_show_an_old_upload_or_a_shop_with_no_units(
    app, client, world, sign_in
):
    h = sign_in(world["org"])  # the owner: how the shop sells is the owner's to say
    assert _grid(_show_layout(client, _new_recording(app, world, "nothing-laid-out"))) == {}
    units = [{"letter": "A", "shelves": [[{"skuId": world["red"]}]]}]
    assert _put_shop(client, h, units, 0).status_code == 200
    # A recording first uploaded long after it began: its shelves stood as they were then.
    late = _new_recording(app, world, "outbox", began_ago=timedelta(hours=13))
    assert _grid(_show_layout(client, late)) == {}
    # A shop that sells one product per listing names products by the listing.
    r = client.patch("/api/team/organization", json={"saleMode": "listing"}, headers=h)
    assert r.status_code == 200, r.get_json()
    listing = _new_recording(app, world, "listing-show")
    assert _put_shop(client, h, units, 1).status_code == 200
    assert _grid(_show_layout(client, listing)) == {}
    assert _grid(_show_layout(client, late)) == {}
    # Sold by the winner's pick from here on: a show on now takes the shop's shelves at once.
    r = client.post(f"/api/shows/{listing}/mode", json={"mode": "winners_pick"}, headers=h)
    assert r.status_code == 200, r.get_json()
    assert _grid(_show_layout(client, listing)) == {"A": [[("A1", "RED", None)]]}


def test_what_a_show_on_now_uses_is_what_picks_read(app, client, world, sign_in):
    p = _products(app, world, "BLU")
    h = sign_in(world["org"], "manager")
    show = _new_recording(app, world, "on-now")
    assert client.get(f"/api/shows/{show}/shelves").get_json()["hasWins"] is False
    units = [
        {"letter": "A", "shelves": [[{"skuId": p["RED"]}, None], [{"skuId": p["BLU"]}]]},
        {"letter": "B", "shelves": [[None, None]]},
    ]
    r = _put_shop(client, h, units, 0)
    assert r.status_code == 200, r.get_json()
    with app.app_context():
        assert sorted(
            (s.code, s.sku_id)
            for s in db.session.scalars(select(ShowShelf).where(ShowShelf.show_id == show))
        ) == [("A1", p["RED"]), ("A3", p["BLU"])]
    # Units with no product at all are still the layout.
    assert _put_shop(client, h, [{"letter": "B", "shelves": [[None]]}], 1).status_code == 200
    assert _grid(_show_layout(client, show)) == {"B": [[("B1", None, None)]]}
    with app.app_context():
        assert shelves.spots(db.session.get(Show, show)) == {}
    # Nobody lays out one show apart from the shop.
    body = {"version": 1, "units": units}
    assert client.put(f"/api/shows/{show}/shelves/layout", json=body, headers=h).status_code == 405
    text = {"shelves": [{"spot": "A1", "code": "RED"}]}
    assert client.post(f"/api/shows/{show}/shelves", json=text, headers=h).status_code == 405


def test_a_layout_typed_before_units_reads_as_one_shelf_per_letter(app, client, world, sign_in):
    p = _products(app, world, "BLU")
    sign_in(world["org"], "fulfillment")
    with app.app_context():
        db.session.add_all(
            [
                ShowShelf(show_id=world["show"], code="B2", sku_id=p["BLU"]),
                ShowShelf(show_id=world["show"], code="A1", sku_id=p["RED"]),
            ]
        )
        db.session.commit()
    assert _grid(_show_layout(client, world["show"])) == {
        "A": [[("A1", "RED", None)]],
        "B": [[("B1", None, None), ("B2", "BLU", None)]],
    }


def test_spot_lines_keep_a_units_shelves_and_counts(app, client, world, sign_in):
    p = _products(app, world, "BLU")
    sign_in(world["org"], "manager")
    show = world["show"]
    units = [
        {"letter": "A", "shelves": [[{"skuId": p["RED"], "quantity": 2}, None], [None]]},
        {"letter": "C", "shelves": [[None]]},
    ]
    _lay(app, show, units)
    with app.app_context():
        lines = [("A1", "RED"), ("A3", "RED"), ("A5", "BLU"), ("B1", "BLU")]
        shelves.save(db.session.get(Show, show), lines)
        db.session.commit()
    # A unit not typed goes (the lines replace the layout); a number past a unit's end goes on
    # its last shelf; a spot keeps its count only while its product stays.
    assert _grid(_show_layout(client, show)) == {
        "A": [
            [("A1", "RED", 2), ("A2", None, None)],
            [("A3", "RED", None), ("A4", None, None), ("A5", "BLU", None)],
        ],
        "B": [[("B1", "BLU", None)]],
    }


# ---------- copying ----------


def _copy(client, h, **body):
    return client.post("/api/shelves/copy", json=body, headers=h)


def test_copying_units_adds_them_under_the_next_free_letters(app, client, world, sign_in):
    p = _products(app, world, "BLU", "OLD")
    h = sign_in(world["org"], "manager")
    shop_units = [
        {"letter": "A", "shelves": [[{"skuId": p["RED"], "quantity": 2}, {"skuId": p["OLD"]}]]},
        {"letter": "B", "shelves": [[{"skuId": p["BLU"]}], [None]]},
    ]
    assert _put_shop(client, h, shop_units, 0).status_code == 200
    show = world["show"]  # a show from before, with units of its own
    _lay(app, show, [{"letter": "A", "shelves": [[{"skuId": p["BLU"], "quantity": 4}, None]]}])
    with app.app_context():
        db.session.get(Sku, p["OLD"]).active = False
        db.session.commit()
    # From a show, one unit with its products: A is taken here, so it comes as C.
    r = _copy(client, h, **{"from": show, "letters": ["A"], "products": True})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["came"] == 1
    assert _grid(r.get_json()["layout"])["C"] == [[("C1", "BLU", 4), ("C2", None, None)]]
    assert _last_words(app, "shelves.saved") == (
        "Laid out the shop's shelves: 3 shelving units, 4 spots with a product, "
        "adding 1 unit from another show"
    )
    # Within the shop: duplicate everything, its structure only; never over a unit that is
    # there (D, E, F), and a product no longer in use never comes.
    r = _copy(client, h, **{"from": "shop", "to": "shop", "products": False})
    assert r.status_code == 200
    got = _grid(r.get_json()["layout"])
    assert [got[x] for x in "DEF"] == [
        [[("D1", None, None), ("D2", None, None)]],
        [[("E1", None, None)], [("E2", None, None)]],
        [[("F1", None, None), ("F2", None, None)]],
    ]
    r = _copy(client, h, **{"from": "shop", "letters": ["a"], "products": True})
    assert _grid(r.get_json()["layout"])["G"] == [[("G1", "RED", 2), ("G2", None, None)]]
    # Units are copied into the shop's shelves only: every show uses those.
    r = _copy(client, h, **{"from": "shop", "to": show, "products": True})
    assert r.status_code == 400 and "copied into the shop's shelves" in r.get_json()["error"]
    sources = client.get("/api/shelves/sources").get_json()["sources"]
    shop = [u["letter"] for u in client.get("/api/shelves").get_json()["layout"]["units"]]
    assert sources[0] == {"kind": "shop", "units": 7, "letters": shop}
    assert [(s["showId"], s["letters"], s["units"]) for s in sources[1:]] == [(show, ["A"], 1)]


def test_a_copied_unit_keeps_its_letter_when_it_is_free(app, client, world, sign_in):
    """Its codes then still name the same spots: "C4" stays C4."""
    h = sign_in(world["org"], "manager")
    assert _put_shop(client, h, [{"letter": "A", "shelves": [[None]]}], 0).status_code == 200
    _lay(app, world["show"], [{"letter": x, "shelves": [[None]]} for x in "AC"])
    r = _copy(client, h, **{"from": world["show"], "letters": ["C"], "products": True})
    assert [u["letter"] for u in r.get_json()["layout"]["units"]] == ["A", "C"]
    # C is taken now: the copy of C takes the first letter free, B.
    r = _copy(client, h, **{"from": world["show"], "letters": ["C"], "products": True})
    assert [u["letter"] for u in r.get_json()["layout"]["units"]] == ["A", "C", "B"]


def test_copying_says_what_is_wrong(app, client, world, sign_in):
    h = sign_in(world["org"], "manager")
    with app.app_context():
        other = Organization(name="Other", slug="other-shop")
        db.session.add(other)
        db.session.flush()
        theirs = Show(
            organization_id=other.id,
            show_key="theirs",
            started_at=datetime.now(UTC),
            show_date=datetime.now(UTC).date(),
        )
        db.session.add(theirs)
        db.session.commit()
        theirs_id = theirs.id
    r = _copy(client, h, **{"from": "shop", "products": True})
    assert r.status_code == 400 and "no shelving units to copy" in r.get_json()["error"]
    units = [{"letter": x, "shelves": [[None]]} for x in "ABCDEFGHIJKLMNOPQRSTUVWXY"]
    assert _put_shop(client, h, units, 0).status_code == 200
    for body, words in [
        ({"from": "shop", "letters": ["Z"], "products": True}, "has no unit Z"),
        ({"from": "shop", "letters": ["A", "a"], "products": True}, "named twice"),
        ({"from": "shop", "letters": [], "products": True}, "list of letters"),
        ({"from": theirs_id, "products": True}, "a show of this shop"),
        ({"from": "shop", "to": world["show"], "products": True}, "into the shop's shelves"),
        ({"from": "shop", "products": "yes"}, "products come too"),
        ({"from": "shop", "to": "shop", "letters": ["A", "B"], "products": True}, "room for 1"),
    ]:
        r = _copy(client, h, **body)
        assert r.status_code == 400 and words in r.get_json()["error"], (body, r.get_json())


# ---------- a show on now with wins takes every save ----------


def _on_air_with_picks(app, client, world, h, p):
    """The shop: A1 RED (2), A2 BLU, A3 and A4 empty, a shelf below. A show on now where one
    winner typed A1 (a spot with a product) and another A3 (an empty one); a viewer typed A2."""
    red = {"skuId": p["RED"], "quantity": 2}
    top = [red, {"skuId": p["BLU"]}, None, None]
    assert _put_shop(client, h, [{"letter": "A", "shelves": [top, [None]]}], 0).status_code == 200
    show = _new_recording(app, world, "on-air")
    say_at(
        app,
        show,
        [
            (0, *won("lani808", 11)),
            (1, "lani808", "a1 please"),
            (2, *won("kat.c", 12)),
            (3, "kat.c", "A3"),
            (4, "4x4_deals", "A2"),  # not a winner: picks nothing
        ],
    )
    run(app, show)
    return show


def _save(client, h, top, rest=([None],), more=()):
    version = client.get("/api/shelves").get_json()["layout"]["version"]
    return _put_shop(client, h, [{"letter": "A", "shelves": [top, *rest]}, *more], version)


def test_a_show_on_now_takes_every_save_whatever_its_winners_typed(app, client, world, sign_in):
    """Javier's call, 2026-12-04: shelves are laid out by an admin regardless of what people
    win. The page asks first; the server refuses nothing for it."""
    p = _products(app, world, "BLU")
    h = sign_in(world["org"], "manager")
    show = _on_air_with_picks(app, client, world, h, p)
    # What the page asks about: the spots a winner typed after their win, never a viewer's.
    got = client.get(f"/api/shows/{show}/shelves").get_json()
    assert (got["hasWins"], got["typedSpots"]) == (True, ["A1", "A3"])
    shop = client.get("/api/shelves").get_json()
    assert (shop["hasWins"], shop["typedSpots"]) == (True, ["A1", "A3"])
    assert len(shop["liveWithWins"]) == 1
    blu = {"skuId": p["BLU"]}
    # A typed spot's product changes, a spot comes on the top shelf (numbers shift), a shelf
    # goes: all saved, and the show on now has it at once.
    r = _save(client, h, [blu, {"skuId": p["RED"]}, None, None, None], rest=())
    assert r.status_code == 200, r.get_json()
    assert _grid(_show_layout(client, show))["A"] == [
        [
            ("A1", "BLU", None),
            ("A2", "RED", None),
            ("A3", None, None),
            ("A4", None, None),
            ("A5", None, None),
        ],
    ]
    with app.app_context():
        spots = shelves.spots(db.session.get(Show, show))
    assert {code: sku_id for code, (sku_id, _) in spots.items()} == {"A1": p["BLU"], "A2": p["RED"]}
    # A unit goes away, spot lines lay the show out: saved as well.
    assert _save(client, h, [None], more=[{"letter": "B", "shelves": [[blu]]}]).status_code == 200
    with app.app_context():
        shelves.save(db.session.get(Show, show), [("A1", "RED")])
        db.session.commit()
    # Once the show is over it keeps what it ended with.
    _over(app, show)
    ended = _grid(_show_layout(client, show))
    assert _save(client, h, [blu]).status_code == 200
    assert _grid(_show_layout(client, show)) == ended
    assert client.get("/api/shelves").get_json()["hasWins"] is False


def test_a_typed_spot_keeps_a_product_gone_out_of_use(app, client, world, sign_in):
    """Javier's call, 2026-12-04: a product taken out of use while it stands on a spot a winner
    typed stays there in the show on now, so the pick still names what the winner saw; anywhere
    else it comes as an empty spot. The save is never refused for it."""
    p = _products(app, world, "BLU")
    h = sign_in(world["org"], "manager")
    show = _on_air_with_picks(app, client, world, h, p)
    with app.app_context():
        db.session.get(Sku, p["RED"]).active = False  # on A1, which lani808 typed
        db.session.get(Sku, p["BLU"]).active = False  # on A2, which only a viewer typed
        db.session.commit()
    # Any save of the shop's: here a count on the empty A4.
    r = _save(client, h, [{"skuId": p["RED"], "quantity": 2}, {"skuId": p["BLU"]}, None, None])
    assert r.status_code == 200, r.get_json()
    assert _grid(_show_layout(client, show))["A"][0][:2] == [("A1", "RED", 2), ("A2", None, None)]
    with app.app_context():
        held = shelves.read(db.session.get(Show, show))
        # What picks read is unchanged: a product out of use is never named by a pick or
        # suggested in Review (shelves.spots); a person decides, seeing it on the show's shelves.
        assert shelves.spots(db.session.get(Show, show)) == {}
    assert [(x["spot"], x["code"]) for x in held] == [("A1", "RED")]
    # Moved by a person to the typed A3, where the show never had it: the show does not take it
    # (only what it already holds stays), and the save still goes through.
    r = _save(client, h, [None, None, {"skuId": p["RED"]}, None])
    assert r.status_code == 200, r.get_json()
    assert _grid(_show_layout(client, show))["A"][0][:3] == [
        ("A1", None, None),
        ("A2", None, None),
        ("A3", None, None),
    ]


# ---------- cost ----------


def test_reading_shelves_costs_the_same_for_many_units(
    app,
    client,
    world,
    sign_in,
    count_statements,  # noqa: F811
):
    h = sign_in(world["org"], "manager")
    p = _products(app, world, *(f"P{i}" for i in range(12)))
    skus = list(p.values())
    urls = ("/api/shelves", f"/api/shows/{world['show']}/shelves")

    def lay(n):
        units = [
            {"letter": x, "shelves": [[{"skuId": skus[(i + j) % len(skus)]} for j in range(6)]]}
            for i, x in enumerate("ABCDEFGHIJKL"[:n])
        ]
        version = client.get("/api/shelves").get_json()["layout"]["version"]
        assert _put_shop(client, h, units, version).status_code == 200
        _lay(app, world["show"], units)

    lay(1)
    few = [measure(client, count_statements, u) for u in urls]
    lay(12)
    many = [measure(client, count_statements, u) for u in urls]
    assert many == few, (few, many)


def test_a_show_with_wins_costs_the_same_for_many_wins(
    app,
    client,
    world,
    sign_in,
    count_statements,  # noqa: F811
):
    p = _products(app, world, "BLU")
    h = sign_in(world["org"], "manager")
    top = [{"skuId": p["RED"]}, {"skuId": p["BLU"]}, None]
    assert _put_shop(client, h, [{"letter": "A", "shelves": [top]}], 0).status_code == 200
    show = _new_recording(app, world, "many-wins")
    urls = (f"/api/shows/{show}/shelves", "/api/shelves")

    def wins(first, n):
        lines = []
        for i in range(first, first + n):
            lines += [(2 * i, *won(f"buyer{i}", 10 + i)), (2 * i + 1, f"buyer{i}", f"A{1 + i % 3}")]
        say_at(app, show, lines)
        run(app, show)

    wins(0, 1)
    few = [measure(client, count_statements, u) for u in urls]
    wins(1, 8)
    assert client.get(urls[0]).get_json()["typedSpots"] == ["A1", "A2", "A3"]
    assert client.get(urls[1]).get_json()["typedSpots"] == ["A1", "A2", "A3"]
    many = [measure(client, count_statements, u) for u in urls]
    assert many == few, (few, many)


def test_saving_the_shops_shelves_costs_the_same_however_many_shows_it_had(
    app,
    client,
    world,
    sign_in,
    count_statements,  # noqa: F811
):
    """Only the shows on now take the save: the shows before are never even read."""
    h = sign_in(world["org"], "manager")
    units = [{"letter": "A", "shelves": [[{"skuId": world["red"]}, None]]}]
    assert _put_shop(client, h, units, 0).status_code == 200
    on_now = _new_recording(app, world, "on-now")

    def old_shows(n, tag):
        for i in range(n):
            _lay(app, _new_recording(app, world, f"{tag}-{i}", began_ago=timedelta(days=4)), units)

    def save():
        version = client.get("/api/shelves").get_json()["layout"]["version"]
        with count_statements() as n:
            r = _put_shop(client, h, units, version)
        assert r.status_code == 200, r.get_json()
        return n.count

    old_shows(1, "few")
    save()  # warm
    few = save()
    old_shows(8, "many")
    many = save()
    assert many == few, (few, many)
    assert _grid(_show_layout(client, on_now)) == {"A": [[("A1", "RED", None), ("A2", None, None)]]}


def test_copy_sources_cost_the_same_for_many_shows(
    app,
    client,
    world,
    sign_in,
    count_statements,  # noqa: F811
):
    sign_in(world["org"], "manager")

    def shows(n):
        with app.app_context():
            made = [
                Show(
                    organization_id=world["org"],
                    show_key=f"sources-{n}-{i}",
                    started_at=datetime.now(UTC),
                    show_date=datetime.now(UTC).date(),
                )
                for i in range(n)
            ]
            db.session.add_all(made)
            db.session.commit()
            ids = [s.id for s in made]
        for i, sid in enumerate(ids):
            if i % 2:  # half of them laid out as spot lines: letters come from their spots
                with app.app_context():
                    shelves.save(db.session.get(Show, sid), [("B2", "RED")])
                    db.session.commit()
            else:
                _lay(app, sid, [{"letter": "A", "shelves": [[None]]}])

    shows(2)
    few = measure(client, count_statements, "/api/shelves/sources")
    shows(6)
    many = measure(client, count_statements, "/api/shelves/sources")
    assert many == few, (few, many)
    got = client.get("/api/shelves/sources").get_json()["sources"]
    assert {tuple(s["letters"]) for s in got[1:]} == {("A",), ("B",)}
