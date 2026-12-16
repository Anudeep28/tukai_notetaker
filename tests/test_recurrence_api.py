"""Sprint 2 task API tests: recurrence, confidence, nextTask, snooze.

Covers tmp/sprint2-contract.md §1:
  * all task objects gain `recurrence` (""|daily|weekdays|weekly|monthly)
  * PATCH recurrence/confidence validation, recurrence-requires-due rules,
    clearing due while recurring, null/unknown/invalid values
  * PATCH status=done on recurring task -> {task: old_done, nextTask: new_open};
    non-recurring unchanged; already-done -> no nextTask; manual open allowed
  * POST /api/tasks/{id}/done recurring variant (non-recurring stays {"ok": true})
  * POST /api/tasks/{id}/snooze validation and effects
  * recurrence normalization at ingestion; device /v1/responses keeps old task
    shape (recurrence stripped) while DB stores it
"""
from __future__ import annotations

import pytest

import verify_helpers as vh

DUE_PAST = "2020-01-01T00:00:00Z"
RULES = ["daily", "weekdays", "weekly", "monthly"]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _headers(client):
    return vh.web_headers(client)


def _create_single_task(
    client,
    fake_ai,
    *,
    title="Test task",
    note_title=None,
    note_summary=None,
    **task_kwargs,
):
    headers = _headers(client)
    text = f"Task API capture {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title=note_title or f"Note for {title}",
            summary=note_summary or "Note summary",
            tasks=[vh.make_task(title, **task_kwargs)],
        ),
    )
    tasks = client.get("/api/tasks", params={"status": "open"}, headers=headers).json()["tasks"]
    task = next(t for t in tasks if t["note_id"] == note_id and t["title"] == title)
    return headers, note_id, task


def _db_task(task_id):
    row = vh.db_row("SELECT * FROM tasks WHERE id = %s", (task_id,))
    assert row is not None, f"task {task_id} missing from DB"
    return row


def _note_tasks(client, headers, note_id):
    note = client.get(f"/api/notes/{note_id}", headers=headers).json()["note"]
    for task in note["tasks"]:
        vh.assert_task_shape(task)
    return note["tasks"]


def _assert_next_occurrence(actual_iso: str, due_iso: str, rule: str, *, tz="Asia/Kolkata"):
    """Compare actual next occurrence to an independent reference computation."""
    expected = vh.reference_next_occurrence(due_iso, rule, timezone_name=tz)
    assert vh.parse_dt(actual_iso) == vh.parse_dt(expected), (
        f"next occurrence mismatch for {rule}: expected {expected}, got {actual_iso}"
    )
    assert actual_iso.endswith(("Z", "+00:00")), f"next due should be UTC: {actual_iso!r}"


# ---------------------------------------------------------------------------
# Task shape / ingestion normalization / device compatibility
# ---------------------------------------------------------------------------


def test_all_task_objects_include_recurrence(client, fake_ai):
    headers, note_id, task = _create_single_task(
        client, fake_ai, title="Shape task", due_utc=vh.future_due_iso(), date_precision="time"
    )
    assert task["recurrence"] == ""
    vh.assert_task_shape(task, with_note=True)

    # Note detail, notes list, and search results all carry recurrence.
    detail_tasks = _note_tasks(client, headers, note_id)
    assert detail_tasks[0]["recurrence"] == ""
    listed = client.get("/api/notes", headers=headers).json()["notes"]
    assert listed[0]["tasks"][0]["recurrence"] == ""
    found = client.get("/api/search", params={"q": "Shape"}, headers=headers).json()["notes"]
    assert found and found[0]["tasks"][0]["recurrence"] == ""

    # PATCH response follows the same shape.
    resp = client.patch(
        f"/api/tasks/{task['id']}", json={"title": "Shape task renamed"}, headers=headers
    )
    assert resp.status_code == 200, resp.text[:300]
    patched = resp.json()["task"]
    assert patched["recurrence"] == ""
    vh.assert_task_shape(patched, with_note=True)


def test_ingest_normalizes_recurrence_defensively(client, fake_ai):
    """Fake/model memory recurrence is coerced: valid kept, invalid -> ''."""
    headers = _headers(client)
    due = vh.future_due_iso(10)
    text = f"Recurrence ingest {vh.uid()}"
    fake_ai.set_memory_for(
        text,
        vh.make_memory(
            title="Recurring ingest",
            tasks=[
                vh.make_task("Weekly review", due_utc=due, date_precision="time", recurrence="weekly"),
                vh.make_task("Bad recurrence", due_utc=due, date_precision="time", recurrence="hourly"),
                vh.make_task("Mixed case", due_utc=due, date_precision="time", recurrence=" Daily "),
                vh.make_task("None recurrence", due_utc=due, date_precision="time", recurrence="none"),
            ],
        ),
    )
    resp = vh.ingest_text(client, headers, text)
    assert resp.status_code == 200, resp.text[:400]
    body = resp.json()
    by_title = {t["title"]: t for t in body["memory"]["tasks"]}
    assert by_title["Weekly review"]["recurrence"] == "weekly"
    assert by_title["Bad recurrence"]["recurrence"] == "", "invalid recurrence must normalise to ''"
    assert by_title["Mixed case"]["recurrence"] == "daily"
    assert by_title["None recurrence"]["recurrence"] == ""

    note_id = body["id"]
    stored = {t["title"]: t["recurrence"] for t in _note_tasks(client, headers, note_id)}
    assert stored == {
        "Weekly review": "weekly",
        "Bad recurrence": "",
        "Mixed case": "daily",
        "None recurrence": "",
    }

    # Web task list reflects stored recurrence.
    listed = client.get("/api/tasks", params={"status": "open"}, headers=headers).json()["tasks"]
    listed_by_title = {t["title"]: t["recurrence"] for t in listed}
    assert listed_by_title["Weekly review"] == "weekly"
    assert listed_by_title["Bad recurrence"] == ""


def test_device_responses_strip_recurrence_from_tasks_but_store_it(client, fake_ai):
    """Firmware-facing memory shape stays the old one (no recurrence key)."""
    transcript = f"Every week water the plants {vh.uid()}"
    due = vh.future_due_iso(24)
    fake_ai.set_memory_for(
        transcript,
        vh.make_memory(
            title="Water plants weekly",
            kind="task",
            tasks=[
                vh.make_task(
                    "Water the plants",
                    due_utc=due,
                    date_precision="time",
                    original_time="every week",
                    recurrence="weekly",
                )
            ],
        ),
    )
    resp = vh.post_responses(client, transcript, schema=vh.FULL_DEVICE_SCHEMA)
    assert resp.status_code == 200, resp.text[:400]
    parsed = vh.responses_memory(resp.json())
    assert len(parsed["tasks"]) == 1
    device_task = parsed["tasks"][0]
    assert "recurrence" not in device_task, (
        "device /v1/responses task payload must not gain the Sprint 2 recurrence field"
    )
    assert device_task["title"] == "Water the plants"

    # DB stores the recurrence; web surfaces expose it.
    row = vh.db_row("SELECT tasks.* FROM tasks JOIN notes ON notes.id = tasks.note_id")
    assert row["recurrence"] == "weekly"
    note_id = vh.db_scalar("SELECT id FROM notes")
    headers = _headers(client)
    tasks = _note_tasks(client, headers, note_id)
    assert tasks[0]["recurrence"] == "weekly"
    listed = client.get("/api/tasks", params={"status": "open"}, headers=headers).json()["tasks"]
    assert listed[0]["recurrence"] == "weekly"


# ---------------------------------------------------------------------------
# PATCH recurrence / confidence
# ---------------------------------------------------------------------------


def test_patch_recurrence_accepts_rules_and_clear(client, fake_ai):
    headers, note_id, task = _create_single_task(
        client, fake_ai, title="Recurring edit", due_utc=vh.future_due_iso(8), date_precision="time"
    )
    task_id = task["id"]

    for rule in RULES:
        resp = client.patch(f"/api/tasks/{task_id}", json={"recurrence": rule}, headers=headers)
        assert resp.status_code == 200, f"recurrence={rule}: {resp.status_code} {resp.text[:300]}"
        body = resp.json()["task"]
        assert body["recurrence"] == rule, f"PATCH recurrence={rule} not persisted: {body['recurrence']!r}"
        assert body["status"] == "open"
        vh.assert_task_shape(body, with_note=True)
        listed = next(
            t
            for t in client.get("/api/tasks", params={"status": "open"}, headers=headers).json()["tasks"]
            if t["id"] == task_id
        )
        assert listed["recurrence"] == rule
        assert _note_tasks(client, headers, note_id)[0]["recurrence"] == rule
        assert _db_task(task_id)["recurrence"] == rule

    # "none" clears; "" clears.
    resp = client.patch(f"/api/tasks/{task_id}", json={"recurrence": "none"}, headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    assert resp.json()["task"]["recurrence"] == ""
    assert _db_task(task_id)["recurrence"] == ""

    resp = client.patch(f"/api/tasks/{task_id}", json={"recurrence": "weekly"}, headers=headers)
    assert resp.status_code == 200
    resp = client.patch(f"/api/tasks/{task_id}", json={"recurrence": ""}, headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    assert resp.json()["task"]["recurrence"] == ""
    assert _db_task(task_id)["recurrence"] == ""


def test_patch_recurrence_requires_final_due(client, fake_ai):
    headers, note_id, task = _create_single_task(client, fake_ai, title="No due task")
    task_id = task["id"]
    due = vh.future_due_iso(12)

    # No due + recurrence -> 422, unchanged.
    resp = client.patch(f"/api/tasks/{task_id}", json={"recurrence": "daily"}, headers=headers)
    assert resp.status_code == 422, f"recurrence without due should be 422, got {resp.status_code}: {resp.text[:200]}"
    row = _db_task(task_id)
    assert row["recurrence"] == "" and row["due_utc"] is None

    # Setting due + recurrence together is allowed.
    resp = client.patch(
        f"/api/tasks/{task_id}",
        json={"recurrence": "daily", "dueUtc": due, "datePrecision": "time"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()["task"]
    assert body["recurrence"] == "daily"
    assert vh.parse_dt(body["due_utc"]) == vh.parse_dt(due)
    assert body["date_precision"] == "time"

    # Clearing due while leaving recurrence non-empty -> 422, unchanged.
    resp = client.patch(f"/api/tasks/{task_id}", json={"dueUtc": None}, headers=headers)
    assert resp.status_code == 422, (
        f"clearing due while recurring should be 422, got {resp.status_code}: {resp.text[:200]}"
    )
    row = _db_task(task_id)
    assert row["due_utc"] is not None and row["recurrence"] == "daily"

    # Clearing due and recurrence together is allowed (either spelling).
    resp = client.patch(
        f"/api/tasks/{task_id}", json={"dueUtc": None, "recurrence": ""}, headers=headers
    )
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()["task"]
    assert body["due_utc"] is None
    assert body["recurrence"] == ""
    assert body["date_precision"] == "none"
    row = _db_task(task_id)
    assert row["due_utc"] is None and row["recurrence"] == ""

    # recurrence "none" also clears while clearing due.
    resp = client.patch(
        f"/api/tasks/{task_id}",
        json={"recurrence": "daily", "dueUtc": due, "datePrecision": "time"},
        headers=headers,
    )
    assert resp.status_code == 200
    resp = client.patch(
        f"/api/tasks/{task_id}", json={"dueUtc": None, "recurrence": "none"}, headers=headers
    )
    assert resp.status_code == 200, resp.text[:300]
    assert resp.json()["task"]["recurrence"] == ""
    assert resp.json()["task"]["due_utc"] is None


INVALID_RECURRENCE_PAYLOADS = [
    ({"recurrence": "yearly"}, "yearly"),
    ({"recurrence": "hourly"}, "hourly"),
    ({"recurrence": "every day"}, "free text"),
    ({"recurrence": None}, "null recurrence"),
    ({"confidence": -1}, "confidence -1"),
    ({"confidence": 101}, "confidence 101"),
    ({"confidence": "high"}, "confidence non-integer"),
    ({"confidence": 1.5}, "confidence fractional"),
    ({"confidence": None}, "null confidence"),
]


@pytest.mark.parametrize(
    "payload,why",
    INVALID_RECURRENCE_PAYLOADS,
    ids=[why for _, why in INVALID_RECURRENCE_PAYLOADS],
)
def test_patch_invalid_recurrence_or_confidence_422(client, fake_ai, payload, why):
    headers, _note_id, task = _create_single_task(
        client,
        fake_ai,
        title="Invalid recurrence task",
        due_utc=vh.future_due_iso(8),
        date_precision="time",
        recurrence="weekly",
        confidence=55,
    )
    resp = client.patch(f"/api/tasks/{task['id']}", json=payload, headers=headers)
    assert resp.status_code == 422, f"{why}: expected 422, got {resp.status_code}: {resp.text[:300]}"
    row = _db_task(task["id"])
    assert row["recurrence"] == "weekly", f"{why}: invalid patch changed recurrence"
    assert row["confidence"] == 55, f"{why}: invalid patch changed confidence"


def test_patch_confidence_bounds_and_persistence(client, fake_ai):
    headers, note_id, task = _create_single_task(
        client, fake_ai, title="Confidence task", confidence=60
    )
    task_id = task["id"]
    assert task["confidence"] == 60

    for value in (0, 100, 70):
        resp = client.patch(f"/api/tasks/{task_id}", json={"confidence": value}, headers=headers)
        assert resp.status_code == 200, f"confidence={value}: {resp.status_code} {resp.text[:200]}"
        body = resp.json()["task"]
        assert body["confidence"] == value
        vh.assert_task_shape(body, with_note=True)
        assert _db_task(task_id)["confidence"] == value
        assert _note_tasks(client, headers, note_id)[0]["confidence"] == value

    listed = next(
        t
        for t in client.get("/api/tasks", params={"status": "open"}, headers=headers).json()["tasks"]
        if t["id"] == task_id
    )
    assert listed["confidence"] == 70


# ---------------------------------------------------------------------------
# Marking recurring tasks done: PATCH / POST
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rule", RULES)
def test_patch_done_recurring_creates_next_occurrence(client, fake_ai, rule):
    headers = _headers(client)
    # Monthly uses a fixed past 31st so clamping is exercised (Jan 31 -> ...);
    # other rules use a dynamically-computed past wall-clock time.
    due = "2026-01-31T03:30:00Z" if rule == "monthly" else vh.past_due_iso(3)
    text = f"Recurring done capture {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title="Recurring note",
            summary="Note summary for recurring task",
            tasks=[
                vh.make_task(
                    "Recurring task",
                    due_utc=due,
                    date_precision="time",
                    original_time="every occurrence",
                    confidence=65,
                    type="reminder",
                    recurrence=rule,
                )
            ],
        ),
    )
    old = client.get("/api/tasks", params={"status": "open"}, headers=headers).json()["tasks"][0]
    assert old["recurrence"] == rule

    resp = client.patch(f"/api/tasks/{old['id']}", json={"status": "done"}, headers=headers)
    assert resp.status_code == 200, f"PATCH done {rule}: {resp.status_code} {resp.text[:400]}"
    body = resp.json()
    assert set(body) == {"task", "nextTask"}, f"recurring done response keys: {body.keys()}"
    done_task = body["task"]
    nxt = body["nextTask"]

    # Old row: done, same id.
    assert done_task["id"] == old["id"]
    assert done_task["status"] == "done"
    vh.assert_task_shape(done_task, with_note=True)

    # New row: open occurrence strictly after now, fields copied.
    assert nxt["id"] != old["id"]
    assert nxt["status"] == "open"
    assert nxt["note_id"] == note_id
    assert nxt["title"] == "Recurring task"
    assert nxt["type"] == "reminder"
    assert nxt["confidence"] == 65
    assert nxt["recurrence"] == rule
    assert nxt["original_time"] == "every occurrence"
    assert nxt["date_precision"] == "time"
    assert nxt["notified_at"] is None
    assert nxt["device_notified_at"] is None
    assert nxt["note_title"] == "Recurring note"
    vh.assert_task_shape(nxt, with_note=True)
    _assert_next_occurrence(nxt["due_utc"], due, rule)
    assert vh.parse_dt(nxt["due_utc"]) > vh.parse_dt(vh.iso_z(__import__("datetime").datetime.now(__import__("datetime").timezone.utc)))

    # DB agrees: two rows, one done (old), one open (new).
    old_row = _db_task(old["id"])
    new_row = _db_task(nxt["id"])
    assert old_row["status"] == "done"
    assert old_row["notified_at"] is None, "web done must not mark Telegram-notified"
    assert old_row["device_notified_at"] is None
    assert new_row["status"] == "open"
    assert new_row["recurrence"] == rule
    assert new_row["notified_at"] is None and new_row["device_notified_at"] is None
    assert vh.db_scalar("SELECT count(*) FROM notes") == 1
    assert vh.db_scalar("SELECT count(*) FROM tasks") == 2

    # Open/done listings and note detail reflect both occurrences.
    open_tasks = client.get("/api/tasks", params={"status": "open"}, headers=headers).json()["tasks"]
    done_tasks = client.get("/api/tasks", params={"status": "done"}, headers=headers).json()["tasks"]
    assert [t["id"] for t in open_tasks] == [nxt["id"]]
    assert [t["id"] for t in done_tasks] == [old["id"]]
    assert sorted(t["recurrence"] for t in _note_tasks(client, headers, note_id)) == [rule, rule]

    # Marking the already-done task done again: no new occurrence, no nextTask key.
    again = client.patch(f"/api/tasks/{old['id']}", json={"status": "done"}, headers=headers)
    assert again.status_code == 200, again.text[:300]
    again_body = again.json()
    assert set(again_body) == {"task"}, f"already-done PATCH done returned: {again_body.keys()}"
    assert again_body["task"]["status"] == "done"
    assert vh.db_scalar("SELECT count(*) FROM tasks") == 2, "already-done task created another occurrence"


def test_patch_done_recurring_preserves_day_precision(client, fake_ai):
    headers, _note_id, task = _create_single_task(
        client,
        fake_ai,
        title="Day precision recurring",
        due_utc="2026-01-15T03:30:00Z",  # 09:00 IST, past
        date_precision="day",
        recurrence="daily",
    )
    resp = client.patch(f"/api/tasks/{task['id']}", json={"status": "done"}, headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    nxt = resp.json()["nextTask"]
    assert nxt["date_precision"] == "day", (
        f"next occurrence of a date-only task should stay date-only, got {nxt['date_precision']!r}"
    )
    expected = vh.reference_next_occurrence("2026-01-15T03:30:00Z", "daily")
    assert vh.parse_dt(nxt["due_utc"]) == vh.parse_dt(expected)


def test_patch_done_non_recurring_unchanged(client, fake_ai):
    headers, _note_id, task = _create_single_task(
        client, fake_ai, title="One-off task", due_utc=vh.future_due_iso(6), date_precision="time"
    )
    resp = client.patch(f"/api/tasks/{task['id']}", json={"status": "done"}, headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert set(body) == {"task"}, f"non-recurring done response must not include nextTask: {body.keys()}"
    assert body["task"]["status"] == "done"
    assert body["task"]["recurrence"] == ""
    vh.assert_task_shape(body["task"], with_note=True)
    assert vh.db_scalar("SELECT count(*) FROM tasks") == 1
    assert _db_task(task["id"])["status"] == "done"

    # Already-done non-recurring: still only {task}.
    again = client.patch(f"/api/tasks/{task['id']}", json={"status": "done"}, headers=headers)
    assert again.status_code == 200
    assert set(again.json()) == {"task"}
    assert vh.db_scalar("SELECT count(*) FROM tasks") == 1


def test_patch_manual_open_on_recurring_does_not_create_next(client, fake_ai):
    headers, _note_id, task = _create_single_task(
        client,
        fake_ai,
        title="Manual open recurring",
        due_utc=vh.past_due_iso(3),
        date_precision="time",
        recurrence="weekly",
    )
    task_id = task["id"]

    # status=open on an already-open recurring task: plain status change, no next.
    resp = client.patch(f"/api/tasks/{task_id}", json={"status": "open"}, headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert set(body) == {"task"}
    assert body["task"]["status"] == "open"
    assert vh.db_scalar("SELECT count(*) FROM tasks") == 1

    # Complete it -> next occurrence appears.
    resp = client.patch(f"/api/tasks/{task_id}", json={"status": "done"}, headers=headers)
    assert resp.status_code == 200
    nxt = resp.json()["nextTask"]
    assert vh.db_scalar("SELECT count(*) FROM tasks") == 2

    # Reopen the old occurrence manually: allowed, no extra occurrence created.
    resp = client.patch(f"/api/tasks/{task_id}", json={"status": "open"}, headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert set(body) == {"task"}, "manual reopen must not create a next occurrence"
    assert body["task"]["id"] == task_id
    assert body["task"]["status"] == "open"
    assert _db_task(task_id)["status"] == "open"
    assert vh.db_scalar("SELECT count(*) FROM tasks") == 2, "manual reopen duplicated the occurrence"
    assert _db_task(nxt["id"])["status"] == "open"
    assert _db_task(nxt["id"])["due_utc"] is not None


def test_post_done_recurring_variant(client, fake_ai):
    headers, note_id, task = _create_single_task(
        client,
        fake_ai,
        title="POST done recurring",
        due_utc=vh.past_due_iso(3),
        date_precision="time",
        original_time="every week",
        confidence=80,
        type="todo",
        recurrence="weekly",
    )
    due = vh.iso_z(_db_task(task["id"])["due_utc"])

    resp = client.post(f"/api/tasks/{task['id']}/done", headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert set(body) == {"ok", "nextTask"}, f"POST done recurring keys: {body.keys()}"
    assert body["ok"] is True
    nxt = body["nextTask"]
    assert nxt["id"] != task["id"]
    assert nxt["status"] == "open"
    assert nxt["note_id"] == note_id
    assert nxt["title"] == "POST done recurring"
    assert nxt["recurrence"] == "weekly"
    assert nxt["confidence"] == 80
    assert nxt["original_time"] == "every week"
    assert nxt["notified_at"] is None
    assert nxt["device_notified_at"] is None
    assert nxt["note_title"] is not None
    vh.assert_task_shape(nxt, with_note=True)
    _assert_next_occurrence(nxt["due_utc"], due, "weekly")

    assert _db_task(task["id"])["status"] == "done"
    assert vh.db_scalar("SELECT count(*) FROM tasks") == 2

    # POST /done on the already-done recurrence: legacy {"ok": true}, no duplicate.
    again = client.post(f"/api/tasks/{task['id']}/done", headers=headers)
    assert again.status_code == 200
    assert again.json() == {"ok": True}
    assert vh.db_scalar("SELECT count(*) FROM tasks") == 2

    # Unknown id keeps the legacy silent-ok shape and creates nothing.
    unknown = client.post("/api/tasks/999999/done", headers=headers)
    assert unknown.status_code == 200
    assert unknown.json() == {"ok": True}
    assert vh.db_scalar("SELECT count(*) FROM tasks") == 2


# ---------------------------------------------------------------------------
# Snooze
# ---------------------------------------------------------------------------


def _set_notified(task_id):
    vh.db_exec(
        "UPDATE tasks SET notified_at = now(), device_notified_at = now() WHERE id = %s",
        (task_id,),
    )


def test_snooze_minutes_effects(client, fake_ai):
    headers, _note_id, task = _create_single_task(
        client,
        fake_ai,
        title="Snooze minutes task",
        due_utc=vh.past_due_iso(1),
        date_precision="time",
        original_time="every day at 9",
        confidence=65,
        recurrence="daily",
    )
    task_id = task["id"]
    _set_notified(task_id)

    before = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    resp = client.post(f"/api/tasks/{task_id}/snooze", json={"minutes": 10}, headers=headers)
    after = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    assert resp.status_code == 200, f"snooze minutes: {resp.status_code} {resp.text[:300]}"
    body = resp.json()
    assert set(body) == {"task"}, f"snooze response keys: {body.keys()}"
    t = body["task"]
    vh.assert_task_shape(t, with_note=True)
    assert t["id"] == task_id
    assert t["status"] == "open"
    assert t["date_precision"] == "time"
    assert t["recurrence"] == "daily", "snooze must keep recurrence"
    assert t["original_time"] == "every day at 9", "snooze must keep original_time"
    assert t["confidence"] == 65
    assert t["notified_at"] is None, "snooze must clear notified_at"
    assert t["device_notified_at"] is None, "snooze must clear device_notified_at"
    due = vh.parse_dt(t["due_utc"])
    low = before + __import__("datetime").timedelta(minutes=10) - __import__("datetime").timedelta(seconds=5)
    high = after + __import__("datetime").timedelta(minutes=10) + __import__("datetime").timedelta(seconds=5)
    assert low <= due <= high, f"snoozed due {due} should be ~now+10min ({low}..{high})"

    # Persisted; no next occurrence created for the recurring task.
    row = _db_task(task_id)
    assert row["status"] == "open"
    assert row["recurrence"] == "daily"
    assert row["original_time"] == "every day at 9"
    assert row["notified_at"] is None and row["device_notified_at"] is None
    assert row["date_precision"] == "time"
    assert vh.db_scalar("SELECT count(*) FROM tasks") == 1, "snooze must not create a next occurrence"

    listed = next(
        t
        for t in client.get("/api/tasks", params={"status": "open"}, headers=headers).json()["tasks"]
        if t["id"] == task_id
    )
    assert vh.parse_dt(listed["due_utc"]) == due
    assert listed["recurrence"] == "daily"


def test_snooze_minutes_bounds_inclusive(client, fake_ai):
    headers, _note_id, task = _create_single_task(client, fake_ai, title="Snooze bounds")
    now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)

    resp = client.post(f"/api/tasks/{task['id']}/snooze", json={"minutes": 1}, headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    due = vh.parse_dt(resp.json()["task"]["due_utc"])
    assert abs((due - now).total_seconds() - 60) < 15, f"minutes=1 due off: {due}"

    # 43200 minutes == 30 days.
    resp = client.post(f"/api/tasks/{task['id']}/snooze", json={"minutes": 43200}, headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    due = vh.parse_dt(resp.json()["task"]["due_utc"])
    assert abs((due - now).total_seconds() - 43200 * 60) < 15, f"minutes=43200 (30 days) due off: {due}"


def test_snooze_until_effects_and_offset_conversion(client, fake_ai):
    headers, _note_id, task = _create_single_task(
        client,
        fake_ai,
        title="Snooze until task",
        due_utc=vh.past_due_iso(1),
        date_precision="time",
        original_time="said wording",
        recurrence="monthly",
    )
    task_id = task["id"]
    _set_notified(task_id)
    now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)

    until = (now + __import__("datetime").timedelta(hours=2)).replace(microsecond=0)
    resp = client.post(
        f"/api/tasks/{task_id}/snooze",
        json={"until": vh.iso_z(until)},
        headers=headers,
    )
    assert resp.status_code == 200, f"snooze until: {resp.status_code} {resp.text[:300]}"
    t = resp.json()["task"]
    assert vh.parse_dt(t["due_utc"]) == until, f"until not set exactly: {t['due_utc']} vs {vh.iso_z(until)}"
    assert t["date_precision"] == "time"
    assert t["status"] == "open"
    assert t["recurrence"] == "monthly"
    assert t["original_time"] == "said wording"
    assert t["notified_at"] is None and t["device_notified_at"] is None
    row = _db_task(task_id)
    assert row["notified_at"] is None and row["device_notified_at"] is None

    # Non-UTC offset (ISO-8601 with +05:30) is converted to the same UTC instant.
    from zoneinfo import ZoneInfo

    until_local = (now + __import__("datetime").timedelta(hours=3)).replace(microsecond=0).astimezone(
        ZoneInfo("Asia/Kolkata")
    )
    resp = client.post(
        f"/api/tasks/{task_id}/snooze",
        json={"until": until_local.isoformat()},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text[:300]
    expected_utc = until_local.astimezone(__import__("datetime").timezone.utc)
    assert vh.parse_dt(resp.json()["task"]["due_utc"]) == expected_utc, (
        "offset-aware until should be converted to the same UTC instant"
    )


INVALID_SNOOZE_PAYLOADS = [
    ({}, "empty"),
    ({"minutes": 0}, "minutes 0"),
    ({"minutes": -1}, "minutes negative"),
    ({"minutes": 43201}, "minutes over max"),
    ({"minutes": 1.5}, "minutes fractional"),
    ({"minutes": "abc"}, "minutes non-numeric"),
    ({"minutes": None}, "minutes null"),
    ({"until": None}, "until null"),
    ({"until": "not-a-date"}, "until unparseable"),
    ({"until": "2030-01-01T10:00:00"}, "until naive (no timezone)"),
    ({"until": 12345}, "until wrong type"),
    ({"bogus": 1}, "unknown only"),
    ({"minutes": 10, "bogus": 1}, "extra field"),
]


@pytest.mark.parametrize(
    "payload,why",
    INVALID_SNOOZE_PAYLOADS,
    ids=[why for _, why in INVALID_SNOOZE_PAYLOADS],
)
def test_snooze_invalid_payload_422_and_unchanged(client, fake_ai, payload, why):
    headers, _note_id, task = _create_single_task(
        client, fake_ai, title="Snooze invalid", due_utc=vh.past_due_iso(1), date_precision="time"
    )
    before = _db_task(task["id"])
    resp = client.post(f"/api/tasks/{task['id']}/snooze", json=payload, headers=headers)
    assert resp.status_code in (400, 422), f"{why}: expected 422, got {resp.status_code}: {resp.text[:300]}"
    assert resp.status_code == 422, f"{why}: expected 422, got {resp.status_code}"
    after = _db_task(task["id"])
    assert after["due_utc"] == before["due_utc"], f"{why}: invalid snooze changed due"
    assert after["status"] == "open"
    assert after["date_precision"] == before["date_precision"]
    assert after["notified_at"] == before["notified_at"]


def test_snooze_rejects_past_until_and_both_fields(client, fake_ai):
    headers, _note_id, task = _create_single_task(
        client, fake_ai, title="Snooze past", due_utc=vh.past_due_iso(1), date_precision="time"
    )
    now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    past = vh.iso_z(now - __import__("datetime").timedelta(hours=1))
    future = vh.iso_z(now + __import__("datetime").timedelta(hours=1))
    before = _db_task(task["id"])

    for payload, why in (
        ({"until": past}, "past until"),
        ({"minutes": 10, "until": future}, "both minutes and until"),
        ({"until": vh.iso_z(now - __import__("datetime").timedelta(seconds=5))}, "just-past until"),
    ):
        resp = client.post(f"/api/tasks/{task['id']}/snooze", json=payload, headers=headers)
        assert resp.status_code == 422, f"{why}: expected 422, got {resp.status_code}: {resp.text[:300]}"
        after = _db_task(task["id"])
        assert after["due_utc"] == before["due_utc"], f"{why}: task was modified"


def test_snooze_missing_task_404(client, fake_ai):
    headers = _headers(client)
    resp = client.post("/api/tasks/999999/snooze", json={"minutes": 5}, headers=headers)
    assert resp.status_code == 404, f"expected 404, got {resp.status_code}: {resp.text[:200]}"
    future = vh.iso_z(__import__("datetime").datetime.now(__import__("datetime").timezone.utc) + __import__("datetime").timedelta(hours=1))
    resp = client.post("/api/tasks/999999/snooze", json={"until": future}, headers=headers)
    assert resp.status_code == 404


def test_snooze_done_task_409(client, fake_ai):
    headers = _headers(client)

    # Non-recurring done task -> 409, stays done.
    _, _n1, t1 = _create_single_task(client, fake_ai, title="Done non-recurring")
    assert client.patch(f"/api/tasks/{t1['id']}", json={"status": "done"}, headers=headers).status_code == 200
    resp = client.post(f"/api/tasks/{t1['id']}/snooze", json={"minutes": 5}, headers=headers)
    assert resp.status_code == 409, f"non-recurring done snooze: expected 409, got {resp.status_code}: {resp.text[:200]}"
    row = _db_task(t1["id"])
    assert row["status"] == "done"
    assert row["due_utc"] is None, "409 snooze must not modify the done task"

    # Recurring task marked done -> old occurrence 409; the open next occurrence can be snoozed.
    _, _n2, t2 = _create_single_task(
        client,
        fake_ai,
        title="Done recurring",
        due_utc=vh.past_due_iso(3),
        date_precision="time",
        recurrence="daily",
    )
    done = client.patch(f"/api/tasks/{t2['id']}", json={"status": "done"}, headers=headers)
    assert done.status_code == 200
    nxt = done.json()["nextTask"]
    resp = client.post(f"/api/tasks/{t2['id']}/snooze", json={"minutes": 5}, headers=headers)
    assert resp.status_code == 409, f"recurring done snooze: expected 409, got {resp.status_code}"
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE note_id = %s", (t2["note_id"],)) == 2

    resp = client.post(f"/api/tasks/{nxt['id']}/snooze", json={"minutes": 5}, headers=headers)
    assert resp.status_code == 200, f"snoozing the open next occurrence should work: {resp.text[:300]}"
    assert resp.json()["task"]["recurrence"] == "daily"
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE note_id = %s", (t2["note_id"],)) == 2
