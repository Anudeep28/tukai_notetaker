"""Device reminder actions: snooze (REC) / dismiss (PWR) support.

Covers `POST /api/reminders/{id}/snooze` (device_auth):
  * device-token gated (web token and no token are rejected)
  * moves due_utc forward by the requested minutes (default 10), sets
    date_precision 'time', clears notified_at / device_notified_at /
    device_unacked_warned_at and keeps the task open
  * the device's nextDueUtc (GET /api/reminders/pending) points at the new due
  * validation: bad minutes -> 422, unknown id -> 404, done task -> 409
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import verify_helpers as vh


def _headers(client):
    return vh.web_headers(client)


def _device_reminders(client):
    r = client.get("/api/reminders/pending", headers=vh.device_headers())
    assert r.status_code == 200, r.text[:300]
    return r.json()


def _create_reminder(client, fake_ai, *, title="Snooze target", due_iso=None):
    headers = _headers(client)
    due_iso = due_iso or vh.past_due_iso(1)
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        f"Snooze capture {vh.uid()}",
        vh.make_memory(
            title="Snooze note",
            summary="Snooze note summary",
            tasks=[vh.make_task(title, due_utc=due_iso, date_precision="time", type="reminder")],
        ),
    )
    tasks = client.get("/api/tasks?status=open", headers=headers).json()["tasks"]
    return next(t for t in tasks if t["note_id"] == note_id and t["title"] == title)


def test_device_snooze_requires_device_token(client, fake_ai):
    task = _create_reminder(client, fake_ai)
    path = f"/api/reminders/{task['id']}/snooze"
    assert client.post(path, json={"minutes": 10}).status_code == 401
    assert client.post(path, json={"minutes": 10}, headers=_headers(client)).status_code == 401
    ok = client.post(path, json={"minutes": 10}, headers=vh.device_headers())
    assert ok.status_code == 200, ok.text[:300]


def test_device_snooze_moves_due_clears_channels_and_rearms_next_due(client, fake_ai):
    task = _create_reminder(client, fake_ai, title="Snooze me")
    pending = _device_reminders(client)
    assert [r["id"] for r in pending["reminders"]] == [task["id"]]

    # Pretend a watchdog follow-up had already fired for the old due.
    vh.db_exec(
        "UPDATE tasks SET device_unacked_warned_at = now(), notified_at = now() "
        "WHERE id = %s",
        (task["id"],),
    )

    before = datetime.now(timezone.utc)
    resp = client.post(
        f"/api/reminders/{task['id']}/snooze",
        json={"minutes": 10},
        headers=vh.device_headers(),
    )
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body["ok"] is True and body["id"] == task["id"]
    assert body["dueUtc"].endswith("Z")
    new_due = vh.parse_dt(body["dueUtc"])
    assert timedelta(minutes=9) < new_due - before < timedelta(minutes=11), body["dueUtc"]

    row = vh.db_row("SELECT * FROM tasks WHERE id = %s", (task["id"],))
    assert row is not None
    assert row["status"] == "open"
    assert row["date_precision"] == "time"
    assert vh.parse_dt(vh.iso_z(row["due_utc"])) == new_due
    assert row["notified_at"] is None, "snooze must clear the Telegram channel"
    assert row["device_notified_at"] is None
    assert row["device_unacked_warned_at"] is None
    assert row["title"] == "Snooze me"
    assert row["type"] == "reminder"

    # The device's wake timer target is the new due time; nothing is due now.
    after = _device_reminders(client)
    assert after["count"] == 0, after["reminders"]
    assert after["nextDueUtc"] is not None
    assert after["nextDueUtc"].endswith("Z")
    assert vh.parse_dt(after["nextDueUtc"]) == new_due


def test_device_snooze_defaults_to_ten_minutes_and_validates(client, fake_ai):
    task = _create_reminder(client, fake_ai, title="Default snooze")
    before = datetime.now(timezone.utc)
    # No body at all -> default 10 minutes.
    resp = client.post(
        f"/api/reminders/{task['id']}/snooze", headers=vh.device_headers()
    )
    assert resp.status_code == 200, resp.text[:300]
    due = vh.parse_dt(resp.json()["dueUtc"])
    assert timedelta(minutes=9) < due - before < timedelta(minutes=11)

    bad = client.post(
        f"/api/reminders/{task['id']}/snooze",
        json={"minutes": 0},
        headers=vh.device_headers(),
    )
    assert bad.status_code == 422
    bad = client.post(
        f"/api/reminders/{task['id']}/snooze",
        json={"minutes": 999999},
        headers=vh.device_headers(),
    )
    assert bad.status_code == 422
    bad = client.post(
        f"/api/reminders/{task['id']}/snooze",
        json={"minutes": "soon"},
        headers=vh.device_headers(),
    )
    assert bad.status_code == 422
    bad = client.post(
        f"/api/reminders/{task['id']}/snooze",
        content='{"minutes": Infinity}',
        headers={**vh.device_headers(), "Content-Type": "application/json"},
    )
    assert bad.status_code == 422

    missing = client.post(
        "/api/reminders/999999/snooze", json={"minutes": 10}, headers=vh.device_headers()
    )
    assert missing.status_code == 404


def test_device_snooze_rejects_done_task(client, fake_ai):
    task = _create_reminder(client, fake_ai, title="Done already")
    vh.db_exec("UPDATE tasks SET status = 'done' WHERE id = %s", (task["id"],))
    resp = client.post(
        f"/api/reminders/{task['id']}/snooze",
        json={"minutes": 10},
        headers=vh.device_headers(),
    )
    assert resp.status_code == 409
    row = vh.db_row("SELECT * FROM tasks WHERE id = %s", (task["id"],))
    assert row is not None
    assert row["status"] == "done"
