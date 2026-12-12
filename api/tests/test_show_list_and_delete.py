"""The owner deletes a show; the Shows list keeps empty shows out of the way; the Messages tab
marks the lines where a winner picked a product.

Every buyer name here is made up. RED starts with 3 on the shelf (the `world` fixture)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update

from app.db import db
from app.models import AuditLog, ChatMessage, DeletedRecording, Sale, Show, WhatnotShow
from app.services import activity, recordings
from app.services.whatnot import sync
from tests import test_whatnot_orders as wo
from tests.test_pick_chat import won
from tests.test_pipeline import _owner, run
from tests.test_sale_chat import say_at
from tests.test_shelves import _lay, _layout

shop = wo.shop


def _old(app, show_id, hours=13):
    """The show started `hours` ago and chat (if any) stopped then."""
    with app.app_context():
        then = datetime.now(UTC) - timedelta(hours=hours)
        db.session.execute(
            update(Show).where(Show.id == show_id).values(started_at=then, updated_at=then)
        )
        db.session.commit()


def _shows(app):
    with app.app_context():
        return db.session.scalar(select(func.count()).select_from(Show)) or 0


# ---------- deleting a show ----------


def test_an_empty_show_is_deleted_outright_and_a_late_upload_of_it_is_ignored(app, world):
    _old(app, world["show"])
    with app.app_context():
        show = db.session.get(Show, world["show"])
        got = recordings.preview(show)
        db.session.rollback()
    assert got["empty"] is True and got["blockers"] == []
    with app.app_context():
        out = recordings.delete_laptop_data(world["org"], world["show"], user=_owner(world["org"]))
        db.session.commit()
    assert out["showId"] is None and out["made"] is False
    assert _shows(app) == 0
    with app.app_context():
        key = db.session.scalar(select(DeletedRecording.show_key))
        assert recordings.was_deleted(world["org"], key)
        line = db.session.scalar(select(AuditLog).where(AuditLog.action == "show.deleted"))
        words = activity.describe(line.action, line.details)
        assert words.startswith("Deleted the ") and words.endswith(
            "show, which had no chat, sales or orders"
        )


def test_a_show_with_only_whatnots_sales_stays(app, world):
    """No chat, but a sale with no line (one Whatnot's order made): deleting would lose it."""
    with app.app_context():
        db.session.add(
            Sale(
                organization_id=world["org"],
                show_id=world["show"],
                buyer_username="lani808",
                item_text="Red bundle",
                price_cents=2500,
                quantity=1,
                external_order_id="WN-1",
            )
        )
        db.session.commit()
        show = db.session.get(Show, world["show"])
        got = recordings.preview(show)
        db.session.rollback()
    assert got["empty"] is False
    assert got["blockers"] == [recordings.ONLY_WHATNOT]
    with app.app_context():
        with pytest.raises(recordings.RecordingError, match="came from Whatnot's orders"):
            recordings.delete_laptop_data(world["org"], world["show"], user=_owner(world["org"]))
        db.session.rollback()
    assert _shows(app) == 1


def test_the_owner_deletes_an_empty_show_through_the_page_and_others_may_not(
    app, client, world, sign_in
):
    _old(app, world["show"])
    url = f"/api/shows/{world['show']}/laptop-data"
    h = sign_in(world["org"], role="manager", email="m@x.test")
    assert client.delete(url, json={"confirm": "delete"}, headers=h).status_code == 403
    client.post("/api/auth/logout", headers=h)
    h = sign_in(world["org"], role="owner")
    assert client.get(url).get_json()["empty"] is True
    r = client.delete(url, json={"confirm": "delete"}, headers=h)
    assert r.status_code == 200 and r.get_json()["showId"] is None
    assert client.get(f"/api/shows/{world['show']}").status_code == 404


def test_a_deleted_empty_made_show_is_not_made_again_until_whatnot_has_an_order(app, shop):
    now, fake = shop["now"], shop["fake"]
    live = fake.add_show(title="Nobody came", status="live", start=now - timedelta(minutes=40))[
        "id"
    ]
    wo.read(app, shop)
    with app.app_context():
        ws = db.session.scalar(select(WhatnotShow).where(WhatnotShow.whatnot_id == live))
        made = sync.ensure_recording(ws)
        assert made is not None and made.whatnot_link == "made"
        db.session.commit()
        made_id = made.id
    with app.app_context():
        out = recordings.delete_laptop_data(shop["org"], made_id, user=_owner(shop["org"]))
        db.session.commit()
    assert out["made"] is True
    with app.app_context():
        ws = db.session.scalar(select(WhatnotShow).where(WhatnotShow.whatnot_id == live))
        assert sync.ensure_recording(ws) is None
        db.session.rollback()
    # An order turns up: it needs a show to live on, so the show is made again.
    fake.add_order(
        show_id=live,
        buyer="lani808",
        items=[{"title": "Red bundle", "price_cents": 2500}],
        created=now - timedelta(minutes=5),
    )
    wo.read(app, shop)
    with app.app_context():
        ws = db.session.scalar(select(WhatnotShow).where(WhatnotShow.whatnot_id == live))
        again = sync.ensure_recording(ws)
        assert again is not None and again.whatnot_link == "made"
        db.session.rollback()


# ---------- the Shows list ----------


def test_the_list_says_which_shows_are_empty(app, client, world, sign_in):
    sign_in(world["org"], role="viewer")
    with app.app_context():
        then = datetime.now(UTC) - timedelta(days=1)
        for key, started in (("empty-old", then), ("empty-new", datetime.now(UTC))):
            db.session.add(
                Show(
                    organization_id=world["org"],
                    show_key=key,
                    started_at=started,
                    show_date=started.date(),
                )
            )
        db.session.commit()
    _old(app, world["show"], hours=30)
    world["say"](app, [("lani808", "hi")])
    shows = {s["key"]: s for s in client.get("/api/shows").get_json()["shows"]}
    assert shows["empty-old"]["empty"] is True
    assert shows["empty-old"]["saleCount"] == 0
    # Just started: its first lines may still be on their way.
    assert shows["empty-new"]["empty"] is False
    chatted = next(s for k, s in shows.items() if k not in ("empty-old", "empty-new"))
    assert chatted["empty"] is False and chatted["messageCount"] == 1


# ---------- the Messages tab marks a winner's pick ----------


def test_the_lines_where_a_winner_picked_a_product_are_marked(app, client, world, sign_in):
    _layout(world, app)
    sign_in(world["org"], "viewer")
    show = world["show"]
    say_at(
        app,
        show,
        [
            (0, *won("lani808", 11)),
            (1, "lani808", "b4 please"),
            (2, *won("kat.c", 12)),
            (3, "kat.c", "A2 or B4"),  # two spots: not one product
            (4, "4x4_deals", "B4"),  # not a winner
            (5, *won("jess88", 13)),
            (6, "jess88", "C9"),  # a spot with nothing on it
        ],
    )
    run(app, show)
    url = f"/api/shows/{show}/messages/picks"
    assert client.get(url).get_json() == {"messageIds": []}  # no shelves yet
    _lay(app, show, [("B4", "BLU-1"), ("A2", "RED")])
    with app.app_context():
        pick = db.session.scalar(select(ChatMessage.id).where(ChatMessage.body == "b4 please"))
    assert client.get(url).get_json() == {"messageIds": [pick]}
    assert client.get(f"/api/shows/{show + 999}/messages/picks").status_code == 404
