"""sale gifts

Revision ID: 00b984e8be7b
Revises: 7b3e5d91c4a8
Create Date: 2026-12-07 17:53:00

A gift with a win: a real product taken from stock, free (services/sale_gifts.py). One new
empty table, no data change and no enum. A gift is never a sale_items row (it has no price).
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "00b984e8be7b"
down_revision = "7b3e5d91c4a8"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "sale_gifts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("sale_id", sa.Integer(), nullable=False),
        sa.Column("sku_id", sa.Integer(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("held_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("held_in_box", sa.Boolean(), nullable=True),
        sa.Column("created_by_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_by_id", sa.Integer(), nullable=True),
        sa.Column("closed_why", sa.String(length=40), nullable=True),
        sa.ForeignKeyConstraint(["closed_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"]),
        sa.ForeignKeyConstraint(["sale_id"], ["sales.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sku_id"], ["skus.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("sale_gifts", schema=None) as batch_op:
        batch_op.create_index("ix_sale_gifts_org", ["organization_id"], unique=False)
        batch_op.create_index("ix_sale_gifts_sale", ["sale_id"], unique=False)
        batch_op.create_index("ix_sale_gifts_sku", ["sku_id"], unique=False)
        batch_op.create_index(
            "ix_sale_gifts_held",
            ["held_since"],
            unique=False,
            postgresql_where=sa.text("held_since IS NOT NULL"),
        )
        batch_op.create_index(
            "uq_sale_gifts_request",
            ["organization_id", "request_id"],
            unique=True,
            postgresql_where=sa.text("request_id IS NOT NULL"),
        )


def downgrade():
    with op.batch_alter_table("sale_gifts", schema=None) as batch_op:
        batch_op.drop_index(
            "uq_sale_gifts_request", postgresql_where=sa.text("request_id IS NOT NULL")
        )
        batch_op.drop_index(
            "ix_sale_gifts_held", postgresql_where=sa.text("held_since IS NOT NULL")
        )
        batch_op.drop_index("ix_sale_gifts_sku")
        batch_op.drop_index("ix_sale_gifts_sale")
        batch_op.drop_index("ix_sale_gifts_org")

    op.drop_table("sale_gifts")
