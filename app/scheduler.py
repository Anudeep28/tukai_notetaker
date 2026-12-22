"""Reminder dispatcher: polls due tasks and pushes them to Telegram.

APScheduler is imported lazily inside `start_scheduler` so `dispatch_due` can be
unit-tested (and imported by tooling) without the scheduler dependency.
"""
from __future__ import annotations

import logging
from zoneinfo import ZoneInfo

import httpx

from . import db, tasks as task_service
from .config import get_settings

log = logging.getLogger(__name__)


async def _send_telegram(text: str) -> bool:
    s = get_settings()
    if not s.telegram_bot_token or not s.telegram_chat_id:
        return False
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(
            f"https://api.telegram.org/bot{s.telegram_bot_token}/sendMessage",
            json={"chat_id": s.telegram_chat_id, "text": text, "parse_mode": "HTML"},
        )
    if r.status_code >= 300:
        log.error("telegram %s: %s", r.status_code, r.text[:300])
        return False
    return True


async def dispatch_due() -> None:
    s = get_settings()
    # No Telegram configured means this channel is disabled, not a failed
    # delivery. Returning early avoids selecting/logging the same due tasks on
    # every 60s tick and avoids marking them notified without sending anything.
    # (The device reminder channel is independent and unaffected.)
    if not s.telegram_bot_token or not s.telegram_chat_id:
        return
    tz = ZoneInfo(s.timezone)
    try:
        rows = await db.due_tasks()
    except Exception:
        log.exception("due_tasks failed")
        return

    for t in rows:
        due = t["due_utc"]
        local = due.astimezone(tz)
        emoji = {"reminder": "⏰", "event": "📅", "todo": "✅"}.get(t["type"], "✅")
        when = local.strftime("%a %d %b, %I:%M %p")
        if t["date_precision"] == "day":
            when = local.strftime("%a %d %b")
        recurrence = t.get("recurrence") or ""
        msg = (
            f"{emoji} <b>{_esc(t['title'])}</b>\n"
            f"🕒 {when}\n"
            f"<i>{_esc(t.get('note_summary') or '')}</i>"
        )
        if recurrence:
            msg += f"\n🔁 Repeats {recurrence}"
        if await _send_telegram(msg):
            # For recurring tasks this also records the old occurrence as done
            # and creates the next open occurrence.
            await task_service.notify_telegram(t["id"])
            log.info("[reminder] sent task #%s recurrence=%s", t["id"], recurrence or "none")
        else:
            log.warning("[reminder] delivery failed for #%s", t["id"])

    await _warn_unacked_device(s)


async def _warn_unacked_device(s) -> None:
    """Follow up when a due reminder still has no device acknowledgement.

    The ESP32 pulls reminders on wake; if it is asleep, offline or its wake
    timer missed, Telegram already told the user but the device never acked.
    Sends ONE short follow-up per due time ("device hasn't picked it up").
    """
    try:
        rows = await db.unacked_device_reminders(s.device_unacked_after_seconds)
    except Exception:
        log.exception("unacked_device_reminders failed")
        return
    if not rows:
        return
    tz = ZoneInfo(s.timezone)
    minutes = max(1, round(s.device_unacked_after_seconds / 60))
    for t in rows:
        due = t["due_utc"]
        when = due.astimezone(tz).strftime("%a %d %b, %I:%M %p")
        msg = (
            f"⚠️ <b>{_esc(t['title'])}</b> was due {when}, but the device "
            f"hasn't picked it up yet ({minutes} min, no ack). "
            "It may be asleep or offline."
        )
        if await _send_telegram(msg):
            await db.mark_device_unacked_warned(t["id"])
            log.info("[watchdog] warned device unacked task #%s", t["id"])
        else:
            log.warning("[watchdog] warning failed for #%s", t["id"])


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def start_scheduler():
    """Create and start the 60s dispatcher (imports APScheduler lazily)."""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    s = get_settings()
    sched = AsyncIOScheduler(timezone=s.timezone)
    sched.add_job(dispatch_due, "interval", minutes=1, id="due_dispatch", max_instances=1)
    sched.start()
    if s.telegram_bot_token and s.telegram_chat_id:
        log.info("scheduler started (due check every 60s)")
    else:
        log.info("scheduler started; Telegram not configured, due dispatch is idle")
    return sched
