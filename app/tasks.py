"""Task lifecycle helpers shared by web, device and Telegram paths."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from . import db
from .config import get_settings
from .recurrence import next_occurrence


def next_due_for_pending(
    db_next: datetime | None, pending_rows: list[dict[str, Any]], timezone_name: str
) -> datetime | None:
    """Earliest future due time, including the next occurrence of recurring
    reminders that are currently pending (so the device's RTC wake timer is set
    even though the old occurrence is still awaiting acknowledgement)."""
    next_due = db_next
    for row in pending_rows:
        if not row.get("recurrence") or row.get("due_utc") is None:
            continue
        candidate = next_occurrence(
            row["due_utc"], row["recurrence"], timezone_name=timezone_name
        )
        if candidate is not None and (next_due is None or candidate < next_due):
            next_due = candidate
    return next_due


def next_due_and_task(
    db_next_row: dict[str, Any] | None,
    pending_rows: list[dict[str, Any]],
    timezone_name: str,
) -> tuple[datetime | None, int | None, str]:
    """Earliest future due time plus the id/title of the task behind it.

    The device caches nextTitle/nextId so a due wake can draw the reminder
    locally before any network call. A pending recurring reminder's next
    occurrence is the target here when it is earlier than the DB's earliest
    future task (same rule as next_due_for_pending).
    """
    next_due: datetime | None = db_next_row["due_utc"] if db_next_row else None
    next_id: int | None = int(db_next_row["id"]) if db_next_row else None
    next_title = str(db_next_row.get("title") or "") if db_next_row else ""
    for row in pending_rows:
        if not row.get("recurrence") or row.get("due_utc") is None:
            continue
        candidate = next_occurrence(
            row["due_utc"], row["recurrence"], timezone_name=timezone_name
        )
        if candidate is not None and (next_due is None or candidate < next_due):
            next_due = candidate
            next_id = int(row["id"])
            next_title = str(row.get("title") or "")
    return next_due, next_id, next_title


async def mark_done(task_id: int) -> dict[str, Any] | None:
    """Mark a task done; for recurring tasks create the next open occurrence.

    Returns {"task": old, "nextTask": new|None} or None for an unknown task.
    Marking an already-done task is a no-op (nextTask None, no new row).
    """
    task = await db.get_task(task_id)
    if task is None:
        return None
    if task["status"] == "done":
        return {"task": task, "nextTask": None}
    next_due = None
    if task.get("recurrence") and task.get("due_utc") is not None:
        next_due = next_occurrence(
            task["due_utc"],
            task["recurrence"],
            timezone_name=get_settings().timezone,
        )
    result = await db.complete_occurrence(task_id, next_due=next_due)
    if result is None:
        current = await db.get_task(task_id)
        return {"task": current, "nextTask": None} if current is not None else None
    old = await db.get_task(task_id)
    new = await db.get_task(result["new_id"]) if result.get("new_id") else None
    return {"task": old, "nextTask": new}


async def ack_device(task_id: int) -> bool:
    """Device acknowledged a reminder. Non-recurring keeps the old behavior
    (set device_notified_at); recurring advances to the next occurrence."""
    task = await db.get_task(task_id)
    if task is None or task["status"] != "open" or task.get("device_notified_at") is not None:
        return False
    if task.get("recurrence") and task.get("due_utc") is not None:
        next_due = next_occurrence(
            task["due_utc"],
            task["recurrence"],
            timezone_name=get_settings().timezone,
        )
        if next_due is not None:
            result = await db.complete_occurrence(
                task_id, next_due=next_due, device_ack=True
            )
            return result is not None
    return await db.mark_device_notified(task_id)


async def notify_telegram(task_id: int) -> bool:
    """Record a successful Telegram delivery; recurring tasks advance."""
    task = await db.get_task(task_id)
    if task is None or task["status"] != "open":
        return False
    if task.get("recurrence") and task.get("due_utc") is not None:
        next_due = next_occurrence(
            task["due_utc"],
            task["recurrence"],
            timezone_name=get_settings().timezone,
        )
        if next_due is not None:
            result = await db.complete_occurrence(
                task_id, next_due=next_due, telegram_sent=True
            )
            return result is not None
    await db.mark_notified(task_id)
    return True
