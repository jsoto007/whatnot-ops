"""Two laptops on one show (services/joins.py): the second laptop's recording joins the
show the first is recording now; a line both caught is stored once. Handles are made up."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.db import db
from app.models import ChatCopy, ChatMessage, DeletedRecording, Device, RecordingJoin, Show
from app.services.devices import create_device

NOW = datetime.now(UTC).replace(microsecond=0)
KEY_A = (NOW - timedelta(minutes=20)).isoformat().replace("+00:00", ".000Z")
KEY_B = (NOW - timedelta(minutes=5)).isoformat().replace("+00:00", ".001Z")


def at(seconds: float) -> str:
    t = NOW - timedelta(minutes=10) + timedelta(seconds=seconds)
    return t.isoformat().replace("+00:00", "") + ("" if t.microsecond else ".000") + "Z"


def row(key, n, text, user="maple_fan", seconds=None, source="chat"):
    r = {
        "id": f"{abs(hash((key, n))) % (1 << 63):016x}",
        "showId": key,
        "username": user,
        "body": text,
        "rawText": f"{user} {text}",
        "capturedAt": at(n if seconds is None else seconds),
        "seq": n,
    }
    if source != "chat":
        r["source"] = source
    return r


def batch(key, rows, url="https://www.whatnot.com/live/0d6f3c2a-1b2c-4d5e-8f90-a1b2c3d4e5f6"):
    return {"version": 1, "show": {"id": key, "startedAt": key, "url": url}, "rows": rows}


@pytest.fixture
def laptops(app, device):
    with app.app_context():
        org = db.session.get(Device, device[0]).organization
        _, key_b = create_device(org, "second laptop")
        db.session.commit()
    return {"Authorization": "Bearer " + device[1]}, {"Authorization": "Bearer " + key_b}


def send(client, auth, key, rows, **kw):
    r = client.post("/api/ingest", json=batch(key, rows, **kw), headers=auth)
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def lines(app):
    with app.app_context():
        return db.session.execute(
            select(ChatMessage.show_id, ChatMessage.body).order_by(ChatMessage.captured_at)
        ).all()


def test_a_second_laptop_joins_the_show_being_recorded(client, app, laptops):
    a, b = laptops
    send(client, a, KEY_A, [row(KEY_A, 1, "B4"), row(KEY_A, 2, "hi all")])
    send(client, b, KEY_B, [row(KEY_B, 3, "B4", seconds=1.5), row(KEY_B, 5, "only b saw this")])
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Show)) == 1
        join = db.session.scalar(select(RecordingJoin))
        assert join.show_key == KEY_B
        assert db.session.scalar(select(func.count()).select_from(ChatCopy)) == 1
    assert [b for _, b in lines(app)] == ["B4", "hi all", "only b saw this"]


def test_a_copy_sent_again_is_still_one_line(client, app, laptops):
    a, b = laptops
    send(client, a, KEY_A, [row(KEY_A, 1, "B4")])
    once = [row(KEY_B, 3, "B4", seconds=2)]
    send(client, b, KEY_B, once)
    send(client, b, KEY_B, once)
    assert len(lines(app)) == 1
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(ChatCopy)) == 1


def test_a_line_typed_twice_and_caught_by_both_stays_two_lines(client, app, laptops):
    a, b = laptops
    send(client, a, KEY_A, [row(KEY_A, 1, "B4"), row(KEY_A, 2, "B4", seconds=4)])
    send(client, b, KEY_B, [row(KEY_B, 3, "B4", seconds=1), row(KEY_B, 4, "B4", seconds=5)])
    assert [b for _, b in lines(app)] == ["B4", "B4"]


def test_the_same_words_far_apart_are_two_lines(client, app, laptops):
    a, b = laptops
    send(client, a, KEY_A, [row(KEY_A, 1, "B4")])
    send(client, b, KEY_B, [row(KEY_B, 2, "B4", seconds=60)])
    assert len(lines(app)) == 2


def test_the_first_laptop_uploading_late_is_deduplicated_too(client, app, laptops):
    a, b = laptops
    send(client, a, KEY_A, [row(KEY_A, 1, "hello")])
    send(client, b, KEY_B, [row(KEY_B, 10, "B7", seconds=30)])
    send(client, a, KEY_A, [row(KEY_A, 11, "B7", seconds=31)])  # laptop A's outbox was behind
    assert [b for _, b in lines(app)] == ["hello", "B7"]


def test_a_laptop_starting_again_on_its_own_show_is_a_new_recording(client, app, laptops):
    a, _ = laptops
    send(client, a, KEY_A, [row(KEY_A, 1, "hello")])
    send(client, a, KEY_B, [row(KEY_B, 2, "hello again")])
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Show)) == 2
        assert db.session.scalar(select(func.count()).select_from(RecordingJoin)) == 0


def test_another_stream_is_not_joined(client, app, laptops):
    a, b = laptops
    send(client, a, KEY_A, [row(KEY_A, 1, "hello")])
    send(
        client,
        b,
        KEY_B,
        [row(KEY_B, 2, "hello")],
        url="https://www.whatnot.com/live/7e8f9a0b-1c2d-4e3f-9a8b-c7d6e5f4a3b2",
    )
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Show)) == 2


def test_a_show_quiet_for_half_an_hour_is_not_joined(client, app, laptops):
    a, b = laptops
    send(client, a, KEY_A, [row(KEY_A, 1, "hello")])
    with app.app_context():
        show = db.session.scalar(select(Show))
        show.updated_at = NOW - timedelta(minutes=45)
        db.session.commit()
    send(client, b, KEY_B, [row(KEY_B, 2, "hello")])
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Show)) == 2


def test_a_joined_laptop_keeps_going_to_the_same_show(client, app, laptops):
    a, b = laptops
    send(client, a, KEY_A, [row(KEY_A, 1, "hello")])
    send(client, b, KEY_B, [row(KEY_B, 2, "first from b", seconds=30)])
    with app.app_context():
        show = db.session.scalar(select(Show))
        show.updated_at = NOW - timedelta(hours=2)  # long after: the join holds
        db.session.commit()
    send(client, b, KEY_B, [row(KEY_B, 3, "later from b", seconds=90)])
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Show)) == 1
    assert len(lines(app)) == 3


def test_deleting_the_show_drops_the_joined_laptops_late_uploads(client, app, laptops, device):
    a, b = laptops
    send(client, a, KEY_A, [row(KEY_A, 1, "hello")])
    send(client, b, KEY_B, [row(KEY_B, 2, "from b", seconds=30)])
    with app.app_context():
        org_id = db.session.get(Device, device[0]).organization_id
        db.session.add(DeletedRecording(organization_id=org_id, show_key=KEY_A))
        db.session.commit()
    r = send(client, b, KEY_B, [row(KEY_B, 3, "late from b", seconds=60)])
    assert r["deleted"] is True
    assert len(lines(app)) == 2


def test_deleting_the_shows_laptop_data_drops_both_laptops_late_uploads(
    client, app, laptops, device
):
    from app.models import User
    from app.services import recordings

    a, b = laptops
    send(client, a, KEY_A, [row(KEY_A, 1, "hello")])
    send(client, b, KEY_B, [row(KEY_B, 2, "from b", seconds=30)])
    with app.app_context():
        show = db.session.scalar(select(Show))
        show.updated_at = NOW - timedelta(hours=1)
        owner = User(
            organization_id=show.organization_id,
            email="owner@shop.test",
            name="Owner",
            password_hash="x",
            role="owner",
            session_token="t" * 32,
        )
        db.session.add(owner)
        db.session.commit()
        recordings.delete_laptop_data(show.organization_id, show.id, user=owner)
        db.session.commit()
    for auth, key in ((a, KEY_A), (b, KEY_B)):
        assert send(client, auth, key, [row(key, 9, "late", seconds=200)])["deleted"] is True
    assert lines(app) == []


def test_a_move_report_from_the_joined_laptop_reaches_the_show(client, app, laptops):
    a, b = laptops
    send(client, a, KEY_A, [row(KEY_A, 1, "hello")])
    send(client, b, KEY_B, [row(KEY_B, 2, "from b", seconds=30)])
    moved = batch(KEY_B, [])
    moved["show"]["movedOnAt"] = at(120)
    r = client.post("/api/ingest", json=moved, headers=b)
    assert r.status_code == 200
    with app.app_context():
        assert db.session.scalar(select(Show.moved_on_at)) is not None


def test_the_joined_laptop_reads_the_show_it_joined(client, app, laptops):
    a, b = laptops
    send(client, a, KEY_A, [row(KEY_A, 1, "hello")])
    send(client, b, KEY_B, [row(KEY_B, 2, "from b", seconds=30)])
    r = client.get(f"/api/ingest/shows/{KEY_B}", headers=b)
    assert r.status_code == 200
    assert r.get_json()["key"] == KEY_A and r.get_json()["messageCount"] == 2
    with app.app_context():
        from app.services import show_split

        org_id = db.session.scalar(select(Show.organization_id))
        assert show_split.current(org_id, KEY_B).show_key == KEY_A
