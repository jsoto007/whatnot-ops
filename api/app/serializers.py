from .models import AuditLog, Device, Invite, Organization, Show, User
from .services import activity, licence, rules, sale_mode
from .services.admin import is_protected
from .services.orders import LEFT_UNNAMED_REASON
from .services.permissions import allowed, clean_overrides, permissions_for


def organization(o: Organization) -> dict:
    return {
        "id": o.id,
        "name": o.name,
        "slug": o.slug,
        "hostUsername": o.host_username,
        # How the shop usually sells; a show can differ (services/sale_mode.py).
        "saleMode": o.sale_mode,
        # Whether a winner's pick names the product by itself after the show (services/picks.py).
        "autoPick": o.auto_pick,
        # Whatnot names, besides the host, whose chat lines may set an offer on a lot.
        "trustedMods": list(o.trusted_mods or []),
        # False when the shop's shows need no laptop: one product per listing, and winners,
        # items and payments come from Whatnot's orders as they arrive.
        "laptopNeeded": sale_mode.laptop_needed(o.sale_mode, o.id),
    }


def user(u: User) -> dict:
    return {
        "id": u.id,
        "email": u.email,
        "name": u.name,
        "role": u.role.value,
        "disabled": u.disabled,
        "isAdmin": is_protected(u.email),
        "createdAt": u.created_at.isoformat(),
        "lastLoginAt": u.last_login_at.isoformat() if u.last_login_at else None,
        # What they may do (role plus what the owner set for them), and what was set apart.
        "permissions": permissions_for(u),
        "customPermissions": clean_overrides(u.permission_overrides),
    }


def me(u: User) -> dict:
    return {
        "user": user(u),
        "organization": organization(u.organization),
        "permissions": permissions_for(u),
        "licence": licence.status(u),
    }


def invite(i: Invite) -> dict:
    return {
        "id": i.id,
        "email": i.email,
        "role": i.role.value,
        "invitedBy": i.invited_by.name if i.invited_by else None,
        "expiresAt": i.expires_at.isoformat(),
        "pending": i.pending,
    }


def device(d: Device) -> dict:
    return {
        "id": d.id,
        "name": d.name,
        "keyPrefix": d.key_prefix,
        "createdAt": d.created_at.isoformat(),
        "lastSeenAt": d.last_seen_at.isoformat() if d.last_seen_at else None,
        "revoked": d.revoked_at is not None,
        "extensionVersion": d.extension_version,
        # Chat lines refused because they came from another seller's show (services/ingest.py).
        "otherChannelLines": d.other_channel_lines or 0,
        "otherChannelAt": d.other_channel_at.isoformat() if d.other_channel_at else None,
        # Who made the key; None for keys from before that was recorded (or the CLI).
        "createdBy": d.created_by.name if d.created_by else None,
        # A key made before 0018 by someone already disabled or demoted was not revoked
        # by it: say so, so the page does not read as if that key were covered.
        "makerLostAccess": d.created_by is not None
        and (d.created_by.disabled or not allowed(d.created_by, "devices.manage")),
    }


def audit_entry(a: AuditLog, target: str = "") -> dict:
    """Only words: the raw action code and details stay in the database
    (services/activity.py)."""
    return {
        "id": a.id,
        "at": a.created_at.isoformat(),
        "who": activity.who(a.action, a.actor_type, a.actor_label),
        "summary": activity.describe(a.action, a.details, target),
    }


def show(s: Show, message_count: int, mode: tuple[str, bool] | None = None) -> dict:
    """`mode`: (how the show sells, whether that was chosen for this show), when the caller
    looked it up for several shows at once (sale_mode.of_shows)."""
    sale_mode_, chosen = mode or sale_mode.of_show(s)
    return {
        "id": s.id,
        "key": s.show_key,
        "date": s.show_date.isoformat(),
        "startedAt": s.started_at.isoformat(),
        "updatedAt": s.updated_at.isoformat(),
        "sourceUrl": s.source_url,
        "messageCount": message_count,
        # The show's title on Whatnot, once the recording is matched to it; and whether a
        # laptop recorded it at all (False: the app made the show from Whatnot's own record).
        "title": s.whatnot_show.title if s.whatnot_show is not None else None,
        "recorded": s.whatnot_link != "made",
        # "winners_pick" or "listing"; `saleModeSet` False: it follows the shop's usual way.
        "saleMode": sale_mode_,
        "saleModeSet": chosen,
    }


def alias(a) -> dict:
    return {"id": a.id, "alias": a.alias}


def ounces(w) -> float | None:
    """A SKU's weight (Decimal, 0.01 oz) as a JSON number; null when not weighed."""
    return None if w is None else float(w)


def sku(s) -> dict:
    return {
        "id": s.id,
        "productId": s.product_id,
        "code": s.code,
        "name": s.name,
        "priceCents": s.price_cents,
        "weightOz": ounces(s.weight_oz),
        "onHand": s.on_hand,
        "reserved": s.reserved,
        "available": s.available,
        "short": s.short,
        "lowStockAt": s.low_stock_at,
        "low": s.available <= s.low_stock_at,
        "active": s.active,
        "aliases": [alias(a) for a in s.aliases],
    }


def product(p) -> dict:
    return {
        "id": p.id,
        "name": p.name,
        "notes": p.notes,
        "active": p.active,
        "skus": [sku(s) for s in p.skus],
    }


def movement(m, names: dict | None = None) -> dict:
    """`names`: user id -> name for the people in these rows (activity.user_names)."""
    return {
        "id": m.id,
        "kind": m.kind.value,
        "quantity": m.quantity,
        "sourceType": m.source_type,
        "sourceId": m.source_id,
        "reason": m.reason,
        "actor": activity.movement_actor(m.actor_type, m.actor_id, m.actor_label, names or {}),
        "onHandAfter": m.on_hand_after,
        "reservedAfter": m.reserved_after,
        "at": m.created_at.isoformat(),
    }


def import_row(r) -> dict:
    return {
        "item": r.item,
        "quantity": r.quantity,
        "skuCode": r.sku_code,
        "action": r.action,
        "before": r.before,
        "error": r.error,
    }


def event(e) -> dict:
    return {
        "id": e.id,
        "messageId": e.message_id,
        "seq": e.message.seq,
        "kind": e.kind.value,
        "buyer": e.buyer_username,
        "item": e.item_text,
        "quantity": e.quantity,
        "priceCents": e.price_cents,
        "auctionType": e.auction_type,
        "rule": e.rule,
        "confidence": e.confidence,
        "rawText": e.message.raw_text,
        "capturedAt": e.message.captured_at.isoformat(),
    }


def _products(s) -> list[dict] | None:
    from sqlalchemy import inspect

    from .services import sale_items

    if "open_items" in inspect(s).unloaded:
        return None
    return [
        {
            "rowId": p["rowId"],
            "quantity": p["quantity"],
            "shareCents": p["shareCents"],
            "sku": {
                "id": p["sku"].id,
                "code": p["sku"].code,
                "name": p["sku"].name,
                "productName": p["sku"].product.name,
            },
        }
        for p in sale_items.products(s)
    ]


def _order_status(s) -> str | None:
    from sqlalchemy import inspect

    if "order" in inspect(s).unloaded or s.order is None:
        return None
    return s.order.status.value


def _gift_items(s) -> list[dict] | None:
    """The gifts that go with this win (services/sale_gifts.py): a product taken from stock,
    free. Never part of its price. None where the caller did not load them."""
    from sqlalchemy import inspect

    if "open_gifts" in inspect(s).unloaded:
        return None
    return [
        {
            "id": gift.id,
            # Held for a declined card (Javier's call, 2026-12-07): out of stock, off the pick
            # list and the slips until the win is paid or cancelled.
            "heldSince": gift.held_since.isoformat() if gift.held_since else None,
            "sku": {
                "id": gift.sku.id,
                "code": gift.sku.code,
                "name": gift.sku.name,
                "productName": gift.sku.product.name,
            },
        }
        for gift in s.open_gifts
    ]


def _listing(s) -> dict | None:
    from .models import SaleStatus
    from .services.whatnot import catalog

    if s.sku_id is not None or s.status is not SaleStatus.detected or not s.external_order_id:
        return None
    row = catalog.listing_of_sale(s)
    if row is None:
        return None
    return {
        "title": row.title,
        "options": row.options,
        "linked": row.sku_id is not None,
        "off": row.link == "off",  # a person said it is none of ours
    }


def sale(
    s,
    chat: list[dict] | None = None,
    *,
    review=None,
    to_pick: bool | None = None,
    not_ours: bool | None = None,
    retried_by: int | None = None,
    buy_now: bool = False,
) -> dict:
    """`review` is the open review item waiting on this sale, when the caller looked it up.
    `to_pick`: whether Whatnot says it is paid while its product is still to pick
    (`orders.to_pick_ids`), when the caller looked it up; None otherwise. `not_ours`: whether
    it is settled with no product (`orders.settled_unnamed_ids`), likewise. `retried_by`: for
    a declined sale whose win was paid in a later Whatnot order, that payment's sale
    (`orders.paid_on_retry`), when the caller looked it up."""
    # A sale the app learnt of from Whatnot's order has no chat line: its order time.
    won = s.event.message.captured_at if s.event else s.ordered_at
    out = {
        "id": s.id,
        "showId": s.show_id,
        "showDate": s.show.show_date.isoformat(),
        "buyer": s.buyer_username,
        "sku": {
            "id": s.sku.id,
            "code": s.sku.code,
            "name": s.sku.name,
            "productName": s.sku.product.name,
        }
        if s.sku
        else None,
        # Every product of the sale, when it holds more than one ("two for one"), each with
        # its part of the price (services/sale_items.py). Only where the caller loaded them.
        "products": _products(s),
        # How many products a person allowed on this win (None: one, or the show's offers).
        "productsAllowed": s.products_allowed,
        # A win still waiting for its product: the Whatnot listing its order was for, so a
        # person can say "always use this product for this listing".
        "listing": _listing(s),
        "item": s.item_text,
        "itemTitle": rules.item_title(s.item_text or ""),
        "lot": rules.lot_number(s.item_text or ""),
        # False when the title names one lot of one show: "remember this name" is not offered.
        "rememberName": bool(s.item_text) and not rules.names_a_lot(s.item_text),
        # The title says the winner chooses ("CHOOSE ANY…"): every such lot is a different
        # product, so "name it once" for the similar lots is never offered.
        "choiceTitle": rules.is_choice_title(s.item_text or ""),
        # How the sale's show sells. In a winner's-pick show the product a person chooses
        # is that winner's pick, so the screens do not tick "remember this name" by default.
        "saleMode": sale_mode.of_show_id(s.show_id),
        "quantity": s.quantity,
        "priceCents": s.price_cents,
        "auctionType": s.auction_type,
        # How Whatnot's order says it was bought, when it was a "Buy it now" (the caller
        # looked it up: `orders.buy_it_now_ids`); else None.
        "saleType": "buy_it_now" if buy_now else None,
        "status": s.status.value,
        # Paid on Whatnot, product to pick: still `detected` here (no stock held until its
        # product is named), but not unpaid.
        "toPick": to_pick,
        # Paid on Whatnot, its listing is "Not one of ours" and a person ignored its question:
        # still `detected` here (no product, no stock), but settled; its order ships with it.
        "notOurs": not_ours,
        # Settled because it left in its buyer's parcel before anyone named its product
        # (`orders._left_unnamed`): the count is a person's to fix in Inventory.
        "leftUnnamed": bool(not_ours) and s.status_reason == LEFT_UNNAMED_REASON,
        # Declined, then paid on a retry: the win stands as this other sale, so the screens
        # never call this one a declined payment (`orders.paid_on_retry`).
        "paidOnRetry": retried_by,
        "statusReason": s.status_reason,
        "flagged": s.flagged,
        "giftCount": s.gift_count,
        # Products given with this win, taken from stock (never part of what it is worth).
        "giftItems": _gift_items(s),
        "orderId": s.order_id,
        # The buyer's order status, only where the caller loaded `Sale.order` (the show's
        # sales list: it decides whether "Change product" is offered). None otherwise.
        "orderStatus": _order_status(s),
        "externalOrderId": s.external_order_id,
        "paidAt": s.paid_at.isoformat() if s.paid_at else None,
        "seq": s.event.message.seq if s.event else None,
        "rawText": s.event.message.raw_text if s.event else None,
        "source": s.event.message.source
        if s.event
        else ("whatnot" if s.external_order_id and s.ordered_at else None),
        "wonAt": won.isoformat() if won else None,
        "review": (
            {
                "id": review.id,
                "reason": review.reason,
                # What the pick worker found once the show was over (services/picks.py).
                "pick": ((review.proposal or {}).get("pick") or {}).get("state"),
            }
            if review is not None
            else None
        ),
        "createdAt": s.created_at.isoformat(),
    }
    if chat is not None:
        out["chat"] = chat
    return out


def chat_message(m) -> dict:
    return {
        "id": m.id,
        "seq": m.seq,
        "username": m.username,
        "body": m.body,
        "rawText": m.raw_text,
        "capturedAt": m.captured_at.isoformat(),
    }


def review_item(
    r,
    context,
    shelf: dict | None = None,
    *,
    to_pick: set[int] | None = None,
    retried: dict[int, int] | None = None,
) -> dict:
    """`shelf`: the spot the winner named in chat, on a show with shelves (services/shelves.py).
    `to_pick`: the ids of the sales Whatnot says are paid with their product still to pick
    (`orders.to_pick_ids`), when the caller looked them up. `retried`: declined sale id → the
    sale of its paid retry (`orders.paid_on_retry`)."""
    return {
        "id": r.id,
        "showId": r.show_id,
        "showDate": r.show_id and context["show_date"],
        "reason": r.reason,
        "summary": r.summary,
        "source": r.source,
        "status": r.status.value,
        "proposal": r.proposal,
        "message": chat_message(r.message) if r.message else None,
        "context": [
            {"seq": m.seq, "username": m.username, "body": m.body} for m in context["lines"]
        ],
        "sale": sale(
            r.sale,
            to_pick=(r.sale.id in to_pick) if to_pick is not None else None,
            retried_by=(retried or {}).get(r.sale.id),
        )
        if r.sale
        else None,
        "shelf": shelf,
        "createdAt": r.created_at.isoformat(),
    }


def order(
    o,
    *,
    with_sales: bool = True,
    with_gifts: bool = False,
    reviews=None,
    parcel: dict | None = None,
    to_pick: set[int] | None = None,
    settled: set[int] | None = None,
    retried: dict[int, int] | None = None,
    buy_now: set[int] | None = None,
) -> dict:
    """`with_gifts` adds the buyer's gift lines for the show (one query; detail view only).
    `reviews` maps sale id → the open review item waiting on it (routes/orders looks them up).
    `to_pick`: the ids of the sales Whatnot says are paid with their product still to pick
    (`orders.to_pick_ids`, one query for the whole list). `settled`: the ids of the wins
    settled with no product (`orders.settled_unnamed_ids`, one query for the whole list).
    `retried`: declined sale id → the sale its paid retry made (`orders.paid_on_retry`)."""
    from .services.orders import gifts_for, verified

    standing = [
        s for s in o.sales if s.status.value in ("detected", "reserved", "paid", "fulfilled")
    ]
    return {
        "id": o.id,
        "showId": o.show_id,
        "showDate": o.show.show_date.isoformat(),
        "buyer": o.buyer_username,
        "status": o.status.value,
        "verified": verified(o, settled=settled),
        # Wins of this order paid on Whatnot whose product is still to pick: an "open" order
        # made only of these and paid items is waiting for picks, not for a payment.
        "toPick": sum(1 for x in o.sales if x.id in (to_pick or ())),
        "items": sum(s.quantity for s in standing),
        "totalCents": sum((s.price_cents or 0) * s.quantity for s in standing),
        "notes": o.notes,
        "tracking": o.tracking,
        # Where the parcel is, as Whatnot last said (services/whatnot/shipping.parcels_of);
        # None when Whatnot lists no parcel for this buyer, or the shop is not connected.
        "parcel": parcel,
        "pickedAt": o.picked_at.isoformat() if o.picked_at else None,
        "packedAt": o.packed_at.isoformat() if o.packed_at else None,
        "packedBy": o.packed_by,
        "shippedAt": o.shipped_at.isoformat() if o.shipped_at else None,
        "createdAt": o.created_at.isoformat(),
        "sales": [
            sale(
                s,
                review=(reviews or {}).get(s.id),
                to_pick=(s.id in to_pick) if to_pick is not None else None,
                not_ours=(s.id in settled) if settled is not None else None,
                retried_by=(retried or {}).get(s.id),
                buy_now=s.id in (buy_now or ()),
            )
            for s in o.sales
        ]
        if with_sales
        else None,
        "gifts": gifts_for(o) if with_gifts else None,
    }


def reconcile_row(r) -> dict:
    return {
        "buyer": r.buyer,
        "item": r.item,
        "quantity": r.quantity,
        "priceCents": r.price_cents,
        "status": r.status,
        "externalId": r.external_id,
        "action": r.action,
        "saleId": r.sale_id,
        "note": r.note,
    }


def whatnot_show(ws, ending=None) -> dict:
    """A show as Whatnot has it. `id` is the app's row id (never Whatnot's own). With its
    `ending` (services/whatnot/showend.py), `assumedEnd` says when the app treats the show as
    over although Whatnot gave no end time: {by: "time" (12 hours after it began) or
    "laptop" (the show laptop saw the page move on), at}; None otherwise."""
    start = ws.started_at or ws.scheduled_start_at
    out = {
        "id": ws.id,
        "title": ws.title,
        "status": ws.status,
        "startsAt": start.isoformat() if start else None,
        "endedAt": ws.ended_at.isoformat() if ws.ended_at else None,
        "url": ws.url,
        "ordersReadAt": ws.orders_synced_at.isoformat() if ws.orders_synced_at else None,
    }
    if ending is not None:
        assumed = ending.over and ending.by in ("time", "laptop")
        out["assumedEnd"] = (
            {"by": ending.by, "at": ending.at.isoformat() if ending.at else None}
            if assumed
            else None
        )
    return out
