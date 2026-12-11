"""whatnot accounts (expand)

Revision ID: 3542696ee9f1
Revises: 00b984e8be7b
Create Date: 2026-12-10 23:40:00

The first step towards one shop selling on several Whatnot seller accounts: every row the
app reads from Whatnot says which account (`whatnot_connections` row) it was read with.
Expand only: a nullable `connection_id` on the eight tables a token reads into, filled from
the shop's one connection, plus indexes. Nothing is dropped, renamed or made NOT NULL, so a
process still on the previous release (the worker, or the old web until the new one is
healthy) keeps working against this schema: it inserts rows with no `connection_id`, which
`connection.adopt_orphans` gives to the shop's first account at the next timer pass, and it
still names `uq_whatnot_sync_org_resource`, which stays until the contract revision.

Order items and lots carry no column: they follow their order and shipment. Recordings
(`shows`) carry none: their account comes from the Whatnot show they are tied to.
Scraper shipments (no `whatnot_id`) were not read with a token and keep NULL.

Raw SQL for the backfill: it leaves `whatnot_shipments.updated_at` alone (that column says
when Whatnot's data last changed).
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "3542696ee9f1"
down_revision = "00b984e8be7b"
branch_labels = None
depends_on = None

TABLES = (
    "whatnot_shows",
    "whatnot_orders",
    "whatnot_shipments",
    "whatnot_variants",
    "whatnot_reports",
    "whatnot_ledger",
    "whatnot_sync_state",
    "whatnot_events",
)

# (index name, table, columns, partial WHERE or None, unique)
# (plus the unique constraint `uq_whatnot_sync_org_conn_resource`: one bookkeeping row
# per shop, account and kind of reading. A constraint, so ON CONFLICT can name it.)
INDEXES = (
    ("ix_whatnot_shows_conn_status", "whatnot_shows", ["connection_id", "status"], None, False),
    (
        "ix_whatnot_orders_conn_status",
        "whatnot_orders",
        ["connection_id", "status", "ordered_at"],
        None,
        False,
    ),
    (
        "ix_whatnot_shipments_conn_status",
        "whatnot_shipments",
        ["connection_id", "status"],
        "whatnot_id IS NOT NULL",
        False,
    ),
    ("ix_whatnot_variants_conn", "whatnot_variants", ["connection_id"], None, False),
    (
        "ix_whatnot_reports_conn_status",
        "whatnot_reports",
        ["connection_id", "status"],
        None,
        False,
    ),
    (
        "ix_whatnot_ledger_conn_completed",
        "whatnot_ledger",
        ["connection_id", "completed_at"],
        None,
        False,
    ),
    ("ix_whatnot_events_conn_status", "whatnot_events", ["connection_id", "status"], None, False),
    ("ix_whatnot_connections_org", "whatnot_connections", ["organization_id"], None, False),
)


def upgrade():
    bind = op.get_bind()
    shared = bind.execute(
        sa.text(
            "SELECT organization_id FROM whatnot_connections "
            "GROUP BY organization_id HAVING count(*) > 1 LIMIT 1"
        )
    ).first()
    if shared is not None:
        raise RuntimeError("a shop has more than one Whatnot connection row; nothing changed")

    for table in TABLES:
        op.add_column(table, sa.Column("connection_id", sa.Integer(), nullable=True))
        op.create_foreign_key(
            f"fk_{table}_connection", table, "whatnot_connections", ["connection_id"], ["id"]
        )

    for table in TABLES:
        only_read = " AND t.whatnot_id IS NOT NULL" if table == "whatnot_shipments" else ""
        op.execute(
            f"UPDATE {table} AS t SET connection_id = c.id "  # noqa: S608 - fixed names
            "FROM whatnot_connections AS c "
            f"WHERE c.organization_id = t.organization_id AND t.connection_id IS NULL{only_read}"
        )

    for name, table, columns, where, unique in INDEXES:
        op.create_index(
            name,
            table,
            columns,
            unique=unique,
            postgresql_where=sa.text(where) if where else None,
        )
    op.create_unique_constraint(
        "uq_whatnot_sync_org_conn_resource",
        "whatnot_sync_state",
        ["organization_id", "connection_id", "resource"],
    )


def downgrade():
    op.drop_constraint("uq_whatnot_sync_org_conn_resource", "whatnot_sync_state", type_="unique")
    for name, table, *_ in reversed(INDEXES):
        op.drop_index(name, table_name=table)
    for table in reversed(TABLES):
        op.drop_constraint(f"fk_{table}_connection", table, type_="foreignkey")
        op.drop_column(table, "connection_id")
