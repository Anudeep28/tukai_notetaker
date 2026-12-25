"""Device task sync endpoints.

`GET /api/device/tasks` gives the device a compact snapshot of the server's open
tasks so website edits, deletions, completions and web-created tasks show up in
the device task list. `POST /api/device/tasks/{id}/done` lets a synced device
Ask completion update the server task.
"""
from __future__ import annotations

import verify_helpers as vh


def _headers(client):
    return vh.web_headers(client)


def _device_tasks(client):
    resp = client.get("/api/device/tasks", headers=vh.device_headers())
    assert resp.status_code == 200, resp.text[:300]
    return resp.json()


def _create_web_tasks(client, fake_ai, tasks, *, title="Web tasks note"):
    return vh.create_note(
        client,
        _headers(client),
        fake_ai,
        f"Capture {vh.uid()}",
        vh.make_memory(title=title, summary="Sync test summary", tasks=tasks),
    )


def test_device_tasks_are_device_token_gated(client):
    assert client.get("/api/device/tasks").status_code == 401
    assert client.get("/api/device/tasks", headers=_headers(client)).status_code == 401


def test_device_tasks_snapshot_reflects_web_edits_and_deletions(client, fake_ai):
    due = vh.future_due_iso(hours_ahead=20)
    note_id = _create_web_tasks(
        client,
        fake_ai,
        [
            vh.make_task("Set up a meeting with Hemant", due_utc=due, type="reminder",
                         date_precision="time"),
            vh.make_task("Buy milk", type="todo"),
        ],
    )
    body = _device_tasks(client)
    assert body["count"] == 2
    by_title = {t["title"]: t for t in body["tasks"]}
    assert by_title["Set up a meeting with Hemant"]["dueUtc"].endswith("Z")
    assert by_title["Set up a meeting with Hemant"]["noteId"] == note_id
    assert by_title["Set up a meeting with Hemant"]["type"] == "reminder"
    assert by_title["Buy milk"]["noteId"] == note_id

    # Web deletes the note (and its tasks): they disappear from the device snapshot.
    deleted = client.delete(f"/api/notes/{note_id}", headers=_headers(client))
    assert deleted.status_code == 200, deleted.text[:300]
    assert _device_tasks(client) == {"count": 0, "tasks": []}


def test_device_tasks_snapshot_excludes_web_completed_tasks(client, fake_ai):
    _create_web_tasks(
        client,
        fake_ai,
        [
            vh.make_task("Open task", type="todo"),
            vh.make_task("Done on web", type="todo"),
        ],
    )
    tasks = _device_tasks(client)["tasks"]
    done_id = next(t["id"] for t in tasks if t["title"] == "Done on web")
    patched = client.patch(
        f"/api/tasks/{done_id}", json={"status": "done"}, headers=_headers(client)
    )
    assert patched.status_code == 200, patched.text[:300]

    remaining = _device_tasks(client)
    assert remaining["count"] == 1
    assert [t["title"] for t in remaining["tasks"]] == ["Open task"]


def test_device_task_done_endpoint_completes_server_task(client, fake_ai):
    _create_web_tasks(client, fake_ai, [vh.make_task("Complete from device", type="todo")])
    task = _device_tasks(client)["tasks"][0]

    path = f"/api/device/tasks/{task['id']}/done"
    assert client.post(path).status_code == 401
    assert client.post(path, headers=_headers(client)).status_code == 401
    assert client.post("/api/device/tasks/999999/done", headers=vh.device_headers()).status_code == 404

    ok = client.post(path, headers=vh.device_headers())
    assert ok.status_code == 200, ok.text[:300]
    assert ok.json()["ok"] is True
    assert _device_tasks(client)["count"] == 0
    assert vh.db_scalar("SELECT status FROM tasks WHERE id = %s", (task["id"],)) == "done"


def test_web_delete_note_removes_tasks_from_device_snapshot(client, fake_ai):
    note_id = _create_web_tasks(
        client, fake_ai, [vh.make_task("Delete through inbox", type="todo")]
    )
    assert _device_tasks(client)["count"] == 1
    assert client.delete(f"/api/notes/{note_id}", headers=_headers(client)).status_code == 200
    assert _device_tasks(client)["count"] == 0
