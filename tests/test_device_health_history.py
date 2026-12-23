"""GET /api/device/health/history — the PWA's recent-wake table feed."""
from __future__ import annotations

import verify_helpers as vh


def _post_health(client, **overrides):
    payload = {
        "firmware": "v2.0.0-rc43",
        "batteryPct": 88,
        "rssi": -50,
        "wakeCause": "rtc_alarm",
        "wakeCauseCode": 3,
        "sleepWaitSec": 83,
        "sleepArm": "ESP_OK",
        "uptimeMs": 8500,
    }
    payload.update(overrides)
    return client.post(
        "/api/device/health", json=payload, headers=vh.device_headers()
    )


def test_health_history_is_web_gated_and_newest_first(client):
    assert client.get("/api/device/health/history").status_code == 401
    assert client.get(
        "/api/device/health/history", headers=vh.device_headers()
    ).status_code == 401

    assert _post_health(client, firmware="v2.0.0-rc43").status_code == 200
    assert _post_health(client, firmware="v2.0.0-rc44").status_code == 200

    r = client.get("/api/device/health/history", headers=vh.web_headers(client))
    assert r.status_code == 200, r.text[:300]
    items = r.json()["items"]
    assert [it["firmware"] for it in items] == ["v2.0.0-rc44", "v2.0.0-rc43"]
    assert items[0]["wake_cause"] == "rtc_alarm"
    assert items[0]["battery_pct"] == 88
    assert "raw" not in items[0]


def test_health_history_limit_param(client):
    for i in range(3):
        assert _post_health(client, firmware=f"v2.0.0-rc4{i}").status_code == 200
    headers = vh.web_headers(client)
    r = client.get("/api/device/health/history?limit=2", headers=headers)
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 2
    assert items[0]["firmware"] == "v2.0.0-rc42"
    # limit is clamped, not rejected
    assert client.get("/api/device/health/history?limit=0", headers=headers).json()["items"]
    assert len(client.get("/api/device/health/history?limit=9999", headers=headers).json()["items"]) == 3


def test_health_history_orders_by_received_time_not_just_id(client):
    first = _post_health(client, firmware="first")
    second = _post_health(client, firmware="second")
    assert first.status_code == 200 and second.status_code == 200

    # A slow transaction that started earlier can insert later (larger id but
    # older received_utc); "newest first" should follow received_utc.
    vh.db_exec(
        "UPDATE device_health SET received_utc = now() + interval '1 minute' "
        "WHERE id = %s",
        (first.json()["id"],),
    )
    items = client.get(
        "/api/device/health/history", headers=vh.web_headers(client)
    ).json()["items"]
    assert [it["id"] for it in items[:2]] == [
        first.json()["id"],
        second.json()["id"],
    ]
