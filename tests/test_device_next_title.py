"""nextTitle / nextId on GET /api/reminders/pending.

The device caches these for its wake target so a due reminder can be drawn
from local state before its Wi-Fi/server sync. Additive fields — older
firmware ignores them.
"""
from __future__ import annotations

import verify_helpers as vh


def _make_note(client, fake_ai, title, due_iso, **task_kwargs):
    headers = vh.web_headers(client)
    text = f"Next-title capture {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title="Next title note",
            tasks=[vh.make_task(title, due_utc=due_iso, date_precision="time", **task_kwargs)],
        ),
    )
    tasks = client.get(
        "/api/tasks", params={"status": "open"}, headers=headers
    ).json()["tasks"]
    return next(
        t for t in tasks if t["note_id"] == note_id and t["title"] == title
    )


def _pending(client):
    r = client.get("/api/reminders/pending", headers=vh.device_headers())
    assert r.status_code == 200, r.text[:300]
    return r.json()


def test_next_title_and_id_follow_the_future_task(client, fake_ai):
    future = _make_note(client, fake_ai, "Call mom", vh.future_due_iso(3), type="reminder")
    body = _pending(client)
    assert body["nextTitle"] == "Call mom"
    assert body["nextId"] == future["id"]
    assert vh.parse_dt(body["nextDueUtc"]) == vh.parse_dt(future["due_utc"])


def test_next_title_ignores_due_now_reminder(client, fake_ai):
    _make_note(client, fake_ai, "Pay rent", vh.past_due_iso(1), type="reminder")
    future = _make_note(client, fake_ai, "Call mom", vh.future_due_iso(3), type="reminder")
    body = _pending(client)
    assert body["count"] == 1
    assert body["reminders"][0]["title"] == "Pay rent"
    assert body["nextTitle"] == "Call mom"
    assert body["nextId"] == future["id"]


def test_next_title_empty_when_nothing_scheduled(client):
    body = _pending(client)
    assert body["count"] == 0
    assert body["nextDueUtc"] is None
    assert body["nextTitle"] == ""
    assert body["nextId"] is None


def test_next_title_follows_pending_recurring_occurrence(client, fake_ai):
    due = vh.past_due_iso(2)
    recurring = _make_note(
        client,
        fake_ai,
        "Daily standup",
        due,
        type="reminder",
        recurrence="daily",
        original_time="every day at 9",
    )
    body = _pending(client)
    assert body["count"] == 1
    expected_next = vh.reference_next_occurrence(due, "daily")
    assert vh.parse_dt(body["nextDueUtc"]) == vh.parse_dt(expected_next)
    assert body["nextTitle"] == "Daily standup"
    assert body["nextId"] == recurring["id"]
