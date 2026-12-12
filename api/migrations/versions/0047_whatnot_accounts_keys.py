"""whatnot accounts: one shop, several accounts (keys)

Revision ID: 4408519a1fea
Revises: 3542696ee9f1
Create Date: 2026-12-11 12:00:00

Lets a shop hold more than one Whatnot account: drops the two keys that allowed one per
shop, `uq_whatnot_connections_org` (one connection row) and `uq_whatnot_sync_org_resource`
(one bookkeeping row per kind of reading; `uq_whatnot_sync_org_conn_resource`, from 0046,
keeps one per account). Safe while the previous release still runs during the deploy: it
names neither key (its `note_failure` updates then inserts with no conflict target, and it
never adds a second connection). Rows that release stored with no account are given the
shop's first account again first, while the old key still holds them to one per shop.

Nothing is made NOT NULL yet: an older process may still write a row with no account, and
`connection.adopt_orphans` gives it one at the next timer pass.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "4408519a1fea"
down_revision = "3542696ee9f1"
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


def upgrade():
    # Dropping a key waits for every open transaction on the table, and every query behind
    # it waits too: an old worker's long read must fail this deploy fast (it is retried),
    # never freeze the live app behind it.
    op.execute("SET LOCAL lock_timeout = '5s'")
    for table in TABLES:
        only_read = " AND t.whatnot_id IS NOT NULL" if table == "whatnot_shipments" else ""
        op.execute(
            f"UPDATE {table} AS t SET connection_id = c.id "  # noqa: S608 - fixed names
            "FROM whatnot_connections AS c "
            f"WHERE c.organization_id = t.organization_id AND t.connection_id IS NULL{only_read}"
        )
    op.drop_constraint("uq_whatnot_sync_org_resource", "whatnot_sync_state", type_="unique")
    op.drop_constraint("uq_whatnot_connections_org", "whatnot_connections", type_="unique")


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    # A shop on one account may hold a row with no account beside its own for the same
    # reading (an older release wrote it during the deploy): that bookkeeping is the same
    # account's, and the account's own row is kept.
    bind.execute(
        sa.text(
            "DELETE FROM whatnot_sync_state AS n WHERE n.connection_id IS NULL AND EXISTS ("
            "SELECT 1 FROM whatnot_sync_state AS o WHERE o.organization_id = n.organization_id "
            "AND o.resource = n.resource AND o.connection_id IS NOT NULL) "
            "AND (SELECT count(*) FROM whatnot_connections AS c "
            "WHERE c.organization_id = n.organization_id) = 1"
        )
    )
    # Two left with no account for the same reading (an older release racing during the
    # deploy), still on a one-account shop: the one most lately read is kept.
    bind.execute(
        sa.text(
            "DELETE FROM whatnot_sync_state AS n WHERE n.connection_id IS NULL AND EXISTS ("
            "SELECT 1 FROM whatnot_sync_state AS o WHERE o.organization_id = n.organization_id "
            "AND o.resource = n.resource AND o.connection_id IS NULL AND ("
            "coalesce(o.last_ok_at, '-infinity') > coalesce(n.last_ok_at, '-infinity') OR "
            "(coalesce(o.last_ok_at, '-infinity') = coalesce(n.last_ok_at, '-infinity') "
            "AND o.id > n.id))) "
            "AND (SELECT count(*) FROM whatnot_connections AS c "
            "WHERE c.organization_id = n.organization_id) = 1"
        )
    )
    shared = bind.execute(
        sa.text(
            "SELECT 1 FROM whatnot_connections GROUP BY organization_id HAVING count(*) > 1 "
            "UNION ALL "
            "SELECT 1 FROM whatnot_sync_state GROUP BY organization_id, resource "
            "HAVING count(*) > 1 LIMIT 1"
        )
    ).first()
    if shared is not None:
        raise RuntimeError(
            "a shop has more than one Whatnot account: the one-account keys cannot come back; "
            "nothing changed"
        )
    op.create_unique_constraint(
        "uq_whatnot_connections_org", "whatnot_connections", ["organization_id"]
    )
    op.create_unique_constraint(
        "uq_whatnot_sync_org_resource", "whatnot_sync_state", ["organization_id", "resource"]
    )
