from datetime import UTC, date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..db import db


def utcnow() -> datetime:
    return datetime.now(UTC)


class Organization(db.Model):
    __tablename__ = "organizations"
    __table_args__ = (
        CheckConstraint(
            "sale_mode IN ('winners_pick', 'listing')", name="ck_organizations_sale_mode"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    # The seller's Whatnot handle: chat lines from this user count as host confirmations.
    host_username: Mapped[str | None] = mapped_column(String(80))
    # How this shop usually sells (services/sale_mode.py): "winners_pick" (the winner names
    # the product in chat) or "listing" (the listing is the product). What a new show starts
    # in; a show can differ (ShowSaleMode).
    sale_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="winners_pick", server_default="winners_pick"
    )
    # Whether a winner's pick names the product with no person (services/picks.py): the
    # shelf spot the win's own buyer typed, applied ten minutes after the show ends. Off
    # (the default): the pick is only suggested, and what would have been assigned is kept
    # on the review item, so a real show can be compared before this is switched on.
    auto_pick: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Whatnot names whose chat lines may set an offer on a lot ("#45 is two for one"), besides
    # the host (services/offers.py). Lower case, plain ASCII.
    trusted_mods: Mapped[list] = mapped_column(
        JSON, nullable=False, default=list, server_default="[]"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    devices: Mapped[list["Device"]] = relationship(back_populates="organization")
    shows: Mapped[list["Show"]] = relationship(back_populates="organization")


class Device(db.Model):
    """A laptop running the extension; authenticates ingest with an API key (hash stored only)."""

    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    key_prefix: Mapped[str] = mapped_column(String(12), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The Chat Scraper version it last called in with (X-Extension-Version); None before 1.5.0.
    extension_version: Mapped[str | None] = mapped_column(String(16))
    # The person who made the key (in Settings, or the pairing code's creator). The key is
    # revoked when that person is disabled or can no longer manage laptops
    # (accounts._withdraw_grants). None for keys made before 0018 or from the CLI.
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    # Chat lines this laptop sent from another seller's show, refused and not stored
    # (services/ingest.py), and when the last such batch came. Only a count: nothing of
    # the lines, nor the other seller's name.
    other_channel_lines: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    other_channel_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    organization: Mapped[Organization] = relationship(back_populates="devices")
    created_by: Mapped["User | None"] = relationship()  # noqa: F821 (models/accounts.py)

    @property
    def active(self) -> bool:
        return self.revoked_at is None


class DevicePairing(db.Model):
    """A short-lived, single-use code a laptop trades for its device key.

    Only the code's SHA-256 is stored. `used_at` is set by one conditional UPDATE,
    so two laptops racing on the same code cannot both get a key.
    """

    __tablename__ = "device_pairings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"))

    device: Mapped["Device | None"] = relationship()


class Show(db.Model):
    __tablename__ = "shows"
    __table_args__ = (
        UniqueConstraint("organization_id", "show_key", name="uq_shows_org_key"),
        # Ingest looks up the parts of the laptop's recording on every batch.
        Index("ix_shows_org_recording_key", "organization_id", "recording_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id"), nullable=False, index=True
    )
    show_key: Mapped[str] = mapped_column(String(64), nullable=False)
    # A part of a laptop recording that ran through two Whatnot shows (services/show_split.py):
    # the laptop's own key for that recording, which it keeps uploading under. Its lines
    # captured from this part's `started_at` on are stored here. None for every other show.
    recording_key: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    show_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    source_url: Mapped[str | None] = mapped_column(String(512))
    # The channel (the seller's Whatnot handle) the laptop read off the show's page when it
    # started recording, as plain text; the first one sent stays. None for recordings from
    # extensions before 1.10.0, for a page where it could not be read, and for made shows.
    channel: Mapped[str | None] = mapped_column(String(80))
    # When the server last heard from the laptop that the show's page moved on to another
    # channel (Whatnot moves a viewer on when a show ends): the server's own clock at the
    # report, never the laptop's. A hint that the show ended (services/whatnot/showend.py).
    moved_on_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The Whatnot show this is a recording of (models/whatnot.py), once known. Several
    # recordings can be of one show (two laptops, or recording restarted). `whatnot_link`
    # says who decided: "auto" (matched by time) may be re-decided, "manual" is a person's,
    # "made" the app made the show from Whatnot's record, "split" the app split a recording
    # that ran through two shows and tied each half by the wins in it (never re-decided).
    whatnot_show_id: Mapped[int | None] = mapped_column(
        ForeignKey("whatnot_shows.id", ondelete="SET NULL", name="fk_shows_whatnot_show_id"),
        index=True,
    )
    whatnot_link: Mapped[str | None] = mapped_column(String(8))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    organization: Mapped[Organization] = relationship(back_populates="shows")
    messages: Mapped[list["ChatMessage"]] = relationship(back_populates="show")
    whatnot_show: Mapped["WhatnotShow | None"] = relationship()  # noqa: F821 (models/whatnot.py)


class DeletedRecording(db.Model):
    """A laptop recording whose data the owner deleted (services/recordings.py), by its key,
    so a late upload of the same recording (a laptop's outbox) is dropped instead of making
    it again. Only the key, who and when: nothing of the chat."""

    __tablename__ = "deleted_recordings"
    __table_args__ = (
        UniqueConstraint("organization_id", "show_key", name="uq_deleted_recordings_org_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    show_key: Mapped[str] = mapped_column(String(64), nullable=False)
    deleted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class ShowShelf(db.Model):
    """Where a product sits for one show: "B4" is shelf B, spot 4 (services/shelves.py). A
    table of its own, so saving a layout never touches the show's `updated_at` (read as the
    time chat last arrived)."""

    __tablename__ = "show_shelves"

    show_id: Mapped[int] = mapped_column(
        ForeignKey("shows.id", ondelete="CASCADE"), primary_key=True
    )
    code: Mapped[str] = mapped_column(String(4), primary_key=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"), nullable=False)


class ShelfLayout(db.Model):
    """A set of shelving units (services/shelf_layouts.py): the shop's own, laid out before any
    show (`show_id` None, one per shop), or one show's copy, which a new winner's-pick show takes
    from the shop's when it is made. A show's spots that hold a product are also rows of
    show_shelves, the table picks read; only shelf_layouts writes either. `version` goes up by
    one on every save, so a save made from an older reading is refused, never lost."""

    __tablename__ = "shelf_layouts"
    __table_args__ = (
        Index(
            "uq_shelf_layouts_shop",
            "organization_id",
            unique=True,
            postgresql_where=text("show_id IS NULL"),
        ),
        UniqueConstraint("show_id", name="uq_shelf_layouts_show"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    show_id: Mapped[int | None] = mapped_column(ForeignKey("shows.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    units: Mapped[list["ShelfUnit"]] = relationship(
        order_by="ShelfUnit.position", cascade="all, delete-orphan", passive_deletes=True
    )


class ShelfUnit(db.Model):
    """One shelving unit of a layout: its letter is its name ("A"), never changed by moving it;
    `position` is only where it stands on screen, left to right."""

    __tablename__ = "shelf_units"
    __table_args__ = (
        UniqueConstraint("layout_id", "letter", name="uq_shelf_units_layout_letter"),
        CheckConstraint("letter ~ '^[A-Z]$'", name="ck_shelf_units_letter"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    layout_id: Mapped[int] = mapped_column(
        ForeignKey("shelf_layouts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    letter: Mapped[str] = mapped_column(String(1), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)

    spots: Mapped[list["ShelfSpot"]] = relationship(
        order_by="ShelfSpot.number", cascade="all, delete-orphan", passive_deletes=True
    )


class ShelfSpot(db.Model):
    """One spot of a unit: "A7" is unit A, number 7. Numbers run on from the top shelf down,
    left to right (`shelf` 0 is the top one), so they follow from where the spot stands. An
    empty spot has no product; `quantity` is how many units were put on it (None: not
    counted)."""

    __tablename__ = "shelf_spots"
    __table_args__ = (
        CheckConstraint("number BETWEEN 1 AND 99", name="ck_shelf_spots_number"),
        CheckConstraint("shelf >= 0", name="ck_shelf_spots_shelf"),
        CheckConstraint("quantity IS NULL OR quantity >= 0", name="ck_shelf_spots_quantity"),
    )

    unit_id: Mapped[int] = mapped_column(
        ForeignKey("shelf_units.id", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    shelf: Mapped[int] = mapped_column(Integer, nullable=False)
    sku_id: Mapped[int | None] = mapped_column(ForeignKey("skus.id", ondelete="SET NULL"))
    quantity: Mapped[int | None] = mapped_column(Integer)

    sku: Mapped["Sku | None"] = relationship()  # noqa: F821 (models/inventory.py)


class ShowSaleMode(db.Model):
    """A show that sells differently from the shop's usual way (services/sale_mode.py). A
    table of its own for the reason ShowShelf is one: changing it never touches the show's
    `updated_at` (read as the time chat last arrived)."""

    __tablename__ = "show_sale_modes"
    __table_args__ = (
        CheckConstraint("mode IN ('winners_pick', 'listing')", name="ck_show_sale_modes_mode"),
    )

    show_id: Mapped[int] = mapped_column(
        ForeignKey("shows.id", ondelete="CASCADE"), primary_key=True
    )
    mode: Mapped[str] = mapped_column(String(16), nullable=False)


class ChatMessage(db.Model):
    """One raw chat line, immutable. client_id is the extension's row id (idempotency key).

    source is "chat" for a line typed in the chat, "player" for a win the extension read
    from Whatnot's video player (viewers cannot write there; see rules.classify)."""

    __tablename__ = "chat_messages"
    __table_args__ = (
        UniqueConstraint("show_id", "client_id", name="uq_chat_messages_show_client"),
        Index("ix_chat_messages_show_seq", "show_id", "seq"),
        Index("ix_chat_messages_show_username", "show_id", "username"),
        Index("ix_chat_messages_show_captured", "show_id", "captured_at"),
        # The parser's "same chat line again, maybe from the other laptop" check looks across
        # the shop's shows by sender and time (pipeline._same_chat_line_near).
        Index("ix_chat_messages_username_captured", "username", "captured_at"),
        CheckConstraint("source IN ('chat', 'player')", name="ck_chat_messages_source"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    show_id: Mapped[int] = mapped_column(ForeignKey("shows.id"), nullable=False)
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"))
    client_id: Mapped[str] = mapped_column(String(16), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    username: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    body: Mapped[str] = mapped_column(Text, nullable=False)
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(
        String(8), nullable=False, default="chat", server_default="chat"
    )
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    show: Mapped[Show] = relationship(back_populates="messages")


class RecordingJoin(db.Model):
    """A second laptop that started recording a show another laptop was already recording
    (both pages name the same Whatnot stream): its key uploads into that show, so one show
    holds both laptops' chat (services/joins.py). Never deleted on its own: it goes with the
    show."""

    __tablename__ = "recording_joins"
    __table_args__ = (
        UniqueConstraint("organization_id", "show_key", name="uq_recording_joins_org_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    show_key: Mapped[str] = mapped_column(String(64), nullable=False)  # the joining laptop's
    show_id: Mapped[int] = mapped_column(
        ForeignKey("shows.id", ondelete="CASCADE"), nullable=False, index=True
    )
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class ChatCopy(db.Model):
    """A line a second laptop also captured, kept as a copy of the line already stored
    instead of a second line (services/joins.py): the chat, the parser and the counts see it
    once. At most one copy per laptop per line; `client_id` makes a re-sent copy a no-op."""

    __tablename__ = "chat_copies"
    __table_args__ = (
        UniqueConstraint("message_id", "device_id", name="uq_chat_copies_message_device"),
        Index("ix_chat_copies_device_client", "device_id", "client_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    message_id: Mapped[int] = mapped_column(
        ForeignKey("chat_messages.id", ondelete="CASCADE"), nullable=False
    )
    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
    )
    client_id: Mapped[str] = mapped_column(String(16), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class RateLimit(db.Model):
    """Fixed-window attempt counters (services/ratelimit.py). Shared by every gunicorn
    worker because it lives in Postgres; rows older than a day are pruned."""

    __tablename__ = "rate_limits"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
