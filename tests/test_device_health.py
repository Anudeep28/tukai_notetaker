"""Device health telemetry + unacked-reminder watchdog tests.

Covers:
  * POST /api/device/health is DEVICE_TOKEN-gated, lenient (unknown/missing
    fields never rejected), stores one row per wake
  * GET /api/device/health is web-token-gated and returns the latest snapshot
  * watchdog: ONE Telegram follow-up when a due reminder was notified and still
    has no device ack after DEVICE_UNACKED_AFTER_SECONDS; no repeat; ignored
    before the grace period, when acknowledged, or without Telegram
  * snooze / due change re-arms the watchdog
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import verify_helpers as vh


def _headers(client):
    return vh.web_headers(client)


def _health_payload(**overrides):
    payload = {
        "firmware": "v2.0.0-rc43",
        "batteryPct": 87,
        "rssi": -55,
        "wakeCause": "timer",
        "wakeCauseCode": 4,
        "nextReminderEpoch": 1797972374,          # 2026-12-22T20:46:14Z
        "sleepNextReminderEpoch": 1797972374,
        "sleepWaitSec": 98,
        "sleepArm": "ESP_OK",
        "freeHeap": 123456,
        "uptimeMs": 8500,
    }
    payload.update(overrides)
    return payload


def _post_health(client, payload=None, headers=None):
    return client.post(
        "/api/device/health",
        json=_health_payload() if payload is None else payload,
        headers=vh.device_headers() if headers is None else headers,
    )


def _create_reminder(client, fake_ai, *, title, due_iso):
    headers = _headers(client)
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        f"Watchdog capture {vh.uid()}",
        vh.make_memory(
            title="Watchdog note",
            summary="Watchdog note summary",
            tasks=[vh.make_task(title, due_utc=due_iso, date_precision="time", type="reminder")],
        ),
    )
    tasks = client.get("/api/tasks?status=open", headers=headers).json()["tasks"]
    return next(t for t in tasks if t["note_id"] == note_id and t["title"] == title)


def _install_telegram(monkeypatch, sent):
    """Configure Telegram env is done by the caller; patch _send_telegram + block HTTP."""
    from app import scheduler as sched

    async def fake_send(text: str) -> bool:
        sent.append(text)
        return True

    monkeypatch.setattr(sched, "_send_telegram", fake_send)

    class NoHTTP:
        def __init__(self, *args, **kwargs):
            raise AssertionError("scheduler attempted a real HTTP call in a test")

    monkeypatch.setattr(httpx, "AsyncClient", NoHTTP)
    return sched


# ---------------------------------------------------------------------------
# POST /api/device/health
# ---------------------------------------------------------------------------


def test_device_health_post_requires_device_token(client):
    body = _health_payload()
    assert client.post("/api/device/health", json=body).status_code == 401
    assert client.post(
        "/api/device/health", json=body, headers={"Authorization": "Bearer not-the-token"}
    ).status_code == 401
    # A web session token is not a device token.
    assert _post_health(client, headers=_headers(client)).status_code == 401
    assert vh.db_scalar("SELECT count(*) FROM device_health") == 0

    ok = _post_health(client)
    assert ok.status_code == 200, ok.text[:300]


def test_device_health_roundtrip_and_latest(client):
    resp = _post_health(client)
    assert resp.status_code == 200, resp.text[:300]
    data = resp.json()
    assert data["ok"] is True and isinstance(data["id"], int)

    row = vh.db_row("SELECT * FROM device_health WHERE id = %s", (data["id"],))
    assert row["firmware"] == "v2.0.0-rc43"
    assert row["battery_pct"] == 87
    assert row["rssi"] == -55
    assert row["wake_cause"] == "timer"
    assert row["wake_cause_code"] == 4
    assert vh.iso_z(row["next_reminder"]) == "2026-12-22T20:46:14Z"
    assert vh.iso_z(row["sleep_next_reminder"]) == "2026-12-22T20:46:14Z"
    assert row["sleep_wait_sec"] == 98
    assert row["sleep_arm"] == "ESP_OK"
    assert row["free_heap"] == 123456
    assert row["uptime_ms"] == 8500
    assert row["raw"]["batteryPct"] == 87

    # GET is web-gated.
    assert client.get("/api/device/health").status_code == 401
    assert client.get("/api/device/health", headers=vh.device_headers()).status_code == 401

    got = client.get("/api/device/health", headers=_headers(client))
    assert got.status_code == 200
    health = got.json()["health"]
    assert health["id"] == data["id"]
    assert health["firmware"] == "v2.0.0-rc43"
    assert health["battery_pct"] == 87
    assert health["rssi"] == -55
    assert health["wake_cause"] == "timer"
    assert health["sleep_arm"] == "ESP_OK"
    assert health["sleep_wait_sec"] == 98
    assert health["received_utc"]
    assert "raw" not in health

    # A newer wake replaces "latest".
    second = _post_health(client, _health_payload(batteryPct=84, wakeCause="button"))
    assert second.status_code == 200
    latest = client.get("/api/device/health", headers=_headers(client)).json()["health"]
    assert latest["id"] == second.json()["id"]
    assert latest["battery_pct"] == 84
    assert latest["wake_cause"] == "button"


def test_device_health_is_lenient(client):
    # Minimal payload: everything optional.
    resp = _post_health(client, {"firmware": "x"})
    assert resp.status_code == 200, resp.text[:300]
    row = vh.db_row("SELECT * FROM device_health WHERE id = %s", (resp.json()["id"],))
    assert row["firmware"] == "x"
    assert row["battery_pct"] is None and row["rssi"] is None
    assert row["sleep_wait_sec"] is None and row["sleep_arm"] == ""
    assert row["next_reminder"] is None

    # Garbage values are clamped/ignored, not 500/422.
    weird = {
        "firmware": 12345,
        "batteryPct": "not-a-number",
        "rssi": 9999,
        "wakeCause": None,
        "wakeCauseCode": "x",
        "nextReminderEpoch": 5,           # implausible epoch -> ignored
        "sleepNextReminderEpoch": "abc",
        "sleepWaitSec": -3,
        "sleepArm": None,
        "freeHeap": "nope",
        "uptimeMs": 1e9,
        "futureField": {"anything": True},
    }
    resp = _post_health(client, weird)
    assert resp.status_code == 200, resp.text[:300]
    row = vh.db_row("SELECT * FROM device_health WHERE id = %s", (resp.json()["id"],))
    assert row["firmware"] == "12345"
    assert row["battery_pct"] is None
    assert row["rssi"] is None            # out of range -> dropped
    assert row["wake_cause"] == ""
    assert row["wake_cause_code"] is None
    assert row["next_reminder"] is None
    assert row["sleep_wait_sec"] is None  # negative -> dropped
    assert row["sleep_arm"] == ""
    assert row["free_heap"] is None
    assert row["uptime_ms"] == 1_000_000_000
    assert row["raw"]["futureField"] == {"anything": True}

    # Non-object JSON / broken JSON -> 422.
    assert client.post(
        "/api/device/health", json=[1, 2, 3], headers=vh.device_headers()
    ).status_code == 422
    broken = client.post(
        "/api/device/health", content="{not json", headers=vh.device_headers()
    )
    assert broken.status_code == 422


# ---------------------------------------------------------------------------
# Unacked-reminder watchdog (scheduler)
# ---------------------------------------------------------------------------


def test_watchdog_warns_once_for_notified_unacked_reminder(
    client, fake_ai, monkeypatch, set_env
):
    set_env(TELEGRAM_BOT_TOKEN="verify-telegram-token", TELEGRAM_CHAT_ID="123456789")
    due = vh.iso_z(datetime.now(timezone.utc) - timedelta(minutes=10))
    task = _create_reminder(client, fake_ai, title="Unacked reminder", due_iso=due)

    sent: list[str] = []
    sched = _install_telegram(monkeypatch, sent)

    # First dispatch: the normal reminder. The watchdog's grace is measured
    # from notified_at too, so the follow-up does NOT fire on the same tick.
    asyncio.run(sched.dispatch_due())
    assert len(sent) == 1, f"expected the normal reminder only, got {sent!r}"
    assert "Unacked reminder" in sent[0] and "⏰" in sent[0]
    row = vh.db_row("SELECT * FROM tasks WHERE id = %s", (task["id"],))
    assert row["notified_at"] is not None
    assert row["device_notified_at"] is None
    assert row["device_unacked_warned_at"] is None

    # Once the notification is older than the grace period, ONE follow-up.
    vh.db_exec(
        "UPDATE tasks SET notified_at = now() - interval '10 minutes' WHERE id = %s",
        (task["id"],),
    )
    asyncio.run(sched.dispatch_due())
    assert len(sent) == 2, f"expected reminder + one watchdog follow-up, got {sent!r}"
    watchdog = sent[1]
    assert "Unacked reminder" in watchdog
    assert "picked it up" in watchdog
    row = vh.db_row("SELECT * FROM tasks WHERE id = %s", (task["id"],))
    assert row["device_unacked_warned_at"] is not None
    assert row["device_notified_at"] is None

    # No repeat on later ticks.
    asyncio.run(sched.dispatch_due())
    asyncio.run(sched.dispatch_due())
    assert len(sent) == 2, f"watchdog should fire once per due time: {sent!r}"

    # Device ack afterwards is still accepted and clears the pending channel.
    ack = client.post(f"/api/reminders/{task['id']}/delivered", headers=vh.device_headers())
    assert ack.status_code == 200
    asyncio.run(sched.dispatch_due())
    assert len(sent) == 2


def test_watchdog_skips_recent_and_acked(client, fake_ai, monkeypatch, set_env):
    set_env(TELEGRAM_BOT_TOKEN="verify-telegram-token", TELEGRAM_CHAT_ID="123456789")

    # Due 2 minutes ago but already notified 2 minutes ago -> inside grace.
    recent_due = vh.iso_z(datetime.now(timezone.utc) - timedelta(minutes=2))
    recent = _create_reminder(client, fake_ai, title="Recent reminder", due_iso=recent_due)
    sent: list[str] = []
    sched = _install_telegram(monkeypatch, sent)
    asyncio.run(sched.dispatch_due())
    assert any("Recent reminder" in m and "⏰" in m for m in sent)
    assert not any("picked it up" in m for m in sent)
    assert vh.db_scalar(
        "SELECT device_unacked_warned_at FROM tasks WHERE id = %s", (recent["id"],)
    ) is None

    # Old due + acknowledged by the device -> no watchdog warning.
    old_due = vh.iso_z(datetime.now(timezone.utc) - timedelta(minutes=10))
    acked = _create_reminder(client, fake_ai, title="Acked reminder", due_iso=old_due)
    ack = client.post(f"/api/reminders/{acked['id']}/delivered", headers=vh.device_headers())
    assert ack.status_code == 200
    vh.db_exec(
        "UPDATE tasks SET notified_at = now() - interval '10 minutes' WHERE id = %s",
        (acked["id"],),
    )
    sent.clear()
    asyncio.run(sched.dispatch_due())
    assert not any("picked it up" in m for m in sent), sent
    assert vh.db_scalar(
        "SELECT device_unacked_warned_at FROM tasks WHERE id = %s", (acked["id"],)
    ) is None


def test_watchdog_silent_without_telegram(client, fake_ai, monkeypatch):
    # TELEGRAM_* empty (baseline): dispatch is a no-op and nothing is marked.
    due = vh.iso_z(datetime.now(timezone.utc) - timedelta(minutes=10))
    task = _create_reminder(client, fake_ai, title="No telegram reminder", due_iso=due)
    sent: list[str] = []
    sched = _install_telegram(monkeypatch, sent)
    asyncio.run(sched.dispatch_due())
    assert sent == []
    row = vh.db_row("SELECT * FROM tasks WHERE id = %s", (task["id"],))
    assert row["notified_at"] is None
    assert row["device_unacked_warned_at"] is None


def test_snooze_and_due_change_rearm_the_watchdog(client, fake_ai, monkeypatch, set_env):
    set_env(TELEGRAM_BOT_TOKEN="verify-telegram-token", TELEGRAM_CHAT_ID="123456789")
    due = vh.iso_z(datetime.now(timezone.utc) - timedelta(minutes=10))
    task = _create_reminder(client, fake_ai, title="Re-armed reminder", due_iso=due)

    sent: list[str] = []
    sched = _install_telegram(monkeypatch, sent)
    asyncio.run(sched.dispatch_due())  # normal reminder
    vh.db_exec(
        "UPDATE tasks SET notified_at = now() - interval '10 minutes' WHERE id = %s",
        (task["id"],),
    )
    asyncio.run(sched.dispatch_due())  # watchdog warning
    assert vh.db_scalar(
        "SELECT device_unacked_warned_at FROM tasks WHERE id = %s", (task["id"],)
    ) is not None

    # Snoozing clears the sentinel (fresh delivery window).
    resp = client.post(
        f"/api/tasks/{task['id']}/snooze",
        json={"minutes": 30},
        headers=_headers(client),
    )
    assert resp.status_code == 200, resp.text[:300]
    assert vh.db_scalar(
        "SELECT device_unacked_warned_at FROM tasks WHERE id = %s", (task["id"],)
    ) is None

    # Re-due it in the past with an old notification: the watchdog fires again.
    vh.db_exec(
        "UPDATE tasks SET due_utc = now() - interval '10 minutes', "
        "notified_at = now() - interval '10 minutes' WHERE id = %s",
        (task["id"],),
    )
    sent.clear()
    asyncio.run(sched.dispatch_due())
    assert sum("picked it up" in m for m in sent) == 1, sent
    assert vh.db_scalar(
        "SELECT device_unacked_warned_at FROM tasks WHERE id = %s", (task["id"],)
    ) is not None

    # Changing dueUtc through the API clears the sentinel too.
    new_due = vh.future_due_iso(5)
    patch = client.patch(
        f"/api/tasks/{task['id']}",
        json={"dueUtc": new_due, "datePrecision": "time"},
        headers=_headers(client),
    )
    assert patch.status_code == 200, patch.text[:300]
    assert vh.db_scalar(
        "SELECT device_unacked_warned_at FROM tasks WHERE id = %s", (task["id"],)
    ) is None


# ---------------------------------------------------------------------------
# Regression: rescheduling must re-arm delivery, not just the watchdog
# ---------------------------------------------------------------------------


def test_reschedule_due_clears_channels_and_renotifies(
    client, fake_ai, monkeypatch, set_env
):
    set_env(TELEGRAM_BOT_TOKEN="verify-telegram-token", TELEGRAM_CHAT_ID="123456789")
    due = vh.iso_z(datetime.now(timezone.utc) - timedelta(minutes=10))
    task = _create_reminder(client, fake_ai, title="Reschedule target", due_iso=due)

    sent: list[str] = []
    sched = _install_telegram(monkeypatch, sent)
    asyncio.run(sched.dispatch_due())
    assert len(sent) == 1
    ack = client.post(
        f"/api/reminders/{task['id']}/delivered", headers=vh.device_headers()
    )
    assert ack.status_code == 200

    row = vh.db_row("SELECT * FROM tasks WHERE id = %s", (task["id"],))
    assert row["notified_at"] is not None
    assert row["device_notified_at"] is not None

    # Moving the due time to a different instant is a fresh delivery window:
    # both channels and the watchdog sentinel are cleared, so the new time is
    # actually delivered (not a watchdog-only follow-up, not silence).
    patch = client.patch(
        f"/api/tasks/{task['id']}",
        json={"dueUtc": vh.future_due_iso(5), "datePrecision": "time"},
        headers=_headers(client),
    )
    assert patch.status_code == 200, patch.text[:300]
    row = vh.db_row("SELECT * FROM tasks WHERE id = %s", (task["id"],))
    assert row["notified_at"] is None
    assert row["device_notified_at"] is None
    assert row["device_unacked_warned_at"] is None

    sent.clear()
    # Simulate time passing until the new due time arrives.
    vh.db_exec(
        "UPDATE tasks SET due_utc = now() - interval '10 minutes' WHERE id = %s",
        (task["id"],),
    )
    asyncio.run(sched.dispatch_due())
    assert len(sent) == 1, f"expected a fresh first reminder, got {sent!r}"
    assert "Reschedule target" in sent[0]
    assert "picked it up" not in sent[0]


def test_same_value_due_patch_does_not_duplicate_delivery(
    client, fake_ai, monkeypatch, set_env
):
    set_env(TELEGRAM_BOT_TOKEN="verify-telegram-token", TELEGRAM_CHAT_ID="123456789")
    due = vh.iso_z(datetime.now(timezone.utc) - timedelta(minutes=10))
    task = _create_reminder(client, fake_ai, title="Same due reminder", due_iso=due)

    sent: list[str] = []
    sched = _install_telegram(monkeypatch, sent)
    asyncio.run(sched.dispatch_due())  # first reminder
    vh.db_exec(
        "UPDATE tasks SET notified_at = now() - interval '10 minutes' WHERE id = %s",
        (task["id"],),
    )
    asyncio.run(sched.dispatch_due())  # one watchdog follow-up
    assert sum("picked it up" in m for m in sent) == 1

    before = vh.db_row("SELECT * FROM tasks WHERE id = %s", (task["id"],))
    patch = client.patch(
        f"/api/tasks/{task['id']}",
        json={"dueUtc": vh.iso_z(before["due_utc"]), "datePrecision": "time"},
        headers=_headers(client),
    )
    assert patch.status_code == 200, patch.text[:300]
    after = vh.db_row("SELECT * FROM tasks WHERE id = %s", (task["id"],))
    assert after["notified_at"] == before["notified_at"]
    assert after["device_notified_at"] == before["device_notified_at"]
    assert after["device_unacked_warned_at"] == before["device_unacked_warned_at"]

    sent.clear()
    asyncio.run(sched.dispatch_due())
    assert sent == [], f"same-value due PATCH duplicated delivery: {sent!r}"


# ---------------------------------------------------------------------------
# Health leniency edge cases
# ---------------------------------------------------------------------------


def test_device_health_extreme_values_are_ignored_not_500(client):
    headers = {**vh.device_headers(), "Content-Type": "application/json"}
    # JSON allows NaN/Infinity in Python's parser; oversized ints overflow the
    # DB columns. None of these may turn telemetry into a 500.
    raw = (
        '{"firmware": "edge", "batteryPct": 1e400, "freeHeap": 2147483648, '
        '"uptimeMs": 100000000000000000000, "wakeCauseCode": 1e400, '
        '"nextReminderEpoch": 1e400, "futureField": [NaN, Infinity]}'
    )
    resp = client.post("/api/device/health", content=raw, headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    row = vh.db_row("SELECT * FROM device_health WHERE id = %s", (resp.json()["id"],))
    assert row["firmware"] == "edge"
    assert row["battery_pct"] is None
    assert row["free_heap"] is None
    assert row["uptime_ms"] is None
    assert row["wake_cause_code"] is None
    assert row["next_reminder"] is None
    assert row["raw"]["futureField"] == [None, None]

    # A normal huge-but-valid value still stores.
    resp = client.post(
        "/api/device/health",
        json={"freeHeap": 2147483647, "uptimeMs": 9223372036854775807},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text[:300]
    row = vh.db_row("SELECT * FROM device_health WHERE id = %s", (resp.json()["id"],))
    assert row["free_heap"] == 2_147_483_647
    assert row["uptime_ms"] == 9_223_372_036_854_775_807


def test_device_health_deeply_nested_payload_never_500(client):
    deep = "[" * 500 + "1" + "]" * 500
    body = '{"firmware": ' + deep + ', "futureField": ' + deep + ', "batteryPct": 42}'
    headers = {**vh.device_headers(), "Content-Type": "application/json"}
    resp = client.post("/api/device/health", content=body, headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    row = vh.db_row("SELECT * FROM device_health WHERE id = %s", (resp.json()["id"],))
    assert row["battery_pct"] == 42
    assert row["firmware"] == ""
    assert isinstance(row["raw"], dict)  # raw may be dropped, never a 500

    got = client.get("/api/device/health", headers=_headers(client))
    assert got.status_code == 200
    assert "raw" not in got.json()["health"]


def test_device_health_nul_and_lone_surrogates_are_scrubbed(client):
    headers = {**vh.device_headers(), "Content-Type": "application/json"}
    body = (
        '{"firmware": "a\\u0000b", "wakeCause": "\\ud800", '
        '"futureField": "x\\u0000y", "batteryPct": 50}'
    )
    resp = client.post("/api/device/health", content=body, headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    row = vh.db_row("SELECT * FROM device_health WHERE id = %s", (resp.json()["id"],))
    assert row["battery_pct"] == 50
    assert row["firmware"] == "ab"
    assert row["wake_cause"] == "?"
    assert row["raw"]["futureField"] == "xy"
    assert row["raw"]["firmware"] == "ab"


def test_device_health_latest_is_null_before_first_wake_and_orders_by_received(client):
    assert client.get("/api/device/health", headers=_headers(client)).json() == {
        "health": None
    }

    first = _post_health(client, _health_payload(firmware="first"))
    second = _post_health(client, _health_payload(firmware="second"))
    assert first.status_code == 200 and second.status_code == 200
    assert client.get("/api/device/health", headers=_headers(client)).json()[
        "health"
    ]["id"] == second.json()["id"]

    # "Latest" is the newest received time, not merely the largest id (for
    # example, a slow transaction that started earlier can insert later).
    vh.db_exec(
        "UPDATE device_health SET received_utc = now() + interval '1 minute' "
        "WHERE id = %s",
        (first.json()["id"],),
    )
    latest = client.get("/api/device/health", headers=_headers(client)).json()["health"]
    assert latest["id"] == first.json()["id"]
    assert latest["firmware"] == "first"
