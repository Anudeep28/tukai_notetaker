"""Recurring task date arithmetic.

Recurrences are computed in the user's local wall-clock timezone (so a 9am
daily reminder stays at 9am across DST changes) and always return UTC-aware
datetimes. Monthly recurrences clamp to the last day of a shorter month.
"""
from __future__ import annotations

import calendar
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

RECURRENCES = ("daily", "weekdays", "weekly", "monthly")
RECURRENCE_LABELS = {
    "daily": "daily",
    "weekdays": "weekdays",
    "weekly": "weekly",
    "monthly": "monthly",
}
_MAX_STEPS = 20000


def normalise_recurrence(value: object) -> str:
    """Coerce a model-supplied recurrence to an allowed value ('' = none)."""
    text = str(value or "").strip().lower()
    if text in ("", "none", "no", "never", "false"):
        return ""
    return text if text in RECURRENCES else ""


def _add_month(local_dt: datetime) -> datetime:
    year = local_dt.year + (1 if local_dt.month == 12 else 0)
    month = 1 if local_dt.month == 12 else local_dt.month + 1
    last_day = calendar.monthrange(year, month)[1]
    return local_dt.replace(year=year, month=month, day=min(local_dt.day, last_day))


def _step(local_dt: datetime, recurrence: str) -> datetime:
    if recurrence == "daily":
        return local_dt + timedelta(days=1)
    if recurrence == "weekly":
        return local_dt + timedelta(days=7)
    if recurrence == "weekdays":
        candidate = local_dt + timedelta(days=1)
        while candidate.weekday() >= 5:  # Saturday=5, Sunday=6
            candidate += timedelta(days=1)
        return candidate
    if recurrence == "monthly":
        return _add_month(local_dt)
    raise ValueError(f"unsupported recurrence: {recurrence!r}")


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def first_occurrence(
    recurrence: str,
    *,
    after: datetime | None = None,
    timezone_name: str = "Asia/Kolkata",
    hour: int = 9,
) -> datetime | None:
    """Fallback first occurrence for a recurring task spoken without a date.

    Starts from today at `hour` local time and advances one recurrence step:
    daily → tomorrow, weekdays → next weekday, weekly → +7 days, monthly → next
    month (clamped). Returns None for an unknown recurrence.
    """
    rec = normalise_recurrence(recurrence)
    if not rec:
        return None
    cutoff = _aware_utc(after) if after is not None else datetime.now(timezone.utc)
    tz = ZoneInfo(timezone_name)
    local_now = cutoff.astimezone(tz)
    base = local_now.replace(hour=hour, minute=0, second=0, microsecond=0)
    return _step(base, rec).astimezone(timezone.utc)


def next_occurrence(
    due_utc: datetime | None,
    recurrence: str,
    *,
    after: datetime | None = None,
    timezone_name: str = "Asia/Kolkata",
) -> datetime | None:
    """Return the first occurrence strictly after `after` (default: now UTC).

    Returns None when recurrence is empty/unknown or `due_utc` is missing.
    """
    rec = normalise_recurrence(recurrence)
    if not rec or due_utc is None:
        return None
    cutoff = _aware_utc(after) if after is not None else datetime.now(timezone.utc)
    tz = ZoneInfo(timezone_name)
    local = _aware_utc(due_utc).astimezone(tz)
    for _ in range(_MAX_STEPS):
        local = _step(local, rec)
        candidate_utc = local.astimezone(timezone.utc)
        if candidate_utc > cutoff:
            return candidate_utc
    return None
