from datetime import UTC, datetime, timedelta

from flask import Blueprint, g, jsonify, request
from sqlalchemy import func, literal_column, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import selectinload

from .. import serializers
from ..auth import require
from ..db import db
from ..models import (
    ChatMessage,
    EventKind,
    Job,
    ParsedEvent,
    ReviewItem,
    ReviewStatus,
    Sale,
    SaleItem,
    Show,
    Sku,
    WhatnotShow,
)
from ..services import (
    audit,
    jobs,
    orders,
    picks,
    pipeline,
    ratelimit,
    recordings,
    sale_chat,
    sale_mode,
    shelf_layouts,
    shelves,
    show_merge,
    show_pulse,
    show_score,
)
from ..services.whatnot import WhatnotError, connection, showend
from ..services.whatnot import catalog as whatnot_catalog
from ..services.whatnot import orders as whatnot_orders
from ..services.whatnot import sync as whatnot_sync

bp = Blueprint("shows", __name__)


def _counts(show_ids: list[int]) -> dict[int, int]:
    if not show_ids:
        return {}
    rows = db.session.execute(
        select(ChatMessage.show_id, func.count())
        .where(ChatMessage.show_id.in_(show_ids))
        .group_by(ChatMessage.show_id)
    ).all()
    return {sid: n for sid, n in rows}


def _sale_counts(show_ids: list[int]) -> dict[int, int]:
    """Every sale on the show, whatever its status: a show whose sales were all cancelled
    still had sales."""
    if not show_ids:
        return {}
    rows = db.session.execute(
        select(Sale.show_id, func.count()).where(Sale.show_id.in_(show_ids)).group_by(Sale.show_id)
    ).all()
    return {sid: n for sid, n in rows}


# A show this recent may be on air with its first lines still to come: never called empty.
EMPTY_AFTER = timedelta(hours=12)


def _show_or_404(show_id: int) -> Show | None:
    show = db.session.get(Show, show_id)
    return show if show and show.organization_id == g.u.organization_id else None


@bp.get("/<int:show_id>/laptop-data")
@require("shows.delete", heavy=True)
def laptop_data(show_id: int):
    """What deleting the show's laptop data would remove and keep (owner only)."""
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    out = recordings.preview(show)
    db.session.rollback()  # a preview never writes
    return jsonify(out)


@bp.delete("/<int:show_id>/laptop-data")
@require("shows.delete")
def delete_laptop_data(show_id: int):
    """Delete what a laptop recorded for the show, never Whatnot's own data (owner only;
    services/recordings.py). Cannot be undone, so the request must say "delete"."""
    body = request.get_json(silent=True) or {}
    if body.get("confirm") != "delete":
        return jsonify({"error": 'Type "delete" to confirm.'}), 400
    try:
        result = recordings.delete_laptop_data(g.u.organization_id, show_id, user=g.u)
    except recordings.RecordingError as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), e.status
    except pipeline.ReviewError as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), e.status
    except OperationalError:
        # A deadlock with the parser or another delete taking the same buyers' locks:
        # Postgres rolled this one back, nothing changed.
        db.session.rollback()
        return jsonify({"error": "These sales were changing just now. Try again in a minute."}), 409
    db.session.commit()
    return jsonify(result)


def _whatnot_show_or_404(show_id: int) -> WhatnotShow | None:
    show = _show_or_404(show_id)
    if show is None or show.whatnot_show_id is None:
        return None
    return db.session.get(WhatnotShow, show.whatnot_show_id)


@bp.get("/<int:show_id>/merge")
@require("shows.merge", heavy=True)
def merge_preview(show_id: int):
    """What merging the app shows of this show's Whatnot show into one would move (owner
    only; services/show_merge.py)."""
    ws = _whatnot_show_or_404(show_id)
    if ws is None:
        return jsonify({"error": "show not found"}), 404
    out = show_merge.preview(ws)
    db.session.rollback()  # a preview never writes
    return jsonify(out)


@bp.post("/<int:show_id>/merge")
@require("shows.merge")
def merge(show_id: int):
    """Merge the app shows of this show's Whatnot show into one (owner only). It cannot be
    undone, so the request must say "merge"."""
    body = request.get_json(silent=True) or {}
    if body.get("confirm") != "merge":
        return jsonify({"error": "Confirm the merge to go on."}), 400
    ws = _whatnot_show_or_404(show_id)
    if ws is None:
        return jsonify({"error": "show not found"}), 404
    try:
        result = show_merge.merge(ws, user=g.u, wait=False)
    except show_merge.MergeError as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), e.status
    except OperationalError:
        # A deadlock with the parser or Whatnot's orders: Postgres rolled this one back.
        db.session.rollback()
        return jsonify({"error": "These sales were changing just now. Try again in a minute."}), 409
    db.session.commit()
    return jsonify(result)


@bp.get("")
@require("shows.view")
def list_shows():
    shows = db.session.scalars(
        select(Show)
        .where(Show.organization_id == g.u.organization_id)
        .options(selectinload(Show.whatnot_show))
        .order_by(Show.started_at.desc())
        .limit(200)
    ).all()
    ids = [s.id for s in shows]
    counts = _counts(ids)
    sold = _sale_counts(ids)
    modes = sale_mode.of_shows(list(shows))
    recent = datetime.now(UTC) - EMPTY_AFTER
    return jsonify(
        {
            "shows": [
                {
                    **serializers.show(s, counts.get(s.id, 0), modes[s.id]),
                    "saleCount": sold.get(s.id, 0),
                    # No chat and no sale, and not just started: the list hides it until asked.
                    "empty": not counts.get(s.id) and not sold.get(s.id) and s.started_at < recent,
                }
                for s in shows
            ]
        }
    )


@bp.get("/scores")
@require("shows.view", heavy=True)
def list_scores():
    """How well the newest shows were read (services/show_score.py), by show id. Apart from
    the list itself, so the list never waits for it."""
    return jsonify({"scores": show_score.latest(g.u.organization_id)})


@bp.get("/<int:show_id>/score")
@require("shows.view")
def get_score(show_id: int):
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    return jsonify({"score": show_score.of_show(show)})


def _stats(show: Show) -> dict:
    events = dict(
        db.session.execute(
            select(ParsedEvent.kind, func.count())
            .where(ParsedEvent.show_id == show.id)
            .group_by(ParsedEvent.kind)
        ).all()
    )
    sales = dict(
        db.session.execute(
            select(Sale.status, func.count()).where(Sale.show_id == show.id).group_by(Sale.status)
        ).all()
    )
    open_reviews = db.session.scalar(
        select(func.count())
        .select_from(ReviewItem)
        .where(ReviewItem.show_id == show.id, ReviewItem.status == ReviewStatus.open)
    )
    job = db.session.scalar(
        select(Job)
        # Written as ix_jobs_kind_show's own expression, so the index serves it.
        .where(
            Job.kind == "parse_show",
            Job.payload.op("->>")(literal_column("'show_id'")) == str(show.id),
        )
        .order_by(Job.id.desc())
        .limit(1)  # a long show leaves one job per upload batch
    )
    return {
        "parsed": sum(events.values()),
        "events": {k.value: v for k, v in events.items()},
        "sales": {k.value: v for k, v in sales.items()},
        "openReviews": open_reviews or 0,
        # The job's own error (an exception line) stays in the worker log and the jobs table.
        "job": {"id": job.id, "status": job.status.value} if job else None,
    }


def _live_gaps(show: Show) -> list[dict]:
    from ..services.whatnot import watch

    ws = db.session.get(WhatnotShow, show.whatnot_show_id) if show.whatnot_show_id else None
    return watch.gaps_of(ws) if ws is not None else []


def _other_account(show: Show) -> dict | None:
    from ..services.whatnot import connection, sync

    if not sync.other_account(show):
        return None
    conn = connection.active(show.organization_id)
    return {"username": conn.username if conn is not None else None}


@bp.get("/<int:show_id>")
@require("shows.view")
def get_show(show_id: int):
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    return jsonify(
        {
            "show": serializers.show(show, _counts([show.id]).get(show.id, 0)),
            "stats": _stats(show),
            # Laptops whose clock is out for this show: winners' picks are then not suggested.
            "clockProblems": sale_chat.clock_problems(show),
            # A winner's-pick show with no shelves laid out: no pick can be read from chat.
            "noShelves": (
                sale_mode.of_show(show)[0] == sale_mode.WINNERS_PICK and not shelves.spots(show)
            ),
            # More than one show here for its Whatnot show: the owner can merge them.
            "split": show_merge.split_of(show),
            # False: winners, items and payments all come from Whatnot's orders.
            "laptopNeeded": sale_mode.laptop_needed(
                sale_mode.of_show(show)[0], show.organization_id
            ),
            # While Whatnot says this show is live: no laptop recording it, one that began
            # late, or one whose chat stopped (`whatnot.watch`).
            "liveGaps": _live_gaps(show),
            # The recording's own page names a Whatnot show the connected account does not
            # list: the connected account's name when so, else null.
            "otherAccount": _other_account(show),
        }
    )


@bp.get("/<int:show_id>/pulse")
@require("shows.view")
def get_pulse(show_id: int):
    """Is the show on now, and did its winnings change? A few cheap reads, no writes: the show
    page polls it (`web/src/lib/useShowPulse.ts`). Not `heavy`: it is meant to be hit often."""
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    return jsonify(show_pulse.pulse(show))


@bp.post("/<int:show_id>/parse")
@require("review.act")
def parse_now(show_id: int):
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    # A full parse of a long show is heavy: a shop gets a few a minute.
    ratelimit.per_org("parse", g.u.organization_id, 20, 60)
    reparse = bool((request.get_json(silent=True) or {}).get("reparse"))
    try:
        stats = pipeline.process_show(show.id, reparse=reparse)
    except pipeline.ParseBusy:
        db.session.rollback()
        return jsonify(
            {"error": "This show is being parsed right now. Try again in a few seconds."}
        ), 409
    audit.record(
        g.u.organization_id,
        "show.parsed",
        user=g.u,
        target_type="show",
        target_id=show.id,
        details=vars(stats),
    )
    db.session.commit()
    # After the parse and its audit line are saved: inline jobs (dev, e2e) run the apply at once.
    pipeline.ask_orders(show.id, stats)
    db.session.commit()
    return jsonify(_stats(show))


@bp.post("/<int:show_id>/ai-audit")
@require("review.act")
def ai_audit(show_id: int):
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    from ..services import supervisor

    if not supervisor.status(g.u.organization_id)["enabled"]:
        return jsonify({"error": "AI checks are not turned on for this shop"}), 409
    # Each audit is a paid call to the AI vendor.
    ratelimit.per_org("ai-audit", g.u.organization_id, 30, 3600)
    supervisor.schedule_audit(show, delay_s=0)
    audit.record(
        g.u.organization_id,
        "show.ai_audit_requested",
        user=g.u,
        target_type="show",
        target_id=show.id,
    )
    db.session.commit()
    return jsonify(_stats(show))


@bp.get("/<int:show_id>/shelves")
@require("shows.view")
def get_shelves(show_id: int):
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    wins = shelf_layouts.has_wins(show)
    return jsonify(
        {
            "shelves": shelves.read(show),
            # The shelving units the show uses: the shop's, as it was when the show was last
            # on (services/shelf_layouts.py). Read only: people lay out the shop's shelves
            # (/api/shelves).
            "layout": shelf_layouts.show_layout(show),
            "hasWins": wins,
            # The spots a winner typed after their win; null when the laptops' clocks cannot
            # tell who typed what.
            "typedSpots": shelf_layouts.typed_spots(show) if wins else [],
        }
    )


@bp.post("/<int:show_id>/mode")
@require("review.act")
def set_mode(show_id: int):
    """How this show sells: `mode` is "winners_pick" or "listing", or null to follow the
    shop's usual way again. Every recording of the same Whatnot show gets the same answer."""
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or "mode" not in body:
        return jsonify({"error": "Say how this show is sold."}), 400
    try:
        before, now = sale_mode.set_show(show, body["mode"])
        shelf_layouts.catch_up(show.organization_id)
    except sale_mode.ModeError as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), e.status
    audit.record(
        g.u.organization_id,
        "show.mode",
        user=g.u,
        target_type="show",
        target_id=show.id,
        details={"mode": now, "was": before, "own": body["mode"] is not None},
    )
    db.session.commit()
    return jsonify({"show": serializers.show(show, _counts([show.id]).get(show.id, 0))})


@bp.get("/<int:show_id>/events")
@require("shows.view")
def events(show_id: int):
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    kind = request.args.get("kind") or ""
    limit = max(1, min(request.args.get("limit", 200, type=int) or 200, 1000))
    if kind and kind not in {k.value for k in EventKind}:
        return jsonify({"error": f"unknown kind {kind!r}"}), 400
    q = (
        select(ParsedEvent)
        .where(ParsedEvent.show_id == show.id)
        .options(selectinload(ParsedEvent.message))
    )
    q = (
        q.where(ParsedEvent.kind == EventKind(kind))
        if kind
        else q.where(ParsedEvent.kind != EventKind.chatter)
    )
    total = db.session.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.session.scalars(
        q.join(ChatMessage, ChatMessage.id == ParsedEvent.message_id)
        .order_by(ChatMessage.seq)
        .limit(limit)
    ).all()
    return jsonify({"total": total, "events": [serializers.event(e) for e in rows]})


@bp.get("/<int:show_id>/sales")
@require("shows.view")
def sales(show_id: int):
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    rows = db.session.scalars(
        select(Sale)
        .where(Sale.show_id == show.id)
        .options(
            selectinload(Sale.sku).selectinload(Sku.product),
            selectinload(Sale.event).selectinload(ParsedEvent.message),
            selectinload(Sale.show),
            # Each sale's products and its buyer's order status: "Change product" is offered
            # from this list exactly as the Orders page offers it.
            selectinload(Sale.open_items).selectinload(SaleItem.sku).selectinload(Sku.product),
            selectinload(Sale.order),
        )
        .order_by(Sale.id)
    ).all()
    chat = sale_chat.around(rows)
    # What a person can settle from this list, next to the chat: each sale's open question
    # (a win with no product is named here, through Review's own resolve), whether Whatnot
    # says it is paid with its product still to pick, and whether it is settled with none.
    reviews = orders.open_reviews(s.id for s in rows)
    to_pick = orders.to_pick_ids(s.id for s in rows)
    settled = orders.settled_unnamed_ids(rows)
    retried = orders.paid_on_retry(rows)  # declined, then paid on a retry: not a decline
    buy_now = orders.buy_it_now_ids(rows)
    sale_mode.prime({show.id})
    whatnot_catalog.prime_listings([s for s in rows if s.sku_id is None and s.external_order_id])
    return jsonify(
        {
            "sales": [
                serializers.sale(
                    s,
                    chat[s.id],
                    review=reviews.get(s.id),
                    to_pick=s.id in to_pick,
                    not_ours=s.id in settled,
                    retried_by=retried.get(s.id),
                    buy_now=s.id in buy_now,
                )
                for s in rows
            ]
        }
    )


@bp.get("/<int:show_id>/messages")
@require("shows.view")
def messages(show_id: int):
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    q = (request.args.get("q") or "").strip()[:200]
    if q:
        ratelimit.per_user("chat-search", g.u.id, 120, 60)
    limit = max(1, min(request.args.get("limit", 200, type=int) or 200, 1000))
    offset = max(request.args.get("offset", 0, type=int) or 0, 0)
    stmt = select(ChatMessage).where(ChatMessage.show_id == show.id)
    if q:
        stmt = stmt.where(ChatMessage.raw_text.ilike(f"%{q}%"))
    total = db.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.session.scalars(stmt.order_by(ChatMessage.seq).offset(offset).limit(limit)).all()
    return jsonify(
        {
            "total": total,
            "messages": [
                {
                    "id": m.id,
                    "seq": m.seq,
                    "username": m.username,
                    "body": m.body,
                    "rawText": m.raw_text,
                    "capturedAt": m.captured_at.isoformat(),
                }
                for m in rows
            ],
        }
    )


@bp.get("/<int:show_id>/messages/picks")
@require("shows.view", heavy=True)
def message_picks(show_id: int):
    """The chat lines where a winner picked a product (shelves.picked_lines), so the Messages
    tab can mark them. Read once per show visit, apart from the paged lines: it reads every
    win's chat."""
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    return jsonify({"messageIds": shelves.picked_lines(show)})


# ---------- Whatnot's own record of the show ----------

WHATNOT_REFRESH_PER_10_MIN = 10  # each one pages through Whatnot's orders


@bp.errorhandler(WhatnotError)
def whatnot_error(e: WhatnotError):
    db.session.rollback()
    return jsonify({"error": e.words}), e.http_status


@bp.errorhandler(whatnot_orders.OrdersError)
def whatnot_orders_error(e):
    db.session.rollback()
    return jsonify({"error": str(e)}), e.status


def _whatnot_view(show: Show) -> dict:
    org_id = show.organization_id
    conn = connection.active(org_id)
    if conn is None:
        return {"connected": False}
    ws = whatnot_orders.whatnot_show_of(show)
    day = show.started_at
    choices = db.session.scalars(
        select(WhatnotShow)
        .where(
            WhatnotShow.organization_id == org_id,
            WhatnotShow.status.in_(("live", "stopped", "ended")),
        )
        .order_by(
            func.abs(
                func.extract(
                    "epoch",
                    func.coalesce(WhatnotShow.started_at, WhatnotShow.scheduled_start_at) - day,
                )
            ).nulls_last()
        )
        .limit(12)
    ).all()
    out = {
        "connected": True,
        "mode": conn.orders_mode,
        "link": show.whatnot_link,
        "show": serializers.whatnot_show(ws, showend.ending(ws)) if ws is not None else None,
        "choices": [serializers.whatnot_show(c) for c in choices],
        "complete": False,
        "info": None,
        "summary": {},
        "rows": [],
        "uncovered": [],
    }
    if ws is None:
        return out
    result = whatnot_orders.compare(show)
    plan = result["plan"]
    uncovered = (
        db.session.scalars(
            select(Sale)
            .where(Sale.id.in_(plan.uncovered))
            .options(selectinload(Sale.sku), selectinload(Sale.show))
            .order_by(Sale.id)
        ).all()
        if plan.uncovered
        else []
    )
    out.update(
        complete=result["complete"],
        info=result["info"],
        summary=plan.summary,
        rows=[serializers.reconcile_row(r) for r in plan.rows],
        uncovered=[
            {
                "saleId": s.id,
                "buyer": s.buyer_username,
                "item": s.item_text or (s.sku.code if s.sku else ""),
                "quantity": s.quantity,
                "priceCents": s.price_cents,
                "status": s.status.value,
            }
            for s in uncovered
        ],
    )
    return out


@bp.get("/<int:show_id>/whatnot")
@require("orders.view", heavy=True)
def whatnot_compare(show_id: int):
    """Whatnot's orders for the show next to the app's sales: what applying them would do."""
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    out = _whatnot_view(show)
    db.session.rollback()  # a comparison never writes
    return jsonify(out)


@bp.post("/<int:show_id>/whatnot/link")
@require("orders.reconcile")
def whatnot_link(show_id: int):
    """Say by hand which Whatnot show this recording is of (or that it is of none)."""
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    if show.whatnot_link == "made":
        return jsonify({"error": "this show was made from the Whatnot show itself"}), 409
    target = (request.get_json(silent=True) or {}).get("whatnotShowId")
    ws = None
    if target is not None:
        ws = db.session.get(WhatnotShow, target) if isinstance(target, int) else None
        if ws is None or ws.organization_id != g.u.organization_id:
            return jsonify({"error": "that Whatnot show was not found"}), 404
    # A link is not chat arriving: the show's "last update" stays as it was.
    # Never a merge: one show made for the same Whatnot show stays until the owner merges
    # them on the show page (services/show_merge.py), with its preview.
    whatnot_sync.tie(show, ws.id if ws is not None else None, "manual")
    audit.record(
        g.u.organization_id,
        "whatnot.show_linked",
        user=g.u,
        target_type="show",
        target_id=show.id,
        details={"title": ws.title if ws is not None else None},
    )
    db.session.commit()
    return jsonify(_whatnot_view(show))


@bp.post("/<int:show_id>/whatnot/refresh")
@require("orders.reconcile")
def whatnot_refresh(show_id: int):
    """Read the show's orders from Whatnot again, now."""
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    ws = whatnot_orders.whatnot_show_of(show)
    if ws is None:
        return jsonify({"error": "This show is not matched to a show on Whatnot yet."}), 409
    ratelimit.per_org("whatnot-refresh", g.u.organization_id, WHATNOT_REFRESH_PER_10_MIN, 600)
    job = jobs.enqueue(
        "whatnot_sync_show",
        {
            "org_id": show.organization_id,
            "whatnot_show_id": ws.whatnot_id,
            "connection_id": ws.connection_id,  # the show's own account reads it
        },
        org_id=show.organization_id,
        dedupe_key=f"whatnot_sync_show:{show.organization_id}:{ws.whatnot_id}",
    )
    db.session.commit()
    job = db.session.get(Job, job.id)
    if job is not None and job.error:  # ran at once (no worker) and Whatnot refused or failed
        return jsonify({"error": "Whatnot could not be read just now. Try again in a minute."}), 502
    queued = job is not None and job.status.value != "done"
    return jsonify({**_whatnot_view(_show_or_404(show_id)), "queued": queued})


@bp.post("/<int:show_id>/whatnot/apply")
@require("orders.reconcile")
def whatnot_apply(show_id: int):
    """Apply Whatnot's orders to the show's sales: payments, cancellations, and a sale for
    each paid order the app has none for."""
    show = _show_or_404(show_id)
    if show is None:
        return jsonify({"error": "show not found"}), 404
    ratelimit.per_user("reconcile", g.u.id, 30, 600)
    try:
        result = whatnot_orders.apply(show, user=g.u)
    except OperationalError as e:
        # Two transactions each waiting on a buyer the other holds (this, and another
        # show being read): Postgres stops one. Nothing was changed; say so and let the
        # person press again.
        db.session.rollback()
        if "deadlock" not in str(getattr(e, "orig", e)).lower():
            raise
        return jsonify(
            {"error": "The show is being read right now. Try again in a few seconds."}
        ), 409
    audit.record(
        g.u.organization_id,
        "whatnot.orders_applied",
        user=g.u,
        target_type="show",
        target_id=show.id,
        details=result["summary"],
    )
    db.session.commit()
    show = _show_or_404(show_id)
    # A show that is over: its winners' picks are read once they close (services/picks.py).
    picks.schedule(whatnot_orders.whatnot_show_of(show))
    db.session.commit()
    return jsonify({**_whatnot_view(show), "applied": result["summary"]})
