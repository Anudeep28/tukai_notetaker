"""rc57 device acknowledgement semantics.

New firmware acks reminders with `?discard=1`: non-recurring non-event tasks
are deleted from the server (and therefore the device snapshot), recurring
tasks advance to the next occurrence and the old row is removed, and events are
kept. Legacy `/delivered` (no discard) keeps the old mark-notified behavior.
"""
from __future__ import annotations

import verify_helpers as vh


def _headers(client):
    return vh.web_headers(client)


def _create_tasks(client, fake_ai, tasks, *, title="Ack cleanup note"):
    return vh.create_note(
        client,
        _headers(client),
        fake_ai,
        f"Capture {vh.uid()}",
        vh.make_memory(title=title, summary="Ack cleanup test", tasks=tasks),
    )


def _open_tasks(client):
    return client.get("/api/tasks?status=open", headers=_headers(client)).json()["tasks"]


def _due_task(client, fake_ai, **task_kwargs):
    task_kwargs.setdefault("due_utc", vh.past_due_iso(1))
    task_kwargs.setdefault("type", "reminder")
    task_kwargs.setdefault("date_precision", "time")
    _create_tasks(client, fake_ai, [vh.make_task(**task_kwargs)])
    return _open_tasks(client)[-1]


def test_discard_delivered_deletes_nonrecurring_task(client, fake_ai):
    task = _due_task(client, fake_ai, title="Delete after ack")
    note_id = task["note_id"]

    resp = client.post(
        f"/api/reminders/{task['id']}/delivered?discard=1", headers=vh.device_headers()
    )
    assert resp.status_code == 200, resp.text[:300]
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE id = %s", (task["id"],)) == 0
    assert vh.db_scalar("SELECT count(*) FROM notes WHERE id = %s", (note_id,)) == 1
    assert client.get("/api/device/tasks", headers=vh.device_headers()).json()["count"] == 0
    # A second ack of the now-deleted task is a 404.
    again = client.post(
        f"/api/reminders/{task['id']}/delivered?discard=1", headers=vh.device_headers()
    )
    assert again.status_code == 404


def test_discard_delivered_advances_recurring_and_removes_old_row(client, fake_ai):
    task = _due_task(client, fake_ai, title="Daily standup", recurrence="daily")
    resp = client.post(
        f"/api/reminders/{task['id']}/delivered?discard=1", headers=vh.device_headers()
    )
    assert resp.status_code == 200, resp.text[:300]
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE id = %s", (task["id"],)) == 0
    rows = _open_tasks(client)
    assert len(rows) == 1
    nxt = rows[0]
    assert nxt["id"] != task["id"]
    assert nxt["title"] == "Daily standup"
    assert nxt["recurrence"] == "daily"
    assert nxt["status"] == "open"


def test_discard_delivered_keeps_event(client, fake_ai):
    task = _due_task(client, fake_ai, title="Real meeting", type="event")
    resp = client.post(
        f"/api/reminders/{task['id']}/delivered?discard=1", headers=vh.device_headers()
    )
    assert resp.status_code == 200, resp.text[:300]
    row = vh.db_row("SELECT status, device_notified_at FROM tasks WHERE id = %s", (task["id"],))
    assert row is not None
    assert row["status"] == "open"
    assert row["device_notified_at"] is not None


def test_device_task_sync_cleans_only_acknowledged_overdue_tasks(client, fake_ai):
    _create_tasks(
        client,
        fake_ai,
        [
            vh.make_task("Old acked", due_utc=vh.past_due_iso(2), type="reminder",
                         date_precision="time"),
            vh.make_task("Old pending", due_utc=vh.past_due_iso(2), type="reminder",
                         date_precision="time"),
            vh.make_task("Daily overdue", due_utc=vh.past_due_iso(2), type="reminder",
                         date_precision="time", recurrence="daily"),
            vh.make_task("Overdue event", due_utc=vh.past_due_iso(2), type="event",
                         date_precision="time"),
        ],
    )
    rows = {t["title"]: t for t in _open_tasks(client)}
    for title in ("Old acked", "Overdue event"):
        vh.db_exec(
            "UPDATE tasks SET device_notified_at = now() WHERE id = %s",
            (rows[title]["id"],),
        )

    body = client.get("/api/device/tasks", headers=vh.device_headers()).json()
    names = {t["title"] for t in body["tasks"]}
    assert "Old acked" not in names, "acknowledged overdue non-event task must be pruned"
    assert "Old pending" in names, "unacknowledged due reminder must stay pending for the device"
    assert "Daily overdue" in names, "recurring tasks must not be deleted by cleanup"
    assert "Overdue event" in names, "events must not be deleted"
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE title = 'Old acked'") == 0
