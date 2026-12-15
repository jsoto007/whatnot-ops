"""per-person permissions: users.permission_overrides

Revision ID: 7c2e4f9a1b50
Revises: 5a1c0d2e7b48
Create Date: 2026-12-15 21:00:00

The owner turns permissions on or off for one person against their role's defaults
(services/permissions.py). Expand-only: one nullable column, NULL means "as the role".
"""

import sqlalchemy as sa
from alembic import op

revision = "7c2e4f9a1b50"
down_revision = "5a1c0d2e7b48"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("permission_overrides", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("users", "permission_overrides")
