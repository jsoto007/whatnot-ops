import uuid

from flask import Blueprint, g, jsonify, request
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import selectinload

from .. import serializers
from ..auth import require
from ..db import db
from ..models import (
    Order,
    OrderStatus,
    ParsedEvent,
    ReviewItem,
    Sale,
    SaleGift,
    SaleItem,
    Show,
    Sku,
)
from ..services import (
    audit,
    buyers,
    catalog,
    dashboard,
    offers,
    order_board,
    order_slips,
    orders,
    pipeline,
    ratelimit,
    reconcile,
    sale_gifts,
    sale_items,
    sale_mode,
)
from ..services.buyers import BuyerError
from ..services.inventory import Actor, InventoryError
from ..services.orders import OrderError
from ..services.reconcile import ReconcileError
from ..services.whatnot import catalog as whatnot_catalog
from ..services.whatnot import shipping

bp = Blueprint("orders", __name__)
BUYER_HISTORY_LIMIT = 200  # newest orders; a regular buyer's full history is not one page
# The most orders one list answers with. Past it the oldest are left out (never the newest
# show) and the answer says so (`truncated`), so the page can tell people to pick a show.
ORDER_LIST_LIMIT = 500


@bp.errorhandler(BuyerError)
@bp.errorhandler(OrderError)
@bp.errorhandler(ReconcileError)
@bp.errorhandler(InventoryError)
@bp.errorhandler(order_board.BoardError)
def order_error(e):
    db.session.rollback()
    return jsonify({"error": str(e)}), e.status


def _body() -> dict:
    """The request's JSON object; anything else (a list, a number, nothing) is no fields."""
    d = request.get_json(silent=True)
    return d if isinstance(d, dict) else {}


def _whole(value) -> int:
    """A whole number a row id can be, as sent, else 0: 1.9 or true would quietly name some
    other row, and a number past the column's range is a database error."""
    ok = isinstance(value, int) and not isinstance(value, bool) and 0 < value < 2**31
    return value if ok else 0


def _loaded():
    return select(Order).options(
        selectinload(Order.show),
        selectinload(Order.sales).selectinload(Sale.sku).selectinload(Sku.product),
        # Every product of each sale (a win can hold more than one).
        selectinload(Order.sales)
        .selectinload(Sale.open_items)
        .selectinload(SaleItem.sku)
        .selectinload(Sku.product),
        # The gifts that go with each win (services/sale_gifts.py): loaded here, never per row.
        selectinload(Order.sales)
        .selectinload(Sale.open_gifts)
        .selectinload(SaleGift.sku)
        .selectinload(Sku.product),
        selectinload(Order.sales).selectinload(Sale.event).selectinload(ParsedEvent.message),
        selectinload(Order.sales).selectinload(Sale.show),
    )


def _open_reviews(rows) -> dict[int, ReviewItem]:
    """sale id → the open review item waiting on it, for every sale of these orders (one query)."""
    return orders.open_reviews(s.id for o in rows for s in o.sales)


def _order_or_404(order_id: int) -> Order | None:
    o = db.session.scalar(_loaded().where(Order.id == order_id))
    return o if o and o.organization_id == g.u.organization_id else None


@bp.get("")
@require("orders.view", heavy=True)
def list_orders():
    q = _loaded().where(Order.organization_id == g.u.organization_id)
    status = request.args.get("status")
    if status == "queue":
        q = q.where(Order.status.in_((OrderStatus.paid, OrderStatus.picking, OrderStatus.packed)))
    elif status and status != "all":
        try:
            q = q.where(Order.status == OrderStatus(status))
        except ValueError:
            return jsonify({"error": f"unknown status {status!r}"}), 400
    if show_id := request.args.get("show", type=int):
        q = q.where(Order.show_id == show_id)
    if buyer := (request.args.get("buyer") or "").strip().lower():
        q = q.where(func.lower(Order.buyer_username) == buyer)
    # Work still to do first (the status enum runs open → paid → … → shipped → cancelled),
    # and the newest orders within each: when the list is cut, what falls off is the oldest
    # shipped and cancelled history, then the oldest waiting orders, never the latest show.
    rows = db.session.scalars(
        q.order_by(Order.status, Order.id.desc()).limit(ORDER_LIST_LIMIT + 1)
    ).all()
    truncated = len(rows) > ORDER_LIST_LIMIT
    rows = rows[:ORDER_LIST_LIMIT]
    return jsonify({"orders": _listed(rows, with_sales=status != "all"), "truncated": truncated})


def _listed(rows: list[Order], *, with_sales: bool = True) -> list[dict]:
    """Orders as the Orders page lists them, in a fixed number of queries however many."""
    reviews = _open_reviews(rows) if with_sales else {}
    if with_sales:
        sale_mode.prime({o.show_id for o in rows})  # each sale says how its show sells
        # and each win still waiting for its product says which Whatnot listing it is for
        whatnot_catalog.prime_listings(
            [s for o in rows for s in o.sales if s.sku_id is None and s.external_order_id]
        )
    parcels = _parcels(rows)
    to_pick = orders.to_pick_ids(s.id for o in rows for s in o.sales)
    settled = orders.settled_unnamed_ids([s for o in rows for s in o.sales])
    # A declined sale whose win was paid on a retry is not shown as declined.
    retried = orders.paid_on_retry([s for o in rows for s in o.sales]) if with_sales else {}
    buy_now = orders.buy_it_now_ids([s for o in rows for s in o.sales]) if with_sales else set()
    return [
        serializers.order(
            o,
            with_sales=with_sales,
            reviews=reviews,
            parcel=parcels.get(o.id),
            to_pick=to_pick,
            settled=settled,
            retried=retried,
            buy_now=buy_now,
        )
        for o in rows
    ]


@bp.get("/board")
@require("orders.view", heavy=True)
def board_shows():
    """The Orders page's shows, newest first, with how many buyers wait in each tab."""
    return jsonify({"shows": order_board.summary(g.u.organization_id)})


@bp.get("/shows/<int:show_id>/board")
@require("orders.view", heavy=True)
def show_board(show_id: int):
    """One show's buyers, each in its tab (`order_board.tab_of`), with its order (as the
    orders list serializes it) and Whatnot's giveaways for it."""
    show = db.session.get(Show, show_id)
    if show is None or show.organization_id != g.u.organization_id:
        return jsonify({"error": "show not found"}), 404
    placed = order_board.board(show)
    ids = [b["orderId"] for b in placed["buyers"] if b["orderId"] is not None]
    rows = db.session.scalars(_loaded().where(Order.id.in_(ids))).all() if ids else []
    listed = dict(zip((o.id for o in rows), _listed(rows), strict=True))
    title = show.whatnot_show.title if show.whatnot_show is not None else None
    return jsonify(
        {
            "showId": show.id,
            "showDate": show.show_date.isoformat(),
            "title": title,
            "counts": placed["counts"],
            "buyers": [{**b, "order": listed.get(b["orderId"])} for b in placed["buyers"]],
        }
    )


def _parcels(orders: list[Order]) -> dict[int, dict]:
    """Where the parcel of each order is, as Whatnot last said: shipped here or not yet (an
    open order's parcel may already be on its way). Three queries however many orders."""
    live = [o for o in orders if o.status is not OrderStatus.cancelled]
    return shipping.parcels_of(g.u.organization_id, live) if live else {}


def _one(o: Order) -> dict:
    """An order as its own page shows it."""
    return serializers.order(
        o,
        with_gifts=True,
        reviews=_open_reviews([o]),
        parcel=_parcels([o]).get(o.id),
        to_pick=orders.to_pick_ids(s.id for s in o.sales),
        settled=orders.settled_unnamed_ids(o.sales),
        retried=orders.paid_on_retry(o.sales),
        buy_now=orders.buy_it_now_ids(o.sales),
    )


@bp.get("/<int:order_id>")
@require("orders.view")
def get_order(order_id: int):
    o = _order_or_404(order_id)
    if o is None:
        return jsonify({"error": "order not found"}), 404
    return jsonify({"order": _one(o)})


@bp.post("/<int:order_id>/status")
@require("orders.fulfill")
def set_status(order_id: int):
    o = _order_or_404(order_id)
    if o is None:
        return jsonify({"error": "order not found"}), 404
    d = _body()
    try:
        status = OrderStatus(d.get("status", ""))
    except ValueError:
        return jsonify({"error": "unknown status"}), 400
    orders.advance(
        o,
        status,
        actor_label=g.u.email,
        tracking=d.get("tracking"),
        packed_by=d.get("packedBy") if isinstance(d.get("packedBy"), str) else g.u.name,
    )
    if "notes" in d:
        o.notes = (d.get("notes") or "").strip() or None
    audit.record(
        g.u.organization_id,
        "order.status",
        user=g.u,
        target_type="order",
        target_id=o.id,
        details={"status": status.value},
    )
    db.session.commit()
    o = _order_or_404(o.id)
    return jsonify({"order": _one(o)})


@bp.patch("/<int:order_id>")
@require("orders.fulfill")
def update_order(order_id: int):
    o = _order_or_404(order_id)
    if o is None:
        return jsonify({"error": "order not found"}), 404
    d = _body()
    before = {"notes": o.notes, "tracking": o.tracking, "packedBy": o.packed_by}
    if "notes" in d:
        v = d.get("notes")
        o.notes = (v.strip()[:2000] or None) if isinstance(v, str) else None
    if "tracking" in d:
        v = d.get("tracking")
        o.tracking = (v.strip()[:120] or None) if isinstance(v, str) else None
    if "packedBy" in d:
        v = d.get("packedBy")
        o.packed_by = (v.strip()[:80] or None) if isinstance(v, str) else None
    audit.record(
        g.u.organization_id,
        "order.updated",
        user=g.u,
        target_type="order",
        target_id=o.id,
        details={
            "before": before,
            "after": {"notes": o.notes, "tracking": o.tracking, "packedBy": o.packed_by},
        },
    )
    db.session.commit()
    return jsonify({"order": _one(o)})


@bp.get("/buyers/<path:username>")
@require("orders.view", heavy=True)
def buyer_history(username: str):
    # Every name the buyer has used: someone who renamed themselves has one history.
    names = buyers.names_for(g.u.organization_id, username)
    rows = db.session.scalars(
        _loaded()
        .join(Show, Show.id == Order.show_id)
        .where(
            Order.organization_id == g.u.organization_id,
            func.lower(Order.buyer_username).in_(names),
            dashboard.held_since(g.u.organization_id, Order.buyer_username, Show.show_date),
        )
        .order_by(Order.id.desc())
        .limit(BUYER_HISTORY_LIMIT)
    ).all()
    reviews = _open_reviews(rows)
    to_pick = orders.to_pick_ids(s.id for o in rows for s in o.sales)
    settled = orders.settled_unnamed_ids([s for o in rows for s in o.sales])
    retried = orders.paid_on_retry([s for o in rows for s in o.sales])
    buy_now = orders.buy_it_now_ids([s for o in rows for s in o.sales])
    return jsonify(
        {
            "buyer": username,
            "orders": [
                serializers.order(
                    o,
                    reviews=reviews,
                    to_pick=to_pick,
                    settled=settled,
                    retried=retried,
                    buy_now=buy_now,
                )
                for o in rows
            ],
        }
    )


@bp.get("/shows/<int:show_id>/pick-list")
@require("orders.view", heavy=True)
def pick_list(show_id: int):
    show = db.session.get(Show, show_id)
    if show is None or show.organization_id != g.u.organization_id:
        return jsonify({"error": "show not found"}), 404
    # `toPick`: wins Whatnot says are paid whose product is still to pick (a winner's pick):
    # listed as rows to settle, never silently left out of the list.
    return jsonify({"items": orders.pick_list(show), "toPick": orders.to_pick(show)})


@bp.post("/shows/<int:show_id>/ready")
@require("review.act")
def mark_ready(show_id: int):
    """A manager's "Mark ready to pack" for one buyer of the show (`order_board.mark_ready`).
    `{"buyer": name, "ready": false}` takes it back."""
    show = db.session.get(Show, show_id)
    if show is None or show.organization_id != g.u.organization_id:
        return jsonify({"error": "show not found"}), 404
    body = _body()
    buyer = body.get("buyer")
    if not isinstance(buyer, str) or not buyer.strip():
        return jsonify({"error": "Say which buyer."}), 400
    if body.get("ready", True) is False:
        changed = order_board.unmark_ready(show, buyer, user=g.u)
    else:
        changed = order_board.mark_ready(show, buyer, user=g.u)
    db.session.commit()
    return jsonify({"changed": changed})


@bp.get("/shows/<int:show_id>/order-slips")
@require("orders.view", heavy=True)
def show_order_slips(show_id: int):
    show = db.session.get(Show, show_id)
    if show is None or show.organization_id != g.u.organization_id:
        return jsonify({"error": "show not found"}), 404
    only = request.args.get("only") or None
    if only is not None and only not in order_slips.FILTERS:
        return jsonify({"error": "unknown filter"}), 400
    buyer = (request.args.get("buyer") or "").strip() or None
    return jsonify(order_slips.build(show, only=only, one=buyer))


@bp.patch("/sales/<int:sale_id>/gifts")
@require("orders.fulfill")
def set_sale_gifts(sale_id: int):
    """How many free gifts go in with one lot ("Gift N" on the order slips)."""
    sale = db.session.get(Sale, sale_id)
    if sale is None or sale.organization_id != g.u.organization_id:
        return jsonify({"error": "sale not found"}), 404
    d = _body()
    try:
        before = order_slips.set_gift_count(sale, d.get("giftCount"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    audit.record(
        g.u.organization_id,
        "sale.gifts",
        user=g.u,
        target_type="sale",
        target_id=sale.id,
        details={"before": before, "after": sale.gift_count},
    )
    db.session.commit()
    return jsonify({"saleId": sale.id, "giftCount": sale.gift_count})


@bp.patch("/sales/<int:sale_id>/product")
@require("review.act")
def change_sale_product(sale_id: int):
    """Give a standing sale another product: the old one goes back to stock, the new one
    leaves it, at any step short of shipped. Once the order is being picked or packed a note
    is left for the packer: swap the unit, and put the old one back on the shelf (it is
    already counted back in, so it is never counted again)."""
    sale = db.session.get(Sale, sale_id)
    if sale is None or sale.organization_id != g.u.organization_id:
        return jsonify({"error": "sale not found"}), 404
    d = _body()
    sku_id = _whole(d.get("skuId"))
    if not sku_id:
        return jsonify({"error": "Choose a product."}), 400
    try:
        sku = catalog.get_sku(g.u.organization_id, sku_id)
        row_id = d.get("rowId")
        result = sale_items.change(
            sale,
            sku,
            actor=Actor.user(g.u),
            reason="product changed",
            row_id=row_id if isinstance(row_id, int) and not isinstance(row_id, bool) else None,
        )
    except (catalog.CatalogError, sale_items.ChangeError) as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), getattr(e, "status", 400)
    if result["changed"]:
        names = {
            i: n
            for i, n in db.session.execute(
                select(Sku.id, Sku.code).where(Sku.id.in_([result["from"], result["to"]]))
            )
        }
        if result["picked"]:
            stage = sale.order.status.value if sale.order is not None else "picking"
            what = {"picking": "being picked"}.get(stage, stage)
            old = names[result["from"]]
            pipeline.open_review(
                sale.organization_id,
                pipeline.SWAPPED_AFTER_PICKING,
                f"{sale.buyer_username}'s {sale.quantity} × {old} was changed to "
                f"{names[result['to']]} after its order was already {what}. Swap it in the "
                f"package, and put the {old} back on the shelf: it is already back in stock.",
                show_id=sale.show_id,
                sale_id=sale.id,
                dedupe=False,  # one note per change: each is another unit to swap
            )
        audit.record(
            g.u.organization_id,
            "sale.product_changed",
            user=g.u,
            target_type="sale",
            target_id=sale.id,
            details={
                "buyer": sale.buyer_username,
                "from": names[result["from"]],
                "to": names[result["to"]],
                "picked": result["picked"],
                # How many units of the old product went back in stock at the change.
                "restocked": result["restocked"],
            },
        )
    db.session.commit()
    return jsonify({"sale": _fresh(sale), **result})


def _fresh(sale: Sale) -> dict:
    """The sale as it now stands, with every product it holds (the rows just changed)."""
    db.session.refresh(sale)
    sale.open_items  # noqa: B018 - load them, so the answer lists them
    sale.open_gifts  # noqa: B018 - and its gifts
    return serializers.sale(sale)


@bp.patch("/sales/<int:sale_id>/allowed")
@require("review.act")
def set_sale_allowed(sale_id: int):
    """How many products this one win may hold (a "two for one" nobody typed in chat). The
    pick worker takes that many of the winner's spots."""
    sale = db.session.get(Sale, sale_id)
    if sale is None or sale.organization_id != g.u.organization_id:
        return jsonify({"error": "sale not found"}), 404
    d = _body()
    if "products" not in d:
        return jsonify({"error": "Say how many products this sale may hold."}), 400
    try:
        before = offers.set_allowed(sale, d["products"])
    except offers.OfferError as e:
        return jsonify({"error": str(e)}), e.status
    if before != sale.products_allowed:
        audit.record(
            g.u.organization_id,
            "sale.products_allowed",
            user=g.u,
            target_type="sale",
            target_id=sale.id,
            details={
                "buyer": sale.buyer_username,
                "before": before,
                "after": sale.products_allowed,
            },
        )
    db.session.commit()
    return jsonify({"saleId": sale.id, "productsAllowed": sale.products_allowed})


def _packers_note(sale: Sale, text: str) -> None:
    pipeline.open_review(
        sale.organization_id,
        pipeline.SWAPPED_AFTER_PICKING,
        text,
        show_id=sale.show_id,
        sale_id=sale.id,
        dedupe=False,  # one note per change: each is another unit to deal with
    )


@bp.post("/sales/<int:sale_id>/products")
@require("review.act")
def add_sale_product(sale_id: int):
    """Give a standing sale one more product (a "two for one"): it leaves the shelf like the
    first; the price the buyer paid does not change."""
    sale = db.session.get(Sale, sale_id)
    if sale is None or sale.organization_id != g.u.organization_id:
        return jsonify({"error": "sale not found"}), 404
    d = _body()
    sku_id = _whole(d.get("skuId"))
    if not sku_id:
        return jsonify({"error": "Choose a product."}), 400
    quantity = d.get("quantity", 1)
    try:
        sku = catalog.get_sku(g.u.organization_id, sku_id)
        result = sale_items.add(
            sale, sku, actor=Actor.user(g.u), quantity=quantity, reason="product added"
        )
    except (catalog.CatalogError, sale_items.ChangeError) as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), getattr(e, "status", 400)
    if result["picked"]:
        _packers_note(
            sale,
            f"{sale.buyer_username}'s order got {result['quantity']} × {sku.code} more after "
            "it was already being picked. Add it to the package.",
        )
    audit.record(
        g.u.organization_id,
        "sale.product_added",
        user=g.u,
        target_type="sale",
        target_id=sale.id,
        details={
            "buyer": sale.buyer_username,
            "product": sku.code,
            "quantity": result["quantity"],
            "picked": result["picked"],
        },
    )
    db.session.commit()
    return jsonify({"sale": _fresh(sale), **result})


@bp.delete("/sales/<int:sale_id>/products/<int:row_id>")
@require("review.act")
def remove_sale_product(sale_id: int, row_id: int):
    """Take one product off a sale that holds several; its stock goes back."""
    sale = db.session.get(Sale, sale_id)
    if sale is None or sale.organization_id != g.u.organization_id:
        return jsonify({"error": "sale not found"}), 404
    try:
        result = sale_items.remove(sale, row_id, actor=Actor.user(g.u), reason="product removed")
    except sale_items.ChangeError as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), e.status
    code = db.session.scalar(select(Sku.code).where(Sku.id == result["skuId"]))
    if result["picked"]:
        _packers_note(
            sale,
            f"{result['quantity']} × {code} was taken off {sale.buyer_username}'s order after "
            "it was already being picked. Take it out of the package and count it back in "
            "Inventory.",
        )
    audit.record(
        g.u.organization_id,
        "sale.product_removed",
        user=g.u,
        target_type="sale",
        target_id=sale.id,
        details={"buyer": sale.buyer_username, "product": code, "picked": result["picked"]},
    )
    db.session.commit()
    return jsonify({"sale": _fresh(sale), **result})


def _changing_just_now():
    """A deadlock with a cancel or decline of the same sale: Postgres rolled this request back
    whole (no unit moved), so it can simply be sent again."""
    db.session.rollback()
    return jsonify({"error": "This sale was changing just now. Try again in a moment."}), 409


def _gift_sale(sale_id: int) -> Sale | None:
    sale = db.session.get(Sale, sale_id)
    return sale if sale is not None and sale.organization_id == g.u.organization_id else None


@bp.post("/sales/<int:sale_id>/gift-items")
@require("review.act")
def add_sale_gift(sale_id: int):
    """Give the buyer a product from stock as a gift with this win (the 🎁 button). One unit
    leaves the shelf; the price and the win's money do not change. `requestId` makes a retry
    harmless."""
    sale = _gift_sale(sale_id)
    if sale is None:
        return jsonify({"error": "sale not found"}), 404
    d = _body()
    sku_id = _whole(d.get("skuId"))
    if not sku_id:
        return jsonify({"error": "Choose a product."}), 400
    try:
        sku = catalog.get_sku(g.u.organization_id, sku_id)
        result = sale_gifts.add(
            sale,
            sku,
            actor=Actor.user(g.u),
            user_id=g.u.id,
            request_id=d.get("requestId"),
        )
    except (catalog.CatalogError, sale_gifts.GiftError, InventoryError) as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), getattr(e, "status", 400)
    except OperationalError:
        return _changing_just_now()
    if not result["replayed"]:
        if result["picked"]:
            _packers_note(
                sale,
                f"{sale.buyer_username}'s order got a gift, {sku.code}, after it was already "
                "being picked. Add it to the package.",
            )
        audit.record(
            g.u.organization_id,
            "sale.gift_added",
            user=g.u,
            target_type="sale",
            target_id=sale.id,
            details={
                "buyer": sale.buyer_username,
                "product": sku.code,
                "picked": result["picked"],
            },
        )
    db.session.commit()
    return jsonify({"sale": _fresh(sale), **result})


@bp.put("/sales/<int:sale_id>/gift-items/<int:gift_id>")
@require("review.act")
def change_sale_gift(sale_id: int, gift_id: int):
    """Give another product as that gift: the old unit goes back, a new one leaves."""
    sale = _gift_sale(sale_id)
    if sale is None:
        return jsonify({"error": "sale not found"}), 404
    sku_id = _whole(_body().get("skuId"))
    if not sku_id:
        return jsonify({"error": "Choose a product."}), 400
    try:
        sku = catalog.get_sku(g.u.organization_id, sku_id)
        result = sale_gifts.change(sale, gift_id, sku, actor=Actor.user(g.u), user_id=g.u.id)
    except (catalog.CatalogError, sale_gifts.GiftError, InventoryError) as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), getattr(e, "status", 400)
    except OperationalError:
        return _changing_just_now()
    if result["changed"]:
        names = dict(
            db.session.execute(
                select(Sku.id, Sku.code).where(Sku.id.in_([result["from"], result["to"]]))
            ).all()
        )
        if result["picked"]:
            _packers_note(
                sale,
                f"{sale.buyer_username}'s gift {names[result['from']]} was changed to "
                f"{names[result['to']]} after its order was already being picked. Swap it in "
                f"the package, and put the {names[result['from']]} back on the shelf: it is "
                "already back in stock.",
            )
        audit.record(
            g.u.organization_id,
            "sale.gift_changed",
            user=g.u,
            target_type="sale",
            target_id=sale.id,
            details={
                "buyer": sale.buyer_username,
                "from": names[result["from"]],
                "to": names[result["to"]],
                "picked": result["picked"],
            },
        )
    db.session.commit()
    return jsonify({"sale": _fresh(sale), **result})


@bp.delete("/sales/<int:sale_id>/gift-items/<int:gift_id>")
@require("review.act")
def remove_sale_gift(sale_id: int, gift_id: int):
    """Take a gift off: its unit goes back on the shelf."""
    sale = _gift_sale(sale_id)
    if sale is None:
        return jsonify({"error": "sale not found"}), 404
    try:
        result = sale_gifts.remove(sale, gift_id, actor=Actor.user(g.u), user_id=g.u.id)
    except (sale_gifts.GiftError, InventoryError) as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), getattr(e, "status", 400)
    except OperationalError:
        return _changing_just_now()
    if result["changed"]:
        code = db.session.scalar(select(Sku.code).where(Sku.id == result["skuId"]))
        if result["picked"]:
            _packers_note(
                sale,
                f"The gift {code} was taken off {sale.buyer_username}'s order after it was "
                "already being picked. Take it out of the package: it is already back in "
                "stock, so do not count it in again.",
            )
        audit.record(
            g.u.organization_id,
            "sale.gift_removed",
            user=g.u,
            target_type="sale",
            target_id=sale.id,
            details={
                "buyer": sale.buyer_username,
                "product": code,
                "picked": result["picked"],
            },
        )
    db.session.commit()
    return jsonify({"sale": _fresh(sale), **result})


@bp.post("/shows/<int:show_id>/reconcile")
@require("orders.reconcile")
def reconcile_show(show_id: int):
    show = db.session.get(Show, show_id)
    if show is None or show.organization_id != g.u.organization_id:
        return jsonify({"error": "show not found"}), 404
    ratelimit.per_user("reconcile", g.u.id, 30, 600)
    d = _body()
    text = d.get("csv") or ""
    if not isinstance(text, str) or not text.strip():
        return jsonify({"error": "paste or upload the payment CSV"}), 400
    p = reconcile.hold_for_whatnot(reconcile.plan(show, reconcile.parse_csv(text)))
    if d.get("apply"):
        import_id = uuid.uuid4().hex[:12]
        reconcile.apply(show, p, actor=Actor.user(g.u), user=g.u, import_id=import_id)
        audit.record(
            g.u.organization_id,
            "payments.reconciled",
            user=g.u,
            target_type="show",
            target_id=show.id,
            details=p.summary,
        )
        db.session.commit()
    else:
        db.session.rollback()
    return jsonify(
        {
            "rows": [serializers.reconcile_row(r) for r in p.rows],
            "uncovered": p.uncovered,
            "summary": p.summary,
            "applied": bool(d.get("apply")),
        }
    )
