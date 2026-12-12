"""two laptops, one show: recording joins and chat copies

Revision ID: 5a1c0d2e7b48
Revises: 4408519a1fea
Create Date: 2026-12-12 19:30:00

`recording_joins`: a second laptop recording a show another laptop already records (both
pages name the same Whatnot stream) uploads into that show (services/joins.py).
`chat_copies`: a line the second laptop also captured is kept as a copy of the stored line,
not as a second line. Expand-only: two new tables, nothing an older release reads.
"""

import sqlalchemy as sa
from alembic import op

revision = "5a1c0d2e7b48"
down_revision = "4408519a1fea"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "recording_joins",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False
        ),
        sa.Column("show_key", sa.String(64), nullable=False),
        sa.Column(
            "show_id", sa.Integer(), sa.ForeignKey("shows.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "device_id",
            sa.Integer(),
            sa.ForeignKey("devices.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("organization_id", "show_key", name="uq_recording_joins_org_key"),
    )
    op.create_index("ix_recording_joins_show_id", "recording_joins", ["show_id"])
    op.create_table(
        "chat_copies",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "message_id",
            sa.BigInteger(),
            sa.ForeignKey("chat_messages.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "device_id",
            sa.Integer(),
            sa.ForeignKey("devices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("client_id", sa.String(16), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("message_id", "device_id", name="uq_chat_copies_message_device"),
    )
    op.create_index("ix_chat_copies_device_client", "chat_copies", ["device_id", "client_id"])


def downgrade():
    op.drop_index("ix_chat_copies_device_client", table_name="chat_copies")
    op.drop_table("chat_copies")
    op.drop_index("ix_recording_joins_show_id", table_name="recording_joins")
    op.drop_table("recording_joins")
