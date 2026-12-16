"""Scheduler behaviour tests.

Contract (Scheduler section):
  * If Telegram is not configured, due-task dispatch does nothing (no repeated
    log spam, no marking notified, no Telegram call); the device reminder
    channel is unaffected.
  * Scheduler can be disabled with SCHEDULER_ENABLED=false; app.main only
    imports/starts it when SCHEDULER_ENABLED=true.
  * `from app.scheduler import dispatch_due` works without APScheduler installed
    (APScheduler is production-only and may be absent from the verification
    environment; the suite installs a minimal fake when it is missing).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import httpx
import pytest

import verify_helpers as vh

DUE_PAST = "2020-01-01T00:00:00Z"
DUE_FUTURE = "2039-12-31T23:59:59Z"


def _using_fake_apscheduler() -> bool:
    import apscheduler

    return bool(getattr(apscheduler, "__verify_fake__", False))


def _headers(client):
    return vh.web_headers(client)


def test_dispatch_due_without_telegram_does_nothing_but_device_channel_works(
    client, fake_ai, monkeypatch, caplog
):
    headers = _headers(client)
    text = f"Due reminder capture {vh.uid()}"
    vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title="Reminder note",
            summary="Reminder summary",
            tasks=[
                vh.make_task(
                    "Call the dentist reminder",
                    due_utc=DUE_PAST,
                    date_precision="time",
                    original_time="yesterday",
                    type="reminder",
                ),
                vh.make_task(
                    "Future task", due_utc=DUE_FUTURE, date_precision="time", type="todo"
                ),
            ],
        ),
    )
    tasks = client.get("/api/tasks?status=open", headers=headers).json()["tasks"]
    due = next(t for t in tasks if t["title"] == "Call the dentist reminder")
    future = next(t for t in tasks if t["title"] == "Future task")
    assert vh.db_scalar("SELECT notified_at FROM tasks WHERE id = %s", (due["id"],)) is None
    assert (
        vh.db_scalar("SELECT device_notified_at FROM tasks WHERE id = %s", (due["id"],))
        is None
    )

    from app import scheduler as sched

    # Telegram must not be called at all while unconfigured.
    telegram_calls: list = []

    async def boom(*args, **kwargs):
        telegram_calls.append((args, kwargs))
        raise AssertionError("Telegram was called while unconfigured")

    monkeypatch.setattr(sched, "_send_telegram", boom)

    class NoHTTP:
        def __init__(self, *args, **kwargs):
            raise AssertionError(
                "scheduler attempted an outbound HTTP request while Telegram is unconfigured"
            )

    monkeypatch.setattr(httpx, "AsyncClient", NoHTTP)
    for attr in ("AsyncClient",):
        if hasattr(sched, attr):
            monkeypatch.setattr(sched, attr, NoHTTP)

    caplog.set_level(logging.INFO, logger="app.scheduler")
    # Run several ticks: nothing should change and nothing should be logged per task.
    for _ in range(3):
        asyncio.run(sched.dispatch_due())

    assert telegram_calls == [], "dispatch_due called Telegram even though it is unconfigured"
    scheduler_logs = [
        r.getMessage() for r in caplog.records if r.name.startswith("app.scheduler")
    ]
    assert not any(due["title"] in msg for msg in scheduler_logs), (
        f"dispatch_due logs due tasks on every tick (log spam): {scheduler_logs!r}"
    )

    # No task is marked (Telegram or device), status unchanged, note count unchanged.
    assert vh.db_scalar("SELECT status FROM tasks WHERE id = %s", (due["id"],)) == "open"
    assert vh.db_scalar("SELECT notified_at FROM tasks WHERE id = %s", (due["id"],)) is None, (
        "due task was marked notified without any Telegram delivery"
    )
    assert (
        vh.db_scalar("SELECT device_notified_at FROM tasks WHERE id = %s", (due["id"],))
        is None
    )
    assert vh.db_scalar("SELECT notified_at FROM tasks WHERE id = %s", (future["id"],)) is None
    assert vh.db_scalar("SELECT count(*) FROM notes") == 1

    # Device reminder channel is independent and still sees the due task.
    pending = client.get("/api/reminders/pending", headers=vh.device_headers())
    assert pending.status_code == 200, pending.text[:300]
    pbody = pending.json()
    assert pbody["count"] == 1, f"device channel should still see the due task: {pbody!r}"
    reminder = pbody["reminders"][0]
    assert reminder["id"] == due["id"]
    assert reminder["title"] == "Call the dentist reminder"
    assert reminder["say"] == "Reminder: Call the dentist reminder"
    # dueUtc is a Zulu ISO-8601 instant in the device reminder payload.
    assert reminder["dueUtc"].endswith("Z"), (
        f"device reminder dueUtc should be Zulu-formatted, got {reminder['dueUtc']!r}"
    )
    assert datetime.fromisoformat(reminder["dueUtc"].replace("Z", "+00:00")) == datetime(
        2020, 1, 1, 0, 0, tzinfo=timezone.utc
    ), f"dueUtc instant mismatch: {reminder['dueUtc']!r}"
    assert reminder["datePrecision"] == "time"
    # The future task is the next device wake time, also Zulu-formatted.
    assert pbody["nextDueUtc"] and pbody["nextDueUtc"].endswith("Z"), (
        f"nextDueUtc should be Zulu-formatted: {pbody['nextDueUtc']!r}"
    )

    # Device ack sets only device_notified_at; device channel empties; notified_at stays NULL.
    ack = client.post(f"/api/reminders/{due['id']}/delivered", headers=vh.device_headers())
    assert ack.status_code == 200, ack.text[:300]
    assert ack.json() == {"ok": True, "id": due["id"]}
    assert (
        vh.db_scalar("SELECT device_notified_at FROM tasks WHERE id = %s", (due["id"],))
        is not None
    )
    assert vh.db_scalar("SELECT notified_at FROM tasks WHERE id = %s", (due["id"],)) is None
    after = client.get("/api/reminders/pending", headers=vh.device_headers()).json()
    assert after["count"] == 0

    # Another dispatch tick after the device ack still does nothing.
    asyncio.run(sched.dispatch_due())
    assert vh.db_scalar("SELECT notified_at FROM tasks WHERE id = %s", (due["id"],)) is None


def test_scheduler_disabled_does_not_start(client):
    """SCHEDULER_ENABLED=false (baseline env): lifespan must not construct/start APScheduler."""
    if not _using_fake_apscheduler():
        pytest.skip("local env has real APScheduler; fake-instance inspection unavailable")
    assert vh.FakeAsyncIOScheduler.instances == [], (
        "scheduler was constructed/started although SCHEDULER_ENABLED=false"
    )


def test_scheduler_enabled_starts_scheduler(client_factory, set_env):
    if not _using_fake_apscheduler():
        pytest.skip("local env has real APScheduler; fake-instance inspection unavailable")
    set_env(SCHEDULER_ENABLED="true")
    client = client_factory()
    assert client.get("/healthz").status_code == 200

    from app.scheduler import dispatch_due

    instances = vh.FakeAsyncIOScheduler.instances
    assert len(instances) == 1, (
        f"scheduler should start exactly once when SCHEDULER_ENABLED=true; got {len(instances)}"
    )
    inst = instances[0]
    assert inst.started is True, "scheduler was created but not started"
    assert len(inst.jobs) == 1, f"expected one due-dispatch job; jobs={inst.jobs!r}"
    func, trigger, kwargs = inst.jobs[0]
    assert func is dispatch_due, f"scheduled job should be dispatch_due, got {func!r}"
    assert trigger == "interval", f"expected interval trigger, got {trigger!r}"
    assert kwargs.get("id") == "due_dispatch"


def test_app_starts_without_apscheduler_when_scheduler_disabled():
    """Fresh subprocess with NO fake/real APScheduler: app must still boot."""
    code = r'''
import json
try:
    from starlette.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        r = c.get("/healthz")
        print("RESULT=" + json.dumps({"started": True, "health": r.status_code}))
except Exception as e:
    print("RESULT=" + json.dumps({"started": False, "error": type(e).__name__, "msg": str(e)[:400]}))
'''
    proc = vh.run_subprocess(
        code,
        env_overrides={"SCHEDULER_ENABLED": "false"},
        fake_apscheduler=False,
    )
    result = vh.subprocess_result(proc)
    assert result["started"] is True and result["health"] == 200, (
        f"app must import/start with SCHEDULER_ENABLED=false and no APScheduler installed: {result}"
    )


def test_scheduler_module_imports_without_apscheduler():
    """`from app.scheduler import dispatch_due` must work with APScheduler absent."""
    code = r'''
import json
try:
    from app.scheduler import dispatch_due
    print("RESULT=" + json.dumps({"ok": True, "callable": callable(dispatch_due)}))
except Exception as e:
    print("RESULT=" + json.dumps({"ok": False, "error": type(e).__name__, "msg": str(e)[:400]}))
'''
    proc = vh.run_subprocess(code, fake_apscheduler=False)
    result = vh.subprocess_result(proc)
    assert result.get("ok") is True and result.get("callable") is True, (
        f"app.scheduler must import without APScheduler (lazy import): {result}"
    )
