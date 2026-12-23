"""Sprint 2 reminder-channel tests: device ack, nextDueUtc, Telegram scheduler.

Covers tmp/sprint2-contract.md §1 recurrence rules for the reminder channels:
  * GET /api/reminders/pending: old keys preserved, plus additive
    timezone/utcOffsetMinutes; reminder items keep the old shape;
    nextDueUtc = min(DB next future open due, next occurrence of pending
    recurring tasks)
  * POST /api/reminders/{id}/delivered: non-recurring unchanged; recurring
    marks old done + device_notified_at and creates the next occurrence,
    response stays {"ok": true, "id": task_id}; second ack -> 404
  * Telegram scheduler: recurring due tasks -> old done + notified_at, next
    occurrence created, message gains "🔁 Repeats <rule>"; non-recurring
    unchanged (notified_at, stays open); delivery failure changes nothing;
    no Telegram configured -> still a no-op
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import httpx
import pytest

import verify_helpers as vh

RULES = ["daily", "weekdays", "weekly", "monthly"]
REMINDER_ITEM_KEYS = {"id", "title", "type", "datePrecision", "dueUtc", "originalTime", "say"}
# Sprint 2's three keys plus the additive server timezone/offset that lets the
# firmware follow the server's TIMEZONE. Older firmware ignores the extras.
REMINDER_PAYLOAD_KEYS = {
    "count", "reminders", "nextDueUtc", "nextId", "nextTitle",
    "timezone", "utcOffsetMinutes",
}


def _headers(client):
    return vh.web_headers(client)


def _db_task(task_id):
    row = vh.db_row("SELECT * FROM tasks WHERE id = %s", (task_id,))
    assert row is not None, f"task {task_id} missing from DB"
    return row


def _create_single_task(client, fake_ai, *, title="Reminder task", **task_kwargs):
    headers = _headers(client)
    text = f"Reminder capture {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title="Reminder note",
            summary="Reminder note summary",
            tasks=[vh.make_task(title, **task_kwargs)],
        ),
    )
    tasks = client.get("/api/tasks", params={"status": "open"}, headers=headers).json()["tasks"]
    task = next(t for t in tasks if t["note_id"] == note_id and t["title"] == title)
    return headers, note_id, task


def _device_reminders(client):
    resp = client.get("/api/reminders/pending", headers=vh.device_headers())
    assert resp.status_code == 200, f"pending: {resp.status_code} {resp.text[:300]}"
    return resp.json()


def _assert_next_due(actual_iso: str, expected_iso: str, why: str = ""):
    assert actual_iso is not None, f"nextDueUtc should be set {why}"
    assert actual_iso.endswith("Z"), f"nextDueUtc should be Zulu: {actual_iso!r}"
    assert vh.parse_dt(actual_iso) == vh.parse_dt(expected_iso), (
        f"nextDueUtc mismatch {why}: expected {expected_iso}, got {actual_iso}"
    )


# ---------------------------------------------------------------------------
# /api/reminders/pending: shape + nextDueUtc
# ---------------------------------------------------------------------------


def test_pending_shape_unchanged_and_next_due_includes_pending_recurring(client, fake_ai):
    headers = _headers(client)
    recurring_due = vh.past_due_iso(3, minute=15)
    oneoff_due = vh.past_due_iso(2, minute=20)

    # One note with a pending recurring task + a pending one-off task.
    vh.create_note(
        client,
        headers,
        fake_ai,
        f"Pending channels {vh.uid()}",
        vh.make_memory(
            title="Pending note",
            summary="Pending summary",
            tasks=[
                vh.make_task(
                    "Daily standup",
                    due_utc=recurring_due,
                    date_precision="time",
                    original_time="every day at 9",
                    type="reminder",
                    recurrence="daily",
                ),
                vh.make_task(
                    "One-off reminder",
                    due_utc=oneoff_due,
                    date_precision="time",
                    original_time="in two hours",
                    type="todo",
                ),
            ],
        ),
    )
    # A far-future non-recurring task: DB next-future due is ~now+5 days.
    _, _, future_task = _create_single_task(
        client,
        fake_ai,
        title="Far future task",
        due_utc=vh.future_due_iso(5 * 24),
        date_precision="time",
    )

    body = _device_reminders(client)
    assert set(body) == REMINDER_PAYLOAD_KEYS, f"device payload shape changed: {sorted(body)}"
    assert body["count"] == 2, f"expected 2 pending reminders, got {body['count']}"
    for item in body["reminders"]:
        assert set(item) == REMINDER_ITEM_KEYS, (
            f"device reminder item keys changed (must stay old shape): {sorted(item)}"
        )
    by_title = {r["title"]: r for r in body["reminders"]}
    assert set(by_title) == {"Daily standup", "One-off reminder"}
    daily = by_title["Daily standup"]
    assert daily["say"] == "Reminder: Daily standup"
    assert daily["type"] == "reminder"
    assert daily["datePrecision"] == "time"
    assert daily["originalTime"] == "every day at 9"
    assert vh.parse_dt(daily["dueUtc"]) == vh.parse_dt(recurring_due)
    assert daily["dueUtc"].endswith("Z")

    # nextDueUtc must be the recurring task's NEXT occurrence (tomorrow-ish),
    # not the already-due current occurrence and not the 5-day future task.
    expected_next = vh.reference_next_occurrence(recurring_due, "daily")
    db_next_row = vh.db_row(
        "SELECT min(due_utc) AS nxt FROM tasks WHERE status='open' AND due_utc > now() "
        "AND device_notified_at IS NULL"
    )
    db_next = db_next_row["nxt"]
    expected = min(
        vh.parse_dt(expected_next),
        db_next.astimezone(timezone.utc),
    )
    _assert_next_due(body["nextDueUtc"], vh.iso_z(expected), "with pending recurring + far future")
    assert vh.parse_dt(body["nextDueUtc"]) == vh.parse_dt(expected_next), (
        "pending recurring next occurrence should be earlier than the 5-day future task"
    )
    assert vh.parse_dt(future_task["due_utc"]) > vh.parse_dt(expected_next)

    # Add an earlier plain future task (30 min ahead): min must switch to it.
    soon_due = vh.future_due_iso(0.5)
    _create_single_task(
        client, fake_ai, title="Soon task", due_utc=soon_due, date_precision="time"
    )
    body2 = _device_reminders(client)
    assert body2["count"] == 2, "future tasks must not appear as pending reminders"
    _assert_next_due(body2["nextDueUtc"], soon_due, "with earlier plain future task")


def test_pending_next_due_with_month_end_recurring(client, fake_ai):
    """Monthly pending task: nextDueUtc uses iterative month-end clamping."""
    headers = _headers(client)
    due = "2026-01-31T03:30:00Z"  # past; monthly chain clamps in short months
    vh.create_note(
        client,
        headers,
        fake_ai,
        f"Monthly pending {vh.uid()}",
        vh.make_memory(
            title="Monthly note",
            tasks=[
                vh.make_task(
                    "Pay rent monthly",
                    due_utc=due,
                    date_precision="time",
                    recurrence="monthly",
                )
            ],
        ),
    )
    expected_next = vh.reference_next_occurrence(due, "monthly")
    body = _device_reminders(client)
    assert body["count"] == 1
    _assert_next_due(body["nextDueUtc"], expected_next, "monthly chain")


# ---------------------------------------------------------------------------
# Device acknowledgement
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rule", RULES)
def test_device_ack_recurring_creates_next_occurrence(client, fake_ai, rule):
    headers = _headers(client)
    due = "2026-01-31T03:30:00Z" if rule == "monthly" else vh.past_due_iso(3)
    _, note_id, task = _create_single_task(
        client,
        fake_ai,
        title="Ack recurring",
        due_utc=due,
        date_precision="time",
        original_time="every time",
        confidence=72,
        type="reminder",
        recurrence=rule,
    )
    old_id = task["id"]

    # Before ack: pending exposes the old occurrence; nextDue is the next occurrence.
    before = _device_reminders(client)
    assert before["count"] == 1
    assert before["reminders"][0]["id"] == old_id
    expected_next = vh.reference_next_occurrence(due, rule)
    _assert_next_due(before["nextDueUtc"], expected_next, "before recurring ack")

    # Ack: response shape unchanged.
    resp = client.post(f"/api/reminders/{old_id}/delivered", headers=vh.device_headers())
    assert resp.status_code == 200, f"ack: {resp.status_code} {resp.text[:300]}"
    assert resp.json() == {"ok": True, "id": old_id}, "device ack response shape must stay unchanged"

    # Old occurrence: done + device_notified_at; Telegram channel untouched.
    old_row = _db_task(old_id)
    assert old_row["status"] == "done"
    assert old_row["device_notified_at"] is not None
    assert old_row["notified_at"] is None, "device ack must not mark the Telegram channel"
    assert old_row["recurrence"] == rule

    # New occurrence created with copied fields and no notifications.
    all_rows = vh.db_rows("SELECT * FROM tasks WHERE note_id = %s ORDER BY id", (note_id,))
    assert len(all_rows) == 2, f"expected old done + new open, got {len(all_rows)}"
    new_row = next(r for r in all_rows if r["id"] != old_id)
    assert new_row["status"] == "open"
    assert new_row["due_utc"] is not None
    assert vh.parse_dt(vh.iso_z(new_row["due_utc"])) == vh.parse_dt(expected_next), (
        f"next occurrence mismatch: expected {expected_next}, got {new_row['due_utc']}"
    )
    assert new_row["recurrence"] == rule
    assert new_row["title"] == "Ack recurring"
    assert new_row["type"] == "reminder"
    assert new_row["confidence"] == 72
    assert new_row["original_time"] == "every time"
    assert new_row["date_precision"] == "time"
    assert new_row["notified_at"] is None
    assert new_row["device_notified_at"] is None

    # Open/done API views agree.
    open_tasks = client.get("/api/tasks", params={"status": "open"}, headers=headers).json()["tasks"]
    done_tasks = client.get("/api/tasks", params={"status": "done"}, headers=headers).json()["tasks"]
    assert [t["id"] for t in open_tasks] == [new_row["id"]]
    assert [t["id"] for t in done_tasks] == [old_id]
    assert open_tasks[0]["recurrence"] == rule
    vh.assert_task_shape(open_tasks[0], with_note=True)

    # After ack: nothing pending; nextDueUtc is the new future occurrence.
    after = _device_reminders(client)
    assert after["count"] == 0, f"new occurrence is in the future; pending should be empty: {after!r}"
    _assert_next_due(after["nextDueUtc"], expected_next, "after recurring ack")

    # Second ack of the old occurrence -> 404 (no longer pending); no extra task.
    again = client.post(f"/api/reminders/{old_id}/delivered", headers=vh.device_headers())
    assert again.status_code == 404, f"repeat ack should be 404, got {again.status_code}"
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE note_id = %s", (note_id,)) == 2


def test_device_ack_non_recurring_unchanged(client, fake_ai):
    _, note_id, task = _create_single_task(
        client,
        fake_ai,
        title="Ack one-off",
        due_utc=vh.past_due_iso(3),
        date_precision="time",
        type="todo",
    )
    task_id = task["id"]
    before = _device_reminders(client)
    assert before["count"] == 1
    assert before["reminders"][0]["id"] == task_id
    assert before["nextDueUtc"] is None, "no future tasks -> nextDueUtc None"

    resp = client.post(f"/api/reminders/{task_id}/delivered", headers=vh.device_headers())
    assert resp.status_code == 200, resp.text[:300]
    assert resp.json() == {"ok": True, "id": task_id}

    row = _db_task(task_id)
    assert row["status"] == "open", "non-recurring ack keeps the task open (unchanged)"
    assert row["device_notified_at"] is not None
    assert row["notified_at"] is None
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE note_id = %s", (note_id,)) == 1

    after = _device_reminders(client)
    assert after["count"] == 0
    assert after["nextDueUtc"] is None
    assert client.post(f"/api/reminders/{task_id}/delivered", headers=vh.device_headers()).status_code == 404


# ---------------------------------------------------------------------------
# Telegram scheduler
# ---------------------------------------------------------------------------


def _install_telegram(monkeypatch, sent: list, *, result=True, raises: Exception | None = None):
    """Configure Telegram env + patch _send_telegram; block real HTTP."""
    from app import scheduler as sched

    async def fake_send(text: str) -> bool:
        sent.append(text)
        if raises is not None:
            raise raises
        return result

    monkeypatch.setattr(sched, "_send_telegram", fake_send)

    class NoHTTP:
        def __init__(self, *args, **kwargs):
            raise AssertionError("scheduler attempted a real HTTP call in a test")

    monkeypatch.setattr(httpx, "AsyncClient", NoHTTP)
    if hasattr(sched, "AsyncClient"):
        monkeypatch.setattr(sched, "AsyncClient", NoHTTP)
    return sched


def test_telegram_scheduler_recurring_advances_and_adds_repeat_line(
    client, fake_ai, monkeypatch, set_env
):
    headers = _headers(client)
    set_env(TELEGRAM_BOT_TOKEN="verify-telegram-token", TELEGRAM_CHAT_ID="123456789")

    recurring_due = vh.past_due_iso(3, minute=15)
    oneoff_due = vh.past_due_iso(2, minute=20)
    _, note_id, recurring = _create_single_task(
        client,
        fake_ai,
        title="Daily standup",
        due_utc=recurring_due,
        date_precision="time",
        original_time="every day at 9",
        confidence=65,
        type="reminder",
        recurrence="daily",
    )
    # Second task in its own note: non-recurring due.
    _headers(client)  # (headers already captured)
    vh.create_note(
        client,
        headers,
        fake_ai,
        f"One-off telegram {vh.uid()}",
        vh.make_memory(
            title="One-off note",
            summary="One-off summary",
            tasks=[
                vh.make_task(
                    "One-off reminder",
                    due_utc=oneoff_due,
                    date_precision="time",
                    original_time="in two hours",
                    type="todo",
                )
            ],
        ),
    )

    sent: list[str] = []
    sched = _install_telegram(monkeypatch, sent)

    asyncio.run(sched.dispatch_due())
    assert len(sent) == 2, f"expected 2 Telegram messages, got {len(sent)}: {sent!r}"
    recurring_msg = next(m for m in sent if "Daily standup" in m)
    oneoff_msg = next(m for m in sent if "One-off reminder" in m)

    # Recurring message gets its own repeat line; non-recurring does not.
    assert "\n🔁 Repeats daily" in recurring_msg or "🔁 Repeats daily" in recurring_msg, (
        f"recurring Telegram message missing repeat line: {recurring_msg!r}"
    )
    assert "Repeats" not in oneoff_msg and "🔁" not in oneoff_msg, (
        f"non-recurring message should not mention recurrence: {oneoff_msg!r}"
    )

    # Recurring: old done + notified_at; next occurrence created open.
    expected_next = vh.reference_next_occurrence(recurring_due, "daily")
    old_row = _db_task(recurring["id"])
    assert old_row["status"] == "done"
    assert old_row["notified_at"] is not None, "Telegram-sent recurring occurrence should set notified_at"
    assert old_row["device_notified_at"] is None, "Telegram send must not mark the device channel"
    rows = vh.db_rows("SELECT * FROM tasks WHERE note_id = %s ORDER BY id", (note_id,))
    assert len(rows) == 2
    new_row = next(r for r in rows if r["id"] != recurring["id"])
    assert new_row["status"] == "open"
    assert new_row["recurrence"] == "daily"
    assert new_row["title"] == "Daily standup"
    assert new_row["type"] == "reminder"
    assert new_row["confidence"] == 65
    assert new_row["original_time"] == "every day at 9"
    assert new_row["notified_at"] is None
    assert new_row["device_notified_at"] is None
    assert vh.parse_dt(vh.iso_z(new_row["due_utc"])) == vh.parse_dt(expected_next), (
        f"next occurrence mismatch: expected {expected_next}, got {new_row['due_utc']}"
    )

    # Non-recurring: stays open, notified_at set, no new task.
    oneoff = vh.db_row(
        "SELECT * FROM tasks WHERE title = 'One-off reminder' AND note_id != %s", (note_id,)
    )
    assert oneoff["status"] == "open", "non-recurring Telegram delivery keeps the task open"
    assert oneoff["notified_at"] is not None
    assert oneoff["device_notified_at"] is None

    # Second tick: nothing further is sent; no more occurrences created.
    asyncio.run(sched.dispatch_due())
    assert len(sent) == 2, f"second dispatch should be idle, sent {len(sent)} messages"
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE note_id = %s", (note_id,)) == 2
    assert vh.db_scalar("SELECT count(*) FROM tasks") == 3

    # Device channel remains independent: the one-off is still pending for the ESP32
    # (notified_at is Telegram-only), the recurring old occurrence is done.
    pending = _device_reminders(client)
    assert [r["title"] for r in pending["reminders"]] == ["One-off reminder"], (
        f"device channel should still show the un-acked one-off: {pending['reminders']!r}"
    )
    _assert_next_due(pending["nextDueUtc"], expected_next, "device nextDue after Telegram advance")


def test_telegram_scheduler_non_recurring_unchanged(client, fake_ai, monkeypatch, set_env):
    headers = _headers(client)
    set_env(TELEGRAM_BOT_TOKEN="verify-telegram-token", TELEGRAM_CHAT_ID="123456789")
    _, note_id, task = _create_single_task(
        client,
        fake_ai,
        title="One-off due",
        due_utc=vh.past_due_iso(2),
        date_precision="time",
        type="todo",
    )
    sent: list[str] = []
    sched = _install_telegram(monkeypatch, sent)

    asyncio.run(sched.dispatch_due())
    assert len(sent) == 1
    assert "One-off due" in sent[0]
    assert "Repeats" not in sent[0]
    row = _db_task(task["id"])
    assert row["status"] == "open"
    assert row["notified_at"] is not None
    assert row["device_notified_at"] is None
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE note_id = %s", (note_id,)) == 1

    asyncio.run(sched.dispatch_due())
    assert len(sent) == 1, "notified non-recurring task must not be sent twice"


@pytest.mark.parametrize("rule", ["daily", "monthly"])
def test_telegram_scheduler_delivery_failure_changes_nothing(client, fake_ai, monkeypatch, set_env, rule):
    headers = _headers(client)
    set_env(TELEGRAM_BOT_TOKEN="verify-telegram-token", TELEGRAM_CHAT_ID="123456789")
    due = "2026-01-31T03:30:00Z" if rule == "monthly" else vh.past_due_iso(2)
    _, note_id, task = _create_single_task(
        client,
        fake_ai,
        title="Failing delivery",
        due_utc=due,
        date_precision="time",
        recurrence=rule,
    )
    sent: list[str] = []
    sched = _install_telegram(monkeypatch, sent, result=False)

    asyncio.run(sched.dispatch_due())
    assert len(sent) == 1, "delivery should have been attempted once"
    assert "Repeats " + rule in sent[0]
    row = _db_task(task["id"])
    assert row["status"] == "open", "failed delivery must not mark the occurrence done"
    assert row["notified_at"] is None, "failed delivery must not set notified_at"
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE note_id = %s", (note_id,)) == 1, (
        "failed delivery must not create a next occurrence"
    )


def test_telegram_scheduler_exception_changes_nothing(client, fake_ai, monkeypatch, set_env):
    headers = _headers(client)
    set_env(TELEGRAM_BOT_TOKEN="verify-telegram-token", TELEGRAM_CHAT_ID="123456789")
    _, note_id, task = _create_single_task(
        client,
        fake_ai,
        title="Exception delivery",
        due_utc=vh.past_due_iso(2),
        date_precision="time",
        recurrence="weekly",
    )
    sent: list[str] = []
    sched = _install_telegram(monkeypatch, sent, raises=RuntimeError("telegram down"))

    with pytest.raises(RuntimeError):
        asyncio.run(sched.dispatch_due())
    row = _db_task(task["id"])
    assert row["status"] == "open"
    assert row["notified_at"] is None
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE note_id = %s", (note_id,)) == 1


def test_dispatch_due_without_telegram_noop_for_recurring(client, fake_ai, monkeypatch, caplog):
    """No Telegram configured: recurring due tasks are untouched (no advance, no send)."""
    import logging

    headers = _headers(client)
    _, note_id, task = _create_single_task(
        client,
        fake_ai,
        title="No-telegram recurring",
        due_utc=vh.past_due_iso(3),
        date_precision="time",
        recurrence="daily",
    )

    from app import scheduler as sched

    sent: list = []

    async def boom(*args, **kwargs):
        sent.append((args, kwargs))
        raise AssertionError("Telegram called while unconfigured")

    monkeypatch.setattr(sched, "_send_telegram", boom)

    class NoHTTP:
        def __init__(self, *args, **kwargs):
            raise AssertionError("scheduler attempted HTTP while Telegram is unconfigured")

    monkeypatch.setattr(httpx, "AsyncClient", NoHTTP)
    if hasattr(sched, "AsyncClient"):
        monkeypatch.setattr(sched, "AsyncClient", NoHTTP)

    caplog.set_level(logging.INFO, logger="app.scheduler")
    for _ in range(2):
        asyncio.run(sched.dispatch_due())

    assert sent == []
    row = _db_task(task["id"])
    assert row["status"] == "open"
    assert row["notified_at"] is None
    assert row["device_notified_at"] is None
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE note_id = %s", (note_id,)) == 1, (
        "no-Telegram dispatch must not create the next occurrence"
    )
    logs = [r.getMessage() for r in caplog.records if r.name.startswith("app.scheduler")]
    assert not any("No-telegram recurring" in msg for msg in logs), (
        f"no-Telegram dispatch still logs due tasks: {logs!r}"
    )

    # Device channel still sees the due recurring reminder and its next wake time.
    pending = _device_reminders(client)
    assert pending["count"] == 1
    assert pending["reminders"][0]["id"] == task["id"]
    expected_next = vh.reference_next_occurrence(vh.iso_z(_db_task(task["id"])["due_utc"]), "daily")
    _assert_next_due(pending["nextDueUtc"], expected_next, "no-telegram pending recurring")
