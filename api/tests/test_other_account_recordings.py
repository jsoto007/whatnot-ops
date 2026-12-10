"""A recording of a show on another Whatnot account than the one Sales Ops reads.

The recording's own page address names the show it is a recording of. When that show is not
one the connected account lists, the clock must not tie the recording to some other show of
the connected account (a seconds-long pop-up show that happened to be live), and the screens
say so in words. Handles and ids here are made up.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.db import db
from app.models import Show, WhatnotConnection, WhatnotShow
from app.services import pipeline
from app.services.whatnot import client_for, connection, sync

OTHER = str(uuid.uuid4())  # a show of another account: not in the connected account's list


@pytest.fixture
def shop(app, world, fake_whatnot):
    now = datetime.now(UTC)
    popup = fake_whatnot.add_show(
        title="Giveaway pop-up", status="live", start=now - timedelta(hours=1)
    )
    with app.app_context():
        db.session.add(
            WhatnotConnection(
                organization_id=world["org"],
                seller_id="1234567",
                username="connected_made_up",
                connected_at=now - timedelta(days=1),
            )
        )
        show = db.session.get(Show, world["show"])
        show.started_at = now - timedelta(hours=1)
        show.source_url = f"https://www.whatnot.com/live/{OTHER}"
        db.session.commit()
    return {**world, "fake": fake_whatnot, "popup": popup["id"], "now": now}


def read_shows(app, shop, *, at=None):
    with app.app_context():
        sync.sync_shows(shop["org"], client_for(shop["org"]))
        state = connection.sync_state(shop["org"], "shows")
        state.last_ok_at = at or datetime.now(UTC)
        db.session.commit()


def link(app, shop):
    with app.app_context():
        s = db.session.get(Show, shop["show"])
        return s.whatnot_show_id, s.whatnot_link


def test_a_recording_of_an_unlisted_show_is_not_tied_by_the_clock(app, shop):
    read_shows(app, shop)
    assert link(app, shop) == (None, None)


def test_an_earlier_clock_tie_is_undone_without_touching_updated_at(app, shop):
    with app.app_context():
        ws = db.session.scalar(select(WhatnotShow).where(WhatnotShow.whatnot_id == "x"))
        assert ws is None
    read_shows(app, shop)  # the pop-up is stored
    with app.app_context():
        pop = db.session.scalar(select(WhatnotShow))
        show = db.session.get(Show, shop["show"])
        before = show.updated_at
        sync.tie(show, pop.id, "auto")
        db.session.commit()
    with app.app_context():
        sync.link_recordings(shop["org"])
        db.session.commit()
    assert link(app, shop) == (None, None)
    with app.app_context():
        assert db.session.get(Show, shop["show"]).updated_at == before


def test_a_persons_link_is_never_changed(app, shop):
    read_shows(app, shop)
    with app.app_context():
        pop = db.session.scalar(select(WhatnotShow))
        sync.tie(db.session.get(Show, shop["show"]), pop.id, "manual")
        db.session.commit()
    read_shows(app, shop)
    assert link(app, shop)[1] == "manual"
    with app.app_context():
        assert sync.other_accounts(shop["org"]) == []  # a person's choice is not second-guessed


def test_a_recording_naming_a_listed_show_is_tied_to_it(app, shop):
    shop["fake"].add_show(
        title="Own show", status="live", start=shop["now"] - timedelta(hours=1), show_id=OTHER
    )
    read_shows(app, shop)
    with app.app_context():
        ws = db.session.scalar(select(WhatnotShow).where(WhatnotShow.whatnot_id == OTHER))
        assert db.session.get(Show, shop["show"]).whatnot_show_id == ws.id
        assert sync.other_accounts(shop["org"]) == []


def test_it_is_flagged_only_once_the_show_list_was_read_after_the_grace(app, client, shop, sign_in):
    sign_in(shop["org"])
    started = shop["now"] - timedelta(hours=1)
    read_shows(app, shop, at=started + timedelta(minutes=3))  # too soon: may only be unlisted
    assert client.get(f"/api/shows/{shop['show']}").get_json()["otherAccount"] is None
    assert client.get("/api/whatnot").get_json()["otherAccountRecordings"] == 0
    read_shows(app, shop, at=started + sync.OTHER_ACCOUNT_GRACE + timedelta(minutes=1))
    assert client.get(f"/api/shows/{shop['show']}").get_json()["otherAccount"] == {
        "username": "connected_made_up"
    }
    assert client.get("/api/whatnot").get_json()["otherAccountRecordings"] == 1


def test_a_recording_with_no_address_is_tied_by_the_clock_as_before(app, shop):
    with app.app_context():
        db.session.get(Show, shop["show"]).source_url = None
        db.session.commit()
    read_shows(app, shop)
    assert link(app, shop)[1] == "auto"


def _clock_tie_to_popup(app, shop):
    read_shows(app, shop)  # the pop-up is stored
    with app.app_context():
        pop = db.session.scalar(select(WhatnotShow))
        sync.tie(db.session.get(Show, shop["show"]), pop.id, "auto")
        db.session.commit()
        return pop.id


def test_a_clock_tie_holding_a_sale_from_a_whatnot_order_is_kept(app, shop):
    # Untied, the paid sale would stay on this recording while the pop-up's own made show
    # took its buyer's giveaways: one buyer in two boxes. Kept, a person decides.
    pop = _clock_tie_to_popup(app, shop)
    with app.app_context():
        show = db.session.get(Show, shop["show"])
        pipeline._lock_buyer(show.organization_id, "made_up_olu")
        pipeline.create_sale_from_order(
            show,
            buyer="made_up_olu",
            item_text="$5 MYSTERY #3",
            quantity=1,
            price_cents=500,
            external_order_id="9000000001",
            ordered_at=shop["now"] - timedelta(minutes=30),
            settled=True,
        )
        sync.link_recordings(shop["org"])
        db.session.commit()
    assert link(app, shop) == (pop, "auto")
    with app.app_context():  # still said in words on the show page
        assert [r.id for r in sync.other_accounts(shop["org"])] == [shop["show"]]
