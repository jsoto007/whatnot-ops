"""One shop selling on two Whatnot accounts: each is read with its own token, keeps its own
bookkeeping, and one account's reads never decide anything about the other's shows, orders,
parcels or listings. Against the in-memory fake (`FakePlatform`: a token reads only its own
seller, the other's objects are a 404); every name here is made up.

Connecting the second account from Settings is not open yet: `two_sellers` inserts it.
"""

import base64
import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db import db
from app.models import (
    Job,
    Show,
    WhatnotConnection,
    WhatnotEvent,
    WhatnotLedgerEntry,
    WhatnotOrder,
    WhatnotShipment,
    WhatnotShow,
    WhatnotSyncState,
    WhatnotVariant,
)
from app.services.whatnot import (
    catalog,
    client_for,
    connection,
    orders,
    results,
    shipping,
    sync,
    tokens,
    webhooks,
)
from app.services.whatnot.client import NotConfigured, Unavailable
from app.services.whatnot.fake import ledger_csv

HOUR = timedelta(hours=1)


def _conn(cid: int) -> WhatnotConnection:
    return db.session.get(WhatnotConnection, cid, populate_existing=True)


def _show(whatnot_id: str) -> WhatnotShow:
    return db.session.scalar(select(WhatnotShow).where(WhatnotShow.whatnot_id == whatnot_id))


def _pass(two, which: str) -> None:
    sync.sync_job({"org_id": two["org"], "connection_id": two[f"conn_{which}"]})
    db.session.commit()


def _ended_show(fake, buyer: str = "buyer_made_up") -> dict:
    end = datetime.now(UTC) - 2 * HOUR
    show = fake.add_show(status="ended", start=end - 3 * HOUR, ended=end)
    fake.add_order(show_id=show["id"], buyer=buyer, items=[{"title": "Lot #3", "price": 500}])
    return show


def test_each_account_is_read_with_its_own_token(app, two_sellers):
    two = two_sellers
    _ended_show(two["a"])
    _ended_show(two["b"])
    with app.app_context():
        two["platform"].calls.clear()
        _pass(two, "a")
        asked = {seller for seller, _, path in two["platform"].calls if path != "/users/me"}
        assert asked == {two["a"].seller["id"]}
        two["platform"].calls.clear()
        _pass(two, "b")
        asked = {seller for seller, _, path in two["platform"].calls if path != "/users/me"}
        assert asked == {two["b"].seller["id"]}


def test_each_account_reads_its_own_show_list(app, two_sellers):
    """The show list is spaced per account: one account's read does not make the other's
    look done."""
    two = two_sellers
    show_a = _ended_show(two["a"])
    show_b = _ended_show(two["b"])
    with app.app_context():
        _pass(two, "a")
        _pass(two, "b")
        assert _show(show_a["id"]).connection_id == two["conn_a"]
        assert _show(show_b["id"]).connection_id == two["conn_b"]


def test_one_accounts_read_never_marks_the_others_show_read(app, two_sellers):
    """The failure that cancels paid sales: account A's order walk reaches its floor with none
    of B's orders and must not mark B's show "read in full"."""
    two = two_sellers
    show_b = _ended_show(two["b"])
    with app.app_context():
        sync.sync_shows(two["org"], client_for(_conn(two["conn_b"])))  # B's show list only
        db.session.commit()
        _pass(two, "a")
        assert _show(show_b["id"]).orders_synced_at is None
        _pass(two, "b")
        ws = _show(show_b["id"])
        assert ws.orders_synced_at is not None
        orders = db.session.scalars(
            select(WhatnotOrder).where(WhatnotOrder.whatnot_show_id == show_b["id"])
        ).all()
        assert [o.connection_id for o in orders] == [two["conn_b"]]


def test_the_shop_id_alone_never_picks_one_of_two_accounts(app, two_sellers):
    with app.app_context(), pytest.raises(RuntimeError):
        client_for(two_sellers["org"])


def test_a_rejected_token_flags_only_its_own_account(app, two_sellers):
    """Whatnot stops accepting the first account's token (revoked): that account is flagged
    "rejected", nothing is retried in a loop, and the second account reads on."""
    two = two_sellers
    _ended_show(two["b"])
    two["a"].token = "wn_pat_tk_revoked"  # Whatnot no longer knows the token the server has
    with app.app_context():
        _pass(two, "a")
        assert _conn(two["conn_a"]).problem == "token_rejected"
        assert _conn(two["conn_b"]).problem is None
        _pass(two, "b")
        assert _conn(two["conn_b"]).problem is None
        state = db.session.scalar(
            select(WhatnotSyncState).where(
                WhatnotSyncState.resource == "shows",
                WhatnotSyncState.connection_id == two["conn_b"],
            )
        )
        assert state.last_ok_at is not None and state.last_error is None


def test_a_refused_read_flags_only_the_account_that_read(app, two_sellers, monkeypatch):
    """A 401 in the middle of the first account's pass, from a token Whatnot then refuses for
    good (asked "who am I" again, it refuses that too), flags that account only."""
    two = two_sellers
    _ended_show(two["a"])
    monkeypatch.setattr(connection, "_token_still_works", lambda org_id, cid: False)
    with app.app_context():
        client_for(_conn(two["conn_a"]))  # who each token is: known before the failure
        two["a"].fail_next(401, "unauthenticated")
        with pytest.raises(Exception):  # noqa: B017 - the job is retried
            _pass(two, "a")
        db.session.rollback()
        assert _conn(two["conn_a"]).problem == "token_rejected"
        assert _conn(two["conn_b"]).problem is None


def test_an_account_whose_token_is_missing_is_flagged_and_skipped(app, two_sellers):
    """The second account's variable is not set on this process (a worker without it): its
    passes flag it and stop quietly; the first account's go on."""
    two = two_sellers
    _ended_show(two["a"])
    app.config["WHATNOT_API_TOKENS"] = {}
    with app.app_context():
        with pytest.raises(NotConfigured):
            client_for(_conn(two["conn_b"]))
    # Two tokens on the server, neither the second account's (the first one's, twice).
    app.config["WHATNOT_API_TOKENS"] = {"OTHER": two["a"].token}
    with app.app_context():
        _pass(two, "b")  # no exception: flagged, nothing read
        assert _conn(two["conn_b"]).problem == connection.TOKEN_MISSING
        _pass(two, "a")
        assert _conn(two["conn_a"]).problem is None


def test_a_one_account_shop_asks_no_one_who_its_token_is(app, fake_whatnot, world):
    """With one token there is nothing to choose: no extra call (the pinned request counts of
    every other test depend on it)."""
    with app.app_context():
        conn = WhatnotConnection(
            organization_id=world["org"],
            seller_id=fake_whatnot.seller["id"],
            username="host_shop",
            connected_at=datetime.now(UTC) - HOUR,
        )
        db.session.add(conn)
        db.session.commit()
        fake_whatnot.calls.clear()
        client_for(conn)
        assert fake_whatnot.calls == []


# ---------- what is decided per account ----------


def _modes(two, a: str, b: str) -> None:
    """Each account's way with Whatnot's orders ("auto": applied as they arrive)."""
    for key, mode in (("conn_a", a), ("conn_b", b)):
        conn = _conn(two[key])
        conn.orders_mode = mode
        conn.auto_since = datetime.now(UTC) - timedelta(days=2) if mode == "auto" else None
    db.session.commit()


def test_orders_are_applied_as_they_arrive_only_where_the_shows_own_account_says_so(
    app, two_sellers, monkeypatch
):
    """A applies as orders arrive, B only compares: B's show is never applied on A's say."""
    two = two_sellers
    show_a, show_b = _ended_show(two["a"], "buyer_a_made_up"), _ended_show(two["b"], "buyer_b")
    applied = []
    monkeypatch.setattr(sync, "ensure_recording", lambda ws: SimpleNamespace(id=-1, ws=ws))
    monkeypatch.setattr(
        orders, "apply", lambda show: applied.append(show.ws.whatnot_id) or {"summary": {}}
    )
    with app.app_context():
        _modes(two, "auto", "shadow")
        _pass(two, "a")
        _pass(two, "b")
        queued = db.session.scalars(select(Job).where(Job.kind == "whatnot_apply_show")).all()
        assert {j.payload["whatnot_show_id"] for j in queued} == {show_a["id"]}
        for show in (show_a, show_b):
            orders.apply_show_job({"org_id": two["org"], "whatnot_show_id": show["id"]})
        assert applied == [show_a["id"]]


def test_a_decline_in_chat_waits_for_whatnot_only_where_the_shows_own_account_applies_orders(
    app, two_sellers
):
    """`orders.decides`: with B only comparing, a decline the stream reads on B's show closes
    the sale as it always did, whatever A does."""
    two = two_sellers
    show_b = _ended_show(two["b"])
    with app.app_context():
        _pass(two, "b")
        show = db.session.get(Show, two["show"])
        show.whatnot_show_id = _show(show_b["id"]).id
        _modes(two, "auto", "shadow")
        assert orders.decides(show) is False
        _modes(two, "shadow", "auto")
        assert orders.decides(show) is True


def test_one_accounts_listings_read_never_marks_the_others_gone(app, two_sellers):
    """A full catalog read goes through ONE account's listings: the other's are not "gone"."""
    two = two_sellers
    two["a"].add_product(title="Red bundle made up", variants=[{"sku": "RED-A", "quantity": 2}])
    two["b"].add_product(title="Blue bundle made up", variants=[{"sku": "BLUE-B", "quantity": 1}])
    with app.app_context():
        for which in ("b", "a"):
            catalog.sync_catalog_job({"org_id": two["org"], "connection_id": two[f"conn_{which}"]})
        rows = {
            (v.sku_code, v.connection_id, v.gone_at is None)
            for v in db.session.scalars(select(WhatnotVariant))
        }
        assert rows == {("RED-A", two["conn_a"], True), ("BLUE-B", two["conn_b"], True)}


def _ledger_line(txn: str, cents: int, at: datetime) -> dict:
    return {
        "transaction_type": "SHIPPING_CHARGE",
        "ledger_transaction_id": txn,
        "transaction_amount": f"{cents / 100:.2f}",
        "transaction_completed_at_utc": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def test_each_accounts_ledger_is_read_from_its_own_last_line_and_keeps_its_own_lines(
    app, two_sellers
):
    """B's first ledger read asks for its first five weeks even though A holds a line from
    yesterday; a transaction id A holds that B's file repeats stays A's, as A read it."""
    two = two_sellers
    now = datetime.now(UTC)
    with app.app_context():
        held = results.store(
            two["org"],
            results.lines(
                ledger_csv([_ledger_line("txn-made-up-1", -250, now - timedelta(days=1))])
            ),
            connection_id=two["conn_a"],
        )
        assert held["new"] == 1
        results.ledger_job({"org_id": two["org"], "connection_id": two["conn_b"]})
        [report] = two["b"].reports.values()
        start = datetime.fromisoformat(
            report["report_parameters"]["start_date"].replace("Z", "+00:00")
        )
        assert abs(start - (now - results.FIRST_SPAN)) < timedelta(minutes=5)
        two["b"].finish_report(
            report["id"],
            ledger_csv(
                [_ledger_line("txn-made-up-1", -999, now - timedelta(days=1))],
                seller_id=two["b"].seller["id"],
            ),
        )
        results.ledger_job({"org_id": two["org"], "connection_id": two["conn_b"], "tries": 1})
        [line] = db.session.scalars(select(WhatnotLedgerEntry)).all()
        assert (line.connection_id, line.amount_cents) == (two["conn_a"], -250)


def _secret(word: str) -> str:
    """A made-up signing secret, built here (never written out as a literal)."""
    return webhooks.SECRET_PREFIX + base64.b64encode(f"made-up {word} key".encode()).decode()


def _deliver(client, secret: str, body: dict, webhook_id: str):
    raw = json.dumps(body).encode()
    stamp = str(int(time.time()))
    signature = webhooks.sign(secret, webhook_id, stamp, raw)
    return client.post(
        "/api/webhooks/whatnot",
        data=raw,
        content_type="application/json",
        headers={
            "webhook-id": webhook_id,
            "webhook-timestamp": stamp,
            "webhook-signature": f"v1,{signature}",
        },
    )


def test_a_webhook_signed_with_the_second_accounts_secret_is_that_accounts_event(
    app, client, two_sellers
):
    two = two_sellers
    app.config.update(
        WHATNOT_WEBHOOK_SECRET=_secret("first"),
        WHATNOT_WEBHOOK_SECRETS={"SECOND": _secret("second")},
    )
    body = {
        "type": "orders.updated",
        "seller_id": two["b"].seller["id"],
        "timestamp": datetime.now(UTC).isoformat(),
        "data": {"id": "1000000777"},
    }
    assert _deliver(client, _secret("second"), body, "msg_made_up_1").status_code == 204
    assert _deliver(client, _secret("nobody"), body, "msg_made_up_2").status_code == 400
    with app.app_context():
        [event] = db.session.scalars(select(WhatnotEvent)).all()
        assert (event.webhook_id, event.connection_id) == ("msg_made_up_1", two["conn_b"])


def test_an_order_or_show_one_account_holds_is_never_rewritten_by_the_other(app, two_sellers):
    """Whatnot's ids are platform-wide, so this should never happen; if it does, what the
    first account read stands and the other read writes nothing."""
    two = two_sellers
    show_a = _ended_show(two["a"])
    with app.app_context():
        _pass(two, "a")
        held = db.session.scalar(select(WhatnotOrder))
        data = two["a"]._order_view(two["a"].orders[held.whatnot_id])
        status = held.status
        # A newer copy, so only the account guard can keep it out (an older answer is ignored
        # anyway).
        later = held.whatnot_updated_at + HOUR
        data = {**data, "status": "cancelled", "updated_at": later.isoformat()}
        assert sync.upsert_order(two["org"], data, two["conn_b"]) == (None, False)
        title = _show(show_a["id"]).title
        assert sync.upsert_show(two["org"], {**show_a, "title": "Renamed"}, two["conn_b"]) is None
        db.session.commit()
        db.session.expire_all()
        order = db.session.get(WhatnotOrder, held.id)
        assert (order.status, order.connection_id) == (status, two["conn_a"])
        assert (_show(show_a["id"]).title, _show(show_a["id"]).connection_id) == (
            title,
            two["conn_a"],
        )


def test_one_account_never_asks_about_the_others_open_orders(app, two_sellers):
    two = two_sellers
    _ended_show(two["a"])
    with app.app_context():
        _pass(two, "a")
        a_ids = set(db.session.scalars(select(WhatnotOrder.whatnot_id)))
        two["platform"].calls.clear()
        sync.refresh_open_orders(two["org"], client_for(_conn(two["conn_b"])))
        asked = {path for _, _, path in two["platform"].calls}
        assert not {p for p in asked if any(i in p for i in a_ids)}


# ---------- a token that is missing, refused or cannot be told ----------


def test_a_lone_named_token_is_only_ever_the_seller_it_belongs_to(app, two_sellers):
    """A process with only the second account's variable (the plain one missing) must not
    read the second seller as the first: the first account is flagged, the second reads."""
    two = two_sellers
    show_b = _ended_show(two["b"])
    app.config.update(WHATNOT_API_TOKEN="", WHATNOT_API_TOKENS={"SECOND": two["b"].token})
    with app.app_context():
        _pass(two, "a")
        assert _conn(two["conn_a"]).problem == "token_missing"
        assert _show(show_b["id"]) is None  # nothing of B's stored as A's
        _pass(two, "b")
        assert _show(show_b["id"]).connection_id == two["conn_b"]


def test_a_webhook_refused_for_one_account_flags_that_account(app, two_sellers):
    two = two_sellers
    with app.app_context():
        two["b"].token = "wn_pat_tk_revoked_b"  # Whatnot stops accepting B's token
        tokens.forget()  # and nothing is known yet about whose each token is
        event = WhatnotEvent(
            organization_id=two["org"],
            connection_id=two["conn_b"],
            webhook_id="msg_made_up_3",
            topic="orders.updated",
            ref={"order_id": "1000000001"},
            status="queued",
        )
        db.session.add(event)
        db.session.commit()
        webhooks.handle_event({"event_id": event.id})
        db.session.commit()
        assert (_conn(two["conn_a"]).problem, _conn(two["conn_b"]).problem) == (
            None,
            "token_rejected",
        )


def test_one_token_whatnot_cannot_answer_for_never_stops_the_other_account(
    app, two_sellers, monkeypatch
):
    """B's /users/me is busy: A (a named token too) still reads; B's job is retried, not
    flagged."""
    two = two_sellers
    app.config.update(
        WHATNOT_API_TOKEN="",
        WHATNOT_API_TOKENS={"FIRST": two["a"].token, "SECOND": two["b"].token},
    )
    real = tokens.seller_of

    def busy(name, token):
        if name == "SECOND":
            raise Unavailable()
        return real(name, token)

    monkeypatch.setattr(tokens, "seller_of", busy)
    with app.app_context():
        tokens.forget()
        assert client_for(_conn(two["conn_a"])).connection_id == two["conn_a"]
        with pytest.raises(Unavailable):
            client_for(_conn(two["conn_b"]))
        assert _conn(two["conn_b"]).problem is None


def test_a_parcel_one_account_holds_is_never_rewritten_by_the_other(app, two_sellers):
    """As for orders and shows: what the first account read stands."""
    two = two_sellers
    now = datetime.now(UTC)
    data = {
        "id": "9000000001",
        "status": "label_generated",
        "recipient": {"username": "buyer_a_made_up"},
        "updated_at": now.isoformat(),
    }
    with app.app_context():
        shipping.store_shipment(two["org"], client_for(_conn(two["conn_a"])), data)
        db.session.commit()
        later = {
            **data,
            "status": "cancelled",
            "recipient": {"username": "other_buyer_made_up"},
            "updated_at": (now + HOUR).isoformat(),
        }
        assert shipping.store_shipment(two["org"], client_for(_conn(two["conn_b"])), later) is None
        db.session.commit()
        row = db.session.scalar(select(WhatnotShipment))
        assert (row.connection_id, row.api_status, row.recipient) == (
            two["conn_a"],
            "label_generated",
            "buyer_a_made_up",
        )


def test_the_plain_token_of_the_other_seller_reads_nothing_as_the_first_account(app, two_sellers):
    """With two accounts, the plain variable set to the SECOND account's token by mistake
    must not read B's orders as A's (they would stay A's for good)."""
    two = two_sellers
    show_b = _ended_show(two["b"])
    app.config.update(WHATNOT_API_TOKEN=two["b"].token, WHATNOT_API_TOKENS={})
    with app.app_context():
        _pass(two, "a")
        assert _conn(two["conn_a"]).problem == "token_missing"
        assert _show(show_b["id"]) is None
        assert db.session.scalar(select(WhatnotOrder)) is None


def test_a_webhook_for_an_account_with_no_token_here_flags_that_account(app, two_sellers):
    two = two_sellers
    app.config.update(WHATNOT_API_TOKENS={})  # the second account's token is not on this server
    with app.app_context():
        event = WhatnotEvent(
            organization_id=two["org"],
            connection_id=two["conn_b"],
            webhook_id="msg_made_up_4",
            topic="orders.updated",
            ref={"order_id": "1000000001"},
            status="queued",
        )
        db.session.add(event)
        db.session.commit()
        webhooks.handle_event({"event_id": event.id})
        db.session.commit()
        assert (_conn(two["conn_a"]).problem, _conn(two["conn_b"]).problem) == (
            None,
            "token_missing",
        )


def test_an_account_disconnected_during_its_pass_ends_the_pass(app, two_sellers, monkeypatch):
    two = two_sellers
    read = sync.sync_shows

    def then_disconnected(org_id, client):
        out = read(org_id, client)
        _conn(two["conn_b"]).disconnected_at = datetime.now(UTC)
        db.session.flush()
        return out

    monkeypatch.setattr(sync, "sync_shows", then_disconnected)
    with app.app_context():
        _pass(two, "b")  # no error: the rest of the pass is the account's, and it is gone


# ---------- bookkeeping an older release left with no account ----------


def test_a_row_left_with_no_account_is_never_the_second_accounts(app, two_sellers):
    """A leftover row with no account is the FIRST account's: the second account, which
    never read anything, must not inherit what it claims (here: a finished 90-day read)."""
    from app.services.whatnot import backfill

    two = two_sellers
    done = {
        "completeSince": "2026-09-01T00:00:00+00:00",
        "completeUntil": "2026-12-01T00:00:00+00:00",
    }
    with app.app_context():
        db.session.add_all(
            [
                WhatnotSyncState(
                    organization_id=two["org"],
                    resource=backfill.RESOURCE,
                    connection_id=two["conn_a"],
                    counts=done,
                ),
                WhatnotSyncState(
                    organization_id=two["org"], resource=backfill.RESOURCE, counts=done
                ),
            ]
        )
        db.session.commit()
        assert backfill.complete_since(two["org"], two["conn_b"]) is None
        assert backfill.due(two["org"], two["conn_b"])
        state = connection.sync_state(two["org"], backfill.RESOURCE, two["conn_b"])
        assert (state.connection_id, state.counts) == (two["conn_b"], None)


def test_a_shows_parcels_count_as_read_by_its_latest_row(app, two_sellers):
    """Two rows of one show's parcel read (an older release racing during a deploy): the
    latest read decides, whichever row Postgres returns first (both orders are tried)."""
    from app.services.whatnot import shipping

    two = two_sellers
    show_a = _ended_show(two["a"])
    now = datetime.now(UTC)
    with app.app_context():
        _pass(two, "a")
        ws = _show(show_a["id"])
        resource = f"shipments:{ws.id}"
        base = {"organization_id": two["org"], "resource": resource}
        read = {"last_ok_at": now, "last_started_at": now}
        mine = {"connection_id": two["conn_a"]}
        # Either row may be the fresher (the older release's has no account), in either order.
        shapes = [({**base}, {**base, **mine, **read}), ({**base, **mine}, {**base, **read})]
        for rows in [
            order for stale, fresh in shapes for order in ((stale, fresh), (fresh, stale))
        ]:
            db.session.execute(
                WhatnotSyncState.__table__.delete().where(WhatnotSyncState.resource == resource)
            )
            for row in rows:
                db.session.add(WhatnotSyncState(**row))
                db.session.flush()
            db.session.commit()
            assert shipping._shipments_read_at(two["org"], ws) == now
            assert sync._parcels_owed(two["org"], now, two["conn_a"]) == []


def test_every_reading_names_its_account():
    """Bookkeeping (`connection.sync_state`) names the account it is for. Leaving it out
    means "the shop's first account", which is right only for what is shop-wide."""
    import ast
    from pathlib import Path

    shop_wide = {
        ("services/buyers.py", "link"),  # one shop's buyers, whatever the account
        ("services/whatnot/results.py", "status"),  # the Reports page, first account (P4)
    }
    root = Path(__file__).resolve().parents[1] / "app"
    unnamed = []
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef):
                continue
            for call in ast.walk(fn):
                if (
                    isinstance(call, ast.Call)
                    and getattr(call.func, "attr", getattr(call.func, "id", None)) == "sync_state"
                    and len(call.args) < 3
                    and not any(k.arg == "connection_id" for k in call.keywords)
                ):
                    where = (str(path.relative_to(root)), fn.name)
                    if where not in shop_wide:
                        unnamed.append(f"{where[0]}:{call.lineno} in {fn.name}")
    assert unnamed == []
