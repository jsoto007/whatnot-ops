"""One shop, several Whatnot seller accounts: the groundwork.

Every row the app reads from Whatnot says which account (`whatnot_connections` row) read
it; a client knows its account; each account has its own request budget; a job names its
account and one queued by an older release means the shop's first; rows an older release
stored with no account are given the shop's. A shop still has at most one account here, so
nothing a person sees changes. Handles and ids are made up.
"""

from datetime import UTC, datetime, timedelta

import pytest
from flask_migrate import downgrade, upgrade
from sqlalchemy import inspect, select, text

from app.db import db
from app.models import (
    Job,
    Organization,
    RateLimit,
    Show,
    WhatnotConnection,
    WhatnotEvent,
    WhatnotOrder,
    WhatnotShipment,
    WhatnotShow,
    WhatnotSyncState,
)
from app.services.whatnot import NotConnected, client_for, connection, sync, throttle, webhooks

SELLER = "7654321"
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


@pytest.fixture
def acct(app, world, fake_whatnot):
    with app.app_context():
        conn = WhatnotConnection(
            organization_id=world["org"],
            seller_id=SELLER,
            username="seller_made_up",
            connected_at=datetime.now(UTC) - timedelta(days=1),
        )
        db.session.add(conn)
        db.session.commit()
        return {**world, "fake": fake_whatnot, "conn": conn.id}


# ---------- the migration ----------


def test_the_migration_adds_and_drops_the_account_columns(app):
    """Down to its parent and up again on the test database (the suite built it with
    `upgrade()`, the up half). Always left at head."""
    with app.app_context():
        db.session.remove()
        db.engine.dispose()
        try:
            downgrade(revision="00b984e8be7b")
            for table in TABLES:
                columns = {c["name"] for c in inspect(db.engine).get_columns(table)}
                assert "connection_id" not in columns, table
        finally:
            upgrade()
        for table in TABLES:
            columns = {c["name"] for c in inspect(db.engine).get_columns(table)}
            assert "connection_id" in columns, table
        sync_keys = {
            u["name"] for u in inspect(db.engine).get_unique_constraints("whatnot_sync_state")
        }
        assert "uq_whatnot_sync_org_conn_resource" in sync_keys
        # At head (0047) the one-account keys are gone: a row per account, several accounts.
        assert "uq_whatnot_sync_org_resource" not in sync_keys
        uniques = {
            u["name"] for u in inspect(db.engine).get_unique_constraints("whatnot_connections")
        }
        assert "uq_whatnot_connections_org" not in uniques


def _keys(table: str) -> set[str]:
    return {u["name"] for u in inspect(db.engine).get_unique_constraints(table)}


def test_0047_puts_the_one_account_keys_back_only_while_no_shop_has_two(app, world):
    """Down to 0046 brings the one-account keys back; with a shop on two accounts it refuses
    and changes nothing. Always left at head."""
    with app.app_context():
        db.session.remove()
        db.engine.dispose()
        try:
            downgrade(revision="3542696ee9f1")
            assert "uq_whatnot_sync_org_resource" in _keys("whatnot_sync_state")
            assert "uq_whatnot_connections_org" in _keys("whatnot_connections")
        finally:
            upgrade()
        assert "uq_whatnot_connections_org" not in _keys("whatnot_connections")
        for seller in ("1000001", "1000002"):
            db.session.add(WhatnotConnection(organization_id=world["org"], seller_id=seller))
        db.session.commit()
        db.session.remove()
        db.engine.dispose()
        try:
            # Flask-Migrate logs the migration's refusal and exits 1.
            with pytest.raises(SystemExit):
                downgrade(revision="3542696ee9f1")
            assert "uq_whatnot_connections_org" not in _keys("whatnot_connections")
        finally:
            upgrade()
        assert "uq_whatnot_connections_org" not in _keys("whatnot_connections")


# ---------- what an account reads carries it ----------


def test_shows_orders_and_bookkeeping_read_by_an_account_carry_it(app, acct):
    fake = acct["fake"]
    ws = fake.add_show(status="ended", start=datetime.now(UTC) - timedelta(hours=2))
    fake.add_order(show_id=ws["id"], buyer="buyer_made_up", items=[{"title": "Lot #1"}])
    with app.app_context():
        client = client_for(db.session.get(WhatnotConnection, acct["conn"]))
        assert client.connection_id == acct["conn"]
        sync._run(
            acct["org"],
            "shows",
            lambda: {"shows": sync.sync_shows(acct["org"], client)},
            connection_id=client.connection_id,
        )
        row = db.session.scalar(select(WhatnotShow).where(WhatnotShow.whatnot_id == ws["id"]))
        sync.sync_show_orders(acct["org"], client, row)
        db.session.commit()
        assert row.connection_id == acct["conn"]
        orders = db.session.scalars(select(WhatnotOrder)).all()
        assert orders and {o.connection_id for o in orders} == {acct["conn"]}
        assert connection.sync_state(acct["org"], "shows").connection_id == acct["conn"]


def test_a_client_made_from_a_shop_id_is_the_shops_first_account(app, acct):
    """Kept for a shop with one account and for tests: the shop's first connected account."""
    with app.app_context():
        assert client_for(acct["org"]).connection_id == acct["conn"]
        db.session.get(WhatnotConnection, acct["conn"]).disconnected_at = datetime.now(UTC)
        db.session.commit()
        with pytest.raises(NotConnected):
            client_for(acct["org"])
        with pytest.raises(NotConnected):
            client_for(None)  # a row whose account is gone


def test_a_webhook_event_carries_the_account_it_came_for(app, acct):
    with app.app_context():
        body = {
            "type": "orders.updated",
            "seller_id": SELLER,
            "data": {"id": "1000000001"},
            "timestamp": datetime.now(UTC).isoformat(),
        }
        assert webhooks.accept(body, "made-up-webhook-1") == "queued"
        db.session.commit()
        event = db.session.scalar(select(WhatnotEvent))
        assert event.connection_id == acct["conn"]


# ---------- each account has its own request budget ----------


def test_each_account_paces_on_its_own_budget(app, acct):
    with app.app_context():
        conn = db.session.get(WhatnotConnection, acct["conn"])
        assert throttle.budget_key(conn) == f"whatnot-out:seller:{SELLER}"
        # Before there is an account (the first "who are you" at Connect): the shop's own.
        assert throttle.budget_key(acct["org"]) == f"whatnot-out:org:{acct['org']}"
        client_for(conn).me()
        keys = set(db.session.scalars(select(RateLimit.key)))
        assert f"whatnot-out:seller:{SELLER}" in keys
        assert not any(k.startswith("whatnot-out:org:") for k in keys)


# ---------- jobs name their account ----------


def test_a_job_names_its_account_and_an_old_one_means_the_shops_first(app, acct):
    with app.app_context():
        conn = db.session.get(WhatnotConnection, acct["conn"])
        assert connection.for_payload({"org_id": acct["org"]}) is conn  # queued by an older release
        assert connection.for_payload({"org_id": acct["org"], "connection_id": conn.id}) is conn
        other = Organization(name="Other shop", slug="other-shop")
        db.session.add(other)
        db.session.flush()
        theirs = WhatnotConnection(organization_id=other.id, seller_id="1111111")
        db.session.add(theirs)
        db.session.flush()
        # Never another shop's account, and never the shop's first in place of a named one.
        assert connection.for_payload({"org_id": acct["org"], "connection_id": theirs.id}) is None
        conn.disconnected_at = datetime.now(UTC)
        db.session.flush()
        assert connection.for_payload({"org_id": acct["org"], "connection_id": conn.id}) is None


def test_the_timer_queues_a_pass_per_account_naming_it(app, acct):
    with app.app_context():
        assert sync.schedule_all() == 1
        job = db.session.scalar(select(Job).where(Job.kind == "whatnot_sync"))
        assert job.payload == {"org_id": acct["org"], "connection_id": acct["conn"]}


# ---------- rows an older release stored with no account ----------


def test_rows_an_older_release_stored_are_given_the_shops_account(app, acct):
    long_ago = datetime(2026, 11, 1, tzinfo=UTC)
    with app.app_context():
        org = acct["org"]
        db.session.add_all(
            [
                WhatnotShow(organization_id=org, whatnot_id="show-made-up"),
                WhatnotOrder(
                    organization_id=org, whatnot_id="1000000002", status="pending_fulfillment"
                ),
                WhatnotSyncState(organization_id=org, resource="orders"),
            ]
        )
        api = WhatnotShipment(
            organization_id=org, row_key="a" * 64, recipient="buyer_made_up", whatnot_id="900000001"
        )
        scraped = WhatnotShipment(organization_id=org, row_key="b" * 64, recipient="buyer_two")
        db.session.add_all([api, scraped])
        db.session.flush()
        db.session.execute(
            WhatnotShipment.__table__.update().values(updated_at=long_ago)  # as Whatnot said
        )
        db.session.commit()

        assert connection.adopt_orphans(org) == 4
        db.session.commit()
        db.session.expire_all()
        assert db.session.scalar(select(WhatnotShow.connection_id)) == acct["conn"]
        assert db.session.scalar(select(WhatnotOrder.connection_id)) == acct["conn"]
        assert connection.sync_state(org, "orders").connection_id == acct["conn"]
        assert db.session.get(WhatnotShipment, api.id).connection_id == acct["conn"]
        # A shipment the laptop scraped from Seller Hub was read with no token: no account.
        assert db.session.get(WhatnotShipment, scraped.id).connection_id is None
        # Giving it its account is not news from Whatnot: "updated" stays as it was.
        assert db.session.get(WhatnotShipment, api.id).updated_at == long_ago
        assert connection.adopt_orphans(org) == 0  # nothing left


def test_the_timer_gives_old_rows_their_account(app, acct):
    with app.app_context():
        db.session.add(WhatnotShow(organization_id=acct["org"], whatnot_id="show-made-up-2"))
        db.session.commit()
        sync.schedule_all()
        db.session.expire_all()
        assert db.session.scalar(select(WhatnotShow.connection_id)) == acct["conn"]


def test_a_shop_with_no_account_adopts_nothing(app, world):
    with app.app_context():
        db.session.add(WhatnotShow(organization_id=world["org"], whatnot_id="show-made-up-3"))
        db.session.commit()
        assert connection.adopt_orphans(world["org"]) == 0
        assert db.session.scalar(select(WhatnotShow.connection_id)) is None


def test_a_row_another_process_holds_never_stops_the_timer(app, acct):
    """During a deploy the old worker may hold a row the sweep would adopt (a label claim
    locks its shipment). The sweep skips that row without waiting for it (so it can never be
    half of a deadlock), gives the others their account, and queues the passes all the same;
    a later sweep adopts the held row."""
    import time

    import psycopg

    with app.app_context():
        held = WhatnotShipment(
            organization_id=acct["org"],
            row_key="c" * 64,
            recipient="buyer_made_up",
            whatnot_id="900000002",
        )
        free = WhatnotOrder(
            organization_id=acct["org"], whatnot_id="1000000009", status="pending_fulfillment"
        )
        db.session.add_all([held, free])
        db.session.commit()
        held_id, free_id = held.id, free.id
        url = db.engine.url.render_as_string(hide_password=False).replace("+psycopg", "")
    other = psycopg.connect(url, autocommit=False)
    try:
        other.execute("SELECT id FROM whatnot_shipments WHERE id = %s FOR UPDATE", (held_id,))
        with app.app_context():
            began = time.monotonic()
            assert sync.schedule_all() == 1
            assert time.monotonic() - began < 1.5  # no wait for the held row's lock
            assert db.session.scalar(select(Job).where(Job.kind == "whatnot_sync")) is not None
            assert db.session.get(WhatnotShipment, held_id).connection_id is None
            assert db.session.get(WhatnotOrder, free_id).connection_id == acct["conn"]
    finally:
        other.rollback()
        other.close()
    with app.app_context():
        assert connection.adopt_orphans(acct["org"]) == 1  # the next sweep


def test_a_refused_read_is_remembered_with_its_account(app, acct):
    """A rejected token is noted on the reading's bookkeeping row with the account that read
    (a new row, or an older release's row with none); an account already there is kept."""
    from app.services.whatnot.client import Unauthorized

    org, cid = acct["org"], acct["conn"]
    with app.app_context():
        db.session.add(WhatnotSyncState(organization_id=org, resource="ledger"))  # older release
        db.session.commit()
        connection.note_failure(org, Unauthorized("no"), "orders", cid)
        connection.note_failure(org, Unauthorized("no"), "ledger", cid)
        connection.note_failure(org, Unauthorized("no"), "orders", None)  # never wipes it
        rows = db.session.scalars(
            select(WhatnotSyncState).where(WhatnotSyncState.organization_id == org)
        ).all()
        assert sorted((r.resource, r.connection_id, bool(r.last_error)) for r in rows) == [
            ("ledger", cid, True),
            ("orders", cid, True),
        ]


def test_a_refused_read_is_remembered_once_the_old_key_is_gone(app, acct):
    """The next release drops the one-row-per-shop key while this code may still run (a
    deploy's old worker): noting a refused read names no key, so it keeps working, and still
    keeps one row per kind of reading."""
    from app.services.whatnot.client import Unauthorized

    org, cid = acct["org"], acct["conn"]
    with app.app_context():
        with db.engine.begin() as c:
            c.execute(
                text("ALTER TABLE whatnot_sync_state DROP CONSTRAINT uq_whatnot_sync_org_resource")
            )
        try:
            connection.note_failure(org, Unauthorized("no"), "orders", cid)
            connection.note_failure(org, Unauthorized("no"), "orders", cid)
            rows = db.session.scalars(
                select(WhatnotSyncState).where(
                    WhatnotSyncState.organization_id == org, WhatnotSyncState.resource == "orders"
                )
            ).all()
            assert [(r.connection_id, bool(r.last_error)) for r in rows] == [(cid, True)]
        finally:
            db.session.rollback()
            with db.engine.begin() as c:
                c.execute(
                    text(
                        "ALTER TABLE whatnot_sync_state ADD CONSTRAINT "
                        "uq_whatnot_sync_org_resource UNIQUE (organization_id, resource)"
                    )
                )


def test_reading_an_order_again_fills_in_its_account_and_moves_no_money(app, acct):
    """An order an older release stored (no account) read again: it gains the account, and
    every figure stays as it was. A read that names no account never wipes one."""
    fake = acct["fake"]
    ws = fake.add_show(status="ended", start=datetime.now(UTC) - timedelta(hours=2))
    fake.add_order(
        show_id=ws["id"], buyer="buyer_made_up", items=[{"title": "Lot #7", "price": 2500}]
    )
    money = (
        "status",
        "buyer_username",
        "subtotal_cents",
        "shipping_cents",
        "tax_cents",
        "discount_cents",
        "total_cents",
        "currency",
        "ordered_at",
    )
    with app.app_context():
        org, cid = acct["org"], acct["conn"]
        client = client_for(db.session.get(WhatnotConnection, cid))
        show = sync.sync_show(org, client, ws["id"])
        sync.sync_show_orders(org, client, show)
        db.session.commit()
        db.session.execute(WhatnotOrder.__table__.update().values(connection_id=None))
        db.session.commit()
        order = db.session.scalar(select(WhatnotOrder))
        before = {k: getattr(order, k) for k in money}
        assert before["subtotal_cents"]  # a real figure to keep

        sync.sync_show_orders(org, client, show)  # this release reads it again
        db.session.commit()
        db.session.refresh(order)
        assert order.connection_id == cid
        assert {k: getattr(order, k) for k in money} == before

        sync.upsert_order(org, client.order(order.whatnot_id), None)  # an account-less write
        db.session.commit()
        db.session.refresh(order)
        assert order.connection_id == cid
        assert {k: getattr(order, k) for k in money} == before


# ---------- rows an older release left with no account (one-account shop) ----------


def _left_by_older_release(org_id: int, resource: str, **values) -> None:
    db.session.add(
        WhatnotSyncState(organization_id=org_id, resource=resource, connection_id=None, **values)
    )
    db.session.commit()


def test_a_show_list_read_by_an_older_release_still_counts_as_read(app, acct):
    """The "recorded on another Whatnot account" warning needs the show list read; the read
    an older release wrote with no account is the first account's."""
    now = datetime.now(UTC)
    with app.app_context():
        show = db.session.get(Show, acct["show"])
        show.started_at = now - timedelta(hours=3)
        show.source_url = "https://www.whatnot.com/live/7b0c2f9e-3d1a-4c55-9e0b-5a6f00c0ffee"
        db.session.commit()
        _left_by_older_release(acct["org"], "shows", last_ok_at=now)
        assert [s.id for s in sync.other_accounts(acct["org"])] == [acct["show"]]


def test_a_working_token_clears_a_refusal_an_older_release_noted(app, acct):
    with app.app_context():
        _left_by_older_release(acct["org"], "ledger", last_error="Unauthorized unauthenticated")
        connection.note_ok(db.session.get(WhatnotConnection, acct["conn"]))
        db.session.commit()
        row = db.session.scalar(
            select(WhatnotSyncState).where(WhatnotSyncState.resource == "ledger")
        )
        assert row.last_error is None


def test_two_leftover_rows_of_one_reading_never_stop_the_others_being_adopted(app, acct):
    """An older release racing during the deploy can leave two rows of one reading with no
    account: adoption leaves those two and still gives every other row its account."""
    with app.app_context():
        _left_by_older_release(acct["org"], "catalog")
        _left_by_older_release(acct["org"], "catalog")
        db.session.add(WhatnotShow(organization_id=acct["org"], whatnot_id="1000000099"))
        db.session.commit()
        assert connection.adopt_orphans(acct["org"]) >= 1
        db.session.expire_all()
        show = db.session.scalar(select(WhatnotShow).where(WhatnotShow.whatnot_id == "1000000099"))
        assert show.connection_id == acct["conn"]
        state = connection.sync_state(acct["org"], "catalog", acct["conn"])
        assert state.connection_id == acct["conn"]  # one of the two is taken when next used


def test_0047_comes_back_down_on_a_one_account_shop_with_leftover_rows(app, acct):
    """Rows an older release left with no account beside the account's own, or two of one
    reading: on a one-account shop the downgrade keeps one row per reading and goes through.
    Always left at head."""
    now = datetime.now(UTC)
    with app.app_context():
        db.session.add_all(
            [
                WhatnotSyncState(
                    organization_id=acct["org"], resource="shows", connection_id=acct["conn"]
                ),
                WhatnotSyncState(organization_id=acct["org"], resource="shows"),
                WhatnotSyncState(organization_id=acct["org"], resource="catalog", last_ok_at=now),
                WhatnotSyncState(organization_id=acct["org"], resource="catalog"),
            ]
        )
        db.session.commit()
        db.session.remove()
        db.engine.dispose()
        try:
            downgrade(revision="3542696ee9f1")
            assert "uq_whatnot_sync_org_resource" in _keys("whatnot_sync_state")
            rows = db.session.execute(
                select(
                    WhatnotSyncState.resource,
                    WhatnotSyncState.connection_id,
                    WhatnotSyncState.last_ok_at,
                )
                .where(WhatnotSyncState.resource.in_(("shows", "catalog")))
                .order_by(WhatnotSyncState.resource)
            ).all()
            assert [(r, c, at is not None) for r, c, at in rows] == [
                ("catalog", None, True),
                ("shows", acct["conn"], False),
            ]
        finally:
            db.session.remove()
            upgrade()
