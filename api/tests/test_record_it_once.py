"""Review's "Record it" never sells a win twice (2026-12-04).

A win line the parser held back ("is this a separate sale?": a second laptop's copy, the
host typing it, a viewer-shaped line) is recorded by a person's "Record it"
(`pipeline.resolve(item, "confirm_sale")` → `record_sale_from_event`). That only refused a
line that already had a sale of its own. Where Whatnot's orders are applied as they arrive,
the win the line is about may already be a sale here, tied to Whatnot's order for it: then
"Record it" made a SECOND sale of the same win and held its stock again.

Whatnot's next apply closes such a question by itself (`whatnot/orders._answer_duplicates`,
tests/test_duplicates_answered.py), but a line held back AFTER the last apply stays open
until the next one (on air, the next order), and a viewer-shaped line ("low confidence") is
never closed that way. So, where Whatnot decides (`whatnot_orders.decides`), "Record it" is
refused once every paid order of the buyer that could be this win has its sale here, naming
the sale (`whatnot_orders.recorded_already`, the same rule as the answer). A real second win
loses nothing: its own order records it when it arrives. The line is never handed to an
order's sale instead (`claim_order_sale`): a held-back line is mostly a copy of a win that
already has its line, so it would land on another win.

Left as it was: Compare only, a line no order could be, an order not applied yet, and a
show where an order with no buyer, or one of the buyer's the app cannot read, may be this
very win.

Every buyer and order here is made up; Whatnot is the in-memory fake.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text

from app.db import db
from app.models import AuditLog, ReviewItem, ReviewStatus, Sale, Show
from app.services import pipeline, supervisor
from app.services.whatnot import orders as whatnot_orders
from tests import test_whatnot_orders as wo
from tests.test_duplicates_answered import BUYER, TITLE, line, second_laptop
from tests.test_order_slips import signed_in
from tests.test_pipeline import _owner, level, run
from tests.test_player_wins import _add
from tests.test_whatnot_decides import followed
from tests.test_whatnot_orders import apply, order, read, sale_rows, win
from tests.test_whatnot_reads import nameless_order

shop = wo.shop  # a connected shop; its show is matched to Whatnot by the first read


def question(app):
    """The one open "is this a separate sale?" question's id."""
    with app.app_context():
        return db.session.scalars(
            select(ReviewItem.id).where(
                ReviewItem.reason == "possible_duplicate",
                ReviewItem.status == ReviewStatus.open,
            )
        ).one()


def is_open(app, item_id):
    with app.app_context():
        return db.session.get(ReviewItem, item_id).status is ReviewStatus.open


def hold_back_the_copy(app, shop, b):
    """Laptop B's copy of the win arrives and is held back; returns its question."""
    _add(app, b, 1, line(), at=datetime.now(UTC) + timedelta(seconds=2))
    run(app, b)
    return question(app)


def copy_after_the_order(app, shop, *, auto=True, also=None, **kw):
    """Laptop A records the win; Whatnot's order for it is read and applied (tied to A's sale);
    THEN laptop B's copy arrives and is held back, after the apply that would answer it.
    `also(shop)` adds other orders before that read. Returns (question, A's sale id)."""
    if auto:
        followed(app, shop)
    else:
        read(app, shop)
    b = second_laptop(app, shop)
    shop["say"](app, [win(BUYER, TITLE)])
    run(app, shop["show"])
    o = order(shop, BUYER, TITLE, **kw)
    if also is not None:
        also(shop)
    read(app, shop)
    apply(app, shop)
    with app.app_context():
        sale = db.session.scalars(select(Sale).where(Sale.buyer_username == BUYER)).one()
        assert (sale.status.value, sale.external_order_id) == ("paid", o["id"])
        # The guard can only ever speak where Whatnot decides for the LINE's show.
        assert whatnot_orders.decides(db.session.get(Show, b)) is auto
        sale_id = sale.id
    return hold_back_the_copy(app, shop, b), sale_id


def copy_before_the_order(app, shop, *, auto=True):
    """Laptop A records the win and laptop B's copy is held back; no order read yet."""
    if auto:
        followed(app, shop)
    else:
        read(app, shop)
    b = second_laptop(app, shop)
    shop["say"](app, [win(BUYER, TITLE)])
    run(app, shop["show"])
    item = hold_back_the_copy(app, shop, b)
    assert len(sale_rows(app)) == 1
    return item


def record_it(app, shop, item_id):
    """A person presses "Record it". (status, the error's words), or None when recorded."""
    with app.app_context():
        item = db.session.get(ReviewItem, item_id)
        try:
            pipeline.resolve(item, "confirm_sale", {}, user=_owner(shop["org"]))
        except pipeline.ReviewError as e:
            db.session.rollback()
            return e.status, str(e)
        db.session.commit()
        return None


def refused(got, sale_id):
    """Refused because Whatnot's order has the win, never for any other reason."""
    assert got is not None, "it was recorded"
    status, words = got
    assert status == 409 and "Whatnot's order" in words and f"sale #{sale_id}" in words, words


# ---------- refused: Whatnot's order already recorded the win ----------


def test_record_it_on_a_second_laptops_copy_of_a_win_whatnot_recorded_is_refused(app, shop):
    item, sale_id = copy_after_the_order(app, shop)
    stock = level(app, shop["red"])
    refused(record_it(app, shop, item), sale_id)
    # Nothing changed: one sale, no unit held again, the question still open for "Ignore".
    assert len(sale_rows(app)) == 1
    assert level(app, shop["red"]) == stock
    assert is_open(app, item)


def test_the_review_page_says_why_in_the_shops_words(app, client, shop):
    item, sale_id = copy_after_the_order(app, shop)
    h = signed_in(app, client, shop["org"])
    r = client.post(f"/api/review/{item}/resolve", json={"action": "confirm_sale"}, headers=h)
    assert r.status_code == 409
    error = r.get_json()["error"]
    assert f"sale #{sale_id}" in error
    for code in ("possible_duplicate", "confirm_sale", "auto", "external_order"):
        assert code not in error
    assert len(sale_rows(app)) == 1 and is_open(app, item)


def test_the_ai_cannot_record_it_either(app, shop):
    """The AI's "this is a sale" reaches the same function; refused, it leaves the item open
    and writes nothing (its caller swallows the error without a rollback)."""
    item, _ = copy_after_the_order(app, shop)
    stock = level(app, shop["red"])
    with app.app_context():
        got = supervisor._apply_classify_sale(db.session.get(ReviewItem, item))
        db.session.commit()
    assert got is None
    assert len(sale_rows(app)) == 1 and level(app, shop["red"]) == stock
    assert is_open(app, item)


def test_a_person_applying_the_ais_record_suggestion_is_told_why_and_nothing_is_logged(
    app, client, shop
):
    """The AI suggested "this is a sale"; a person presses Apply on it. A refusal reaches the
    person (it used to be swallowed: a 200, the item still open, and an activity line for a
    decision nobody made). The AI's own auto-apply still leaves the item quietly open."""
    item, sale_id = copy_after_the_order(app, shop)
    with app.app_context():
        row = db.session.get(ReviewItem, item)
        row.proposal = {"action": "classify_sale", "confidence": 0.9, "summary": "a sale"}
        row.source = "ai"
        db.session.commit()
    h = signed_in(app, client, shop["org"])
    r = client.post(f"/api/review/{item}/resolve", json={"action": "apply_proposal"}, headers=h)
    assert r.status_code == 409 and f"sale #{sale_id}" in r.get_json()["error"]
    assert len(sale_rows(app)) == 1 and is_open(app, item)
    with app.app_context():
        row = db.session.get(ReviewItem, item)
        assert (row.resolved_at, row.resolved_by_id) == (None, None)
        assert not db.session.scalars(
            select(AuditLog).where(
                AuditLog.target_type == "review", AuditLog.target_id == str(item)
            )
        ).all()


def test_a_discounted_order_still_names_the_win(app, shop):
    """The line read $25.00; the buyer used $1.25 off, so the order states $23.75. Its
    discount explains the gap: the same win, refused."""
    item, sale_id = copy_after_the_order(app, shop, discount_cents=125)
    refused(record_it(app, shop, item), sale_id)
    assert len(sale_rows(app)) == 1


def test_a_held_back_line_about_a_sale_whatnots_order_made_is_refused_and_moves_nothing(app, shop):
    """Nobody recorded the win; Whatnot's order made its sale. A line about it held back
    (the winner's name arrived as the sender: "low confidence", which Whatnot's answer to
    duplicates never closes) is refused, naming that sale. It is not handed to the sale
    either: the sale keeps Whatnot's own time and price, which later matching reads."""
    followed(app, shop)
    o = order(shop, BUYER, TITLE)
    read(app, shop)
    apply(app, shop)
    stock = level(app, shop["red"])
    shop["say"](app, [("", f"Auction #1: {TITLE}"), (BUYER, "won the auction!")])
    run(app, shop["show"])
    with app.app_context():
        item = db.session.scalars(
            select(ReviewItem.id).where(
                ReviewItem.reason == "low_confidence", ReviewItem.status == ReviewStatus.open
            )
        ).one()
        sale_id = db.session.scalar(select(Sale.id))
    refused(record_it(app, shop, item), sale_id)
    with app.app_context():
        (sale,) = db.session.scalars(select(Sale)).all()
        assert (sale.external_order_id, sale.event_id) == (o["id"], None)
    assert level(app, shop["red"]) == stock
    assert is_open(app, item)


def test_while_the_show_is_being_read_record_it_asks_to_try_again(app, shop):
    """Whatnot's apply ties orders to sales under the show's parse lock. A click while one is
    in flight must not check a state it is about to change: it is refused, nothing written.
    The apply that was in flight then answers the question itself."""
    item = copy_before_the_order(app, shop)
    o = order(shop, BUYER, TITLE)
    read(app, shop)  # stored; the apply below stands for one in flight
    with app.app_context():
        b = db.session.get(ReviewItem, item).show_id
        busy = db.engine.connect()
        tx = busy.begin()
        busy.execute(
            text("SELECT pg_advisory_xact_lock(:cls, :show)"),
            {"cls": pipeline.PARSE_LOCK, "show": b},
        )
        try:
            status, words = record_it(app, shop, item)
        finally:
            tx.rollback()
            busy.close()
    assert status == 409 and "Try again" in words
    assert len(sale_rows(app)) == 1 and is_open(app, item)
    assert apply(app, shop).get("duplicates_answered") == 1
    assert sale_rows(app)[0][4] == o["id"] and len(sale_rows(app)) == 1
    assert not is_open(app, item)


# ---------- still recorded: nothing says the win is a sale here ----------


def test_an_order_read_but_not_applied_yet_leaves_record_it_alone(app, shop):
    """The order is stored, not tied to any sale yet: the line may be its only sale."""
    item = copy_before_the_order(app, shop)
    order(shop, BUYER, TITLE)
    read(app, shop)  # no apply
    assert record_it(app, shop, item) is None
    assert len(sale_rows(app)) == 2


def test_an_order_for_another_price_is_another_win(app, shop):
    item = copy_before_the_order(app, shop)
    order(shop, BUYER, TITLE, 2000)  # $20.00, no discount: not the $25.00 win
    read(app, shop)
    apply(app, shop)  # the $20.00 order is recorded as a sale of its own
    before = len(sale_rows(app))
    assert record_it(app, shop, item) is None
    assert len(sale_rows(app)) == before + 1


def test_one_of_two_matching_orders_without_its_sale_leaves_record_it_alone(app, shop):
    """Two paid orders could be this win; only one has its sale. The other may be exactly
    the win this line is the only trace of."""
    item, _ = copy_after_the_order(app, shop)
    order(shop, BUYER, TITLE, created=datetime.now(UTC) - timedelta(seconds=5))
    read(app, shop)  # stored, not applied: no sale of its own yet
    assert record_it(app, shop, item) is None
    assert len(sale_rows(app)) == 2


def test_an_order_with_no_buyer_may_be_this_win_so_record_it_stays(app, shop):
    """A paid order Whatnot names no buyer for is never made a sale; it may be this win. A
    refusal would leave a real win with no way to be recorded."""

    def others(shop):
        nameless_order(shop, "Green bundle", 700)
        for i in range(5):  # one order in seven with no buyer: a closed account
            order(shop, f"buyer_{i}_made_up", f"Lot {i}")

    item, _ = copy_after_the_order(app, shop, also=others)
    before = len(sale_rows(app))
    assert record_it(app, shop, item) is None
    assert len(sale_rows(app)) == before + 1


def test_an_order_the_app_cannot_read_may_be_this_win_so_record_it_stays(app, shop):
    """The buyer's other order is in a state the app does not know: every apply leaves it
    out, so if it is this win, only this line can record it."""

    def unreadable(shop):
        order(shop, BUYER, TITLE, status="on_hold_made_up")

    item, _ = copy_after_the_order(app, shop, also=unreadable)
    before = len(sale_rows(app))
    assert record_it(app, shop, item) is None
    assert len(sale_rows(app)) == before + 1


def test_whatnots_answer_also_waits_for_an_order_the_app_cannot_read(app, shop):
    """The answer that closes the question by itself follows the same rule as the refusal:
    while the buyer has an order the app cannot read, a person decides."""
    item = copy_before_the_order(app, shop)
    order(shop, BUYER, TITLE)
    order(shop, BUYER, TITLE, status="on_hold_made_up")
    read(app, shop)
    assert "duplicates_answered" not in apply(app, shop)
    assert is_open(app, item)


def test_compare_only_leaves_the_decision_to_the_person(app, shop):
    """Nothing applies the next order in Compare only, so a real second win would be left
    unrecorded by a refusal: the person's "Record it" stands, as before (an owner's call)."""
    item, _ = copy_after_the_order(app, shop, auto=False)  # a person's Apply tied the order
    assert record_it(app, shop, item) is None
    assert len(sale_rows(app)) == 2
