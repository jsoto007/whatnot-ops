"""Whatnot refunded a win: the ledger's ORDER_REFUND line opens a Review question that holds
the buyer's box (`services/refunds.py`). Against the in-memory fake Whatnot; buyer names are
made up. Whether Whatnot's ledger names an order by the same id the app keeps as
`Sale.external_order_id` is the one thing the fake cannot prove."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.db import db
from app.models import (
    AuditLog,
    InventoryMovement,
    Order,
    OrderStatus,
    ReviewItem,
    ReviewStatus,
    Sale,
    SaleStatus,
    Show,
    WhatnotShipment,
    WhatnotShow,
)
from app.services import order_slips, orders, pipeline, refunds
from app.services.ai.policy import may_auto_apply
from app.services.whatnot import client_for, connection, fake, results, sync
from app.services.whatnot.fake import ledger_csv
from tests import test_whatnot_orders as wo
from tests.test_label_printing import press
from tests.test_whatnot_orders import apply, order, read
from tests.test_whatnot_results import line, report
from tests.test_whatnot_shipping import parcel, read_shipments, view

shop = wo.shop


@pytest.fixture
def labels(app):
    """Label downloads answer with a real PDF and are noted; the ledger report still comes
    from the fake's own file store."""
    fetched: list[str] = []
    ledger = app.config.get("WHATNOT_FETCH")

    def fetch(url: str) -> bytes:
        if "reports.example" in url:
            return ledger(url)
        fetched.append(url)
        return fake.label_pdf(url)

    app.config["WHATNOT_FETCH"] = fetch
    yield {"fetched": fetched}
    app.config["WHATNOT_FETCH"] = ledger


def stage(app, shop, buyer="made_up_ann", price=2500):
    """A paid, named win of `buyer`: returns Whatnot's order id (the sale's external id)."""
    made = order(shop, buyer, "Red bundle", price=price)
    read(app, shop)
    apply(app, shop)
    return made["id"]


def refund(app, shop, order_id, txn="r-1", amount="-12.00"):
    return report(
        app, shop, [line("ORDER_REFUND", txn, shop["wshow"], amount, order_id=str(order_id))]
    )


def items(reason=refunds.REASON, status=None):
    q = select(ReviewItem).where(ReviewItem.reason == reason).order_by(ReviewItem.id)
    if status is not None:
        q = q.where(ReviewItem.status == status)
    return db.session.scalars(q).all()


def only_order():
    return db.session.scalar(select(Order))


# ---------- the refund opens one question ----------


def test_a_new_refund_line_opens_one_question_and_reading_it_again_opens_no_second(app, shop):
    oid = stage(app, shop)
    got = refund(app, shop, oid)
    assert got["refunds"] == {"held": 1, "late": 0}
    with app.app_context():
        (item,) = items()
        assert item.status is ReviewStatus.open and item.sale.buyer_username == "made_up_ann"
        assert "$12.00" in item.summary and "Do not pack it" in item.summary
        # Never a suggestion to apply: nothing in `proposal` is an action.
        assert "action" not in item.proposal and item.proposal["cents"] == 1200
    # The same file again, and an overlapping one, change nothing.
    refund(app, shop, oid)
    with app.app_context():
        assert len(items()) == 1


def test_a_person_answered_refund_does_not_come_back_when_the_ledger_is_read_again(
    app, client, shop, sign_in
):
    oid = stage(app, shop)
    refund(app, shop, oid)
    h = sign_in(shop["org"], "manager")
    with app.app_context():
        rid = items()[0].id
    assert (
        client.post(
            f"/api/review/{rid}/resolve", json={"action": "pack_anyway"}, headers=h
        ).status_code
        == 200
    )
    refund(app, shop, oid)  # the same line, read again
    with app.app_context():
        assert [i.status for i in items()] == [ReviewStatus.resolved]


def test_a_second_refund_while_one_is_open_adds_to_the_same_question(app, shop):
    oid = stage(app, shop)
    refund(app, shop, oid, "r-1", "-5.00")
    refund(app, shop, oid, "r-2", "-7.00")
    with app.app_context():
        (item,) = items()
        assert item.proposal["cents"] == 1200 and len(item.proposal["refunds"]) == 2
        assert "$12.00" in item.summary


def test_a_refund_of_an_order_the_app_has_no_sale_for_opens_nothing(app, shop):
    stage(app, shop)
    got = refund(app, shop, "999999")
    assert "refunds" not in got
    with app.app_context():
        assert items() == [] and items(refunds.LATE_REASON) == []


def test_a_positive_line_is_not_a_refund(app, shop):
    oid = stage(app, shop)
    refund(app, shop, oid, "r-1", "12.00")
    with app.app_context():
        assert items() == []


def test_a_refund_after_the_order_shipped_holds_nothing_and_leaves_a_note(
    app, client, shop, sign_in
):
    oid = stage(app, shop)
    with app.app_context():
        o = only_order()
        orders.advance(o, OrderStatus.picking, actor_label="Packer")
        orders.advance(o, OrderStatus.packed, actor_label="Packer")
        orders.advance(o, OrderStatus.shipped, actor_label="Packer")
        db.session.commit()
    got = refund(app, shop, oid)
    assert got["refunds"] == {"held": 0, "late": 1}
    with app.app_context():
        assert items() == []
        (note,) = items(refunds.LATE_REASON)
        assert "after its order shipped" in note.summary
        assert refunds.held_order_ids([only_order().id]) == set()
    sign_in(shop["org"], "manager")
    r = client.get(f"/api/orders/shows/{shop['show']}/board").get_json()
    assert [b["tab"] for b in r["buyers"]] == ["shipped"]


def test_an_unreadable_file_leaves_no_question_behind(app, shop):
    oid = stage(app, shop)
    with app.app_context():
        c = client_for(shop["org"])
        run = results.request(shop["org"], c)
        db.session.commit()
        shop["fake"].finish_report(run.whatnot_id, "not,the,report\n1,2,3\n")
        results.check(shop["org"], c)
        db.session.commit()
        assert items() == []
    refund(app, shop, oid)  # and a good file afterwards still opens it
    with app.app_context():
        assert len(items()) == 1


# ---------- what it holds ----------


def test_the_box_is_in_need_review_and_no_mark_ready_covers_it(app, client, shop, sign_in):
    oid = stage(app, shop)
    other = stage(app, shop, "made_up_bob")
    h = sign_in(shop["org"], "manager")
    url = f"/api/orders/shows/{shop['show']}/ready"
    # Marked ready first, then refunded: the mark does not cover a refund.
    refund(app, shop, oid)
    r = client.get(f"/api/orders/shows/{shop['show']}/board").get_json()
    found = {b["username"]: b for b in r["buyers"]}
    assert found["made_up_ann"]["tab"] == "review" and not found["made_up_ann"]["mayMarkReady"]
    assert found["made_up_bob"]["tab"] == "pack"
    assert client.post(url, json={"buyer": "made_up_ann"}, headers=h).status_code == 409
    slips = client.get(f"/api/orders/shows/{shop['show']}/order-slips?only=pack").get_json()
    assert [s["username"] for s in slips["slips"]] == ["made_up_bob"]
    assert other  # bob is untouched


def test_a_mark_made_before_the_refund_does_not_hold_against_it(app, client, shop, sign_in):
    """Even a box a manager marked ready goes back to Need review when a refund arrives."""
    oid = stage(app, shop)
    h = sign_in(shop["org"], "manager")
    with app.app_context():
        # Something that holds, marked past, then the refund on top.
        pipeline.open_review(
            shop["org"], "possible_duplicate", "made up", sale_id=db.session.scalar(select(Sale.id))
        )
        db.session.commit()
    url = f"/api/orders/shows/{shop['show']}/ready"
    assert client.post(url, json={"buyer": "made_up_ann"}, headers=h).status_code == 200
    refund(app, shop, oid)
    r = client.get(f"/api/orders/shows/{shop['show']}/board").get_json()
    assert r["buyers"][0]["tab"] == "review" and not r["buyers"][0]["mayMarkReady"]


def test_the_order_cannot_move_into_picking_while_a_refund_is_open(app, client, shop, sign_in):
    oid = stage(app, shop)
    refund(app, shop, oid)
    h = sign_in(shop["org"], "manager")
    with app.app_context():
        order_id = only_order().id
    r = client.post(f"/api/orders/{order_id}/status", json={"status": "picking"}, headers=h)
    assert r.status_code == 409 and "refunded" in r.get_json()["error"]
    assert "Review" in r.get_json()["error"] and refunds.REASON not in r.get_json()["error"]
    with app.app_context():
        assert only_order().status is OrderStatus.paid


def test_a_refund_arriving_mid_picking_stops_the_next_step_too(app, shop):
    oid = stage(app, shop)
    with app.app_context():
        orders.advance(only_order(), OrderStatus.picking, actor_label="Packer")
        db.session.commit()
    refund(app, shop, oid)
    with app.app_context():
        for step in (OrderStatus.packed,):
            with pytest.raises(orders.OrderError, match="refunded"):
                orders.advance(only_order(), step, actor_label="Packer")
        db.session.rollback()
        # Going back a step is still allowed.
        orders.advance(only_order(), OrderStatus.paid, actor_label="Packer")


def test_the_pick_list_leaves_the_refunded_win_out(app, client, shop, sign_in):
    oid = stage(app, shop)
    stage(app, shop, "made_up_bob")
    sign_in(shop["org"], "manager")
    url = f"/api/orders/shows/{shop['show']}/pick-list"
    assert client.get(url).get_json()["items"][0]["quantity"] == 2
    refund(app, shop, oid)
    assert client.get(url).get_json()["items"][0]["quantity"] == 1


def test_the_slip_is_not_packable_and_says_refunded(app, shop):
    oid = stage(app, shop)
    refund(app, shop, oid)
    with app.app_context():
        doc = order_slips.build(db.session.get(Show, shop["show"]))
        (slip,) = doc["slips"]
        assert slip["refunded"] is True and not order_slips._packable(slip)
        assert [r["refunded"] for r in slip["rows"] if r["kind"] == "sale"] == [True]
        assert order_slips.build(db.session.get(Show, shop["show"]), only="ready")["ready"] == 0


def test_a_sale_whatnot_cancelled_meanwhile_lets_the_box_go_of_its_own_accord(
    app, client, shop, sign_in
):
    oid = stage(app, shop)
    stage(app, shop, "made_up_bob")
    refund(app, shop, oid)
    with app.app_context():
        pipeline.set_sale_status(
            db.session.scalar(select(Sale).where(Sale.buyer_username == "made_up_ann")),
            SaleStatus.cancelled,
            reason="whatnot cancelled",
            actor=pipeline.Actor("whatnot", None, "Whatnot"),
        )
        db.session.commit()
        assert refunds.held_order_ids([o.id for o in db.session.scalars(select(Order))]) == set()


# ---------- labels ----------


def test_no_label_is_printed_for_a_buyer_with_an_open_refund(app, client, shop, sign_in, labels):
    ann = order(shop, "buyer_ann", "Red bundle")
    bob = order(shop, "buyer_bob", "Red bundle")
    parcel(shop, "buyer_ann", [ann], status="label_generated", tracking="94")
    parcel(shop, "buyer_bob", [bob], status="label_generated", tracking="95")
    read(app, shop)
    apply(app, shop)
    read_shipments(app, shop)
    refund(app, shop, ann["id"])
    h = sign_in(shop["org"], role="fulfillment")
    r = press(client, shop, h)
    assert r.status_code == 200 and r.headers["X-Labels-Printed"] == "1"
    assert r.headers["X-Labels-Refunded"] == "1"
    assert len(labels["fetched"]) == 1 and "buyer_ann" not in labels["fetched"][0]
    packs = {b["buyer"]: b for b in view(app, shop)["buyers"]}
    assert packs["buyer_ann"]["refundHeld"] and not packs["buyer_bob"]["refundHeld"]
    assert not any(p["printedAt"] for p in packs["buyer_ann"]["packages"])
    # Everything left is held: said in words, nothing fetched, nothing printed.
    labels["fetched"].clear()
    r = press(client, shop, h)
    assert r.status_code == 409 and "buyer_ann" in r.get_json()["error"]
    assert "Settle it in Review" in r.get_json()["error"] and labels["fetched"] == []
    # The single label is refused too.
    ann_pack = packs["buyer_ann"]["packages"][0]["id"]
    r = client.get(f"/api/shipping/shipments/{ann_pack}/label.pdf")
    assert r.status_code == 409 and "Settle it in Review" in r.get_json()["error"]
    assert labels["fetched"] == []


def test_an_answered_refund_lets_the_label_print(app, client, shop, sign_in, labels):
    ann = order(shop, "buyer_ann", "Red bundle")
    parcel(shop, "buyer_ann", [ann], status="label_generated", tracking="94")
    read(app, shop)
    apply(app, shop)
    read_shipments(app, shop)
    refund(app, shop, ann["id"])
    h = sign_in(shop["org"], role="manager")
    with app.app_context():
        rid = items()[0].id
    client.post(f"/api/review/{rid}/resolve", json={"action": "pack_anyway"}, headers=h)
    assert press(client, shop, h).status_code == 200


# ---------- how a person answers it ----------


def test_cancel_this_win_restocks_through_the_normal_path(app, client, shop, sign_in):
    oid = stage(app, shop)
    refund(app, shop, oid)
    h = sign_in(shop["org"], "manager")
    with app.app_context():
        rid = items()[0].id
        before = db.session.scalar(select(db.func.count()).select_from(InventoryMovement))
    r = client.post(
        f"/api/review/{rid}/resolve",
        json={"action": "set_status", "status": "cancelled"},
        headers=h,
    )
    assert r.status_code == 200, r.get_json()
    with app.app_context():
        sale = db.session.scalar(select(Sale))
        assert sale.status is SaleStatus.cancelled
        assert items()[0].status is ReviewStatus.resolved
        # The unit went back through inventory.move(): a movement, never a direct write.
        assert db.session.scalar(select(db.func.count()).select_from(InventoryMovement)) > before
        assert db.session.scalar(select(AuditLog).where(AuditLog.action == "review.resolved"))


def test_pack_it_anyway_resolves_the_item_audited_and_releases_the_box(app, client, shop, sign_in):
    oid = stage(app, shop)
    refund(app, shop, oid)
    h = sign_in(shop["org"], "manager")
    with app.app_context():
        rid = items()[0].id
    r = client.post(f"/api/review/{rid}/resolve", json={"action": "pack_anyway"}, headers=h)
    assert r.status_code == 200
    with app.app_context():
        item = db.session.get(ReviewItem, rid)
        assert item.status is ReviewStatus.resolved and item.resolution == {"action": "pack_anyway"}
        assert item.resolved_by_id is not None
        entry = db.session.scalar(select(AuditLog).where(AuditLog.action == "review.resolved"))
        assert entry.details["action"] == "pack_anyway"
        assert db.session.scalar(select(Sale)).status is SaleStatus.paid  # nothing else changed
        orders.advance(only_order(), OrderStatus.picking, actor_label="Packer")
    r = client.get(f"/api/orders/shows/{shop['show']}/board").get_json()
    assert r["buyers"][0]["tab"] == "pack"


@pytest.mark.parametrize(
    "body",
    [
        {"action": "dismiss"},
        {"action": "assign_sku", "skuId": 1},
        {"action": "set_status", "status": "paid"},
    ],
)
def test_nothing_but_the_two_answers_closes_it(app, client, shop, sign_in, body):
    oid = stage(app, shop)
    refund(app, shop, oid)
    h = sign_in(shop["org"], "manager")
    with app.app_context():
        rid = items()[0].id
    r = client.post(f"/api/review/{rid}/resolve", json=body, headers=h)
    assert r.status_code == 409 and "cancel the win, or pack it anyway" in r.get_json()["error"]
    with app.app_context():
        assert db.session.get(ReviewItem, rid).status is ReviewStatus.open


def test_the_ai_can_never_answer_it(app, shop):
    from app.services import supervisor
    from app.services.inventory import Actor

    oid = stage(app, shop)
    refund(app, shop, oid)
    assert may_auto_apply("pack_anyway", 1.0) is False
    with app.app_context():
        item = items()[0]
        for action in ("dismiss", "cancel_sale", "pack_anyway"):
            item.proposal = {"action": action, "confidence": 1.0, **item.proposal}
            with pytest.raises(pipeline.ReviewError):
                supervisor.apply_proposal(item, actor=Actor("ai", None, "AI"))
        with pytest.raises(pipeline.ReviewError):
            pipeline.resolve(item, "pack_anyway", {}, user=None, actor=Actor("ai", None, "AI"))
        assert item.status is ReviewStatus.open


# ---------- reading the ledger sooner while it matters ----------


def test_the_ledger_is_read_every_two_hours_only_while_a_recent_show_has_unshipped_boxes(app, shop):
    stage(app, shop)  # the show ended 5 minutes ago and a paid box is waiting
    now = datetime.now(UTC)
    org = shop["org"]

    def asked(ago):
        with app.app_context():
            state = connection.sync_state(org, "ledger")
            state.last_started_at = now - ago
            db.session.commit()

    with app.app_context():
        assert results.ledger_due(org) is True  # never asked yet
    asked(timedelta(minutes=30))
    with app.app_context():
        assert results.refunds.watching(org) is True
        assert results.ledger_due(org) is False  # asked half an hour ago
    asked(timedelta(hours=2, minutes=1))
    with app.app_context():
        assert results.ledger_due(org) is True  # two hours: sooner than the daily read
        # Every box shipped: back to daily.
        o = only_order()
        for step in (OrderStatus.picking, OrderStatus.packed, OrderStatus.shipped):
            orders.advance(o, step, actor_label="Packer")
        db.session.commit()
        assert results.refunds.watching(org) is False
        assert results.ledger_due(org) is False
    asked(timedelta(days=1, minutes=1))
    with app.app_context():
        assert results.ledger_due(org) is True  # the daily read is as it was


def test_the_faster_read_waits_while_a_show_is_on_air(app, shop):
    stage(app, shop)
    org = shop["org"]
    with app.app_context():
        state = connection.sync_state(org, "ledger")
        state.last_started_at = datetime.now(UTC) - timedelta(hours=3)
        db.session.commit()
        assert results.ledger_due(org) is True
        # A show on air again: Whatnot calls it live and it began minutes ago.
        ws = db.session.scalar(select(WhatnotShow))
        ws.status = "live"
        ws.ended_at = None
        ws.started_at = datetime.now(UTC) - timedelta(minutes=20)
        db.session.commit()
        assert sync.on_air_now(org) is True
        assert results.ledger_due(org) is False
        # A report already being built is still looked at, on air or not.
        results.request(org, client_for(org))
        db.session.commit()
        assert results.ledger_due(org) is True


def test_a_show_that_ended_long_ago_does_not_speed_the_ledger_up(app, shop):
    stage(app, shop)
    org = shop["org"]
    with app.app_context():
        ws = db.session.scalar(select(WhatnotShow))
        ws.ended_at = datetime.now(UTC) - timedelta(days=6)
        ws.started_at = ws.ended_at - timedelta(hours=3)
        ws.created_at = ws.started_at
        ws.live_seen_at = ws.scheduled_start_at = None
        db.session.commit()
        assert refunds.watching(org) is False


# ---------- review findings: a decline cannot lose the hold, two reads open one question ----------


def test_a_decline_then_paid_again_keeps_the_refund_hold(app, shop):
    oid = stage(app, shop)
    refund(app, shop, oid)
    with app.app_context():
        sale = db.session.scalar(select(Sale))
        pipeline.set_sale_status(
            sale, SaleStatus.payment_failed, reason="declined", actor=pipeline.RULE_ACTOR
        )
        db.session.commit()
        assert [i.status for i in items()] == [ReviewStatus.open]
        pipeline.set_sale_status(sale, SaleStatus.paid, reason="repaid", actor=pipeline.RULE_ACTOR)
        db.session.commit()
        assert [i.status for i in items()] == [ReviewStatus.open]
        with pytest.raises(orders.OrderError, match="refunded"):
            orders.advance(only_order(), OrderStatus.picking, actor_label="Packer")
        db.session.rollback()
        assert only_order().status is OrderStatus.paid


def test_a_declined_sale_with_an_open_refund_question_can_still_be_cancelled(
    app, client, shop, sign_in
):
    oid = stage(app, shop)
    refund(app, shop, oid)
    h = sign_in(shop["org"], "manager")
    with app.app_context():
        sale = db.session.scalar(select(Sale))
        pipeline.set_sale_status(
            sale, SaleStatus.payment_failed, reason="declined", actor=pipeline.RULE_ACTOR
        )
        db.session.commit()
        rid = items()[0].id
        assert items()[0].status is ReviewStatus.open
    r = client.post(
        f"/api/review/{rid}/resolve",
        json={"action": "set_status", "status": "cancelled"},
        headers=h,
    )
    assert r.status_code == 200, r.get_json()
    with app.app_context():
        assert db.session.scalar(select(Sale)).status is SaleStatus.cancelled
        assert [i.status for i in items()] == [ReviewStatus.resolved]


def test_two_different_refund_lines_stored_at_once_open_one_question(app, shop):
    import threading

    oid = stage(app, shop)
    org = shop["org"]
    texts = [
        ledger_csv([line("ORDER_REFUND", txn, shop["wshow"], amount, order_id=str(oid))])
        for txn, amount in (("r-1", "-5.00"), ("r-2", "-7.00"))
    ]
    barrier = threading.Barrier(len(texts))
    errors: list[str] = []

    def work(text):
        with app.app_context():
            try:
                rows, _ = results.parse(text)
                barrier.wait()
                results.store(org, rows)
                db.session.commit()
            except Exception as e:  # noqa: BLE001 - reported by the assertion below
                db.session.rollback()
                errors.append(repr(e))
            finally:
                db.session.remove()

    threads = [threading.Thread(target=work, args=(t,)) for t in texts]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    with app.app_context():
        (item,) = items(status=ReviewStatus.open)
        assert item.proposal["cents"] == 1200


# ---------- verifier findings: a package shared with another show, a refund read while declined


def _thursday_win_in_a_shared_package(app, shop, **package):
    """lani808's Thursday win and Friday win sit in ONE Whatnot package; Thursday's is refunded.
    Returns (the package, Thursday's order). Buyer bob has a package of his own."""
    thursday = shop["fake"].add_show(
        title="Thursday",
        start=shop["now"] - timedelta(hours=20),
        ended=shop["now"] - timedelta(hours=19),
    )
    earlier = shop["fake"].add_order(
        show_id=thursday["id"],
        buyer="lani808",
        items=[{"title": "Red bundle", "price_cents": 2500}],
        created=shop["now"] - timedelta(hours=19, minutes=30),
    )
    shared = parcel(
        shop, "lani808", [earlier, order(shop, "lani808", "Red bundle", 700)], **package
    )
    other = parcel(shop, "buyer_bob", [order(shop, "buyer_bob", "Red bundle")], **package)
    read(app, shop)
    apply(app, shop)
    with app.app_context():
        ws = db.session.scalar(select(WhatnotShow).where(WhatnotShow.whatnot_id == thursday["id"]))
        sync.sync_show_orders(shop["org"], client_for(shop["org"]), ws)
        made = sync.ensure_recording(ws)
        db.session.commit()
        from app.services.whatnot import orders as whatnot_orders

        whatnot_orders.apply(db.session.get(Show, made.id))
        db.session.commit()
    read_shipments(app, shop)
    refund(app, shop, earlier["id"])
    return shared, other


def test_a_package_holding_another_shows_refunded_win_gets_no_label(app, shop):
    from types import SimpleNamespace

    from app.models import Job
    from app.services.whatnot import shipping

    shared, other = _thursday_win_in_a_shared_package(app, shop)
    with app.app_context():
        assert len(items(status=ReviewStatus.open)) == 1
        friday = db.session.get(Show, shop["show"])
        by_id = {p["id"]: p for b in shipping.packages(friday)["buyers"] for p in b["packages"]}
        rows = {r.whatnot_id: r.id for r in db.session.scalars(select(WhatnotShipment))}
        assert by_id[rows[shared["id"]]]["refundHeld"] is True
        assert by_id[rows[shared["id"]]]["askable"] is False
        assert by_id[rows[other["id"]]]["askable"] is True
        assert shipping.request_labels(friday, user=SimpleNamespace(id=None)) == {"requested": 1}
        db.session.commit()
        job = db.session.scalar(select(Job).where(Job.kind == "whatnot_labels"))
        shipping.labels_job(job.payload)
    assert shop["fake"].labels_requested == [other["id"]]


def test_printing_skips_a_package_holding_another_shows_refunded_win(
    app, client, shop, sign_in, labels
):
    shared, other = _thursday_win_in_a_shared_package(
        app, shop, status="label_generated", tracking="94"
    )
    h = sign_in(shop["org"], role="fulfillment")
    r = press(client, shop, h)
    assert r.headers["X-Labels-Printed"] == "1" and r.headers["X-Labels-Refunded"] == "1"
    assert len(labels["fetched"]) == 1 and f"/{other['id']}-" in labels["fetched"][0]


def test_a_refund_read_while_the_sale_is_declined_holds_the_box_once_it_is_paid_again(
    app, client, shop, sign_in
):
    oid = stage(app, shop)
    with app.app_context():
        sale = db.session.scalar(select(Sale))
        pipeline.set_sale_status(
            sale, SaleStatus.payment_failed, reason="declined", actor=pipeline.RULE_ACTOR
        )
        db.session.commit()
    assert refund(app, shop, oid)["refunds"]["held"] == 1
    with app.app_context():
        assert [i.status for i in items()] == [ReviewStatus.open]
        # A declined sale holds no box: the question blocks nothing yet.
        assert refunds.held(only_order()) is False
        sale = db.session.scalar(select(Sale))
        pipeline.set_sale_status(sale, SaleStatus.paid, reason="repaid", actor=pipeline.RULE_ACTOR)
        db.session.commit()
    refund(app, shop, oid)  # the same line again: nothing new opens
    with app.app_context():
        assert len(items()) == 1 and refunds.held(only_order()) is True
        with pytest.raises(orders.OrderError, match="refunded"):
            orders.advance(only_order(), OrderStatus.picking, actor_label="Packer")
        db.session.rollback()


def test_a_declined_sale_with_a_refund_read_meanwhile_can_still_be_cancelled(
    app, client, shop, sign_in
):
    oid = stage(app, shop)
    with app.app_context():
        pipeline.set_sale_status(
            db.session.scalar(select(Sale)),
            SaleStatus.payment_failed,
            reason="declined",
            actor=pipeline.RULE_ACTOR,
        )
        db.session.commit()
    refund(app, shop, oid)
    h = sign_in(shop["org"], "manager")
    with app.app_context():
        rid = items()[0].id
    r = client.post(
        f"/api/review/{rid}/resolve",
        json={"action": "set_status", "status": "cancelled"},
        headers=h,
    )
    assert r.status_code == 200, r.get_json()
    with app.app_context():
        assert db.session.scalar(select(Sale)).status is SaleStatus.cancelled
        assert [i.status for i in items()] == [ReviewStatus.resolved]


def test_a_refund_held_buyer_with_two_packages_prints_none_of_them(
    app, client, shop, sign_in, labels
):
    ann_order = order(shop, "buyer_ann", "Red bundle")
    ann = [
        parcel(shop, "buyer_ann", [ann_order], status="label_generated", tracking="94"),
        parcel(
            shop, "buyer_ann", [order(shop, "buyer_ann", "Blue bundle", 900)],
            status="label_generated", tracking="95",
        ),
    ]  # fmt: skip
    bob = [
        parcel(shop, "buyer_bob", [order(shop, "buyer_bob", t, 900)], status="label_generated")
        for t in ("Red bundle", "Blue bundle")
    ]
    read(app, shop)
    apply(app, shop)
    read_shipments(app, shop)
    refund(app, shop, ann_order["id"])
    h = sign_in(shop["org"], role="fulfillment")
    r = press(client, shop, h)
    assert r.headers["X-Labels-Printed"] == "2" and r.headers["X-Labels-Refunded"] == "1"
    assert len(labels["fetched"]) == 2
    assert all(f"/{x['id']}-" not in u for x in ann for u in labels["fetched"])
    assert all(any(f"/{x['id']}-" in u for u in labels["fetched"]) for x in bob)


def test_a_refund_that_opens_mid_job_stops_the_next_buyers_label(app, shop, monkeypatch):
    """A label buys postage and cannot be undone: the job reads each package's rule again
    before every request, so a refund question that opens after the first label was sent
    holds the second buyer's."""
    from app.services.whatnot import shipping

    ann = parcel(shop, "buyer_ann", [order(shop, "buyer_ann", "Red bundle")])
    bob = parcel(shop, "buyer_bob", [order(shop, "buyer_bob", "Red bundle")])
    read(app, shop)
    apply(app, shop)
    read_shipments(app, shop)
    with app.app_context():
        show = db.session.get(Show, shop["show"])
        by_buyer = {b["buyer"]: b["packages"][0]["id"] for b in shipping.packages(show)["buyers"]}
        assert set(by_buyer) == {"buyer_ann", "buyer_bob"}
        bob_sale = db.session.scalar(select(Sale).where(Sale.buyer_username == "buyer_bob"))
        real = shipping._claim

        def claim(org_id, row_id, user_id):
            ok = real(org_id, row_id, user_id)
            if row_id == by_buyer["buyer_ann"]:
                # The refund lands while the job is working through its list.
                pipeline.open_review(
                    org_id, refunds.REASON, "refund", show_id=show.id, sale_id=bob_sale.id
                )
                db.session.commit()
            return ok

        monkeypatch.setattr(shipping, "_claim", claim)
        ids = [by_buyer["buyer_ann"], by_buyer["buyer_bob"]]
        shipping.labels_job(
            {"org_id": shop["org"], "shipment_ids": ids, "user_id": None, "show_id": show.id}
        )
    assert shop["fake"].labels_requested == [ann["id"]]
    assert bob["id"] not in shop["fake"].labels_requested
