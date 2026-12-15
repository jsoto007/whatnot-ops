"""Gifts with a win (services/sale_gifts.py): a real product taken from stock, free.

A gift is its own row (`SaleGift`), never a `SaleItem`, so it takes no part of the win's money.
Stock leaves under ("sale_gift", row id) and comes back once. Names here are made up.
"""

import threading
from datetime import UTC, datetime, timedelta

import pytest
from flask_migrate import downgrade, upgrade
from sqlalchemy import inspect, select, update
from sqlalchemy.exc import OperationalError

from app.db import db
from app.models import (
    AuditLog,
    InventoryMovement,
    MovementKind,
    OrderStatus,
    ReviewItem,
    ReviewStatus,
    Sale,
    SaleGift,
    SaleItem,
    SaleStatus,
    Show,
    Sku,
)
from app.services import (
    activity,
    catalog,
    dashboard,
    inventory,
    order_slips,
    orders,
    pipeline,
    sale_gifts,
    sale_items,
    supervisor,
)
from app.services.ai import policy
from tests.test_pipeline import level, run
from tests.test_query_counts import count_statements, grow, measure  # noqa: F401


@pytest.fixture
def blue(app, world):
    """A second product, three on the shelf: the gift."""
    with app.app_context():
        sku = catalog.create_product(world["org"], "Blue bundle", skus=[{"code": "BLUE"}]).skus[0]
        inventory.move(sku.id, MovementKind.restock, 3, source_type="test", source_id="seed-blue")
        db.session.commit()
        return sku.id


@pytest.fixture
def green(app, world):
    with app.app_context():
        sku = catalog.create_product(world["org"], "Green bundle", skus=[{"code": "GRN"}]).skus[0]
        inventory.move(sku.id, MovementKind.restock, 3, source_type="test", source_id="seed-grn")
        db.session.commit()
        return sku.id


def paid_sale(app, world):
    """ann_made_up won Red bundle ($25): paid at once, RED 3 -> 2."""
    world["say"](app, [("", "ann_made_up won Red bundle")])
    run(app, world["show"])
    with app.app_context():
        return db.session.scalar(select(Sale.id))


def give(app, sale_id, sku_id, request_id=None):
    with app.app_context():
        sale = db.session.get(Sale, sale_id)
        out = sale_gifts.add(
            sale,
            db.session.get(Sku, sku_id),
            actor=pipeline.RULE_ACTOR,
            request_id=request_id,
        )
        db.session.commit()
        return out


def gift_moves(app, sku_id):
    with app.app_context():
        return [
            (k.value, i)
            for k, i in db.session.execute(
                select(InventoryMovement.kind, InventoryMovement.source_id)
                .where(
                    InventoryMovement.sku_id == sku_id,
                    InventoryMovement.source_type == sale_gifts.SOURCE,
                )
                .order_by(InventoryMovement.id)
            )
        ]


def gifts(app, sale_id=None):
    with app.app_context():
        q = select(SaleGift).order_by(SaleGift.id)
        return [
            (g.id, g.sku_id, g.closed_at is None, g.closed_why)
            for g in db.session.scalars(q)
            if sale_id is None or g.sale_id == sale_id
        ]


def setup_picking(app, sale_id, stage=OrderStatus.picking):
    with app.app_context():
        sale = db.session.get(Sale, sale_id)
        for step in [OrderStatus.picking] + ([stage] if stage is OrderStatus.packed else []):
            orders.advance(sale.order, step, actor_label="Packer")
        db.session.commit()


def close(app, sale_id, status=SaleStatus.cancelled):
    with app.app_context():
        sale = db.session.get(Sale, sale_id)
        pipeline.set_sale_status(sale, status, reason="called off", actor=pipeline.RULE_ACTOR)
        db.session.commit()


# ---------- stock: out once, back once ----------


def test_a_gift_takes_one_unit_out_under_its_own_key_once(app, world, blue):
    sale_id = paid_sale(app, world)
    out = give(app, sale_id, blue, request_id="form-1")
    assert out["replayed"] is False and out["picked"] is False
    assert level(app, blue) == (2, 0) and level(app, world["red"]) == (2, 0)
    key = str(out["giftId"])
    assert gift_moves(app, blue) == [("reserve", key), ("commit", key)]
    # The same form sent again (a double click, a retry): the request id finds its row.
    again = give(app, sale_id, blue, request_id="form-1")
    assert again["replayed"] is True and again["giftId"] == out["giftId"]
    assert level(app, blue) == (2, 0)
    assert len(gifts(app)) == 1 and len(gift_moves(app, blue)) == 2
    # Another request is another unit.
    give(app, sale_id, blue, request_id="form-2")
    assert level(app, blue) == (1, 0) and len(gifts(app)) == 2


def test_a_request_id_cannot_be_reused_for_another_product(app, world, blue, green):
    sale_id = paid_sale(app, world)
    give(app, sale_id, blue, request_id="form-1")
    with pytest.raises(sale_gifts.GiftError):
        give(app, sale_id, green, request_id="form-1")
    assert level(app, green) == (3, 0)


def test_a_gift_may_take_a_product_below_zero_like_any_sale(app, world, blue):
    sale_id = paid_sale(app, world)
    for i in range(4):
        give(app, sale_id, blue, request_id=f"f{i}")
    assert level(app, blue) == (-1, 0)
    with app.app_context():
        assert db.session.get(Sku, blue).short == 1


def test_taking_a_gift_off_puts_the_unit_back_once(app, world, blue):
    sale_id = paid_sale(app, world)
    gid = give(app, sale_id, blue)["giftId"]
    with app.app_context():
        sale = db.session.get(Sale, sale_id)
        first = sale_gifts.remove(sale, gid, actor=pipeline.RULE_ACTOR)
        again = sale_gifts.remove(sale, gid, actor=pipeline.RULE_ACTOR)  # a retry
        db.session.commit()
    assert first["changed"] is True and again["changed"] is False
    assert level(app, blue) == (3, 0)
    assert [k for k, _ in gift_moves(app, blue)] == ["reserve", "commit", "restock"]
    assert gifts(app) == [(gid, blue, False, sale_gifts.REMOVED)]


def test_changing_a_gift_puts_the_old_back_and_takes_the_new_out_each_time(app, world, blue, green):
    sale_id = paid_sale(app, world)
    gid = give(app, sale_id, blue)["giftId"]
    with app.app_context():
        sale = db.session.get(Sale, sale_id)
        r = sale_gifts.change(sale, gid, db.session.get(Sku, green), actor=pipeline.RULE_ACTOR)
        assert r["changed"] is True and r["from"] == blue and r["to"] == green
        # A -> B -> A: the new row has a key of its own, so the ledger moves every time.
        back = sale_gifts.change(
            sale, r["giftId"], db.session.get(Sku, blue), actor=pipeline.RULE_ACTOR
        )
        assert (
            sale_gifts.change(
                sale, back["giftId"], db.session.get(Sku, blue), actor=pipeline.RULE_ACTOR
            )["changed"]
            is False
        )
        db.session.commit()
    assert (level(app, blue), level(app, green)) == ((2, 0), (3, 0))
    assert len(gifts(app)) == 3 and [g[2] for g in gifts(app)] == [False, False, True]
    assert [k for k, _ in gift_moves(app, green)] == ["reserve", "commit", "restock"]


# ---------- refused ----------


def test_the_routes_refuse_what_cannot_be_given_and_say_so(app, client, world, blue, sign_in):
    sale_id = paid_sale(app, world)
    h = sign_in(world["org"], "manager")
    url = f"/api/orders/sales/{sale_id}/gift-items"
    r = client.post(url, json={"skuId": blue, "requestId": "a"}, headers=h)
    assert r.status_code == 200 and r.get_json()["sale"]["giftItems"][0]["sku"]["code"] == "BLUE"
    gid = r.get_json()["giftId"]
    assert client.post(url, json={}, headers=h).status_code == 400
    assert client.post(url, json={"skuId": 10**6}, headers=h).status_code == 404
    viewer = sign_in(world["org"], "viewer")
    assert client.post(url, json={"skuId": blue}, headers=viewer).status_code == 403
    assert client.delete(f"{url}/{gid}", headers=viewer).status_code == 403
    h = sign_in(world["org"], "manager")
    with app.app_context():  # the order ships
        sale = db.session.get(Sale, sale_id)
        for step in (OrderStatus.picking, OrderStatus.packed, OrderStatus.shipped):
            orders.advance(sale.order, step, actor_label="Packer")
        db.session.commit()
    assert level(app, blue) == (2, 0)
    for r in (
        client.post(url, json={"skuId": blue}, headers=h),
        client.put(f"{url}/{gid}", json={"skuId": blue}, headers=h),
        client.delete(f"{url}/{gid}", headers=h),
    ):
        assert r.status_code == 409 and r.get_json()["error"]
    assert level(app, blue) == (2, 0) and gifts(app)[0][2] is True  # nothing moved


def test_a_sale_that_does_not_stand_has_no_gifts_added(app, world, blue):
    sale_id = paid_sale(app, world)
    close(app, sale_id)
    with pytest.raises(sale_gifts.GiftError) as e:
        give(app, sale_id, blue)
    assert e.value.status == 409
    assert level(app, blue) == (3, 0) and gifts(app) == []


def test_another_shops_sale_and_gift_are_not_found(app, client, world, blue, sign_in):
    from app.models import Organization

    sale_id = paid_sale(app, world)
    gid = give(app, sale_id, blue)["giftId"]
    with app.app_context():
        other = Organization(name="Other", slug="other", host_username="host_other")
        db.session.add(other)
        db.session.commit()
        other_id = other.id
    h = sign_in(other_id, "owner", email="x@y.test")
    url = f"/api/orders/sales/{sale_id}/gift-items"
    assert client.post(url, json={"skuId": blue}, headers=h).status_code == 404
    assert client.delete(f"{url}/{gid}", headers=h).status_code == 404
    assert level(app, blue) == (2, 0)


def test_the_ai_never_adds_or_takes_off_a_gift(app, world, blue):
    for action in ("add_gift", "remove_gift", "change_gift"):
        assert policy.may_auto_apply(action, 1.0) is False
    sale_id = paid_sale(app, world)
    with app.app_context():
        item = pipeline.open_review(world["org"], "unmatched_item", "x", sale_id=sale_id)
        item.proposal = {"action": "add_gift", "skuId": blue, "saleId": sale_id}
        with pytest.raises(pipeline.ReviewError):
            supervisor.apply_proposal(item, actor=pipeline.RULE_ACTOR)
    assert level(app, blue) == (3, 0) and gifts(app) == []


# ---------- it follows its win ----------


def test_a_win_cancelled_before_picking_takes_its_gifts_back(app, world, blue):
    sale_id = paid_sale(app, world)
    give(app, sale_id, blue, request_id="a")
    give(app, sale_id, blue, request_id="b")
    assert level(app, blue) == (1, 0)
    close(app, sale_id)
    assert (level(app, blue), level(app, world["red"])) == ((3, 0), (3, 0))
    assert {g[3] for g in gifts(app)} == {sale_gifts.SALE_CLOSED}
    close(app, sale_id, SaleStatus.payment_failed)  # closing again moves nothing more
    assert level(app, blue) == (3, 0)
    assert [k for k, _ in gift_moves(app, blue)].count("restock") == 2


def test_a_win_cancelled_after_picking_leaves_the_gift_out_and_says_so(app, world, blue):
    sale_id = paid_sale(app, world)
    give(app, sale_id, blue)
    setup_picking(app, sale_id)
    close(app, sale_id)
    # The unit may be in the box: nothing goes back, for the win's product or its gift.
    assert (level(app, blue), level(app, world["red"])) == ((2, 0), (2, 0))
    assert gifts(app)[0][2:] == (False, sale_gifts.IN_THE_BOX)
    with app.app_context():
        note = db.session.scalar(
            select(ReviewItem).where(ReviewItem.reason == "closed_after_picking")
        )
        assert note.status is ReviewStatus.open
        assert "Its gift, Blue bundle, is in the package too" in note.summary
        show = db.session.get(Show, world["show"])
        slip = order_slips.build(show)["slips"][0]
        assert "its gift: Blue bundle" in slip["rows"][-1]["product"]
        assert slip["items"] == 0  # a closed win is no item to pack, and neither is its gift
    # Taking it off now is refused: the win is closed.
    with app.app_context():
        with pytest.raises(sale_gifts.GiftError):
            sale_gifts.remove(
                db.session.get(Sale, sale_id), gifts(app)[0][0], actor=pipeline.RULE_ACTOR
            )


def test_a_gift_alone_in_the_box_still_gets_its_note(app, world, blue):
    """A win still waiting for its product has nothing in the box, but its gift may be."""
    world["say"](app, [("", "bo_made_up won mystery box")])
    run(app, world["show"])
    with app.app_context():
        sale_id = db.session.scalar(select(Sale.id))
    give(app, sale_id, blue)
    assert level(app, blue) == (2, 0)
    # (its order cannot be picked while the win waits, so mark picking by hand)
    with app.app_context():
        sale = db.session.get(Sale, sale_id)
        sale.order.status = OrderStatus.picking
        db.session.commit()
    close(app, sale_id)
    assert level(app, blue) == (2, 0)
    with app.app_context():
        note = db.session.scalar(
            select(ReviewItem).where(ReviewItem.reason == "closed_after_picking")
        )
        assert note is not None and "Its gift, Blue bundle" in note.summary


def test_a_gift_added_after_picking_leaves_a_note_for_the_packer(app, client, world, blue, sign_in):
    sale_id = paid_sale(app, world)
    setup_picking(app, sale_id)
    h = sign_in(world["org"], "manager")
    r = client.post(
        f"/api/orders/sales/{sale_id}/gift-items", json={"skuId": blue, "requestId": "z"}, headers=h
    )
    assert r.status_code == 200 and r.get_json()["picked"] is True
    with app.app_context():
        note = db.session.scalar(
            select(ReviewItem).where(ReviewItem.reason == pipeline.SWAPPED_AFTER_PICKING)
        )
        assert "Add it to the package" in note.summary
        assert db.session.get(Sale, sale_id).flagged is True
    # Taking it off again: the unit goes back (once), and the sale is still flagged.
    gid = r.get_json()["giftId"]
    r = client.delete(f"/api/orders/sales/{sale_id}/gift-items/{gid}", headers=h)
    assert r.status_code == 200 and r.get_json()["picked"] is True and level(app, blue) == (3, 0)
    assert [k for k, _ in gift_moves(app, blue)] == ["reserve", "commit", "restock"]


def test_a_gift_follows_its_sale_when_the_show_is_re_pointed(app, world, blue):
    """A gift is tied to its sale by sale_id alone: moving the sale to another show (a split,
    a merge) leaves the gift on it."""
    sale_id = paid_sale(app, world)
    give(app, sale_id, blue)
    with app.app_context():
        other = Show(
            organization_id=world["org"],
            show_key="other",
            started_at=db.session.get(Show, world["show"]).started_at,
            show_date=db.session.get(Show, world["show"]).show_date,
        )
        db.session.add(other)
        db.session.flush()
        sale = db.session.get(Sale, sale_id)
        sale.show_id = other.id
        db.session.commit()
        assert [g.sku_id for g in sale.open_gifts] == [blue]
        assert sale_gifts.open_of(sale)[0].sale_id == sale_id


def test_deleting_a_laptop_recording_closes_and_drops_its_sales_gifts(app, world, blue, sign_in):
    from app.models import User
    from app.services import recordings

    sale_id = paid_sale(app, world)
    give(app, sale_id, blue)
    assert level(app, blue) == (2, 0)
    sign_in(world["org"], "owner")
    with app.app_context():
        db.session.execute(
            update(Show)
            .where(Show.id == world["show"])
            .values(updated_at=datetime.now(UTC) - timedelta(hours=1))
        )
        db.session.commit()
        user = db.session.scalar(select(User))
        recordings.delete_laptop_data(world["org"], world["show"], user=user)
        db.session.commit()
        assert db.session.get(Sale, sale_id) is None
    # Cancelled before picking: the unit went back, and the rows went with the sale.
    assert level(app, blue) == (3, 0)
    assert gifts(app) == []


# ---------- never money ----------


def test_a_gift_changes_no_revenue_count_price_or_split(app, world, blue):
    sale_id = paid_sale(app, world)
    with app.app_context():
        show = db.session.get(Show, world["show"])
        before = (
            dashboard.show_tiles(show),
            dashboard.top_skus(world["org"]),
            dashboard.overview(world["org"]),
            [
                (p["sku"].id, p["quantity"], p["shareCents"])
                for p in sale_items.products(db.session.get(Sale, sale_id))
            ],
        )
    give(app, sale_id, blue)
    with app.app_context():
        show = db.session.get(Show, world["show"])
        sale = db.session.get(Sale, sale_id)
        after = (
            dashboard.show_tiles(show),
            dashboard.top_skus(world["org"]),
            dashboard.overview(world["org"]),
            [(p["sku"].id, p["quantity"], p["shareCents"]) for p in sale_items.products(sale)],
        )
        assert after == before
        assert after[3] == [(world["red"], 1, 2500)]  # the whole price, still on the win
        assert (sale.price_cents, sale.quantity, sale.sku_id) == (2500, 1, world["red"])
        assert db.session.scalar(select(db.func.count()).select_from(SaleItem)) == 1
        assert sale_items.spelled(sale) is False and len(sale.open_items) == 1
        assert not any(c["code"] == "BLUE" for c in dashboard.top_skus(world["org"]))


def test_the_excel_workbook_has_no_gift_in_its_money_sheets(app, world, blue):
    import io

    from openpyxl import load_workbook

    from app.models import Organization
    from app.services import reports

    sale_id = paid_sale(app, world)

    def sheets():
        with app.app_context():
            wb = load_workbook(
                io.BytesIO(
                    reports.build(
                        db.session.get(Organization, world["org"]),
                        show=db.session.get(Show, world["show"]),
                    )
                )
            )
            return {
                n: list(wb[n].iter_rows(values_only=True))
                for n in ("Sales by show", "Products sold")
                if n in wb.sheetnames
            }

    before = sheets()
    give(app, sale_id, blue)
    assert sheets() == before and before


# ---------- the pick list and the slips ----------


def test_the_pick_list_pulls_the_gift_from_the_shelf_too(app, world, blue):
    sale_id = paid_sale(app, world)
    with app.app_context():
        show = db.session.get(Show, world["show"])
        assert [(p["code"], p["quantity"], p["gifts"]) for p in orders.pick_list(show)] == [
            ("RED", 1, 0)
        ]
    gid = give(app, sale_id, blue)["giftId"]
    with app.app_context():
        show = db.session.get(Show, world["show"])
        assert [(p["code"], p["quantity"], p["gifts"]) for p in orders.pick_list(show)] == [
            ("BLUE", 1, 1),
            ("RED", 1, 0),
        ]
        sale_gifts.remove(db.session.get(Sale, sale_id), gid, actor=pipeline.RULE_ACTOR)
        db.session.commit()
        assert [p["code"] for p in orders.pick_list(db.session.get(Show, world["show"]))] == ["RED"]


def test_the_slip_prints_a_gift_row_under_its_win_and_counts_it_like_a_giveaway(
    app, world, blue, green
):
    world["say"](app, [("", "ann_made_up won Red bundle"), ("", "bo_made_up won Red bundle")])
    run(app, world["show"])
    with app.app_context():
        ann = db.session.scalar(select(Sale.id).where(Sale.buyer_username == "ann_made_up"))
    give(app, ann, blue, request_id="a")
    give(app, ann, green, request_id="b")
    with app.app_context():
        show = db.session.get(Show, world["show"])
        sale = db.session.get(Sale, ann)
        sale.gift_count = 1  # the unnamed "Gift N" is untouched by named gifts
        db.session.commit()
        slips = {b["username"]: b for b in order_slips.build(show)["slips"]}
        rows = [(r["kind"], r["product"], r["auction"]) for r in slips["ann_made_up"]["rows"]]
        assert rows[0][:2] == ("sale", "Red bundle")
        assert rows[1:] == [("gift", "Blue bundle", "Gift"), ("gift", "Green bundle", "Gift")]
        assert slips["ann_made_up"]["items"] == 3 and slips["bo_made_up"]["items"] == 1
        assert slips["ann_made_up"]["gifts"] == 1  # "Gift N" as before
        built = order_slips.build(show)
        assert built["totals"]["items"] == 4 and built["totals"]["gifts"] == 1
        gift_row = slips["ann_made_up"]["rows"][1]
        assert gift_row["priceCents"] is None and gift_row["saleId"] is None
        assert gift_row["matched"] is True and gift_row["onWhatnot"] is True


# ---------- the Orders page and its audit trail ----------


def test_the_orders_list_names_each_wins_gifts_and_the_audit_reads_in_words(
    app, client, world, blue, sign_in
):
    sale_id = paid_sale(app, world)
    h = sign_in(world["org"], "manager", money=True)
    url = f"/api/orders/sales/{sale_id}/gift-items"
    gid = client.post(url, json={"skuId": blue}, headers=h).get_json()["giftId"]
    row = client.get("/api/orders?status=queue", headers=h).get_json()["orders"][0]["sales"][0]
    assert [(g["id"], g["sku"]["code"]) for g in row["giftItems"]] == [(gid, "BLUE")]
    assert row["priceCents"] == 2500 and row["products"][0]["shareCents"] == 2500
    assert client.delete(f"{url}/{gid}", headers=h).status_code == 200
    row = client.get("/api/orders?status=queue", headers=h).get_json()["orders"][0]["sales"][0]
    assert row["giftItems"] == []
    with app.app_context():
        said = [
            activity.describe(e.action, e.details)
            for e in db.session.scalars(
                select(AuditLog).where(AuditLog.action.like("sale.gift_%")).order_by(AuditLog.id)
            )
        ]
        assert said == [
            "Gave ann_made_up “BLUE” as a gift",
            "Took the gift “BLUE” off ann_made_up's sale",
        ]


def test_stock_history_calls_a_gift_a_gift(app, world, blue):
    sale_id = paid_sale(app, world)
    give(app, sale_id, blue)
    assert activity.movement_source(sale_gifts.SOURCE, "7") == "gift"


@pytest.mark.parametrize("url", ["/api/orders?status=queue", "/api/orders/shows/{show}/board"])
def test_the_orders_page_costs_no_statement_per_gift(
    app,
    world,
    client,
    sign_in,
    count_statements,  # noqa: F811
    url,
):
    """The Orders page's rows come from the show board; its gifts are loaded with the sales,
    not one query per row."""
    sign_in(world["org"])
    url = url.format(show=world["show"])
    with app.app_context():
        sku = catalog.create_product(world["org"], "Gift thing", skus=[{"code": "GIFT"}]).skus[0]
        sku_id = sku.id
        db.session.commit()

    def gift_every_named_sale():
        with app.app_context():
            for s in db.session.scalars(
                select(Sale).where(Sale.sku_id.is_not(None)).order_by(Sale.id)
            ):
                if not sale_gifts.open_of(s):
                    sale_gifts.add(s, db.session.get(Sku, sku_id), actor=pipeline.RULE_ACTOR)
            db.session.commit()

    grow(app, world, 0, 5)
    gift_every_named_sale()
    few = measure(client, count_statements, url)
    grow(app, world, 5, 40)
    gift_every_named_sale()
    many = measure(client, count_statements, url)
    assert many <= few + 2, f"{url}: {few} statements at 5 rows, {many} at 40"
    body = client.get(url).get_json()
    sales = (
        [x for o in body["orders"] for x in o["sales"]]
        if "orders" in body
        else [x for b in body["buyers"] if b["order"] for x in b["order"]["sales"]]
    )
    gifted = [x for x in sales if x["giftItems"]]
    assert gifted and all(x["giftItems"][0]["sku"]["code"] == "GIFT" for x in gifted)


def test_a_win_attached_after_picking_with_a_gift_is_told_apart_on_the_slip(app, world, blue):
    """The win's own unit was never in the box (it was won after picking began) and is put back
    on cancel; only the gift stays out. The note and the slip must name only the gift, or a
    packer would count the win's product back in a second time."""
    world["say"](app, [("", "ann_made_up won Red bundle")])
    run(app, world["show"])
    with app.app_context():
        sale = db.session.scalar(select(Sale))
        order = sale.order
        order.status = OrderStatus.picking
        order.picked_at = sale.paid_at - timedelta(minutes=5)  # picking began before the win
        db.session.commit()
        sale_id = sale.id
    give(app, sale_id, blue)
    close(app, sale_id)
    # The win's unit went back (it was never pulled); the gift stays out.
    assert (level(app, world["red"]), level(app, blue)) == ((3, 0), (2, 0))
    with app.app_context():
        note = db.session.scalar(
            select(ReviewItem).where(ReviewItem.reason == "closed_after_picking")
        )
        assert "Its gift, Blue bundle" in note.summary
        slip = order_slips.build(db.session.get(Show, world["show"]))["slips"][0]
        text = slip["rows"][-1]["product"]
        assert text == "CANCELLED, take its gift out: Blue bundle"


# ---------- two people at once ----------


def test_many_gifts_added_at_once_lose_no_unit(app, world, blue):
    sale_id = paid_sale(app, world)
    errors = []

    def go(i):
        try:
            give(app, sale_id, blue, request_id=f"f{i}")
        except Exception as e:  # noqa: BLE001 - the test reports whatever went wrong
            errors.append(e)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(gifts(app)) == 8 and level(app, blue) == (3 - 8, 0)
    assert len(gift_moves(app, blue)) == 16


def test_the_same_form_sent_many_times_at_once_makes_one_gift(app, world, blue):
    sale_id = paid_sale(app, world)
    errors = []

    def go():
        try:
            give(app, sale_id, blue, request_id="same-form")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=go) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(gifts(app)) == 1 and level(app, blue) == (2, 0)


def test_taking_a_gift_off_while_the_sale_is_cancelled_returns_the_unit_once(app, world, blue):
    sale_id = paid_sale(app, world)
    gid = give(app, sale_id, blue)["giftId"]
    errors = []

    def remove():
        try:
            with app.app_context():
                sale_gifts.remove(db.session.get(Sale, sale_id), gid, actor=pipeline.RULE_ACTOR)
                db.session.commit()
        except (sale_gifts.GiftError, OperationalError):
            pass  # the cancel got there first (refused), or Postgres stopped one of a deadlock
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    def cancel():
        try:
            close(app, sale_id)
        except OperationalError:
            pass  # a deadlock with the removal: that attempt is undone whole
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=f) for f in (remove, cancel) * 3]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    # Whatever got in first: the unit is never counted back twice, and never lost.
    back = [k for k, _ in gift_moves(app, blue)].count("restock")
    assert back <= 1 and level(app, blue) == (3 - 1 + back, 0)
    close(app, sale_id)  # a deadlocked attempt is simply done again
    assert level(app, blue) == (3, 0)
    assert [k for k, _ in gift_moves(app, blue)].count("restock") == 1


# ---------- the migration ----------


def test_the_migration_makes_and_drops_the_table(app):
    """Down to its parent and up again on the test database (the suite already built it from
    scratch with `upgrade()`, which is the up half). Serial suite, no parallel workers: always
    left at head."""
    with app.app_context():
        db.session.remove()
        db.engine.dispose()
        try:
            downgrade(revision="7b3e5d91c4a8")
            assert "sale_gifts" not in inspect(db.engine).get_table_names()
        finally:
            upgrade()
        assert "sale_gifts" in inspect(db.engine).get_table_names()
        indexes = {i["name"] for i in inspect(db.engine).get_indexes("sale_gifts")}
        assert {"ix_sale_gifts_sale", "ix_sale_gifts_org", "uq_sale_gifts_request"} <= indexes


# ---------- a declined card keeps its gifts held (Javier, 2026-12-07) ----------


def held_since(app):
    with app.app_context():
        return [g.held_since for g in db.session.scalars(select(SaleGift).order_by(SaleGift.id))]


def age_hold(app, days=31):
    with app.app_context():
        db.session.execute(
            update(SaleGift)
            .where(SaleGift.held_since.is_not(None))
            .values(held_since=datetime.now(UTC) - timedelta(days=days))
        )
        db.session.commit()


def set_status(app, sale_id, status):
    with app.app_context():
        pipeline.set_sale_status(
            db.session.get(Sale, sale_id), status, reason="test", actor=pipeline.RULE_ACTOR
        )
        db.session.commit()


def test_a_declined_win_keeps_its_gifts_held_and_off_the_pick_list_and_slips(app, world, blue):
    sale_id = paid_sale(app, world)
    give(app, sale_id, blue)
    close(app, sale_id, SaleStatus.payment_failed)
    assert level(app, blue) == (2, 0)  # still out of stock
    assert gifts(app)[0][2] is True and held_since(app)[0] is not None
    with app.app_context():
        show = db.session.get(Show, world["show"])
        assert [p["code"] for p in orders.pick_list(show)] == []
        assert all(r["kind"] != "gift" for s in order_slips.build(show)["slips"] for r in s["rows"])
    # Its gift can be taken off or changed while declined (the unit goes back once), not added.
    with app.app_context():
        sale = db.session.get(Sale, sale_id)
        with pytest.raises(sale_gifts.GiftError):
            sale_gifts.add(sale, db.session.get(Sku, blue), actor=pipeline.RULE_ACTOR)
        sale_gifts.remove(sale, gifts(app)[0][0], actor=pipeline.RULE_ACTOR)
        db.session.commit()
    assert level(app, blue) == (3, 0)


def test_paid_after_all_keeps_the_same_gift_with_no_second_reserve_or_commit(app, world, blue):
    sale_id = paid_sale(app, world)
    gid = give(app, sale_id, blue)["giftId"]
    before = gift_moves(app, blue)
    close(app, sale_id, SaleStatus.payment_failed)
    set_status(app, sale_id, SaleStatus.paid)
    assert held_since(app) == [None] and gifts(app)[0][2] is True
    assert level(app, blue) == (2, 0)
    assert gift_moves(app, blue) == before == [("reserve", str(gid)), ("commit", str(gid))]
    with app.app_context():
        show = db.session.get(Show, world["show"])
        assert [(p["code"], p["gifts"]) for p in orders.pick_list(show)][0] == ("BLUE", 1)


def test_a_decline_after_picking_keeps_the_gift_held(app, world, blue):
    sale_id = paid_sale(app, world)
    give(app, sale_id, blue)
    setup_picking(app, sale_id)
    close(app, sale_id, SaleStatus.payment_failed)
    assert level(app, blue) == (2, 0)
    assert gifts(app)[0][2] is True and held_since(app)[0] is not None


def test_cancelling_a_declined_win_puts_the_gift_back_or_leaves_it_in_the_box(
    app, world, blue, green
):
    a = paid_sale(app, world)
    give(app, a, blue)
    close(app, a, SaleStatus.payment_failed)
    close(app, a)  # cancel it
    assert level(app, blue) == (3, 0) and gifts(app)[0][3] == sale_gifts.SALE_CLOSED
    assert held_since(app) == [None]
    # After picking the unit may be in the box: stays out, with the note.
    world["say"](app, [("", "bo_made_up won Red bundle")])
    run(app, world["show"])
    with app.app_context():
        b = db.session.scalar(select(Sale.id).where(Sale.buyer_username == "bo_made_up"))
    give(app, b, green)
    setup_picking(app, b)
    close(app, b, SaleStatus.payment_failed)
    close(app, b)
    assert level(app, green) == (2, 0)
    assert gifts(app, b)[0][3] == sale_gifts.IN_THE_BOX


def test_paid_as_a_different_sale_moves_the_gift_with_no_stock_move_audited(app, world, blue):
    declined = paid_sale(app, world)
    gid = give(app, declined, blue)["giftId"]
    close(app, declined, SaleStatus.payment_failed)
    world["say"](app, [("", "bo_made_up won Red bundle")])
    run(app, world["show"])
    before = gift_moves(app, blue)
    with app.app_context():
        paid = db.session.scalar(select(Sale).where(Sale.buyer_username == "bo_made_up"))
        pipeline.settle_recorded_again(db.session.get(Sale, declined), paid)
        db.session.commit()
        paid_id = paid.id
        row = db.session.get(SaleGift, gid)
        assert row.sale_id == paid_id and row.held_since is None and row.closed_at is None
        entry = db.session.scalar(select(AuditLog).where(AuditLog.action == "sale.gifts_moved"))
        assert entry.target_id == str(paid_id) and entry.details["count"] == 1
        assert "1 held gift" in activity.describe(entry.action, entry.details)
    assert gift_moves(app, blue) == before and level(app, blue) == (2, 0)
    # Doing it again moves nothing (the gift is no longer the declined sale's).
    with app.app_context():
        assert (
            sale_gifts.move_held(db.session.get(Sale, declined), db.session.get(Sale, paid_id)) == 0
        )


def test_a_paid_retry_moves_the_gift_where_the_payment_is_written(app, world, blue, monkeypatch):
    from app.services import orders as order_service
    from app.services.whatnot import orders as wn_orders

    declined = paid_sale(app, world)
    gid = give(app, declined, blue)["giftId"]
    close(app, declined, SaleStatus.payment_failed)
    world["say"](app, [("", "ann_made_up won Red bundle")])
    with app.app_context():
        retry = Sale(
            organization_id=world["org"],
            show_id=world["show"],
            buyer_username="ann_made_up",
            status=SaleStatus.paid,
            price_cents=2500,
            quantity=1,
        )
        db.session.add(retry)
        db.session.flush()
        sale = db.session.get(Sale, declined)
        pipeline.open_review(
            world["org"], "payment_declined", "declined", show_id=world["show"], sale_id=declined
        )
        retry_id = retry.id
        monkeypatch.setattr(order_service, "paid_on_retry", lambda sales: {declined: retry_id})
        wn_orders._answer_paid_retries([world["show"]])
        db.session.commit()
        assert sale.status is SaleStatus.payment_failed
        assert db.session.get(SaleGift, gid).sale_id == retry_id
    assert level(app, blue) == (2, 0)


def test_the_sweep_gives_back_a_gift_held_30_days_once_and_only_then(app, world, blue):
    sale_id = paid_sale(app, world)
    gid = give(app, sale_id, blue)["giftId"]
    close(app, sale_id, SaleStatus.payment_failed)
    with app.app_context():
        assert sale_gifts.sweep_held() == 0  # not 30 days yet
    age_hold(app, 29)
    with app.app_context():
        assert sale_gifts.sweep_held() == 0
    age_hold(app, 31)
    with app.app_context():
        assert sale_gifts.sweep_held() == 1
        assert sale_gifts.sweep_held() == 0  # once
    assert level(app, blue) == (3, 0)
    assert gift_moves(app, blue)[-1] == ("restock", str(gid))
    assert [k for k, _ in gift_moves(app, blue)].count("restock") == 1
    with app.app_context():
        row = db.session.get(SaleGift, gid)
        assert row.closed_why == sale_gifts.HELD_EXPIRED
        entry = db.session.scalar(select(AuditLog).where(AuditLog.action == "sale.gift_released"))
        assert entry.actor_type == "system"
        # Nothing about it is a person's: the movement is the system's, in words.
        assert "Blue bundle" in activity.describe(entry.action, entry.details)


def test_the_sweep_leaves_a_sale_paid_meanwhile_and_notes_a_boxed_one(app, world, blue, green):
    paid = paid_sale(app, world)
    give(app, paid, blue)
    close(app, paid, SaleStatus.payment_failed)
    age_hold(app)
    set_status(app, paid, SaleStatus.paid)  # paid after all just before the sweep
    with app.app_context():
        assert sale_gifts.sweep_held() == 0
    assert level(app, blue) == (2, 0) and gifts(app)[0][2] is True
    # A decline whose order was picking: the unit may be in the box.
    setup_picking(app, paid)
    close(app, paid, SaleStatus.payment_failed)
    age_hold(app)
    with app.app_context():
        assert sale_gifts.sweep_held() == 1
    assert level(app, blue) == (2, 0)  # nothing went back
    assert gifts(app)[0][3] == sale_gifts.IN_THE_BOX
    with app.app_context():
        note = db.session.scalar(
            select(ReviewItem).where(ReviewItem.reason == "closed_after_picking")
        )
        assert note is not None and "Blue bundle" in note.summary


def test_the_sweep_skips_a_sale_someone_else_holds(app, world, blue):
    sale_id = paid_sale(app, world)
    give(app, sale_id, blue)
    close(app, sale_id, SaleStatus.payment_failed)
    age_hold(app)
    with app.app_context():
        holder = db.engine.connect()
    try:
        tx = holder.begin()
        holder.execute(select(Sale.id).where(Sale.id == sale_id).with_for_update())
        with app.app_context():
            assert sale_gifts.sweep_held() == 0  # skipped, not blocked
        tx.rollback()
    finally:
        holder.close()
    assert level(app, blue) == (2, 0)
    with app.app_context():
        assert sale_gifts.sweep_held() == 1


def test_the_worker_runs_the_sweep(app, world, blue):
    import inspect as pyinspect

    from app import worker

    assert "sweep_held" in pyinspect.getsource(worker)


# ---------- a refunded win's gifts (R5), the Excel Fulfilment sheet (R4) ----------


def test_a_refunded_wins_gifts_leave_the_pick_list_until_answered(app, world, blue):
    from app.services import refunds

    sale_id = paid_sale(app, world)
    give(app, sale_id, blue)
    with app.app_context():
        item = pipeline.open_review(
            world["org"], refunds.REASON, "refunded", show_id=world["show"], sale_id=sale_id
        )
        db.session.commit()
        show = db.session.get(Show, world["show"])
        assert orders.pick_list(show) == []
        item.status = ReviewStatus.resolved  # "Pack anyway": the gift stays on the list
        db.session.commit()
        assert [p["code"] for p in orders.pick_list(db.session.get(Show, world["show"]))] == [
            "BLUE",
            "RED",
        ]
    close(app, sale_id)  # "Cancel it": the unit goes back
    assert level(app, blue) == (3, 0)


def test_the_fulfilment_sheet_lists_gifts_as_text_rows_with_no_price(app, world, blue):
    import io

    from openpyxl import load_workbook

    from app.models import Organization
    from app.services import reports

    sale_id = paid_sale(app, world)
    give(app, sale_id, blue)
    with app.app_context():
        wb = load_workbook(
            io.BytesIO(
                reports.build(
                    db.session.get(Organization, world["org"]),
                    show=db.session.get(Show, world["show"]),
                )
            )
        )
        name = next(n for n in wb.sheetnames if "ulfil" in n)
        rows = list(wb[name].iter_rows(values_only=True))
    gift_rows = [r for r in rows if "Gift" in [str(c) for c in r]]
    assert len(gift_rows) == 1 and "Blue bundle" in [str(c) for c in gift_rows[0]]
    assert not any(isinstance(c, (int, float)) and c == 25 for c in gift_rows[0])


# ---------- deleting laptop data, and a payment onto a shipped box ----------


def test_deleting_laptop_data_gives_back_a_declined_sales_held_gift(app, world, blue):
    from app.services import recordings
    from tests.test_recordings import _owner

    sale_id = paid_sale(app, world)
    gid = give(app, sale_id, blue)["giftId"]
    close(app, sale_id, SaleStatus.payment_failed)
    assert level(app, blue) == (2, 0)
    with app.app_context():
        db.session.execute(
            update(Show)
            .where(Show.id == world["show"])
            .values(updated_at=datetime.now(UTC) - timedelta(hours=1))
        )
        db.session.commit()
        recordings.delete_laptop_data(world["org"], world["show"], user=_owner(world["org"]))
        db.session.commit()
    assert level(app, blue) == (3, 0)
    assert gift_moves(app, blue)[-1] == ("restock", str(gid))
    assert [k for k, _ in gift_moves(app, blue)].count("restock") == 1


def test_deleting_laptop_data_leaves_a_boxed_declined_gift_with_a_note(app, world, blue):
    from app.services import recordings
    from tests.test_recordings import _owner

    sale_id = paid_sale(app, world)
    give(app, sale_id, blue)
    setup_picking(app, sale_id)
    close(app, sale_id, SaleStatus.payment_failed)
    with app.app_context():
        db.session.execute(
            update(Show)
            .where(Show.id == world["show"])
            .values(updated_at=datetime.now(UTC) - timedelta(hours=1))
        )
        db.session.commit()
        recordings.delete_laptop_data(world["org"], world["show"], user=_owner(world["org"]))
        db.session.commit()
        note = db.session.scalar(
            select(ReviewItem).where(ReviewItem.reason == "closed_after_picking")
        )
        assert note is not None and "Blue bundle" in note.summary
    assert level(app, blue) == (2, 0)  # may be in the box: nothing goes back


def test_held_gifts_never_move_onto_a_shipped_box(app, world, blue):
    declined = paid_sale(app, world)
    gid = give(app, declined, blue)["giftId"]
    close(app, declined, SaleStatus.payment_failed)
    world["say"](app, [("", "bo_made_up won Red bundle")])
    run(app, world["show"])
    with app.app_context():
        paid = db.session.scalar(select(Sale).where(Sale.buyer_username == "bo_made_up"))
        for step in (OrderStatus.picking, OrderStatus.packed, OrderStatus.shipped):
            orders.advance(paid.order, step, actor_label="Packer")
        db.session.commit()
        paid = db.session.scalar(select(Sale).where(Sale.buyer_username == "bo_made_up"))
        assert sale_gifts.move_held(db.session.get(Sale, declined), paid) == 0
        assert db.session.get(SaleGift, gid).sale_id == declined
    # It stays on the declined sale, where the sweep gives it back.
    age_hold(app)
    with app.app_context():
        assert sale_gifts.sweep_held() == 1
    assert level(app, blue) == (3, 0)


# ---------- a held gift is judged by the box AT THE DECLINE ----------


def two_wins(app, world):
    """ann_made_up's two wins: (first, second)."""
    a = paid_sale(app, world)
    world["say"](app, [("", "ann_made_up won Red bundle #2")])
    run(app, world["show"])
    with app.app_context():
        ids = db.session.scalars(select(Sale.id).order_by(Sale.id)).all()
    return a, next(i for i in ids if i != a)


def advance(app, sale_id, *steps):
    with app.app_context():
        for step in steps:
            orders.advance(db.session.get(Sale, sale_id).order, step, actor_label="Packer")
        db.session.commit()


def age_show(app, world):
    with app.app_context():
        db.session.execute(
            update(Show)
            .where(Show.id == world["show"])
            .values(updated_at=datetime.now(UTC) - timedelta(hours=1))
        )
        db.session.commit()


def test_a_gift_held_before_picking_is_given_back_though_the_other_wins_were_packed(
    app, world, blue
):
    a, b = two_wins(app, world)
    give(app, a, blue)
    close(app, a, SaleStatus.payment_failed)  # declined before any picking
    with app.app_context():
        assert db.session.scalar(select(SaleGift.held_in_box)) is False
    advance(app, b, OrderStatus.picking)
    with app.app_context():
        show = db.session.get(Show, world["show"])
        assert all(p["code"] != "BLUE" for p in orders.pick_list(show))  # never pulled
    advance(app, b, OrderStatus.packed)
    age_hold(app)
    with app.app_context():
        assert sale_gifts.sweep_held() == 1
    assert level(app, blue) == (3, 0)
    assert gifts(app, a)[0][3] == sale_gifts.HELD_EXPIRED


def test_cancelling_such_a_declined_win_restocks_its_never_pulled_gift(app, world, blue):
    a, b = two_wins(app, world)
    give(app, a, blue)
    close(app, a, SaleStatus.payment_failed)
    advance(app, b, OrderStatus.picking)
    close(app, a)
    assert level(app, blue) == (3, 0)
    assert gifts(app, a)[0][3] == sale_gifts.SALE_CLOSED


def test_deleting_laptop_data_restocks_such_a_gift_too(app, world, blue):
    from app.services import recordings
    from tests.test_recordings import _owner

    a, b = two_wins(app, world)
    give(app, a, blue)
    close(app, a, SaleStatus.payment_failed)  # declined before any picking: never pulled
    # The buyer's other win ships (a box being picked would make the delete wait instead).
    advance(app, b, OrderStatus.picking, OrderStatus.packed, OrderStatus.shipped)
    age_show(app, world)
    with app.app_context():
        recordings.delete_laptop_data(world["org"], world["show"], user=_owner(world["org"]))
        db.session.commit()
    with app.app_context():
        assert db.session.scalar(select(SaleGift.id)) is None  # the rows went with the sales
    assert level(app, blue) == (3, 0)  # so the never-pulled unit must be back


def test_a_held_gift_can_be_taken_off_after_the_buyers_other_wins_shipped(app, world, blue):
    a, b = two_wins(app, world)
    gid = give(app, a, blue)["giftId"]
    close(app, a, SaleStatus.payment_failed)
    advance(app, b, OrderStatus.picking, OrderStatus.packed, OrderStatus.shipped)
    with app.app_context():
        with pytest.raises(sale_gifts.GiftError):  # adding stays refused
            sale_gifts.add(
                db.session.get(Sale, a), db.session.get(Sku, blue), actor=pipeline.RULE_ACTOR
            )
        sale_gifts.remove(db.session.get(Sale, a), gid, actor=pipeline.RULE_ACTOR)
        db.session.commit()
    assert level(app, blue) == (3, 0)


def test_a_gift_held_after_picking_began_stays_in_the_box_whatever_happens_next(app, world, blue):
    a, b = two_wins(app, world)
    give(app, a, blue)
    advance(app, a, OrderStatus.picking)
    close(app, a, SaleStatus.payment_failed)
    with app.app_context():
        assert db.session.scalar(select(SaleGift.held_in_box)) is True
    age_hold(app)
    with app.app_context():
        assert sale_gifts.sweep_held() == 1
    assert level(app, blue) == (2, 0)
    assert gifts(app, a)[0][3] == sale_gifts.IN_THE_BOX


def test_paid_after_all_clears_the_decline_flag(app, world, blue):
    a, b = two_wins(app, world)
    give(app, a, blue)
    close(app, a, SaleStatus.payment_failed)
    set_status(app, a, SaleStatus.paid)
    with app.app_context():
        row = db.session.scalar(select(SaleGift))
        assert row.held_since is None and row.held_in_box is None


def test_same_buyer_retry_on_a_shipped_order_leaves_the_gift_for_the_sweep_to_restock(
    app, world, blue
):
    declined = paid_sale(app, world)
    give(app, declined, blue)
    close(app, declined, SaleStatus.payment_failed)
    world["say"](app, [("", "ann_made_up won Red bundle #9")])  # the same buyer's paid retry
    run(app, world["show"])
    with app.app_context():
        paid = db.session.scalar(select(Sale.id).where(Sale.id != declined))
    advance(app, paid, OrderStatus.picking, OrderStatus.packed, OrderStatus.shipped)
    with app.app_context():
        assert sale_gifts.move_held(db.session.get(Sale, declined), db.session.get(Sale, paid)) == 0
    age_hold(app)
    with app.app_context():
        assert sale_gifts.sweep_held() == 1
    assert level(app, blue) == (3, 0)
