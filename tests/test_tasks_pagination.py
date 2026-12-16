"""Tasks + notes pagination contract tests.

Covers:
  * GET /api/tasks?status=open|done, task fields incl. note_title/note_summary
  * PATCH /api/tasks/{id}: status open<->done, title/dueUtc/datePrecision/
    originalTimeText, due clearing, invalid values (422), 404
  * POST /api/tasks/{id}/done still works (backward compatible)
  * GET /api/notes limit/offset + has_more (default 50, max 200, newest first,
    tasks included incl. completed ones with status)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import verify_helpers as vh

DUE_FUTURE = "2031-03-04T05:06:07Z"


def _headers(client):
    return vh.web_headers(client)


def _create_note(client, headers, fake_ai, *, title, summary="", tasks=None):
    text = f"Task test capture {title} {vh.uid()}"
    return vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(title=title, summary=summary or title, tasks=tasks or []),
    )


def _tasks(client, headers, status="open"):
    resp = client.get("/api/tasks", params={"status": status}, headers=headers)
    assert resp.status_code == 200, f"GET /api/tasks?status={status}: {resp.status_code} {resp.text[:300]}"
    return resp.json()["tasks"]


def _task_by_title(tasks, title):
    found = [t for t in tasks if t["title"] == title]
    assert len(found) == 1, f"expected exactly one task titled {title!r}, got {tasks!r}"
    return found[0]


def _parse_dt(value):
    assert value, f"expected a due timestamp, got {value!r}"
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# ---------------------------------------------------------------------------
# Task listing + status transitions
# ---------------------------------------------------------------------------


def test_tasks_list_contract_fields_and_status_filter(client, fake_ai):
    headers = _headers(client)
    note_id = _create_note(
        client,
        headers,
        fake_ai,
        title="Task list note",
        summary="Summary for task list",
        tasks=[
            vh.make_task(
                "Open task",
                due_utc=DUE_FUTURE,
                date_precision="time",
                original_time="March 4 at 5",
                type="reminder",
            ),
            vh.make_task("Done task"),
        ],
    )
    open_tasks = _tasks(client, headers, "open")
    assert len(open_tasks) == 2
    for task in open_tasks:
        vh.assert_task_shape(task, with_note=True)
        assert task["note_id"] == note_id
        assert task["status"] == "open"
        assert task["note_title"] == "Task list note"
        assert task["note_summary"] == "Summary for task list"
    due_task = _task_by_title(open_tasks, "Open task")
    assert _parse_dt(due_task["due_utc"]) == datetime(2031, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
    assert due_task["due_utc"].endswith(("Z", "+00:00")), (
        f"task due_utc should be a UTC instant, got {due_task['due_utc']!r}"
    )
    assert due_task["date_precision"] == "time"
    assert due_task["original_time"] == "March 4 at 5"
    assert due_task["type"] == "reminder"
    for field in ("notified_at", "device_notified_at", "confidence", "created_utc"):
        assert field in due_task

    # limit is honored.
    limited = client.get(
        "/api/tasks", params={"status": "open", "limit": 1}, headers=headers
    ).json()["tasks"]
    assert len(limited) == 1

    # No tasks are done yet.
    assert _tasks(client, headers, "done") == []

    # Mark one done through PATCH; open/done views must reflect it.
    resp = client.patch(
        f"/api/tasks/{due_task['id']}", json={"status": "done"}, headers=headers
    )
    assert resp.status_code == 200, f"PATCH task status: {resp.status_code} {resp.text[:300]}"
    patched = resp.json()["task"]
    assert patched["id"] == due_task["id"]
    assert patched["status"] == "done"
    assert patched["note_id"] == note_id
    assert patched["note_title"] == "Task list note"
    vh.assert_task_shape(patched, with_note=True)
    assert [t["id"] for t in _tasks(client, headers, "open")] == [
        t["id"] for t in open_tasks if t["id"] != due_task["id"]
    ]
    done_tasks = _tasks(client, headers, "done")
    assert [t["id"] for t in done_tasks] == [due_task["id"]]
    assert done_tasks[0]["status"] == "done"
    assert done_tasks[0]["note_title"] == "Task list note"

    # Reopen through PATCH.
    resp = client.patch(
        f"/api/tasks/{due_task['id']}", json={"status": "open"}, headers=headers
    )
    assert resp.status_code == 200, resp.text[:300]
    assert resp.json()["task"]["status"] == "open"
    assert due_task["id"] in [t["id"] for t in _tasks(client, headers, "open")]
    assert _tasks(client, headers, "done") == []
    assert vh.db_scalar("SELECT status FROM tasks WHERE id = %s", (due_task["id"],)) == "open"


def test_tasks_post_done_still_works(client, fake_ai):
    headers = _headers(client)
    note_id = _create_note(
        client, headers, fake_ai, title="Post done note", tasks=[vh.make_task("Legacy done task")]
    )
    task = _tasks(client, headers, "open")[0]
    resp = client.post(f"/api/tasks/{task['id']}/done", headers=headers)
    assert resp.status_code == 200, f"POST done failed: {resp.status_code} {resp.text[:300]}"
    assert resp.json() == {"ok": True}
    assert _tasks(client, headers, "open") == []
    done = _tasks(client, headers, "done")
    assert [t["id"] for t in done] == [task["id"]]
    assert done[0]["status"] == "done"
    assert done[0]["note_id"] == note_id
    assert vh.db_scalar("SELECT status FROM tasks WHERE id = %s", (task["id"],)) == "done"

    # Repeating POST /done is harmless.
    again = client.post(f"/api/tasks/{task['id']}/done", headers=headers)
    assert again.status_code == 200
    assert vh.db_scalar("SELECT status FROM tasks WHERE id = %s", (task["id"],)) == "done"


def test_task_patch_editable_fields_and_due_roundtrip(client, fake_ai):
    headers = _headers(client)
    _create_note(
        client,
        headers,
        fake_ai,
        title="Task edit note",
        summary="Edit summary",
        tasks=[vh.make_task("Original task title", original_time="")],
    )
    task_id = _tasks(client, headers, "open")[0]["id"]

    edit = {
        "title": "Renamed task",
        "dueUtc": DUE_FUTURE,
        "datePrecision": "time",
        "originalTimeText": "March 4 at 5",
    }
    resp = client.patch(f"/api/tasks/{task_id}", json=edit, headers=headers)
    assert resp.status_code == 200, f"PATCH task: {resp.status_code} {resp.text[:300]}"
    task = resp.json()["task"]
    assert task["id"] == task_id
    assert task["title"] == "Renamed task"
    assert _parse_dt(task["due_utc"]) == datetime(2031, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
    assert task["date_precision"] == "time"
    assert task["original_time"] == "March 4 at 5"
    assert task["note_title"] == "Task edit note"
    vh.assert_task_shape(task, with_note=True)

    # Read back through the list endpoint.
    listed = _task_by_title(_tasks(client, headers, "open"), "Renamed task")
    assert listed["id"] == task_id
    assert _parse_dt(listed["due_utc"]) == datetime(2031, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
    assert listed["date_precision"] == "time"
    assert listed["original_time"] == "March 4 at 5"

    # datePrecision="day" round-trip (all three enum values covered).
    resp = client.patch(
        f"/api/tasks/{task_id}",
        json={"dueUtc": "2031-03-04T00:00:00Z", "datePrecision": "day"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text[:300]
    task = resp.json()["task"]
    assert task["date_precision"] == "day"
    assert _parse_dt(task["due_utc"]) == datetime(2031, 3, 4, 0, 0, tzinfo=timezone.utc)

    # Clear the due date explicitly (null + precision none).
    resp = client.patch(
        f"/api/tasks/{task_id}",
        json={"dueUtc": None, "datePrecision": "none"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text[:300]
    task = resp.json()["task"]
    assert task["due_utc"] is None
    assert task["date_precision"] == "none"
    assert task["title"] == "Renamed task"
    assert task["original_time"] == "March 4 at 5"
    listed = _task_by_title(_tasks(client, headers, "open"), "Renamed task")
    assert listed["due_utc"] is None
    assert listed["date_precision"] == "none"

    # Frontend toggling status only must not disturb other fields.
    resp = client.patch(f"/api/tasks/{task_id}", json={"status": "done"}, headers=headers)
    assert resp.status_code == 200
    task = resp.json()["task"]
    assert task["status"] == "done"
    assert task["title"] == "Renamed task"


def test_task_patch_due_only_inference(client, fake_ai):
    """Lead-confirmed inference: setting dueUtc alone -> precision 'time';
    clearing dueUtc alone -> precision 'none'."""
    headers = _headers(client)
    _create_note(client, headers, fake_ai, title="Inference note", tasks=[vh.make_task("Infer task")])
    task_id = _tasks(client, headers, "open")[0]["id"]
    assert _tasks(client, headers, "open")[0]["date_precision"] == "none"

    # Non-null due without precision -> time.
    resp = client.patch(f"/api/tasks/{task_id}", json={"dueUtc": DUE_FUTURE}, headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    assert resp.json()["task"]["date_precision"] == "time"

    # Null due without precision -> none.
    resp = client.patch(f"/api/tasks/{task_id}", json={"dueUtc": None}, headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    task = resp.json()["task"]
    assert task["due_utc"] is None
    assert task["date_precision"] == "none"


INVALID_TASK_PATCHES = [
    ({}, "empty patch"),
    ({"bogus": 1}, "unknown field"),
    ({"status": "completed"}, "invalid status"),
    ({"status": "bogus"}, "invalid status"),
    ({"status": "OPEN"}, "uppercase status"),
    ({"status": None}, "null status"),
    ({"datePrecision": "week"}, "invalid datePrecision"),
    ({"datePrecision": None}, "null datePrecision"),
    ({"dueUtc": "not-a-date"}, "invalid dueUtc"),
    ({"title": ""}, "empty title"),
    ({"title": "   "}, "whitespace title"),
    ({"title": None}, "null title"),
    ({"title": "x" * 301}, "title too long"),
    ({"dueUtc": DUE_FUTURE, "datePrecision": "none"}, "due set with precision none"),
    ({"dueUtc": None, "datePrecision": "day"}, "due null with precision day"),
]


@pytest.mark.parametrize(
    "payload,why",
    INVALID_TASK_PATCHES,
    ids=[why for _, why in INVALID_TASK_PATCHES],
)
def test_task_patch_invalid_422_and_unchanged(client, fake_ai, payload, why):
    headers = _headers(client)
    _create_note(client, headers, fake_ai, title="Invalid task patch note", tasks=[vh.make_task("Stable task")])
    before = _tasks(client, headers, "open")[0]

    resp = client.patch(f"/api/tasks/{before['id']}", json=payload, headers=headers)
    assert resp.status_code in (400, 422), (
        f"{why}: expected 422 (or 400), got {resp.status_code}: {resp.text[:300]}"
    )
    if payload not in ({}, {"bogus": 1}):
        assert resp.status_code == 422, f"{why}: contract says 422 on invalid values"

    after = _tasks(client, headers, "open")
    assert len(after) == 1
    assert after[0]["id"] == before["id"]
    assert after[0]["title"] == before["title"]
    assert after[0]["status"] == before["status"]
    assert after[0]["due_utc"] == before["due_utc"]
    assert after[0]["date_precision"] == before["date_precision"]


def test_task_patch_missing_404(client, fake_ai):
    headers = _headers(client)
    resp = client.patch("/api/tasks/999999", json={"status": "done"}, headers=headers)
    assert resp.status_code == 404, f"expected 404, got {resp.status_code}: {resp.text[:200]}"


# ---------------------------------------------------------------------------
# Notes pagination: limit/offset + has_more + newest first + tasks included
# ---------------------------------------------------------------------------


def test_notes_pagination_limit_offset_has_more(client, fake_ai):
    headers = _headers(client)
    created = []
    for i in range(5):
        note_id = _create_note(
            client,
            headers,
            fake_ai,
            title=f"Paged note {i}",
            tasks=[vh.make_task(f"Task for paged note {i}")],
        )
        created.append(note_id)
    # Mark the newest note's task done: completed tasks must still be listed with status.
    newest_task_id = _tasks(client, headers, "open")[0]["id"]
    for task in _tasks(client, headers, "open"):
        if task["note_id"] == created[-1]:
            newest_task_id = task["id"]
    assert client.patch(
        f"/api/tasks/{newest_task_id}", json={"status": "done"}, headers=headers
    ).status_code == 200

    # Defaults: limit 50, offset 0, newest first, has_more present.
    resp = client.get("/api/notes", headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert set(body) >= {"notes", "has_more"}
    assert body["has_more"] is False
    assert [n["id"] for n in body["notes"]] == list(reversed(created)), (
        f"notes not newest-first: {[n['id'] for n in body['notes']]} vs {list(reversed(created))}"
    )
    for note in body["notes"]:
        vh.assert_note_shape(note)
        assert len(note["tasks"]) == 1, "notes list must include tasks"
    newest = body["notes"][0]
    assert newest["id"] == created[-1]
    assert newest["tasks"][0]["status"] == "done", "completed tasks must be listed with status"
    second = body["notes"][1]
    assert second["tasks"][0]["status"] == "open"
    for note in body["notes"]:
        for internal in ("embedding", "raw_memory", "search_tsv"):
            assert internal not in note

    # Page 1: newest 2, more pages exist.
    page1 = client.get("/api/notes", params={"limit": 2, "offset": 0}, headers=headers).json()
    assert [n["id"] for n in page1["notes"]] == [created[4], created[3]]
    assert page1["has_more"] is True

    # Page 2: next 2, still more.
    page2 = client.get("/api/notes", params={"limit": 2, "offset": 2}, headers=headers).json()
    assert [n["id"] for n in page2["notes"]] == [created[2], created[1]]
    assert page2["has_more"] is True

    # Last page: 1 note, no more.
    page3 = client.get("/api/notes", params={"limit": 2, "offset": 4}, headers=headers).json()
    assert [n["id"] for n in page3["notes"]] == [created[0]]
    assert page3["has_more"] is False

    # Past the end: empty, has_more False.
    past = client.get("/api/notes", params={"limit": 2, "offset": 5}, headers=headers).json()
    assert past["notes"] == []
    assert past["has_more"] is False

    # Exact-boundary: 3 notes from offset 2 fills the page exactly -> no more pages.
    exact = client.get("/api/notes", params={"limit": 3, "offset": 2}, headers=headers).json()
    assert [n["id"] for n in exact["notes"]] == [created[2], created[1], created[0]]
    assert exact["has_more"] is False, (
        "has_more must be false when the page exactly exhausts the notes"
    )

    # Over-max limit: rejected or clamped, never returns more than 200.
    over = client.get("/api/notes", params={"limit": 201}, headers=headers)
    assert over.status_code in (200, 422), f"limit=201: {over.status_code}"
    if over.status_code == 200:
        assert len(over.json()["notes"]) <= 200


def test_notes_pagination_default_50_and_max_200(client):
    """With 205 rows: default page is 50; limit=200 gives 200 + has_more; offset works."""
    headers = _headers(client)
    base = datetime.now(timezone.utc) - timedelta(seconds=500)
    for i in range(205):
        vh.direct_insert_note(
            title=f"Bulk {i:03d}",
            created_utc=base + timedelta(seconds=i),
        )

    default = client.get("/api/notes", headers=headers).json()
    assert len(default["notes"]) == 50, f"default limit should be 50, got {len(default['notes'])}"
    assert default["has_more"] is True
    assert default["notes"][0]["title"] == "Bulk 204", "newest note should be first"
    assert default["notes"][-1]["title"] == "Bulk 155"

    maxed = client.get("/api/notes", params={"limit": 200}, headers=headers).json()
    assert len(maxed["notes"]) == 200, f"limit=200 should return 200 notes, got {len(maxed['notes'])}"
    assert maxed["has_more"] is True
    assert maxed["notes"][0]["title"] == "Bulk 204"
    assert maxed["notes"][-1]["title"] == "Bulk 005"

    rest = client.get("/api/notes", params={"limit": 200, "offset": 200}, headers=headers).json()
    assert len(rest["notes"]) == 5
    assert rest["has_more"] is False
    assert [n["title"] for n in rest["notes"]] == [
        "Bulk 004",
        "Bulk 003",
        "Bulk 002",
        "Bulk 001",
        "Bulk 000",
    ]
    # Each bulk row still matches the public note contract.
    vh.assert_note_shape(maxed["notes"][0])
    assert maxed["notes"][0]["tasks"] == []

    # > max is rejected or clamped to 200; both are acceptable "max 200" behavior.
    over = client.get("/api/notes", params={"limit": 500}, headers=headers)
    assert over.status_code in (200, 422), f"limit=500: {over.status_code}"
    if over.status_code == 200:
        assert len(over.json()["notes"]) == 200
