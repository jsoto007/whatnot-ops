"""Two laptops, one show. When a second laptop starts recording a show another laptop is
recording right now (both pages name the same Whatnot stream, `/live/<id>`), it JOINS that
show: its lines are stored in the same show, so the show list, the chat, the parser and the
counts see one show with every line either laptop caught.

A line both laptops caught is stored once. The second laptop's copy is kept as a copy of the
line already there (`chat_copies`), never as a second line: same kind of line (chat or the
video player's), same sender, same words, captured within `COPY_WINDOW` of each other by a
DIFFERENT laptop. Each stored line takes at most one copy from each other laptop, so a line
typed twice and caught twice by both laptops stays two lines. A laptop's own lines are never
copies of each other (a real repeat). Nothing is lost: a line only the second laptop caught is
stored as a line of its own.

Only a laptop with no recording of its own under that key yet joins, and only a show whose
chat arrived in the last `LIVE_WITHIN` from another laptop (a laptop that starts again on the
same show is a new recording, as before: its screen's backlog would come in twice). Two
laptops that recorded separately before this existed stay two recordings (the owner's "Merge
into one show"). Whose show it is is already decided (the stream is the show), so a join
never changes which Whatnot account or show the recording belongs to.

A laptop's clock is judged, never corrected (`sale_chat.clocks`): two laptops whose clocks
are more than `COPY_WINDOW` apart store each other's lines twice, and the parser's own
copy checks put any sale that would come of it to a person, as they always did.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from ..db import db
from ..models import ChatCopy, ChatMessage, RecordingJoin, Show

LIVE_WITHIN = timedelta(minutes=30)
STARTED_WITHIN = timedelta(hours=12)
COPY_WINDOW = {"chat": timedelta(seconds=10), "player": timedelta(seconds=20)}


def joined(org_id: int, key: str) -> Show | None:
    """The show the laptop's recording `key` joined, if it joined one."""
    return db.session.scalar(
        select(Show)
        .join(RecordingJoin, RecordingJoin.show_id == Show.id)
        .where(RecordingJoin.organization_id == org_id, RecordingJoin.show_key == key)
    )


def keys_of(show: Show) -> list[str]:
    """The keys of the laptops that joined this show (for deleting its laptop data)."""
    return list(
        db.session.scalars(
            select(RecordingJoin.show_key)
            .where(RecordingJoin.show_id == show.id)
            .order_by(RecordingJoin.id)
        )
    )


def laptops(show: Show) -> int:
    """How many laptops recorded this show's chat."""
    return (
        db.session.scalar(
            select(func.count(func.distinct(ChatMessage.device_id))).where(
                ChatMessage.show_id == show.id
            )
        )
        or 0
    )


def try_join(org_id: int, device_id: int, key: str, url: str | None) -> Show | None:
    """The show this laptop's new recording `key` joins, or None (it records its own). Only
    for a key with no show yet. Taken under a lock per stream, so two laptops starting
    together do not both decide they are first."""
    from .show_split import PART_KEY
    from .whatnot.sync import _stream_of

    stream = _stream_of(url)
    if stream is None:
        return None
    if db.session.scalar(
        select(Show.id).where(Show.organization_id == org_id, Show.show_key == key)
    ):
        return None
    db.session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": f"join:{org_id}:{stream}"},
    )
    now = datetime.now(UTC)
    candidates = db.session.scalars(
        select(Show)
        .where(
            Show.organization_id == org_id,
            Show.show_key != key,
            ~Show.show_key.startswith(PART_KEY),
            func.lower(Show.source_url).contains(stream),
            Show.started_at >= now - STARTED_WITHIN,
            Show.updated_at >= now - LIVE_WITHIN,
        )
        .order_by(Show.id)
    ).all()
    from .recordings import was_deleted

    for host in candidates:
        if was_deleted(org_id, host.show_key):
            continue
        others = select(ChatMessage.id).where(
            ChatMessage.show_id == host.id,
            ChatMessage.device_id.is_distinct_from(device_id),
        )
        mine = select(ChatMessage.id).where(
            ChatMessage.show_id == host.id, ChatMessage.device_id == device_id
        )
        if not db.session.scalar(select(others.exists())) or db.session.scalar(
            select(mine.exists())
        ):
            continue  # only this laptop's own earlier recording: it starts a new one
        db.session.execute(
            insert(RecordingJoin)
            .values(
                organization_id=org_id,
                show_key=key,
                show_id=host.id,
                device_id=device_id,
                created_at=now,
            )
            .on_conflict_do_nothing(constraint="uq_recording_joins_org_key")
        )
        return joined(org_id, key)
    return None


def drop_copies(show_ids: list[int], device_id: int, rows: list[dict]) -> tuple[list[dict], int]:
    """Split a batch's rows (ready to insert, each with its `show_id`) into the lines to store
    and the copies of lines another laptop already stored, which are recorded as copies here.
    Returns (rows to store, how many were copies or re-sent copies)."""
    if not rows:
        return rows, 0
    resent = set(
        db.session.scalars(
            select(ChatCopy.client_id).where(
                ChatCopy.device_id == device_id,
                ChatCopy.client_id.in_([r["client_id"] for r in rows]),
            )
        )
    )
    widest = max(COPY_WINDOW.values())
    lo = min(r["captured_at"] for r in rows) - widest
    hi = max(r["captured_at"] for r in rows) + widest
    others = db.session.execute(
        select(
            ChatMessage.id,
            ChatMessage.show_id,
            ChatMessage.source,
            func.lower(ChatMessage.username),
            ChatMessage.raw_text,
            ChatMessage.captured_at,
        ).where(
            ChatMessage.show_id.in_(show_ids),
            ChatMessage.device_id.is_distinct_from(device_id),
            ChatMessage.captured_at.between(lo, hi),
        )
    ).all()
    if not others:
        return [r for r in rows if r["client_id"] not in resent], len(
            [r for r in rows if r["client_id"] in resent]
        )
    taken = set(
        db.session.scalars(
            select(ChatCopy.message_id).where(
                ChatCopy.device_id == device_id, ChatCopy.message_id.in_([o[0] for o in others])
            )
        )
    )
    by_words: dict[tuple, list] = {}
    for o in others:
        by_words.setdefault((o[1], o[2], o[3] or "", o[4]), []).append(o)
    keep: list[dict] = []
    copies: list[dict] = []
    dropped = 0
    for r in rows:
        if r["client_id"] in resent:
            dropped += 1
            continue
        window = COPY_WINDOW.get(r["source"], COPY_WINDOW["chat"])
        same = by_words.get(
            (r["show_id"], r["source"], (r["username"] or "").lower(), r["raw_text"])
        )
        best = None
        for o in same or ():
            gap = abs(o[5] - r["captured_at"])
            if o[0] in taken or gap > window:
                continue
            if best is None or gap < best[0]:
                best = (gap, o[0])
        if best is None:
            keep.append(r)
            continue
        taken.add(best[1])
        copies.append(
            {
                "message_id": best[1],
                "device_id": device_id,
                "client_id": r["client_id"],
                "captured_at": r["captured_at"],
                "created_at": datetime.now(UTC),
            }
        )
        dropped += 1
    if copies:
        db.session.execute(
            insert(ChatCopy)
            .values(copies)
            .on_conflict_do_nothing(constraint="uq_chat_copies_message_device")
        )
    return keep, dropped
