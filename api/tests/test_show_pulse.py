"""`GET /api/shows/<id>/pulse`: the show page's cheap "did anything change?" read."""

from datetime import UTC, datetime, timedelta

from app.db import db
from app.models import (
    Organization,
    ReviewItem,
    ReviewStatus,
    Sale,
    SaleStatus,
    Show,
    WhatnotShow,
)


def pulse(client, show_id):
    return client.get(f"/api/shows/{show_id}/pulse")


def add_sale(app, world, buyer="pat_demo", status=SaleStatus.detected):
    with app.app_context():
        s = Sale(
            organization_id=world["org"],
            show_id=world["show"],
            buyer_username=buyer,
            item_text="Lot #1",
            quantity=1,
            price_cents=2500,
            status=status,
        )
        db.session.add(s)
        db.session.commit()
        return s.id


def set_chat_at(app, world, ago):
    with app.app_context():
        db.session.get(Show, world["show"]).updated_at = datetime.now(UTC) - ago
        db.session.commit()


def test_other_shop_and_signed_out_cannot_read_it(app, world, client, sign_in):
    assert pulse(client, world["show"]).status_code == 401
    with app.app_context():
        other = Organization(name="Other", slug="other")
        db.session.add(other)
        db.session.commit()
        other_id = other.id
    sign_in(other_id)
    assert pulse(client, world["show"]).status_code == 404
    assert pulse(client, 999999).status_code == 404


def test_mark_moves_with_the_winnings_and_only_then(app, world, client, sign_in):
    sign_in(world["org"])
    first = pulse(client, world["show"]).get_json()["mark"]
    assert pulse(client, world["show"]).get_json()["mark"] == first  # nothing changed

    sale_id = add_sale(app, world)
    second = pulse(client, world["show"]).get_json()["mark"]
    assert second != first
    assert pulse(client, world["show"]).get_json()["mark"] == second

    with app.app_context():
        s = db.session.get(Sale, sale_id)
        s.status = SaleStatus.paid
        db.session.commit()
    third = pulse(client, world["show"]).get_json()["mark"]
    assert third not in (first, second)

    with app.app_context():
        db.session.delete(db.session.get(Sale, sale_id))
        db.session.commit()
    assert pulse(client, world["show"]).get_json()["mark"] == first  # back to no sales


def test_mark_moves_when_chat_is_parsed_into_a_win(app, world, client, sign_in):
    from tests.test_pipeline import run

    sign_in(world["org"])
    before = pulse(client, world["show"]).get_json()["mark"]
    world["say"](app, [("", "buyer1 won the auction for Red bundle for $25.00", "player")])
    run(app, world["show"])
    after = pulse(client, world["show"]).get_json()["mark"]
    assert after != before


def test_another_shows_sales_do_not_move_the_mark(app, world, client, sign_in):
    sign_in(world["org"])
    with app.app_context():
        base = db.session.get(Show, world["show"])
        other = Show(
            organization_id=base.organization_id,
            show_key="other-show",
            started_at=base.started_at - timedelta(days=3),
            show_date=base.show_date - timedelta(days=3),
        )
        db.session.add(other)
        db.session.commit()
        other_id = other.id
    before = pulse(client, world["show"]).get_json()["mark"]
    with app.app_context():
        db.session.add(
            Sale(
                organization_id=world["org"],
                show_id=other_id,
                buyer_username="sam_demo",
                item_text="Lot #2",
                quantity=1,
                price_cents=1000,
                status=SaleStatus.paid,
            )
        )
        db.session.commit()
    assert pulse(client, world["show"]).get_json()["mark"] == before


def test_live_follows_chat_for_a_laptop_recording(app, world, client, sign_in):
    sign_in(world["org"])
    set_chat_at(app, world, timedelta(minutes=2))
    assert pulse(client, world["show"]).get_json()["live"] is True
    set_chat_at(app, world, timedelta(minutes=30))
    assert pulse(client, world["show"]).get_json()["live"] is False


def test_live_follows_whatnot_when_the_show_is_on_air(app, world, client, sign_in):
    sign_in(world["org"])
    with app.app_context():
        ws = WhatnotShow(
            organization_id=world["org"],
            whatnot_id="ws-pulse",
            status="live",
            started_at=datetime.now(UTC) - timedelta(minutes=40),
        )
        db.session.add(ws)
        db.session.flush()
        db.session.get(Show, world["show"]).whatnot_show_id = ws.id
        db.session.commit()
        ws_id = ws.id
    set_chat_at(app, world, timedelta(hours=2))  # no chat for a while (set after linking)
    assert pulse(client, world["show"]).get_json()["live"] is True
    with app.app_context():  # Whatnot's own end: no longer on air
        ws = db.session.get(WhatnotShow, ws_id)
        ws.status = "ended"
        ws.ended_at = datetime.now(UTC) - timedelta(minutes=5)
        db.session.commit()
    assert pulse(client, world["show"]).get_json()["live"] is False


def test_pulse_writes_nothing(app, world, client, sign_in):
    sign_in(world["org"])
    add_sale(app, world)
    set_chat_at(app, world, timedelta(minutes=3))
    with app.app_context():
        stamp = db.session.get(Show, world["show"]).updated_at
    for _ in range(3):
        assert pulse(client, world["show"]).status_code == 200
    with app.app_context():
        assert db.session.get(Show, world["show"]).updated_at == stamp


def test_polling_is_not_rate_limited(app, world, client, sign_in):
    sign_in(world["org"])
    for _ in range(150):  # more than a 4 s poll makes in 10 minutes from several tabs
        assert pulse(client, world["show"]).status_code == 200


def test_mark_moves_when_a_question_is_reopened(app, world, client, sign_in):
    # A reopened question keeps its id and its old resolved_at; the open count still moves.
    sign_in(world["org"])
    with app.app_context():
        item = ReviewItem(
            organization_id=world["org"],
            show_id=world["show"],
            reason="unmatched_item",
            summary="Which product?",
            status=ReviewStatus.resolved,
            resolved_at=datetime.now(UTC),
        )
        db.session.add(item)
        db.session.commit()
        item_id = item.id
    resolved = pulse(client, world["show"]).get_json()["mark"]
    with app.app_context():
        db.session.get(ReviewItem, item_id).status = ReviewStatus.open
        db.session.commit()
    assert pulse(client, world["show"]).get_json()["mark"] != resolved
