"""Where each product sits for one show, so a winner's pick ("B4": shelf B, spot 4) can be read.

Optional, per show: a person lays the shelves out before the show when they want to (Javier's
call, 2026-11-13). The layout only suggests a product in Review; a person still picks it.
Chat is attacker-controlled, so a line never names a product on its own.

One show on Whatnot can be several recordings here (two laptops, or recording started again).
The layout is the show's: saving it writes it to every recording, and a recording that
appears later uses the oldest one's (`_sources`).
"""

import re
from collections import defaultdict
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from ..db import db
from ..models import ParsedEvent, Product, Sale, ShelfLayout, ShelfUnit, Show, ShowShelf, Sku
from . import sale_chat
from .dashboard import STANDING

_SPOT = re.compile(r"([A-Za-z])0*([0-9]{1,2})")
# A spot as a winner types it: "B4", "b04" (not inside a longer word or number).
_IN_CHAT = re.compile(r"(?<![A-Za-z0-9])([A-Za-z][0-9]{1,3})(?![A-Za-z0-9])")
MAX_SPOTS = 300


class ShelfError(ValueError):
    status = 400


# A product as the shop names it: the product, then the SKU's own name when it has one.
_NAME = func.trim(func.concat(Product.name, " ", Sku.name))


def _spot(text: str) -> str | None:
    """ "b04" → "B4"; None for anything that is not a letter and a number."""
    m = _SPOT.fullmatch(text.strip())
    return f"{m[1].upper()}{m[2]}" if m else None


def _few(codes: list[str]) -> str:
    return ", ".join(c[:64] for c in codes[:5])


def _sources(show_ids) -> dict[int, int]:
    """show id → the recording whose layout it uses. Every recording of one Whatnot show
    uses the same one: the oldest of them that has a layout (so two recordings that were
    each laid out before they were matched to the show still agree). A recording not
    matched to a Whatnot show uses its own. A show with none is left out."""
    shows = db.session.execute(
        select(Show.id, Show.whatnot_show_id, Show.organization_id).where(
            Show.id.in_(set(show_ids))
        )
    ).all()
    whole = {w for _, w, _ in shows if w is not None}
    recordings: dict[int, list[int]] = defaultdict(list)
    if whole:
        for show_id, w in db.session.execute(
            select(Show.id, Show.whatnot_show_id)
            .where(
                Show.organization_id.in_({org for _, _, org in shows}),
                Show.whatnot_show_id.in_(whole),
            )
            .order_by(Show.id)
        ):
            recordings[w].append(show_id)
    every = {i for i, _, _ in shows} | {i for ids in recordings.values() for i in ids}
    # Laid out: spots with a product (what picks read), or shelving units, even empty ones
    # (services/shelf_layouts.py writes both together).
    laid_out = set(
        db.session.scalars(
            select(ShowShelf.show_id)
            .where(ShowShelf.show_id.in_(every))
            .union(
                select(ShelfLayout.show_id)
                .join(ShelfUnit, ShelfUnit.layout_id == ShelfLayout.id)
                .where(ShelfLayout.show_id.in_(every))
            )
        )
    )
    out = {}
    for show_id, w, _ in shows:
        if w is not None:
            source = next((i for i in recordings[w] if i in laid_out), None)
        else:
            source = show_id if show_id in laid_out else None
        if source is not None:
            out[show_id] = source
    return out


def read(show: Show) -> list[dict]:
    source = _sources([show.id]).get(show.id)
    rows = db.session.execute(
        select(ShowShelf.code, Sku.id, Sku.code, _NAME)
        .join(Sku, Sku.id == ShowShelf.sku_id)
        .join(Product, Product.id == Sku.product_id)
        .where(ShowShelf.show_id == source)
    ).all()
    spots = [{"spot": c, "skuId": i, "code": code, "name": name} for c, i, code, name in rows]
    return sorted(spots, key=lambda r: (r["spot"][0], int(r["spot"][1:])))


def save(show: Show, lines: list[tuple[str, str]], *, user_id: int | None = None) -> list[dict]:
    """Replace the show's layout from spot lines: `lines` are (spot, product code) pairs; all
    or nothing. Returns the new layout. Only tests lay a show out this way now: people lay out
    the shop's shelves (services/shelf_layouts.py), which every show on now takes."""
    if len(lines) > MAX_SPOTS:
        raise ShelfError(f"A show can have at most {MAX_SPOTS} shelf spots.")
    wanted: dict[str, str] = {}
    for typed, code in lines:
        spot = _spot(typed)
        if spot is None:
            raise ShelfError(
                f"“{typed.strip()[:8]}” is not a shelf spot: a letter and a number, like B4."
            )
        if spot in wanted:
            raise ShelfError(f"{spot} is listed twice.")
        if not code.strip():
            raise ShelfError(f"{spot} needs a product code after it.")
        wanted[spot] = code.strip()
    found: dict[str, list[int]] = defaultdict(list)
    for code, sku_id in db.session.execute(
        select(func.lower(Sku.code), Sku.id).where(
            Sku.organization_id == show.organization_id,
            Sku.active,
            func.lower(Sku.code).in_({c.lower() for c in wanted.values()}),
        )
    ):
        found[code].append(sku_id)
    missing = sorted({c for c in wanted.values() if not found.get(c.lower())})
    if missing:
        raise ShelfError(f"No product in use has the code {_few(missing)}.")
    twice = sorted({c for c in wanted.values() if len(found[c.lower()]) > 1})
    if twice:
        raise ShelfError(f"More than one product has the code {_few(twice)}.")
    # The layout is the show's, whichever recording it was typed on: every one gets it, as
    # shelving units (services/shelf_layouts.py), which also write what picks read.
    from . import shelf_layouts

    chosen = {spot: found[code.lower()][0] for spot, code in wanted.items()}
    shelf_layouts.save_typed(show, chosen, user_id=user_id)
    return read(show)


def spots(show: Show) -> dict[str, tuple[int, str]]:
    """spot → (sku id, product name) of the layout this show uses, for the spots whose product
    is in use. Empty when the show has no layout."""
    source = _sources({show.id}).get(show.id)
    if source is None:
        return {}
    return {
        spot: (sku_id, name)
        for spot, sku_id, name in db.session.execute(
            select(ShowShelf.code, Sku.id, _NAME)
            .join(Sku, Sku.id == ShowShelf.sku_id)
            .join(Product, Product.id == Sku.product_id)
            .where(ShowShelf.show_id == source, Sku.active)
        )
    }


def typed(text: str) -> list[str]:
    """The shelf spots a chat line names, in the order typed, each once ("b04 then C3" →
    ["B4", "C3"])."""
    out: list[str] = []
    for code in _IN_CHAT.findall(text or ""):
        spot = _spot(code)
        if spot and spot not in out:
            out.append(spot)
    return out


# ---------- colours: one product, several SKUs ----------
#
# A product can come in several colours (Javier's call, 2026-12-12: "wireless headphone, 10
# pink, 15 black"): each colour is a SKU of the product with its own stock, its name the
# colour. A spot holds the product (one of its SKUs is laid out); which colour a winner gets
# is chosen per win. The winner may say it on their pick line ("B4 pink"); otherwise a person
# picks it in Review. A colour is never guessed.

_COLOUR_WORD = re.compile(r"[a-z0-9]+")


def colours(sku_ids) -> dict[int, list[dict]]:
    """sku id → the colours of its product, when the product has more than one SKU in use:
    [{"skuId", "colour", "name", "product"}], by colour. A SKU whose product has one SKU in
    use is left out."""
    ids = {i for i in sku_ids if i}
    if not ids:
        return {}
    products = select(Sku.product_id).where(Sku.id.in_(ids))
    rows = db.session.execute(
        select(Sku.id, Sku.product_id, Sku.name, _NAME, Product.name)
        .join(Product, Product.id == Sku.product_id)
        .where(Sku.product_id.in_(products), Sku.active)
        .order_by(Sku.product_id, func.lower(Sku.name), Sku.id)
    ).all()
    by_product: dict[int, list[dict]] = defaultdict(list)
    product_of: dict[int, int] = {}
    for sku_id, product_id, colour, name, product in rows:
        by_product[product_id].append(
            {
                "skuId": sku_id,
                "colour": (colour or "").strip() or name,
                "name": name,
                "product": product,
            }
        )
        product_of[sku_id] = product_id
    return {
        sku_id: by_product[product_of[sku_id]]
        for sku_id in ids
        if sku_id in product_of and len(by_product[product_of[sku_id]]) > 1
    }


def _words(text: str) -> list[str]:
    return _COLOUR_WORD.findall((text or "").lower())


def colour_said(body: str, options: list[dict]) -> dict | None:
    """The one colour of `options` that a line names, as whole words ("B4 pink please" →
    the pink SKU; "light blue" needs both words). None when it names none, or more than one
    (a longer name wins over one inside it: "light blue" over "blue")."""
    said_ = _words(body)
    joined = f" {' '.join(said_)} "
    found = [
        o for o in options if _words(o["colour"]) and f" {' '.join(_words(o['colour']))} " in joined
    ]
    # "light blue" said: "blue" is inside it, not a second colour.
    found = [
        o
        for o in found
        if not any(
            other is not o
            and len(_words(other["colour"])) > len(_words(o["colour"]))
            and f" {' '.join(_words(o['colour']))} " in f" {' '.join(_words(other['colour']))} "
            for other in found
        )
    ]
    return found[0] if len(found) == 1 else None


def colour_words(options: list[dict]) -> set[str]:
    """Every word of these colours' names (a pick line may hold them besides the spot)."""
    return {w for o in options for w in _words(o["colour"])}


def with_colour(pick: dict, body: str, options: list[dict] | None) -> dict:
    """A pick {"skuId", "name", …} of a product that comes in several colours: the colour the
    line names (its SKU and name), else the pick with `colourOpen` and the product's own name
    (a person picks the colour).
    Either way `colours` lists them, so a person can change it. Unchanged for one colour."""
    if not options:
        return pick
    chosen = colour_said(body, options)
    if chosen is None:
        # The product, not the colour the spot happens to hold.
        return {**pick, "name": options[0]["product"], "colours": options, "colourOpen": True}
    return {**pick, "skuId": chosen["skuId"], "name": chosen["name"], "colours": options}


def suggest(sales: list[Sale]) -> dict[int, dict]:
    """sale id → the spot its winner named, as {"spot", "skuId", "name"}: from the winner's
    latest own chat line after the win that names a spot, when it names exactly one and that
    spot is laid out with a product in use. Only for shows with a layout. Which win a line
    belongs to is sale_chat's rule, so it needs every standing sale of those shows."""
    return {
        sale_id: {
            "spot": said_["spots"][0],
            "skuId": said_["skuId"],
            "name": said_["name"],
            **{k: said_[k] for k in ("colours", "colourOpen") if k in said_},
        }
        for sale_id, said_ in said(sales).items()
        if said_["skuId"] is not None
    }


def picked_lines(show: Show) -> list[int]:
    """The chat lines where a winner of the show picked a product: each standing win's
    latest own line that names exactly one spot laid out with a product in use (what
    `suggest` offers in Review). Ids of chat lines, of this recording or another recording
    of the same Whatnot show."""
    sales = list(
        db.session.scalars(select(Sale).where(Sale.show_id == show.id, Sale.status.in_(STANDING)))
    )
    if not sales:
        return []
    return sorted(
        {said_["messageId"] for said_ in said(sales).values() if said_["skuId"] is not None}
    )


def said(sales: list[Sale], *, until: datetime | None = None) -> dict[int, dict]:
    """sale id → what its winner last typed about a shelf spot after the win, as {"spots",
    "skuId", "name", "at"}: the spots named in the winner's latest own chat line that names
    any, and the product when that is exactly one spot laid out with a product in use
    (`skuId` None otherwise: two spots in one line, or a spot with nothing on it). A sale
    whose winner named no spot is left out. Only for shows with a layout, and never for a
    show whose laptops' clocks would hand a line to the wrong win (`sale_chat.unsafe`).

    The latest line decides: "actually C9" after "B4" drops B4, even when C9 is not laid out.
    `until`: lines typed after that moment are not read (picks close when the show ends).
    A product that comes in several colours carries `colours`, and `colourOpen` when the line
    named none of them (`with_colour`)."""
    sources = _sources({s.show_id for s in sales})
    if not sources:
        return {}
    laid: dict[int, dict[str, tuple[int, str]]] = defaultdict(dict)
    for show_id, spot, sku_id, name in db.session.execute(
        select(ShowShelf.show_id, ShowShelf.code, Sku.id, _NAME)
        .join(Sku, Sku.id == ShowShelf.sku_id)
        .join(Product, Product.id == Sku.product_id)
        .where(ShowShelf.show_id.in_(set(sources.values())), Sku.active)
    ):
        laid[show_id][spot] = (sku_id, name)
    # Each show asked about, with the layout of the recording it uses.
    layout = {show_id: laid[source] for show_id, source in sources.items() if laid.get(source)}
    if layout:
        # A laptop whose clock is out stamps a line a minute from when it was typed: the pick
        # would be handed to the wrong win. Such a show gets no suggestion; a person reads it.
        shows = db.session.scalars(select(Show).where(Show.id.in_(list(layout)))).all()
        for show_id in sale_chat.unsafe(list(shows)):
            layout.pop(show_id, None)
    if not layout:
        return {}
    standing = db.session.scalars(
        select(Sale)
        .where(Sale.show_id.in_(list(layout)), Sale.status.in_(STANDING))
        # sale_chat reads each win's line: one query for all, not two per sale.
        .options(selectinload(Sale.event).selectinload(ParsedEvent.message))
    ).all()
    lines = sale_chat.around(list(standing), limit=None)
    # The products that come in several colours: the line may name the colour too.
    options = colours({sku for shown in layout.values() for sku, _ in shown.values()})
    out: dict[int, dict] = {}
    for sale in sales:
        spots = layout.get(sale.show_id)
        for line in reversed(lines.get(sale.id, []) if spots else []):
            if line["role"] != "buyer" or not line["after"]:
                continue
            if until is not None and datetime.fromisoformat(line["capturedAt"]) > until:
                continue
            named = sorted({spot for spot in map(_spot, _IN_CHAT.findall(line["body"])) if spot})
            if not named:
                continue
            one = spots.get(named[0]) if len(named) == 1 else None
            found = {
                "spots": named,
                "skuId": one[0] if one else None,
                "name": one[1] if one else None,
                "at": line["capturedAt"],
                "messageId": line["id"],
            }
            out[sale.id] = with_colour(found, line["body"], options.get(one[0])) if one else found
            break
    return out
