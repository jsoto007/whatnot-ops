"""shelf layouts

Revision ID: 7b3e5d91c4a8
Revises: 7d3e9a41c0b2
Create Date: 2026-12-04 15:00:00

Shelving units (Javier's calls, 2026-12-04): a layout is the shop's own (show_id NULL, one per
shop) or one show's copy; a layout has lettered units, a unit has numbered spots on stacked
shelves, a spot may be empty and may say how many units were put on it. show_shelves stays
the table picks read: a show's spots that hold a product are written there too
(services/shelf_layouts.py).

Three new empty tables, no data change and no enum (written by hand: `flask db migrate`
reads the development database). A show laid out before this revision keeps its
show_shelves rows; the editor reads them as one shelf per letter until it is saved again.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "7b3e5d91c4a8"
down_revision = "7d3e9a41c0b2"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "shelf_layouts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("show_id", sa.Integer(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"]),
        sa.ForeignKeyConstraint(["show_id"], ["shows.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["updated_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("show_id", name="uq_shelf_layouts_show"),
    )
    op.create_index(
        "uq_shelf_layouts_shop",
        "shelf_layouts",
        ["organization_id"],
        unique=True,
        postgresql_where=sa.text("show_id IS NULL"),
    )
    op.create_table(
        "shelf_units",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("layout_id", sa.Integer(), nullable=False),
        sa.Column("letter", sa.String(length=1), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint("letter ~ '^[A-Z]$'", name="ck_shelf_units_letter"),
        sa.ForeignKeyConstraint(["layout_id"], ["shelf_layouts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("layout_id", "letter", name="uq_shelf_units_layout_letter"),
    )
    op.create_index("ix_shelf_units_layout_id", "shelf_units", ["layout_id"])
    op.create_table(
        "shelf_spots",
        sa.Column("unit_id", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("shelf", sa.Integer(), nullable=False),
        sa.Column("sku_id", sa.Integer(), nullable=True),
        sa.Column("quantity", sa.Integer(), nullable=True),
        sa.CheckConstraint("number BETWEEN 1 AND 99", name="ck_shelf_spots_number"),
        sa.CheckConstraint("shelf >= 0", name="ck_shelf_spots_shelf"),
        sa.CheckConstraint("quantity IS NULL OR quantity >= 0", name="ck_shelf_spots_quantity"),
        sa.ForeignKeyConstraint(["sku_id"], ["skus.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["unit_id"], ["shelf_units.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("unit_id", "number"),
    )


def downgrade():
    op.drop_table("shelf_spots")
    op.drop_index("ix_shelf_units_layout_id", table_name="shelf_units")
    op.drop_table("shelf_units")
    op.drop_index("uq_shelf_layouts_shop", table_name="shelf_layouts")
    op.drop_table("shelf_layouts")
