"""Shelving units (Javier's calls, 2026-12-04).

A layout is a row of lettered shelving units ("A", "B"…), each a stack of shelves holding
numbered spots. The numbers run on from the top shelf down, left to right, so "A7" is unit A's
seventh spot. A spot may be empty, and may say how many units were put on it. A unit's letter is
its name: moving it on screen never changes a code.

The shop has ONE layout, laid out on the Shelves page, and every show uses it until a person
changes it (Javier's call, 2026-12-04, replacing "each show its own copy"). A show still keeps a
copy of its own, because what its winners typed must keep naming what it named once the show is
over: a new winner's-pick show takes the shop's when it is made (`adopt`), and each save of the
shop's reaches every show that is not over yet (`following`, `_reach`). A show that is over keeps
the layout it ended with. A show's copy is written to every recording of the same Whatnot show and
read from the recording `shelves._sources` names. Nobody lays out one show apart from the shop.

show_shelves stays what picks read (`shelves.spots`, `said`, the pick worker): every write here
puts a show's spots that hold a product there too, in the same transaction, so the rules that turn
a typed "B4" into a pick are unchanged.

The shop's layout always saves, wins or not (Javier's call, 2026-12-04: "shelves can be created
or edited by an admin regardless of what people win"). A show on now takes every save, and its
winners' picks are read against the layout it has when they are read, after the show. So the
Shelves page asks first (`live_picks`: the spots winners typed in the shows on now) before a save
changes what such a spot holds; the server refuses nothing for it. One thing a save never does to
a show on now: empty a spot a winner typed only because its product went out of use (`_for_shows`
keeps it there, so the pick still names what the winner saw).

Every save is all or nothing and carries the version it was made from: a save from an older
reading is refused (409), never lost.
"""

import logging
import string
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import selectinload

from ..db import db
from ..models import ParsedEvent, Sale, ShelfLayout, ShelfSpot, ShelfUnit, Show, ShowShelf, Sku
from . import sale_chat, shelves
from .shelves import ShelfError

log = logging.getLogger(__name__)

LETTERS = string.ascii_uppercase
MAX_UNITS = len(LETTERS)
MAX_UNIT_SPOTS = 99  # a spot is a letter and at most two digits (shelves._SPOT)
MAX_SHELVES = 20
MAX_QUANTITY = 9999
STALE = "Someone else changed these shelves since you opened them. Reload them and try again."


class Stale(ShelfError):
    status = 409


@dataclass(frozen=True)
class Spot:
    number: int
    shelf: int  # 0 is the top shelf
    sku_id: int | None = None
    quantity: int | None = None


@dataclass(frozen=True)
class Unit:
    letter: str
    spots: tuple[Spot, ...]


# ---------- what the editor sends ----------


def parse(data) -> list[Unit]:
    """The units as the editor sends them, left to right:
    [{"letter": "A", "shelves": [[{"skuId": 5, "quantity": 3} | null, …], …]}]. Each spot's
    number follows from where it stands. All or nothing; the words say what is wrong."""
    if not isinstance(data, list):
        raise ShelfError("Send the shelving units as a list.")
    if len(data) > MAX_UNITS:
        raise ShelfError(f"A layout holds at most {MAX_UNITS} shelving units, A to Z.")
    units: list[Unit] = []
    seen: set[str] = set()
    for given in data:
        if not isinstance(given, dict) or not isinstance(given.get("letter"), str):
            raise ShelfError("Each shelving unit needs a letter, A to Z.")
        letter = given["letter"].strip().upper()
        if len(letter) != 1 or letter not in LETTERS:
            raise ShelfError(
                f"“{given['letter'].strip()[:4]}” is not a unit letter: one letter, A to Z."
            )
        if letter in seen:
            raise ShelfError(f"There are two units {letter}.")
        seen.add(letter)
        rows = given.get("shelves")
        if not isinstance(rows, list) or not rows:
            raise ShelfError(f"Unit {letter} needs at least one shelf.")
        if len(rows) > MAX_SHELVES:
            raise ShelfError(f"Unit {letter} has more than {MAX_SHELVES} shelves.")
        spots: list[Spot] = []
        for shelf, row in enumerate(rows):
            if not isinstance(row, list) or not row:
                raise ShelfError(f"Every shelf of unit {letter} needs at least one spot.")
            for cell in row:
                number = len(spots) + 1
                if number > MAX_UNIT_SPOTS:
                    raise ShelfError(f"Unit {letter} has more than {MAX_UNIT_SPOTS} spots.")
                spots.append(Spot(number, shelf, *_cell(cell, f"{letter}{number}")))
        units.append(Unit(letter, tuple(spots)))
    _check_size(units)
    return units


def _cell(cell, code: str) -> tuple[int | None, int | None]:
    if cell is None:
        return None, None
    if not isinstance(cell, dict):
        raise ShelfError(f"{code} is not a spot.")
    sku, qty = cell.get("skuId"), cell.get("quantity")
    if sku is not None and (not isinstance(sku, int) or isinstance(sku, bool) or sku < 1):
        raise ShelfError(f"{code} names no product.")
    if qty is not None and (
        not isinstance(qty, int) or isinstance(qty, bool) or not 0 <= qty <= MAX_QUANTITY
    ):
        raise ShelfError(f"How many are on {code} must be a whole number from 0 to {MAX_QUANTITY}.")
    # A count says how many of the spot's product are on it: an empty spot has none.
    return sku, (qty if sku is not None else None)


def _check_size(units: list[Unit]) -> None:
    if len(units) > MAX_UNITS:
        raise ShelfError(f"A layout holds at most {MAX_UNITS} shelving units, A to Z.")
    if sum(len(u.spots) for u in units) > shelves.MAX_SPOTS:
        raise ShelfError(f"A layout can have at most {shelves.MAX_SPOTS} spots.")


def _check_products(org_id: int, units: list[Unit], keep: set[int]) -> None:
    """Every product is the shop's and in use; one already on this layout may stay after it was
    archived (`keep`), so archiving a product never stops the rest of a layout being saved."""
    wanted = {s.sku_id for u in units for s in u.spots if s.sku_id is not None}
    if not wanted:
        return
    active = dict(
        db.session.execute(
            select(Sku.id, Sku.active).where(Sku.organization_id == org_id, Sku.id.in_(wanted))
        ).all()
    )
    for u in units:
        for s in u.spots:
            if s.sku_id is None:
                continue
            if s.sku_id not in active or (not active[s.sku_id] and s.sku_id not in keep):
                raise ShelfError(f"The product on {u.letter}{s.number} is not one in use.")


# ---------- reading ----------


def _load(*where) -> ShelfLayout | None:
    return db.session.scalars(
        select(ShelfLayout)
        .where(*where)
        .options(
            selectinload(ShelfLayout.units)
            .selectinload(ShelfUnit.spots)
            .selectinload(ShelfSpot.sku)
            .selectinload(Sku.product)
        )
        # A save in this same session replaced the units with plain SQL: read them again.
        .execution_options(populate_existing=True)
    ).first()


def _units(row: ShelfLayout) -> list[Unit]:
    return [
        Unit(u.letter, tuple(Spot(s.number, s.shelf, s.sku_id, s.quantity) for s in u.spots))
        for u in row.units
    ]


def _skus_of(row: ShelfLayout) -> dict[int, Sku]:
    return {s.sku.id: s.sku for u in row.units for s in u.spots if s.sku is not None}


def _from_rows(rows) -> list[Unit]:
    """A layout typed as spot lines (show_shelves only, before units): a unit per letter on one
    shelf, every number up to its highest one, the numbers not typed empty."""
    by: dict[str, dict[int, int]] = defaultdict(dict)
    for code, sku_id in rows:
        by[code[0]][int(code[1:])] = sku_id
    return [
        Unit(letter, tuple(Spot(n, 0, by[letter].get(n)) for n in range(1, max(by[letter]) + 1)))
        for letter in sorted(by)
    ]


def _skus(ids) -> dict[int, Sku]:
    ids = set(ids)
    if not ids:
        return {}
    return {
        sku.id: sku
        for sku in db.session.scalars(
            select(Sku).where(Sku.id.in_(ids)).options(selectinload(Sku.product))
        )
    }


def _name(sku: Sku) -> str:
    return f"{sku.product.name} {sku.name}".strip()


def _view(units: list[Unit], skus: dict[int, Sku], version: int) -> dict:
    out = []
    for u in units:
        rows: list[list[dict]] = []
        for s in u.spots:
            while len(rows) <= s.shelf:
                rows.append([])
            sku = skus.get(s.sku_id) if s.sku_id is not None else None
            rows[s.shelf].append(
                {
                    "spot": f"{u.letter}{s.number}",
                    "number": s.number,
                    "skuId": s.sku_id,
                    "code": sku.code if sku else None,
                    "name": _name(sku) if sku else None,
                    "inUse": bool(sku and sku.active),
                    "quantity": s.quantity,
                }
            )
        out.append({"letter": u.letter, "shelves": rows})
    return {"version": version, "units": out}


def _shop_state(org_id: int) -> tuple[list[Unit], dict[int, Sku], int]:
    row = _load(ShelfLayout.organization_id == org_id, ShelfLayout.show_id.is_(None))
    if row is None:
        return [], {}, 0
    return _units(row), _skus_of(row), row.version


def _show_state(show: Show) -> tuple[list[Unit], dict[int, Sku], int]:
    """The units the show uses (those of the recording picks read), their products, and the
    version a save must name: the highest of every recording's layout (each save writes the
    same one to all of them)."""
    ids = sale_chat.recordings_of(show)
    version = (
        db.session.scalar(select(func.max(ShelfLayout.version)).where(ShelfLayout.show_id.in_(ids)))
        or 0
    )
    source = shelves._sources([show.id]).get(show.id)
    if source is None:
        return [], {}, version
    row = _load(ShelfLayout.show_id == source)
    if row is not None and row.units:
        return _units(row), _skus_of(row), version
    legacy = db.session.execute(
        select(ShowShelf.code, ShowShelf.sku_id).where(ShowShelf.show_id == source)
    ).all()
    return _from_rows(legacy), _skus(k for _, k in legacy), version


def shop_layout(org_id: int) -> dict:
    return _view(*_shop_state(org_id))


def show_layout(show: Show) -> dict:
    return _view(*_show_state(show))


def has_wins(show: Show) -> bool:
    """Whether any recording of the show has a win (in any state): from then on its winners may
    have typed spots that a save would re-point."""
    ids = sale_chat.recordings_of(show)
    return db.session.scalar(select(Sale.id).where(Sale.show_id.in_(ids)).limit(1)) is not None


# ---------- once a show has wins ----------


def _typed(ids: list[int]) -> set[str] | None:
    """Every spot a winner typed in chat after their win, in any recording of the show. None
    when that cannot be told: a laptop clock that would hand a line to the wrong win
    (`sale_chat.unsafe`)."""
    shows = db.session.scalars(select(Show).where(Show.id.in_(ids))).all()
    if sale_chat.unsafe(list(shows)):
        return None
    sales = db.session.scalars(
        select(Sale)
        .where(Sale.show_id.in_(ids))
        .options(selectinload(Sale.event).selectinload(ParsedEvent.message))
    ).all()
    out: set[str] = set()
    for lines in sale_chat.around(list(sales), limit=None).values():
        for line in lines:
            if line["role"] == "buyer" and line["after"]:
                out.update(shelves.typed(line["body"]))
    return out


def typed_spots(show: Show) -> list[str] | None:
    """On a show with wins: the spots a winner typed after their win, in shelf order, which a
    save would re-point. None when that cannot be told (a laptop's clock)."""
    typed = _typed(sale_chat.recordings_of(show))
    if typed is None:
        return None
    return sorted(typed, key=_in_order)


def _in_order(code: str) -> tuple[str, int]:
    """Shelf order: A2 before A10."""
    return code[0], int(code[1:]) if code[1:].isdigit() else 0


# ---------- the shows that use the shop's layout ----------

# No show begun longer ago than this can still be on air (showend: 12 hours at most). It only
# keeps the look-up small; whether a show is over is showend's to say.
RECENT = timedelta(days=2)


def following(org_id: int, now: datetime | None = None) -> list[Show]:
    """The shows a save of the shop's layout reaches: every winner's-pick show that is not over
    (`showend`; a recording not tied to a Whatnot show yet counts as on air for the same 12 hours
    from its start), one recording for each Whatnot show (a save writes all its recordings). A
    show sold one product per listing names its products by the listings, and a show that is over
    keeps the layout it ended with."""
    from . import sale_mode
    from .whatnot import showend

    now = now or datetime.now(UTC)
    shows = db.session.scalars(
        select(Show)
        .where(Show.organization_id == org_id, Show.started_at >= now - RECENT)
        .options(selectinload(Show.whatnot_show))
        .order_by(Show.id)
    ).all()
    ends = showend.endings([s.whatnot_show for s in shows if s.whatnot_show is not None], now)
    live = [
        s
        for s in shows
        if (
            not ends[id(s.whatnot_show)].over
            if s.whatnot_show is not None
            else now - s.started_at < showend.ON_AIR_AT_MOST
        )
    ]
    modes = sale_mode.of_shows(live)
    out: list[Show] = []
    seen: set[tuple[str, int]] = set()
    for s in live:
        key = ("whatnot", s.whatnot_show_id) if s.whatnot_show_id is not None else ("show", s.id)
        if modes[s.id][0] == sale_mode.WINNERS_PICK and key not in seen:
            seen.add(key)
            out.append(s)
    return out


def _called(show: Show) -> str:
    """The show as people know it: "Tue, Dec 9 · Tech Drop"."""
    day = f"{show.show_date:%a, %b} {show.show_date.day}"
    title = show.whatnot_show.title if show.whatnot_show is not None else None
    return f"{day} · {title}" if title else f"The show of {day}"


def _for_shows(
    units: list[Unit], skus: dict[int, Sku], keep: frozenset[str] = frozenset()
) -> list[Unit]:
    """The shop's units as a show takes them: a product no longer in use comes as an empty spot
    (a show is never handed one), each spot keeps its count. Except on a spot in `keep`
    (`_kept`): there it stays, so a winner's pick still names what they saw."""
    in_use = {k for k, sku in skus.items() if sku.active}
    return [
        Unit(
            u.letter,
            tuple(
                s
                if s.sku_id in in_use or f"{u.letter}{s.number}" in keep
                else Spot(s.number, s.shelf)
                for s in u.spots
            ),
        )
        for u in units
    ]


def _products_at(units: list[Unit]) -> dict[str, int | None]:
    """code ("A7") → its product or None."""
    return {f"{u.letter}{s.number}": s.sku_id for u in units for s in u.spots}


def _kept(show: Show, units: list[Unit]) -> frozenset[str]:
    """The spots of a show on now where a product gone out of use stays (Javier's call,
    2026-12-04): a spot a winner of the show typed after their win (every spot, when who typed
    what cannot be told) whose product in the show's own copy is the one the shop's layout still
    has there. Only what the show already holds, so the product check never refuses the save."""
    if not has_wins(show):
        return frozenset()
    typed = _typed(sale_chat.recordings_of(show))
    held = _products_at(_show_state(show)[0])
    return frozenset(
        code
        for code, sku_id in _products_at(units).items()
        if sku_id is not None and held.get(code) == sku_id and (typed is None or code in typed)
    )


def _reach(org_id: int, units: list[Unit], user_id: int | None) -> None:
    """Every show on now takes the shop's layout as just saved, in the same transaction, wins or
    not: the Shelves page has already said which winners' picks the save re-points
    (`live_picks`). A spot a winner of the show typed keeps a product gone out of use (`_kept`)."""
    shows = following(org_id)
    if not shows:
        return
    skus = _skus(s.sku_id for u in units for s in u.spots if s.sku_id)
    for show in shows:
        save_show(show, _for_shows(units, skus, _kept(show, units)), version=None, user_id=user_id)


def live_picks(org_id: int) -> dict:
    """For the Shelves page, to ask before a save re-points a winner's pick: the shows on now
    that have wins (`liveWithWins`, by name), and the spots their winners typed after their win
    (`typedSpots`, shelf order; None when a laptop's clock cannot tell who typed what)."""
    names: list[str] = []
    typed: set[str] | None = set()
    for show in following(org_id):
        if not has_wins(show):
            continue
        names.append(_called(show))
        got = _typed(sale_chat.recordings_of(show))
        typed = None if got is None or typed is None else typed | got
    return {
        "hasWins": bool(names),
        "liveWithWins": names,
        "typedSpots": None if typed is None else sorted(typed, key=_in_order),
    }


def catch_up(org_id: int) -> None:
    """After a person changes how a show or the shop sells: a show on now that has just become
    winner's-pick takes the shop's layout, as a show made that way would have (`adopt`: only a
    show with none). A show that is over is left as it was."""
    for show in following(org_id):
        adopt(show)


# ---------- writing ----------


def _replace(rows: list[ShelfLayout], units: list[Unit], version: int, user_id: int | None):
    """Give each layout row these units, as one new version."""
    ids = [r.id for r in rows]
    # Its spots go with each unit (ON DELETE CASCADE).
    db.session.execute(delete(ShelfUnit).where(ShelfUnit.layout_id.in_(ids)))
    now = datetime.now(UTC)
    for r in rows:
        r.version, r.updated_at, r.updated_by_id = version, now, user_id
    if units:
        made = db.session.execute(
            insert(ShelfUnit).returning(ShelfUnit.id, ShelfUnit.layout_id, ShelfUnit.letter),
            [
                {"layout_id": r.id, "letter": u.letter, "position": i}
                for r in rows
                for i, u in enumerate(units)
            ],
        ).all()
        unit_id = {(layout_id, letter): uid for uid, layout_id, letter in made}
        spots = [
            {
                "unit_id": unit_id[(r.id, u.letter)],
                "number": s.number,
                "shelf": s.shelf,
                "sku_id": s.sku_id,
                "quantity": s.quantity,
            }
            for r in rows
            for u in units
            for s in u.spots
        ]
        if spots:
            db.session.execute(insert(ShelfSpot), spots)
    for r in rows:
        db.session.expire(r, ["units"])
    db.session.flush()


def _show_rows(org_id: int, ids: list[int]) -> list[ShelfLayout]:
    """Each recording's layout row, made when missing, locked."""
    db.session.execute(
        pg_insert(ShelfLayout)
        .values(
            [
                {
                    "organization_id": org_id,
                    "show_id": i,
                    "version": 0,
                    "updated_at": datetime.now(UTC),
                }
                for i in ids
            ]
        )
        .on_conflict_do_nothing(constraint="uq_shelf_layouts_show")
    )
    return list(
        db.session.scalars(
            select(ShelfLayout)
            .where(ShelfLayout.show_id.in_(ids))
            .order_by(ShelfLayout.show_id)
            .with_for_update()
        )
    )


def _mirror(ids: list[int], units: list[Unit]) -> None:
    """show_shelves, what picks read: the spots that hold a product."""
    db.session.execute(delete(ShowShelf).where(ShowShelf.show_id.in_(ids)))
    rows = [
        {"show_id": i, "code": f"{u.letter}{s.number}", "sku_id": s.sku_id}
        for i in ids
        for u in units
        for s in u.spots
        if s.sku_id is not None
    ]
    if rows:
        db.session.execute(insert(ShowShelf), rows)


def save_shop(org_id: int, units: list[Unit], *, version: int | None, user_id: int | None):
    """Replace the shop's layout, and with it the layout of every show on now (`_reach`).
    `version` is the one the person read (None: not held to one). Returns the new layout."""
    _check_size(units)
    db.session.execute(
        pg_insert(ShelfLayout)
        .values(organization_id=org_id, show_id=None, version=0, updated_at=datetime.now(UTC))
        .on_conflict_do_nothing(
            index_elements=["organization_id"], index_where=ShelfLayout.show_id.is_(None)
        )
    )
    # Two saves at once: the second waits here, then is held to the version it read.
    row = db.session.scalars(
        select(ShelfLayout)
        .where(ShelfLayout.organization_id == org_id, ShelfLayout.show_id.is_(None))
        .with_for_update()
    ).one()
    before, _, current = _shop_state(org_id)
    if version is not None and version != current:
        raise Stale(STALE)
    _check_products(org_id, units, {s.sku_id for u in before for s in u.spots if s.sku_id})
    _replace([row], units, current + 1, user_id)
    _reach(org_id, units, user_id)
    return shop_layout(org_id)


def save_show(show: Show, units: list[Unit], *, version: int | None, user_id: int | None):
    """Replace the show's layout, on every recording of it: the shop's save reaching a show on
    now (`_reach`), a merge or split carrying one, and tests laying a show out. Nobody lays out
    one show apart from the shop. `version` is the one read (None: not held to one). Wins never
    refuse it (Javier's call, 2026-12-04). Returns the new layout."""
    _check_size(units)
    ids = sale_chat.recordings_of(show)
    # Two saves at once for one show: the second waits, then is held to the version it read.
    db.session.execute(
        select(Show.id).where(Show.id.in_(ids)).order_by(Show.id).with_for_update(key_share=True)
    )
    before, _, current = _show_state(show)
    if version is not None and version != current:
        raise Stale(STALE)
    _check_products(
        show.organization_id, units, {s.sku_id for u in before for s in u.spots if s.sku_id}
    )
    _replace(_show_rows(show.organization_id, ids), units, current + 1, user_id)
    _mirror(ids, units)
    db.session.flush()
    return show_layout(show)


def save_typed(show: Show, chosen: dict[str, int], *, user_id: int | None = None) -> None:
    """A show laid out from spot lines (`shelves.save`, `chosen` is spot → product): a unit
    per letter typed, replacing the layout. A unit laid out already keeps
    where each of its spots stands and the count of a spot whose product stays; a number past
    its end goes on its last shelf."""
    before, _, _ = _show_state(show)
    old = {u.letter: u for u in before}
    order = {u.letter: i for i, u in enumerate(before)}
    by: dict[str, dict[int, int]] = defaultdict(dict)
    for code, sku_id in chosen.items():
        by[code[0]][int(code[1:])] = sku_id
    units = []
    for letter in sorted(by, key=lambda x: (order.get(x, MAX_UNITS), x)):
        was = {s.number: s for s in old[letter].spots} if letter in old else {}
        last = max((s.shelf for s in was.values()), default=0)
        top = max(max(by[letter]), max(was, default=0))
        spots = []
        for n in range(1, top + 1):
            sku_id = by[letter].get(n)
            prev = was.get(n)
            spots.append(
                Spot(
                    n,
                    prev.shelf if prev else last,
                    sku_id,
                    prev.quantity if prev and prev.sku_id == sku_id and sku_id else None,
                )
            )
        units.append(Unit(letter, tuple(spots)))
    save_show(show, units, version=None, user_id=user_id)


# ---------- copying ----------


def copy(
    org_id: int,
    *,
    source: Show | None,
    target: Show | None,
    letters: list[str] | None,
    products: bool,
    user_id: int | None,
) -> tuple[dict, int]:
    """Add units of a layout (`source`: that show's, None: the shop's) at the end of another
    (`target`, None: the shop's), never over a unit that is there: a unit keeps its own letter
    when the target has none of it (so its codes still name the same spots), else it takes the
    next free one. `letters` picks units (None: all of them). With `products` each spot keeps
    its product and count while the product is in use, else it comes empty; without, every
    spot comes empty. Returns the target's new layout and how many units came."""
    src, src_skus, _ = _shop_state(org_id) if source is None else _show_state(source)
    if letters is not None:
        have = {u.letter: u for u in src}
        wanted = [str(x).strip().upper()[:2] for x in letters]
        missing = [x for x in wanted if x not in have]
        if missing:
            raise ShelfError(f"That layout has no unit {missing[0]}.")
        if len(set(wanted)) != len(wanted):
            raise ShelfError("A unit is named twice.")
        src = [have[x] for x in wanted]
    if not src:
        raise ShelfError("That layout has no shelving units to copy.")
    current, _, version = _shop_state(org_id) if target is None else _show_state(target)
    taken = {u.letter for u in current}
    free = [x for x in LETTERS if x not in taken]
    if len(src) > len(free):
        raise ShelfError(
            f"A layout holds at most {MAX_UNITS} shelving units, A to Z: "
            f"there is room for {len(free)} more."
        )
    own = {u.letter for u in src if u.letter not in taken}
    spare = iter(x for x in free if x not in own)
    in_use = {k for k, sku in src_skus.items() if sku.active}
    came = [
        Unit(
            u.letter if u.letter in own else next(spare),
            tuple(
                Spot(s.number, s.shelf, s.sku_id, s.quantity)
                if products and s.sku_id in in_use
                else Spot(s.number, s.shelf)
                for s in u.spots
            ),
        )
        for u in src
    ]
    units = current + came
    if target is None:
        layout = save_shop(org_id, units, version=version, user_id=user_id)
    else:
        layout = save_show(target, units, version=version, user_id=user_id)
    return layout, len(came)


def adopt(show: Show) -> None:
    """A show just made starts with the shop's layout: a product no longer in use comes as an
    empty spot, each spot keeps its count. Only a winner's-pick show (a show sold one product
    per listing names its products by the listings) and only when it has no layout yet. Never
    fails the caller (a laptop's upload, Whatnot's show read): a show left without the copy
    takes the shop's at its next save (`_reach`)."""
    from . import sale_mode

    try:
        with db.session.begin_nested():
            if sale_mode.of_show(show)[0] != sale_mode.WINNERS_PICK:
                return
            if shelves._sources([show.id]):
                return
            units, skus, _ = _shop_state(show.organization_id)
            if not units:
                return
            units = _for_shows(units, skus)
            _replace(_show_rows(show.organization_id, [show.id]), units, 1, None)
            _mirror([show.id], units)
    except Exception:
        log.exception("show %s: the shop's shelves were not copied to it", show.id)


def carry(source_id: int, target_id: int, org_id: int) -> None:
    """The layout `source_id` uses goes on in `target_id` (a show folded into another, or the
    later half of a split recording), over the target's: units and show_shelves as they are,
    an archived product included, so a typed spot names what it named."""
    row = _load(ShelfLayout.show_id == source_id)
    legacy = db.session.execute(
        select(ShowShelf.code, ShowShelf.sku_id).where(ShowShelf.show_id == source_id)
    ).all()
    units = _units(row) if row is not None and row.units else _from_rows(legacy)
    target = _show_rows(org_id, [target_id])
    version = max(row.version if row is not None else 0, target[0].version) + 1
    _replace(target, units, version, None)
    db.session.execute(delete(ShowShelf).where(ShowShelf.show_id == target_id))
    if legacy:
        db.session.execute(
            insert(ShowShelf),
            [{"show_id": target_id, "code": c, "sku_id": k} for c, k in legacy],
        )
    db.session.flush()


def sources(org_id: int, limit: int = 30) -> list[dict]:
    """What the copy can take units from: the shop's layout, then the newest shows that have
    units, one per Whatnot show (the recording its picks read)."""
    from ..models import WhatnotShow

    out: list[dict] = []
    shop = db.session.scalars(
        select(ShelfUnit.letter)
        .join(ShelfLayout, ShelfLayout.id == ShelfUnit.layout_id)
        .where(ShelfLayout.organization_id == org_id, ShelfLayout.show_id.is_(None))
        .order_by(ShelfUnit.position)
    ).all()
    out.append({"kind": "shop", "units": len(shop), "letters": list(shop)})
    laid = (
        select(ShowShelf.show_id)
        .union(select(ShelfLayout.show_id).join(ShelfUnit, ShelfUnit.layout_id == ShelfLayout.id))
        .subquery()
    )
    rows = db.session.execute(
        select(Show.id, Show.show_date, Show.whatnot_show_id, WhatnotShow.title)
        .outerjoin(WhatnotShow, WhatnotShow.id == Show.whatnot_show_id)
        .where(Show.organization_id == org_id, Show.id.in_(select(laid.c.show_id)))
        .order_by(Show.show_date.desc(), Show.started_at.desc(), Show.id.desc())
        .limit(limit * 3)
    ).all()
    picked = shelves._sources([r[0] for r in rows]) if rows else {}
    seen: set[int] = set()
    for show_id, day, _, title in rows:
        source = picked.get(show_id)
        if source is None or source in seen:
            continue
        seen.add(source)
        out.append(
            {"kind": "show", "showId": source, "date": day.isoformat(), "title": title or ""}
        )
        if len(out) > limit:
            break
    # Each show's unit letters, in two statements: its units, else its typed spots' letters.
    ids = [s["showId"] for s in out[1:]]
    letters: dict[int, list[str]] = defaultdict(list)
    if ids:
        for show_id, letter in db.session.execute(
            select(ShelfLayout.show_id, ShelfUnit.letter)
            .join(ShelfUnit, ShelfUnit.layout_id == ShelfLayout.id)
            .where(ShelfLayout.show_id.in_(ids))
            .order_by(ShelfUnit.position)
        ):
            letters[show_id].append(letter)
        legacy = [i for i in ids if i not in letters]
        typed: dict[int, set[str]] = defaultdict(set)
        if legacy:
            for show_id, code in db.session.execute(
                select(ShowShelf.show_id, ShowShelf.code).where(ShowShelf.show_id.in_(legacy))
            ):
                typed[show_id].add(code[0])
        for show_id, found in typed.items():
            letters[show_id] = sorted(found)
    for s in out[1:]:
        s["letters"] = letters.get(s["showId"], [])
        s["units"] = len(s["letters"])
    return out
