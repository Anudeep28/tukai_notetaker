"""Server-provided timezone/offset in device payloads.

The device keeps RTC/NTP/wake/health in UTC and only uses the server's offset
for local display. These additive fields let it follow the server's TIMEZONE
without a firmware rebuild; older firmware ignores them.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import verify_helpers as vh


def _expected_offset(timezone_name: str) -> int:
    offset = datetime.now(ZoneInfo(timezone_name)).utcoffset()
    return int(round((offset.total_seconds() if offset else 0) / 60))


def test_pending_exposes_server_timezone_and_offset(client, set_env):
    for tz in ("Asia/Kolkata", "Asia/Kathmandu", "America/New_York"):
        set_env(TIMEZONE=tz)
        r = client.get("/api/reminders/pending", headers=vh.device_headers())
        assert r.status_code == 200, r.text[:300]
        body = r.json()
        assert body["timezone"] == tz
        assert body["utcOffsetMinutes"] == _expected_offset(tz), (tz, body)

    # A fractional, non-IST zone proves the payload is computed, not hardcoded.
    set_env(TIMEZONE="Asia/Kathmandu")
    assert client.get("/api/reminders/pending", headers=vh.device_headers()).json()[
        "utcOffsetMinutes"
    ] == 345


def test_health_post_response_exposes_server_timezone_and_offset(client, set_env):
    set_env(TIMEZONE="Asia/Kolkata")
    r = client.post(
        "/api/device/health", json={"firmware": "v2"}, headers=vh.device_headers()
    )
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert set(body) == {"ok", "id", "timezone", "utcOffsetMinutes"}
    assert body["ok"] is True
    assert body["timezone"] == "Asia/Kolkata"
    assert body["utcOffsetMinutes"] == 330
