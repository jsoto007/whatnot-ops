"""The shop's shelving units, the one layout every show uses until a person changes it, and
copying units into it from a show (services/shelf_layouts.py). What one show used is read at
/api/shows/<id>/shelves; nobody lays out a show apart from the shop."""

from flask import Blueprint, g, jsonify, request

from ..auth import require
from ..db import db
from ..models import Show
from ..services import audit, shelf_layouts
from ..services.shelves import ShelfError

bp = Blueprint("shelves", __name__)


def _spots(layout: dict) -> int:
    """How many spots hold a product."""
    return sum(1 for u in layout["units"] for row in u["shelves"] for s in row if s["skuId"])


def _version(body: dict):
    version = body.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 0:
        raise ShelfError("Send the version of the shelves you changed.")
    return version


# A save names at most one pick per spot of every show on now: far fewer than this.
MAX_ACKNOWLEDGED = 2000


def _acknowledged(body: dict) -> frozenset[str]:
    """The winners' picks the person was shown and saved anyway (`PicksMoved`): none at first."""
    given = body.get("acknowledged", [])
    if not (
        isinstance(given, list)
        and len(given) <= MAX_ACKNOWLEDGED
        and all(isinstance(x, str) and len(x) <= 64 for x in given)
    ):
        raise ShelfError("Send the picks you were shown as a list.")
    return frozenset(given)


def _refused(e: ShelfError):
    """Nothing of the save is kept. A save that changes winners' picks answers with them
    (`PicksMoved.payload`), so the page can ask the person."""
    db.session.rollback()
    return jsonify({"error": str(e), **getattr(e, "payload", {})}), e.status


@bp.get("")
@require("shows.view")
def get_shop():
    """The layout, and the shows on now that have wins (`live_picks`), for the page's note."""
    org_id = g.u.organization_id
    return jsonify(
        {"layout": shelf_layouts.shop_layout(org_id), **shelf_layouts.live_picks(org_id)}
    )


@bp.get("/board")
@require("shows.view", heavy=True)
def live_board():
    """The live board, read again every few seconds while it is open: for each show on now, its
    shelves and how many wins took each spot so far (`shelf_layouts.board`)."""
    return jsonify({"boards": shelf_layouts.board(g.u.organization_id)})


@bp.put("")
@require("review.act")
def save_shop():
    """Lay out the shop's own shelving units: {version, units, acknowledged?}, the whole layout.
    A save that changes what a winner of a show on now typed is answered 409 with those picks
    (`picksMoved`) and writes nothing; sent again with their keys in `acknowledged`, it saves."""
    body = request.get_json(silent=True) or {}
    try:
        layout, changed = shelf_layouts.save_shop(
            g.u.organization_id,
            shelf_layouts.parse(body.get("units")),
            version=_version(body),
            user_id=g.u.id,
            acknowledged=_acknowledged(body),
        )
    except ShelfError as e:
        return _refused(e)
    details = {"units": len(layout["units"]), "spots": _spots(layout)}
    if changed:
        # How many, for the activity sentence; which (show, spot, product before > after), so
        # what a winner's typed spot named can be told afterwards.
        details["picksChanged"] = len(changed)
        details["picks"] = changed
    audit.record(
        g.u.organization_id,
        "shelves.saved",
        user=g.u,
        target_type="organization",
        target_id=g.u.organization_id,
        details=details,
    )
    db.session.commit()
    return jsonify({"layout": layout})


@bp.get("/sources")
@require("shows.view")
def copy_sources():
    """Where units can be copied from: the shop's layout, then the newest shows with units."""
    return jsonify({"sources": shelf_layouts.sources(g.u.organization_id)})


def _end(given, what: str) -> Show | None:
    """ "shop" → None (the shop's layout); a show id → that show of this shop."""
    if given == "shop":
        return None
    if isinstance(given, int) and not isinstance(given, bool):
        show = db.session.get(Show, given)
        if show is not None and show.organization_id == g.u.organization_id:
            return show
    raise ShelfError(f"Say which layout to copy {what}: the shop's, or a show of this shop.")


@bp.post("/copy")
@require("review.act")
def copy():
    """Copy shelving units into the shop's layout: {from: "shop" | show id, letters?: ["A"],
    products: bool, acknowledged?} (`to`, when sent, is "shop"). They come at the end under the
    next free letters, and reach the shows on now like any save of the shop's, asking first the
    same way when that changes a winner's pick."""
    body = request.get_json(silent=True) or {}
    try:
        source = _end(body.get("from"), "from")
        if body.get("to", "shop") != "shop":
            raise ShelfError("Units are copied into the shop's shelves, which every show uses.")
        letters = body.get("letters")
        if letters is not None and not (
            isinstance(letters, list) and letters and all(isinstance(x, str) for x in letters)
        ):
            raise ShelfError("Send the units to copy as a list of letters.")
        products = body.get("products")
        if not isinstance(products, bool):
            raise ShelfError("Say whether the products come too.")
        layout, came, changed = shelf_layouts.copy(
            g.u.organization_id,
            source=source,
            target=None,
            letters=letters,
            products=products,
            user_id=g.u.id,
            acknowledged=_acknowledged(body),
        )
    except ShelfError as e:
        return _refused(e)
    details = {
        "units": len(layout["units"]),
        "spots": _spots(layout),
        "copied": "shop" if source is None else "show",
        "came": came,
    }
    if changed:
        # How many, for the activity sentence; which (show, spot, product before > after), so
        # what a winner's typed spot named can be told afterwards.
        details["picksChanged"] = len(changed)
        details["picks"] = changed
    audit.record(
        g.u.organization_id,
        "shelves.saved",
        user=g.u,
        target_type="organization",
        target_id=g.u.organization_id,
        details=details,
    )
    db.session.commit()
    return jsonify({"layout": layout, "came": came})
