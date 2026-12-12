"""One refused call during a show is not a rejected token. Whatnot answered "who am I" for
the same token a moment later, so no "make a new access token" banner goes up, orders keep
deciding (`orders.decides`), and the failed read is only noted on its own row. A token that
Whatnot refuses for good is still flagged (tests/test_read_alerts.py).
"""

import pytest

from app.db import db
from app.services.whatnot import connection, sync
from app.services.whatnot.client import Unauthorized
from tests import test_read_alerts as ra

shop = ra.shop


def test_a_single_refusal_of_a_token_that_still_works_flags_nothing(app, shop, client, sign_in):
    from app.services.whatnot import orders as whatnot_orders

    org = shop["org"]
    with app.app_context():
        conn = ra.conn_of(org)
        conn.orders_mode = "auto"
        conn.auto_since = ra.ago(days=1)
        ws = ra.add_show(org, started=ra.ago(minutes=30), synced=ra.ago(minutes=1))
        rec = ra.recording(org, ws, started=ra.ago(minutes=30), last_chat=ra.ago(seconds=10))
        db.session.commit()
        with pytest.raises(Unauthorized):
            sync._run(org, "orders", ra.failing(Unauthorized()))
        db.session.commit()
        assert ra.conn_of(org).problem is None
        assert whatnot_orders.decides(rec) is True  # declines still wait for Whatnot's order
        assert connection.sync_state(org, "orders").last_error.startswith("Unauthorized")
    sign_in(org)
    assert client.get("/api/dashboard/counts").get_json()["whatnotProblem"] is False


def test_a_token_whatnot_refuses_for_good_is_still_flagged(app, shop):
    org = shop["org"]
    shop["fake"].token = "revoked"  # Whatnot no longer knows the server's token
    with app.app_context():
        with pytest.raises(Unauthorized):
            sync._run(org, "orders", ra.failing(Unauthorized()))
        assert ra.conn_of(org).problem == "token_rejected"
