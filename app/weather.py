"""Ambient temperature for the device Home screen.

The Waveshare board has no thermometer, so the backend fills `tempC` in the
device health response from Open-Meteo (no API key, ~15 min cache). When
WEATHER_LATITUDE/LONGITUDE are unset, or the lookup fails, the field is
omitted and the firmware falls back to its die-temperature sensor.
"""
from __future__ import annotations

import logging
import time

import httpx

from .config import get_settings

log = logging.getLogger(__name__)

# (expires_at_monotonic, temp_c)
_cache: tuple[float, float] | None = None


async def current_temp_c() -> float | None:
    """Ambient °C for the configured coordinates, or None when
    unconfigured/unavailable. Result is cached for WEATHER_CACHE_SECONDS."""
    global _cache
    s = get_settings()
    if s.weather_latitude is None or s.weather_longitude is None:
        return None
    now = time.monotonic()
    if _cache is not None and _cache[0] > now:
        return _cache[1]
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": s.weather_latitude,
                    "longitude": s.weather_longitude,
                    "current": "temperature_2m",
                },
            )
            resp.raise_for_status()
            temp = float(resp.json()["current"]["temperature_2m"])
    except Exception as e:
        log.warning("[weather] lookup failed: %s", e)
        return None
    _cache = (now + max(60, s.weather_cache_seconds), temp)
    return temp
