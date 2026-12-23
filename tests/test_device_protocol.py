"""Virtual-device protocol tests.

These drive the wire contract exactly the way the ESP32 does on a wake:

    GET  /api/reminders/pending      -> [{id,title,say,...}], nextDueUtc
    POST /api/reminders/{id}/delivered          (after showing/speaking)
    POST /api/reminders/{id}/snooze   {"minutes":10}  (REC button)
    GET  /api/reminders/pending      -> nextDueUtc is the new wake target

No hardware involved: a "virtual device" is just the TestClient using the
device token.  These flows are the ones whose bugs cost a flash cycle before.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import verify_helpers as vh


def _create_reminder(client, fake_ai, *, title, due_iso, recurrence=""):
    headers = vh.web_headers(client)
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        f"Protocol capture {vh.uid()}",
        vh.make_memory(
            title="Protocol note",
            summary="Protocol note summary",
            tasks=[
                vh.make_task(
                    title,
                    due_utc=due_iso,
                    date_precision="time",
                    type="reminder",
                    recurrence=recurrence,
                )
            ],
        ),
    )
    tasks = client.get("/api/tasks?status=open", headers=headers).json()["tasks"]
    return next(t for t in tasks if t["note_id"] == note_id and t["title"] == title)


def _pending(client):
    r = client.get("/api/reminders/pending", headers=vh.device_headers())
    assert r.status_code == 200, r.text[:300]
    return r.json()


def test_wake_cycle_due_now_then_future(client, fake_ai):
    due = _create_reminder(client, fake_ai, title="Pay rent", due_iso=vh.past_due_iso(1))
    future = _create_reminder(client, fake_ai, title="Call mom", due_iso=vh.future_due_iso(3))

    p = _pending(client)
    assert p["count"] == 1
    assert p["reminders"][0]["id"] == due["id"]
    assert p["reminders"][0]["say"] == "Reminder: Pay rent"
    assert p["reminders"][0]["dueUtc"].endswith("Z")
    assert vh.parse_dt(p["nextDueUtc"]) == vh.parse_dt(future["due_utc"])

    # Device shows + speaks it, then acks. A second ack is a 404.
    r = client.post(f"/api/reminders/{due['id']}/delivered", headers=vh.device_headers())
    assert r.status_code == 200, r.text[:300]
    r = client.post(f"/api/reminders/{due['id']}/delivered", headers=vh.device_headers())
    assert r.status_code == 404

    p2 = _pending(client)
    assert p2["count"] == 0
    assert vh.parse_dt(p2["nextDueUtc"]) == vh.parse_dt(future["due_utc"])


def test_snooze_rearms_next_due_to_the_snoozed_time(client, fake_ai):
    task = _create_reminder(client, fake_ai, title="Take pills", due_iso=vh.past_due_iso(1))
    assert _pending(client)["count"] == 1

    before = datetime.now(timezone.utc)
    r = client.post(
        f"/api/reminders/{task['id']}/snooze",
        json={"minutes": 10},
        headers=vh.device_headers(),
    )
    assert r.status_code == 200, r.text[:300]
    new_due = vh.parse_dt(r.json()["dueUtc"])
    assert timedelta(minutes=9) < new_due - before < timedelta(minutes=11)

    p = _pending(client)
    assert p["count"] == 0
    assert vh.parse_dt(p["nextDueUtc"]) == new_due


def test_recurring_delivery_advances_next_due(client, fake_ai):
    due_iso = vh.past_due_iso(1)
    task = _create_reminder(client, fake_ai, title="Daily meds", due_iso=due_iso, recurrence="daily")
    assert _pending(client)["count"] == 1

    r = client.post(f"/api/reminders/{task['id']}/delivered", headers=vh.device_headers())
    assert r.status_code == 200, r.text[:300]

    expected = vh.reference_next_occurrence(due_iso, "daily")
    p = _pending(client)
    assert p["count"] == 0
    assert p["nextDueUtc"] is not None
    assert vh.parse_dt(p["nextDueUtc"]) == vh.parse_dt(expected)

    # The old occurrence is done; the new open occurrence is in the future.
    open_tasks = client.get("/api/tasks?status=open", headers=vh.web_headers(client)).json()["tasks"]
    same = [t for t in open_tasks if t["title"] == "Daily meds"]
    assert len(same) == 1
    assert vh.parse_dt(same[0]["due_utc"]) == vh.parse_dt(expected)


def test_telegram_channel_does_not_hide_a_reminder_from_the_device(client, fake_ai):
    task = _create_reminder(client, fake_ai, title="Water plants", due_iso=vh.past_due_iso(1))
    vh.db_exec("UPDATE tasks SET notified_at = now() WHERE id = %s", (task["id"],))
    p = _pending(client)
    assert p["count"] == 1
    assert p["reminders"][0]["id"] == task["id"]


def test_pending_respects_limit(client, fake_ai):
    for i in range(3):
        _create_reminder(client, fake_ai, title=f"Overdue {i}", due_iso=vh.past_due_iso(1))
    r = client.get("/api/reminders/pending?limit=2", headers=vh.device_headers())
    assert r.status_code == 200
    body = r.json()
    assert len(body["reminders"]) == 2
    assert body["count"] == 2
