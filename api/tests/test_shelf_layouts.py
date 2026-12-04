"""Shelving units (services/shelf_layouts.py): the shop's own layout, the copy a new show takes,
copying units, the old text box, and spots fixed once a show has wins. Names here are made up."""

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


def _put_show(client, h, show, units, version):
    return client.put(
        f"/api/shows/{show}/shelves/layout", json={"version": version, "units": units}, headers=h
    )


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
    assert client.get("/api/shelves").get_json() == {"layout": {"version": 0, "units": []}}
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
    assert _put_show(client, h, world["show"], [], 0).status_code == 403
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


# ---------- a new show takes the shop's ----------


def _new_recording(app, world, key, *, began_ago=timedelta(minutes=1)):
    with app.app_context():
        show = ingest.get_or_create_show(world["org"], key, datetime.now(UTC) - began_ago, None)
        db.session.commit()
        return show.id


def test_a_new_show_starts_with_the_shops_units_and_keeps_them(app, client, world, sign_in):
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
    # The same recording's next upload copies nothing again; the shop's later changes never
    # reach a show that began.
    assert _put_shop(client, h, [{"letter": "Z", "shelves": [[None]]}], 1).status_code == 200
    _new_recording(app, world, "laptop-one")
    assert _grid(_show_layout(client, show)) == expected
    assert client.get(f"/api/shows/{show}/shelves").get_json()["shelves"] == [
        {"spot": "A1", "skuId": p["RED"], "code": "RED", "name": "Red bundle"},
        {"spot": "A3", "skuId": p["BLU"], "code": "BLU", "name": "Blu bundle"},
    ]


def test_no_copy_for_a_listing_show_an_old_upload_or_a_shop_with_no_units(
    app, client, world, sign_in
):
    h = sign_in(world["org"])
    assert _grid(_show_layout(client, _new_recording(app, world, "nothing-laid-out"))) == {}
    units = [{"letter": "A", "shelves": [[{"skuId": world["red"]}]]}]
    assert _put_shop(client, h, units, 0).status_code == 200
    # A recording first uploaded long after it began: its shelves stood as they were then.
    late = _new_recording(app, world, "outbox", began_ago=timedelta(hours=13))
    assert _grid(_show_layout(client, late)) == {}
    # A shop that sells one product per listing names products by the listing.
    client.patch("/api/team/organization", json={"saleMode": "listing"}, headers=h)
    assert _grid(_show_layout(client, _new_recording(app, world, "listing-show"))) == {}


# ---------- a show's own layout ----------


def test_a_shows_layout_is_what_picks_read(app, client, world, sign_in):
    p = _products(app, world, "BLU")
    h = sign_in(world["org"], "manager")
    show = world["show"]
    assert client.get(f"/api/shows/{show}/shelves").get_json()["hasWins"] is False
    units = [
        {"letter": "A", "shelves": [[{"skuId": p["RED"]}, None], [{"skuId": p["BLU"]}]]},
        {"letter": "B", "shelves": [[None, None]]},
    ]
    r = _put_show(client, h, show, units, 0)
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["layout"]["version"] == 1
    with app.app_context():
        assert sorted(
            (s.code, s.sku_id)
            for s in db.session.scalars(select(ShowShelf).where(ShowShelf.show_id == show))
        ) == [("A1", p["RED"]), ("A3", p["BLU"])]
    assert _last_words(app, "show.shelves") == "Laid out 2 shelf spots for a show"
    # Units with no product at all are still the show's layout.
    r = _put_show(client, h, show, [{"letter": "B", "shelves": [[None]]}], 1)
    assert r.status_code == 200
    assert _grid(_show_layout(client, show)) == {"B": [[("B1", None, None)]]}
    with app.app_context():
        assert shelves.spots(db.session.get(Show, show)) == {}
    assert _put_show(client, h, show, [], 1).status_code == 409  # an older reading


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


def test_the_text_box_keeps_a_units_shelves_and_counts(app, client, world, sign_in):
    p = _products(app, world, "BLU")
    h = sign_in(world["org"], "manager")
    show = world["show"]
    units = [
        {"letter": "A", "shelves": [[{"skuId": p["RED"], "quantity": 2}, None], [None]]},
        {"letter": "C", "shelves": [[None]]},
    ]
    assert _put_show(client, h, show, units, 0).status_code == 200
    text = [
        {"spot": "A1", "code": "RED"},
        {"spot": "A3", "code": "RED"},
        {"spot": "A5", "code": "BLU"},
        {"spot": "B1", "code": "BLU"},
    ]
    r = client.post(f"/api/shows/{show}/shelves", json={"shelves": text}, headers=h)
    assert r.status_code == 200, r.get_json()
    # A unit not typed goes (the text replaces the layout); a number past a unit's end goes on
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
    with app.app_context():
        db.session.get(Sku, p["OLD"]).active = False
        db.session.commit()
    show = world["show"]
    r = _copy(client, h, **{"from": "shop", "to": show, "products": True})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["came"] == 2
    assert _grid(r.get_json()["layout"]) == {
        "A": [[("A1", "RED", 2), ("A2", None, None)]],  # archived: an empty spot
        "B": [[("B1", "BLU", None)], [("B2", None, None)]],
    }
    assert _last_words(app, "show.shelves") == (
        "Laid out 2 shelf spots for a show, adding 2 units from the shop's shelves"
    )
    # Never over a unit that is there: again, they come as C and D.
    r = _copy(client, h, **{"from": "shop", "to": show, "letters": ["b"], "products": False})
    assert r.status_code == 200
    assert _grid(r.get_json()["layout"])["C"] == [[("C1", None, None)], [("C2", None, None)]]
    # From a show to the shop, one unit, its structure only.
    r = _copy(client, h, **{"from": show, "to": "shop", "letters": ["A"], "products": False})
    assert r.status_code == 200
    assert _grid(r.get_json()["layout"])["C"] == [[("C1", None, None), ("C2", None, None)]]
    assert _last_words(app, "shelves.saved") == (
        # The shop's A2 keeps its archived product: it is the shop's own, never copied.
        "Laid out the shop's shelves: 3 shelving units, 3 spots with a product, "
        "adding 1 unit from another show"
    )
    # Within one show: duplicate unit A.
    r = _copy(client, h, **{"from": show, "to": show, "letters": ["A"], "products": True})
    assert _grid(r.get_json()["layout"])["D"] == [[("D1", "RED", 2), ("D2", None, None)]]
    sources = client.get("/api/shelves/sources").get_json()["sources"]
    shop = [u["letter"] for u in client.get("/api/shelves").get_json()["layout"]["units"]]
    assert sources[0] == {"kind": "shop", "units": 3, "letters": shop}
    theirs = [u["letter"] for u in _show_layout(client, show)["units"]]
    assert [(s["showId"], s["letters"], s["units"]) for s in sources[1:]] == [
        (show, theirs, len(theirs))
    ]


def test_a_copied_unit_keeps_its_letter_when_it_is_free(app, client, world, sign_in):
    """Its codes then still name the same spots: "C4" stays C4."""
    h = sign_in(world["org"], "manager")
    units = [{"letter": x, "shelves": [[None]]} for x in "AC"]
    assert _put_shop(client, h, units, 0).status_code == 200
    r = _copy(client, h, **{"from": "shop", "to": world["show"], "products": True})
    assert [u["letter"] for u in r.get_json()["layout"]["units"]] == ["A", "C"]
    # C is taken now: the copy of C takes the first letter free, B.
    r = _copy(
        client, h, **{"from": "shop", "to": world["show"], "letters": ["C"], "products": True}
    )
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
    show = world["show"]
    r = _copy(client, h, **{"from": "shop", "to": show, "products": True})
    assert r.status_code == 400 and "no shelving units to copy" in r.get_json()["error"]
    units = [{"letter": x, "shelves": [[None]]} for x in "ABCDEFGHIJKLMNOPQRSTUVWXY"]
    assert _put_shop(client, h, units, 0).status_code == 200
    for body, words in [
        ({"from": "shop", "to": show, "letters": ["Z"], "products": True}, "has no unit Z"),
        ({"from": "shop", "to": show, "letters": ["A", "a"], "products": True}, "named twice"),
        ({"from": "shop", "to": show, "letters": [], "products": True}, "list of letters"),
        ({"from": theirs_id, "to": "shop", "products": True}, "a show of this shop"),
        ({"from": "shop", "to": theirs_id, "products": True}, "a show of this shop"),
        ({"from": "shop", "to": show, "products": "yes"}, "products come too"),
        ({"from": "shop", "to": "shop", "letters": ["A", "B"], "products": True}, "room for 1"),
    ]:
        r = _copy(client, h, **body)
        assert r.status_code == 400 and words in r.get_json()["error"], (body, r.get_json())


# ---------- once the show has wins its spots are fixed ----------


def test_once_a_show_has_wins_its_spots_are_fixed(app, client, world, sign_in):
    p = _products(app, world, "BLU")
    h = sign_in(world["org"], "manager")
    show = world["show"]
    red, blu = {"skuId": p["RED"], "quantity": 2}, {"skuId": p["BLU"]}
    top = [red, {"skuId": p["BLU"]}, None, None]  # A1 RED, A2 BLU, A3 and A4 empty
    assert (
        _put_show(client, h, show, [{"letter": "A", "shelves": [top, [None]]}], 0).status_code
        == 200
    )
    say_at(
        app,
        show,
        [
            (0, *won("lani808", 11)),
            (1, "lani808", "a1 please"),  # a winner's pick of a spot with a product
            (2, *won("kat.c", 12)),
            (3, "kat.c", "A3"),  # a winner's pick of an empty spot
            (4, "4x4_deals", "A2"),  # not a winner: picks nothing
        ],
    )
    run(app, show)
    got = client.get(f"/api/shows/{show}/shelves").get_json()
    # What the editor locks: the spots a winner typed after their win, never a viewer's.
    assert (got["hasWins"], got["typedSpots"]) == (True, ["A1", "A3"])

    def tried(top_, rest=([None],), more=()):
        layout = _show_layout(client, show)
        units = [{"letter": "A", "shelves": [top_, *rest]}, *more]
        return _put_show(client, h, show, units, layout["version"])

    # The product a winner picked cannot change, nor be taken off.
    r = tried([blu, {"skuId": p["BLU"]}, None, None])
    assert r.status_code == 409 and "A1" in r.get_json()["error"]
    r = tried([None, {"skuId": p["BLU"]}, None, None])
    assert r.status_code == 409 and "A1" in r.get_json()["error"]
    # Numbers cannot shift: a spot added on the top shelf would make A5 another spot.
    r = tried([red, {"skuId": p["BLU"]}, None, None, None])
    assert r.status_code == 409 and "A5" in r.get_json()["error"]
    # Allowed: an empty spot a winner typed gets its product (a layout finished late), a spot
    # no winner typed changes, counts change, spots and units are added at the end.
    r = tried(
        [{"skuId": p["RED"], "quantity": 0}, {"skuId": p["RED"]}, blu, None],
        rest=([None, None],),
        more=[{"letter": "B", "shelves": [[None]]}],
    )
    assert r.status_code == 200, r.get_json()
    # A spot that is there cannot be taken away, even an empty one at the end.
    r = tried([red, {"skuId": p["RED"]}, blu, None], rest=([None],))
    assert r.status_code == 409 and "A6" in r.get_json()["error"]
    assert _grid(_show_layout(client, show))["A"] == [
        [("A1", "RED", 0), ("A2", "RED", None), ("A3", "BLU", None), ("A4", None, None)],
        [("A5", None, None), ("A6", None, None)],
    ]
    # The old text box is held to the same rule.
    text = [{"spot": "A1", "code": "BLU"}]
    r = client.post(f"/api/shows/{show}/shelves", json={"shelves": text}, headers=h)
    assert r.status_code == 409


def test_the_rule_for_a_show_with_wins():
    old = {"A1": (0, 5), "A2": (0, None), "A3": (0, 6), "A4": (1, None)}
    same = dict(old)
    assert shelf_layouts.locked_changes(old, same, {"A1", "A2"}) is None
    # A typed spot with a product keeps it; an untyped one may change.
    assert "A1" in shelf_layouts.locked_changes(old, {**old, "A1": (0, 6)}, {"A1"})
    assert shelf_layouts.locked_changes(old, {**old, "A3": (0, 5)}, {"A1"}) is None
    # A typed empty spot may get a product.
    assert shelf_layouts.locked_changes(old, {**old, "A2": (0, 7)}, {"A2"}) is None
    # When it cannot be told who typed what, no spot's product changes.
    assert "A3" in shelf_layouts.locked_changes(old, {**old, "A3": (0, 5)}, None)
    assert shelf_layouts.locked_changes(old, {**old, "A2": (0, 7)}, None) is None
    # A spot never moves to another shelf nor goes away; new ones may come.
    assert "A4" in shelf_layouts.locked_changes(old, {**old, "A4": (0, None)}, set())
    gone = {k: v for k, v in old.items() if k != "A4"}
    assert "A4" in shelf_layouts.locked_changes(old, gone, set())
    assert shelf_layouts.locked_changes(old, {**old, "A5": (1, 9), "B1": (0, None)}, set()) is None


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

    def lay(n):
        units = [
            {"letter": x, "shelves": [[{"skuId": skus[(i + j) % len(skus)]} for j in range(6)]]}
            for i, x in enumerate("ABCDEFGHIJKL"[:n])
        ]
        for url, put in [
            ("/api/shelves", lambda v: _put_shop(client, h, units, v)),
            (
                f"/api/shows/{world['show']}/shelves",
                lambda v: _put_show(client, h, world["show"], units, v),
            ),
        ]:
            version = client.get(url).get_json()["layout"]["version"]
            assert put(version).status_code == 200

    lay(1)
    few = [
        measure(client, count_statements, u)
        for u in ("/api/shelves", f"/api/shows/{world['show']}/shelves")
    ]
    lay(12)
    many = [
        measure(client, count_statements, u)
        for u in ("/api/shelves", f"/api/shows/{world['show']}/shelves")
    ]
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
    show = world["show"]
    top = [{"skuId": p["RED"]}, {"skuId": p["BLU"]}, None]
    assert _put_show(client, h, show, [{"letter": "A", "shelves": [top]}], 0).status_code == 200
    url = f"/api/shows/{show}/shelves"

    def wins(first, n):
        lines = []
        for i in range(first, first + n):
            lines += [(2 * i, *won(f"buyer{i}", 10 + i)), (2 * i + 1, f"buyer{i}", f"A{1 + i % 3}")]
        say_at(app, show, lines)
        run(app, show)

    wins(0, 1)
    few = measure(client, count_statements, url)
    wins(1, 8)
    assert client.get(url).get_json()["typedSpots"] == ["A1", "A2", "A3"]
    many = measure(client, count_statements, url)
    assert many == few, (few, many)


def test_copy_sources_cost_the_same_for_many_shows(
    app,
    client,
    world,
    sign_in,
    count_statements,  # noqa: F811
):
    h = sign_in(world["org"], "manager")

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
            units = [{"letter": "A", "shelves": [[None]]}]
            if i % 2:  # half of them typed in the old box: letters come from their spots
                text = [{"spot": "B2", "code": "RED"}]
                r = client.post(f"/api/shows/{sid}/shelves", json={"shelves": text}, headers=h)
                assert r.status_code == 200, r.get_json()
            else:
                assert _put_show(client, h, sid, units, 0).status_code == 200

    shows(2)
    few = measure(client, count_statements, "/api/shelves/sources")
    shows(6)
    many = measure(client, count_statements, "/api/shelves/sources")
    assert many == few, (few, many)
    got = client.get("/api/shelves/sources").get_json()["sources"]
    assert {tuple(s["letters"]) for s in got[1:]} == {("A",), ("B",)}
