"""Reminder dispatcher: polls due tasks and pushes them to Telegram."""
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from . import db
from .config import get_settings

log = logging.getLogger(__name__)


async def _send_telegram(text: str) -> bool:
    s = get_settings()
    if not s.telegram_bot_token or not s.telegram_chat_id:
        log.info("[reminder] %s", text.replace("\n", " | "))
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
    tz = ZoneInfo(s.timezone)
    try:
        tasks = await db.due_tasks()
    except Exception:
        log.exception("due_tasks failed")
        return

    for t in tasks:
        due = t["due_utc"]
        local = due.astimezone(tz)
        emoji = {"reminder": "⏰", "event": "📅", "todo": "✅"}.get(t["type"], "✅")
        when = local.strftime("%a %d %b, %I:%M %p")
        if t["date_precision"] == "day":
            when = local.strftime("%a %d %b")
        msg = (
            f"{emoji} <b>{_esc(t['title'])}</b>\n"
            f"🕒 {when}\n"
            f"<i>{_esc(t.get('note_summary') or '')}</i>"
        )
        if await _send_telegram(msg):
            await db.mark_notified(t["id"])
            log.info("[reminder] sent task #%s", t["id"])
        else:
            # don't mark notified if delivery failed and no logger fallback
            if get_settings().telegram_bot_token:
                log.warning("[reminder] delivery failed for #%s", t["id"])


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def start_scheduler() -> AsyncIOScheduler:
    sched = AsyncIOScheduler(timezone=get_settings().timezone)
    sched.add_job(dispatch_due, "interval", minutes=1, id="due_dispatch", max_instances=1)
    sched.start()
    log.info("scheduler started (due check every 60s)")
    return sched
