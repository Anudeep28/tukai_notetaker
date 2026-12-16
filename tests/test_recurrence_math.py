"""Sprint 2 unit tests: recurrence math + all-day default-hour normalization.

Covers tmp/sprint2-contract.md:
  * next-occurrence math: daily / weekdays / weekly / monthly, month-end
    clamping, DST-safe local wall clock (ZoneInfo), strictly-after-now
  * `first_occurrence` fallback for a recurring task spoken without a date
  * `normalise_recurrence` coercion
  * `ai._normalise`: datePrecision=day -> local calendar date at
    DEFAULT_REMINDER_HOUR (UTC Zulu); timed tasks unchanged; recurrence
    without due -> first occurrence at default hour; invalid recurrence -> ""
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import verify_helpers as vh
from app import ai
from app.recurrence import (
    RECURRENCES,
    first_occurrence,
    next_occurrence,
    normalise_recurrence,
)

IST = "Asia/Kolkata"
NY = "America/New_York"


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _z(dt: datetime | None) -> str:
    assert dt is not None, "expected a datetime, got None"
    return vh.iso_z(dt)


# ---------------------------------------------------------------------------
# normalise_recurrence
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("daily", "daily"),
        ("weekdays", "weekdays"),
        ("weekly", "weekly"),
        ("monthly", "monthly"),
        (" Daily ", "daily"),
        ("WEEKLY", "weekly"),
        ("", ""),
        ("none", ""),
        ("None", ""),
        ("no", ""),
        ("never", ""),
        ("false", ""),
        ("yearly", ""),
        ("hourly", ""),
        (None, ""),
        (123, ""),
    ],
)
def test_normalise_recurrence(raw, expected):
    assert normalise_recurrence(raw) == expected


def test_recurrences_constant():
    assert tuple(RECURRENCES) == ("daily", "weekdays", "weekly", "monthly")


# ---------------------------------------------------------------------------
# next_occurrence: basic rules (Asia/Kolkata = UTC+05:30, no DST)
# ---------------------------------------------------------------------------

# 09:00 IST == 03:30 UTC.
DUE_0900_IST = "2026-01-15T03:30:00Z"  # Thu 15 Jan 2026, 09:00 IST


def test_next_daily_advances_one_local_day_same_wall_clock():
    # After is 10:00 IST on the due day -> next is tomorrow 09:00 IST.
    nxt = next_occurrence(
        _utc(DUE_0900_IST), "daily", after=_utc("2026-01-15T04:30:00Z"), timezone_name=IST
    )
    assert _z(nxt) == "2026-01-16T03:30:00Z"


def test_next_daily_from_long_past_due_lands_strictly_after_now():
    # Due in 2020; "now" 2026-01-15 09:30 IST -> next is 2026-01-16 09:00 IST.
    nxt = next_occurrence(
        _utc("2020-01-01T03:30:00Z"),
        "daily",
        after=_utc("2026-01-15T04:00:00Z"),
        timezone_name=IST,
    )
    assert _z(nxt) == "2026-01-16T03:30:00Z"


def test_next_occurrence_is_strictly_after_after():
    # Candidate == after must be skipped (strictly after).
    # daily due 2026-01-14 09:00 IST; after = 2026-01-15 09:00 IST (a candidate).
    nxt = next_occurrence(
        _utc("2026-01-14T03:30:00Z"),
        "daily",
        after=_utc("2026-01-15T03:30:00Z"),
        timezone_name=IST,
    )
    assert _z(nxt) == "2026-01-16T03:30:00Z"


def test_next_weekly_adds_seven_local_days():
    nxt = next_occurrence(
        _utc(DUE_0900_IST), "weekly", after=_utc("2026-01-15T04:30:00Z"), timezone_name=IST
    )
    assert _z(nxt) == "2026-01-22T03:30:00Z"


def test_next_weekdays_skips_weekend():
    # Thursday -> Friday
    nxt = next_occurrence(
        _utc(DUE_0900_IST), "weekdays", after=_utc("2026-01-15T04:30:00Z"), timezone_name=IST
    )
    assert _z(nxt) == "2026-01-16T03:30:00Z"

    # Friday 2026-01-16 -> Monday 2026-01-19
    nxt = next_occurrence(
        _utc("2026-01-16T03:30:00Z"),
        "weekdays",
        after=_utc("2026-01-16T04:30:00Z"),
        timezone_name=IST,
    )
    assert _z(nxt) == "2026-01-19T03:30:00Z"

    # Saturday 2026-01-17 -> Monday 2026-01-19
    nxt = next_occurrence(
        _utc("2026-01-17T03:30:00Z"),
        "weekdays",
        after=_utc("2026-01-17T04:30:00Z"),
        timezone_name=IST,
    )
    assert _z(nxt) == "2026-01-19T03:30:00Z"


def test_next_monthly_clamps_to_month_end():
    # Jan 31 09:00 IST -> Feb 28 09:00 IST (2026 is not a leap year)
    nxt = next_occurrence(
        _utc("2026-01-31T03:30:00Z"), "monthly", after=_utc("2026-01-31T04:30:00Z"), timezone_name=IST
    )
    assert _z(nxt) == "2026-02-28T03:30:00Z"

    # Mar 31 -> Apr 30
    nxt = next_occurrence(
        _utc("2026-03-31T03:30:00Z"), "monthly", after=_utc("2026-03-31T04:30:00Z"), timezone_name=IST
    )
    assert _z(nxt) == "2026-04-30T03:30:00Z"

    # Dec 31 -> Jan 31 next year
    nxt = next_occurrence(
        _utc("2026-12-31T03:30:00Z"), "monthly", after=_utc("2026-12-31T04:30:00Z"), timezone_name=IST
    )
    assert _z(nxt) == "2027-01-31T03:30:00Z"

    # Iterative (per current occurrence): Feb 28 -> Mar 28.
    nxt = next_occurrence(
        _utc("2026-02-28T03:30:00Z"), "monthly", after=_utc("2026-02-28T04:30:00Z"), timezone_name=IST
    )
    assert _z(nxt) == "2026-03-28T03:30:00Z"


def test_next_monthly_clamps_to_leap_day():
    # Jan 31 2028 -> Feb 29 2028 (leap year)
    nxt = next_occurrence(
        _utc("2028-01-31T03:30:00Z"), "monthly", after=_utc("2028-01-31T04:30:00Z"), timezone_name=IST
    )
    assert _z(nxt) == "2028-02-29T03:30:00Z"


# ---------------------------------------------------------------------------
# DST-safe local wall clock (America/New_York)
# ---------------------------------------------------------------------------

# 2026 US DST: starts Sun 8 Mar 2026 (EST->EDT), ends Sun 1 Nov 2026 (EDT->EST).
# 09:00 local is 14:00Z in EST (UTC-5) and 13:00Z in EDT (UTC-4).


def test_next_daily_preserves_local_wall_clock_across_spring_forward():
    # Sat 2026-03-07 09:00 EST (14:00Z) -> Sun 2026-03-08 09:00 EDT (13:00Z).
    nxt = next_occurrence(
        _utc("2026-03-07T14:00:00Z"),
        "daily",
        after=_utc("2026-03-07T15:00:00Z"),
        timezone_name=NY,
    )
    assert _z(nxt) == "2026-03-08T13:00:00Z", (
        "9am local should stay 9am local across the DST jump (13:00Z, not 14:00Z)"
    )


def test_next_daily_preserves_local_wall_clock_across_fall_back():
    # Sat 2026-10-31 09:00 EDT (13:00Z) -> Sun 2026-11-01 09:00 EST (14:00Z).
    nxt = next_occurrence(
        _utc("2026-10-31T13:00:00Z"),
        "daily",
        after=_utc("2026-10-31T14:00:00Z"),
        timezone_name=NY,
    )
    assert _z(nxt) == "2026-11-01T14:00:00Z", (
        "9am local should stay 9am local across the fall-back jump (14:00Z, not 13:00Z)"
    )


def test_next_weekly_preserves_local_wall_clock_across_dst():
    # Sat 2026-03-07 09:00 EST -> Sat 2026-03-14 09:00 EDT.
    nxt = next_occurrence(
        _utc("2026-03-07T14:00:00Z"),
        "weekly",
        after=_utc("2026-03-07T15:00:00Z"),
        timezone_name=NY,
    )
    assert _z(nxt) == "2026-03-14T13:00:00Z"


def test_next_occurrence_uses_supplied_timezone():
    # 2026-01-30T20:00Z is 2026-01-31 01:30 IST but 2026-01-30 15:00 EST.
    # Monthly advances the *local* calendar month and clamps:
    #   IST: Jan 31 -> Feb 28 01:30 IST = 2026-02-27T20:00Z
    #   NY:  Jan 30 -> Feb 28 15:00 EST = 2026-02-28T20:00Z
    due = _utc("2026-01-30T20:00:00Z")
    after = _utc("2026-01-31T00:00:00Z")
    nxt_ist = next_occurrence(due, "monthly", after=after, timezone_name=IST)
    assert _z(nxt_ist) == "2026-02-27T20:00:00Z"
    nxt_ny = next_occurrence(due, "monthly", after=after, timezone_name=NY)
    assert _z(nxt_ny) == "2026-02-28T20:00:00Z"


def test_next_occurrence_invalid_inputs_return_none():
    due = _utc(DUE_0900_IST)
    assert next_occurrence(due, "", after=_utc("2026-01-15T04:30:00Z")) is None
    assert next_occurrence(due, "yearly", after=_utc("2026-01-15T04:30:00Z")) is None
    assert next_occurrence(None, "daily", after=_utc("2026-01-15T04:30:00Z")) is None


def test_next_occurrence_default_after_is_now():
    # A due in the far past with no explicit `after` must land in the future.
    nxt = next_occurrence(
        datetime(2020, 1, 1, 3, 30, tzinfo=timezone.utc), "daily", timezone_name=IST
    )
    assert nxt is not None
    assert nxt > datetime.now(timezone.utc), "result must be strictly after now"
    local = nxt.astimezone(timezone.utc)  # instant check only
    assert local.tzinfo is not None


# ---------------------------------------------------------------------------
# first_occurrence: recurring task with no resolved date
# ---------------------------------------------------------------------------


def test_first_occurrence_after_hour_advances_one_step():
    # 2026-01-15 09:30 IST (Thu): today's 09:00 slot has passed.
    after = _utc("2026-01-15T04:00:00Z")
    assert _z(first_occurrence("daily", after=after, timezone_name=IST, hour=9)) == "2026-01-16T03:30:00Z"
    assert _z(first_occurrence("weekly", after=after, timezone_name=IST, hour=9)) == "2026-01-22T03:30:00Z"
    # Thursday after 09:00 -> next weekday is Friday.
    assert _z(first_occurrence("weekdays", after=after, timezone_name=IST, hour=9)) == "2026-01-16T03:30:00Z"
    # Jan 15 + 1 month = Feb 15 (no clamp needed).
    assert _z(first_occurrence("monthly", after=after, timezone_name=IST, hour=9)) == "2026-02-15T03:30:00Z"


def test_first_occurrence_month_end_clamps():
    # 2026-01-31 09:30 IST: today's slot passed -> +1 month clamped to Feb 28.
    after = _utc("2026-01-31T04:00:00Z")
    assert _z(first_occurrence("monthly", after=after, timezone_name=IST, hour=9)) == "2026-02-28T03:30:00Z"


def test_first_occurrence_weekday_skips_weekend():
    # Friday 2026-01-16 09:30 IST -> Monday 2026-01-19 09:00 IST.
    after = _utc("2026-01-16T04:00:00Z")
    assert _z(first_occurrence("weekdays", after=after, timezone_name=IST, hour=9)) == "2026-01-19T03:30:00Z"
    # Saturday 2026-01-17 09:30 IST -> Monday 2026-01-19.
    after_sat = _utc("2026-01-17T04:00:00Z")
    assert _z(first_occurrence("weekdays", after=after_sat, timezone_name=IST, hour=9)) == "2026-01-19T03:30:00Z"


def test_first_occurrence_always_advances_one_step():
    """Contract: daily -> next day, weekly -> +7, even if today's hour is still ahead."""
    # 2026-01-15 07:30 IST, hour=9: base is today 09:00 IST, then one step.
    after = _utc("2026-01-15T02:00:00Z")
    # daily -> tomorrow 09:00 IST
    assert _z(first_occurrence("daily", after=after, timezone_name=IST, hour=9)) == "2026-01-16T03:30:00Z"
    # weekly -> +7 local days at 09:00 IST
    assert _z(first_occurrence("weekly", after=after, timezone_name=IST, hour=9)) == "2026-01-22T03:30:00Z"
    # weekdays: Thu -> Fri 09:00 IST
    assert _z(first_occurrence("weekdays", after=after, timezone_name=IST, hour=9)) == "2026-01-16T03:30:00Z"
    # monthly: Jan 15 -> Feb 15 09:00 IST
    assert _z(first_occurrence("monthly", after=after, timezone_name=IST, hour=9)) == "2026-02-15T03:30:00Z"
    # hour=7: base today 07:00 IST (01:30Z), then +7 days -> 2026-01-22 07:00 IST.
    assert _z(first_occurrence("weekly", after=after, timezone_name=IST, hour=7)) == "2026-01-22T01:30:00Z"


def test_first_occurrence_honours_hour_and_timezone():
    # 09:30 IST on 2026-01-15; NY local is 2026-01-14 23:00 EST (after 22:00Z).
    after = _utc("2026-01-15T04:00:00Z")
    # NY: today 09:00 (Jan 14) already passed; hour=7 passed too -> next day 07:00 EST = 12:00Z.
    assert _z(first_occurrence("daily", after=after, timezone_name=NY, hour=7)) == "2026-01-15T12:00:00Z"


def test_first_occurrence_invalid_recurrence_returns_none():
    after = _utc("2026-01-15T04:00:00Z")
    assert first_occurrence("", after=after) is None
    assert first_occurrence("yearly", after=after) is None


def test_first_occurrence_dst_safe_local_wall_clock():
    # 2026-03-07 10:00 EST (15:00Z), hour=9 in New York. Base today 09:00 EST
    # already passed -> daily step to 2026-03-08 09:00 local, which is EDT
    # (UTC-4) => 13:00Z, not 14:00Z.
    after = _utc("2026-03-07T15:00:00Z")
    nxt = first_occurrence("daily", after=after, timezone_name=NY, hour=9)
    assert _z(nxt) == "2026-03-08T13:00:00Z", (
        "first_occurrence must keep local wall-clock time across the DST jump"
    )
    # Fall back: 2026-10-31 10:00 EDT (14:00Z), hour=9 -> base 09:00 EDT passed ->
    # 2026-11-01 09:00 EST (UTC-5) = 14:00Z.
    after_fall = _utc("2026-10-31T14:00:00Z")
    nxt = first_occurrence("daily", after=after_fall, timezone_name=NY, hour=9)
    assert _z(nxt) == "2026-11-01T14:00:00Z"


# ---------------------------------------------------------------------------
# ai._normalise: default all-day hour, timed tasks, recurrence fallback
# ---------------------------------------------------------------------------


def _norm(task: dict, *, tz: str = IST, hour: int = 9, now: str | None = None) -> dict:
    mem = {"title": "Task memo", "summary": "Memo", "kind": "task", "tasks": [task]}
    out = ai._normalise(
        mem,
        "Voice memo transcript",
        tz=tz,
        default_hour=hour,
        now_utc=_utc(now) if now else None,
    )
    return out["tasks"][0]


def test_normalise_day_precision_moves_to_default_local_hour_ist():
    # dueUtc is UTC midnight = 05:30 IST on Jan 15 -> 09:00 IST = 03:30Z.
    t = _norm(
        {
            "title": "Pay rent",
            "dueUtc": "2030-01-15T00:00:00Z",
            "datePrecision": "day",
            "originalTimeText": "on the 15th",
        }
    )
    assert t["dueUtc"] == "2030-01-15T03:30:00Z", (
        f"date-only task should fire at 09:00 IST (03:30Z), got {t['dueUtc']!r}"
    )
    assert t["recurrence"] == ""
    assert t["datePrecision"] == "day"


def test_normalise_day_precision_uses_local_calendar_date():
    # 2030-01-15T20:00Z is 2030-01-16 01:30 IST -> local date Jan 16 -> 09:00 IST Jan 16 = 03:30Z.
    t = _norm(
        {"title": "Call bank", "dueUtc": "2030-01-15T20:00:00Z", "datePrecision": "day"}
    )
    assert t["dueUtc"] == "2030-01-16T03:30:00Z", (
        "day precision should use the local calendar date, not the UTC date"
    )


def test_normalise_day_precision_respects_default_hour_and_timezone():
    task = {"title": "Standup", "dueUtc": "2030-01-15T00:00:00Z", "datePrecision": "day"}

    # Hour 7 in IST -> 07:00 IST = 01:30Z on Jan 15.
    assert _norm(task, hour=7)["dueUtc"] == "2030-01-15T01:30:00Z"

    # Hour 0 in IST: local Jan 15 00:00 IST = 2030-01-14T18:30:00Z.
    assert _norm(task, hour=0)["dueUtc"] == "2030-01-14T18:30:00Z"

    # New York: 2030-01-15T00:00Z = Jan 14 19:00 EST -> local date Jan 14.
    # hour 9 -> 09:00 EST = 14:00Z on Jan 14.
    assert _norm(task, tz=NY, hour=9)["dueUtc"] == "2030-01-14T14:00:00Z"
    # hour 7 -> 07:00 EST = 12:00Z on Jan 14.
    assert _norm(task, tz=NY, hour=7)["dueUtc"] == "2030-01-14T12:00:00Z"


def test_normalise_timed_task_keeps_resolved_time():
    t = _norm(
        {
            "title": "Dentist",
            "dueUtc": "2030-01-15T10:00:00Z",
            "datePrecision": "time",
            "originalTimeText": "tomorrow at 10am UTC",
            "recurrence": "weekly",
        }
    )
    assert t["dueUtc"] == "2030-01-15T10:00:00Z", "timed tasks must keep their resolved time"
    assert t["datePrecision"] == "time"
    assert t["recurrence"] == "weekly"


def test_normalise_recurrence_without_due_gets_first_occurrence_at_default_hour():
    # now = 2026-01-15 09:30 IST (Thu); today's 09:00 slot has passed.
    now = "2026-01-15T04:00:00Z"
    base = {"datePrecision": "day", "originalTimeText": "every day"}

    daily = _norm({**base, "title": "Daily", "recurrence": "daily"}, now=now)
    assert daily["dueUtc"] == "2026-01-16T03:30:00Z"
    assert daily["datePrecision"] == "day"
    assert daily["recurrence"] == "daily"

    weekdays = _norm({**base, "title": "Weekdays", "recurrence": "weekdays"}, now=now)
    assert weekdays["dueUtc"] == "2026-01-16T03:30:00Z"  # Thu -> Fri
    assert weekdays["recurrence"] == "weekdays"

    weekly = _norm({**base, "title": "Weekly", "recurrence": "weekly"}, now=now)
    assert weekly["dueUtc"] == "2026-01-22T03:30:00Z"  # +7 local days
    assert weekly["recurrence"] == "weekly"

    monthly = _norm({**base, "title": "Monthly", "recurrence": "monthly"}, now=now)
    assert monthly["dueUtc"] == "2026-02-15T03:30:00Z"  # +1 month
    assert monthly["recurrence"] == "monthly"


def test_normalise_recurrence_without_due_honours_default_hour_and_timezone():
    now = "2026-01-15T04:00:00Z"  # 09:30 IST / 23:00 EST Jan 14
    daily = _norm(
        {"title": "Daily", "recurrence": "daily", "datePrecision": "day"},
        tz=NY,
        hour=7,
        now=now,
    )
    # NY local now = 2026-01-14 23:00 EST; today 07:00 passed -> next day 07:00 EST = 12:00Z.
    assert daily["dueUtc"] == "2026-01-15T12:00:00Z"
    assert daily["recurrence"] == "daily"


def test_normalise_recurrence_without_due_and_without_precision():
    # datePrecision omitted -> fallback fills a due and marks it day precision.
    t = _norm(
        {"title": "Every day", "recurrence": "daily", "dueUtc": ""},
        now="2026-01-15T04:00:00Z",
    )
    assert t["dueUtc"] == "2026-01-16T03:30:00Z"
    assert t["datePrecision"] == "day"
    assert t["recurrence"] == "daily"


def test_normalise_invalid_or_empty_recurrence_becomes_empty():
    for raw in ("yearly", "hourly", "sometimes", "", "none", None):
        t = _norm(
            {
                "title": "Task",
                "dueUtc": "2030-01-15T10:00:00Z",
                "datePrecision": "time",
                "recurrence": raw,
            }
        )
        assert t["recurrence"] == "", f"recurrence={raw!r} should normalise to '', got {t['recurrence']!r}"


def test_normalise_recurrence_with_invalid_due_falls_back_to_first_occurrence():
    # Recurrence with a garbage/empty due and no date -> fallback occurrence.
    t = _norm(
        {
            "title": "Daily standup",
            "dueUtc": "not-a-date",
            "datePrecision": "day",
            "recurrence": "daily",
        },
        now="2026-01-15T04:00:00Z",
    )
    assert t["dueUtc"] == "2026-01-16T03:30:00Z"
    assert t["recurrence"] == "daily"


def test_normalise_confidence_clamped_and_recurrence_present_on_every_task():
    mem = {
        "title": "Memo",
        "summary": "Memo",
        "kind": "task",
        "tasks": [
            {"title": "Low", "confidence": -20, "datePrecision": "none"},
            {"title": "High", "confidence": 250, "datePrecision": "none"},
            {"title": "Normal", "confidence": 70, "datePrecision": "none"},
        ],
    }
    out = ai._normalise(mem, "transcript", tz=IST, default_hour=9, now_utc=_utc("2026-01-15T04:00:00Z"))
    by_title = {t["title"]: t for t in out["tasks"]}
    assert by_title["Low"]["confidence"] == 0
    assert by_title["High"]["confidence"] == 100
    assert by_title["Normal"]["confidence"] == 70
    for task in out["tasks"]:
        assert "recurrence" in task, f"normalised task missing recurrence: {task!r}"
        assert task["recurrence"] == ""


# ---------------------------------------------------------------------------
# Classification prompt mentions the default reminder hour
# ---------------------------------------------------------------------------


def test_classify_prompt_includes_default_reminder_hour(set_env, monkeypatch):
    """`classify` user prompt tells the model the configured default hour."""
    from app import ai as ai_mod

    captured: dict = {}

    class _FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": '{"title":"T","summary":"S","kind":"thought","tasks":[]}'
                        }
                    }
                ]
            }

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, **kwargs):
            captured["url"] = url
            captured["json"] = kwargs.get("json") or {}
            return _FakeResponse()

    set_env(DEEPSEEK_API_KEY="verify-deepseek-key", DEFAULT_REMINDER_HOUR="7")
    monkeypatch.setattr(ai_mod.httpx, "AsyncClient", _FakeClient)
    result = __import__("asyncio").run(
        ai_mod.classify("remind me tomorrow", "2026-01-15T04:00:00Z", "Asia/Kolkata")
    )
    assert result["title"] == "T"
    messages = captured["json"]["messages"]
    user_msg = next(m["content"] for m in messages if m["role"] == "user")
    assert "Default reminder hour (local): 07:00" in user_msg, (
        f"classification user prompt should mention default hour; got:\n{user_msg}"
    )
    system_msg = next(m["content"] for m in messages if m["role"] == "system")
    assert "recurrence" in system_msg
    assert "default reminder hour" in system_msg.lower()
