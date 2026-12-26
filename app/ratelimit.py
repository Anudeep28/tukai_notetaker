"""Tiny in-memory per-IP login rate limiter.

This is a single-user self-hosted app, so a process-local limiter is enough.
Put a reverse proxy in front for internet-facing deployments and note that all
requests arriving through that proxy share the proxy's IP.  (If you need
per-client limiting behind a trusted proxy, configure the proxy to pass the
real client address and run uvicorn with --proxy-headers.)
"""
from __future__ import annotations

import asyncio
import math
import time
from collections import deque

from .config import get_settings


class LoginRateLimiter:
    """Sliding-window failed-login limiter keyed by client IP."""

    def __init__(self) -> None:
        self._failures: dict[str, deque[float]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    @staticmethod
    def _prune(failures: deque[float], now: float, window: int) -> None:
        cutoff = now - window
        while failures and failures[0] <= cutoff:
            failures.popleft()

    async def retry_after(self, key: str) -> int:
        """Seconds until another attempt is allowed, or 0 if allowed now."""
        s = get_settings()
        now = time.monotonic()
        async with self._lock(key):
            failures = self._failures.get(key)
            if not failures:
                return 0
            self._prune(failures, now, s.login_window_seconds)
            if not failures:
                self._failures.pop(key, None)
                return 0
            if len(failures) < s.login_max_attempts:
                return 0
            wait = s.login_window_seconds - (now - failures[0])
            return max(1, int(math.ceil(wait)))

    async def record_failure(self, key: str) -> None:
        s = get_settings()
        now = time.monotonic()
        async with self._lock(key):
            failures = self._failures.get(key)
            if failures is None:
                failures = deque()
                self._failures[key] = failures
            self._prune(failures, now, s.login_window_seconds)
            failures.append(now)

    async def reset(self, key: str) -> None:
        async with self._lock(key):
            self._failures.pop(key, None)

    def reset_all(self) -> None:
        """Clear every counter (used by tests and after a config change)."""
        self._failures.clear()


class RequestRateLimiter:
    """Sliding-window limiter that counts every request (cost guard).

    Endpoints that hit paid upstreams (STT, LLM, TTS, embeddings) get a
    per-source request budget so a leaked token or a buggy client loop cannot
    burn quota unboundedly. Keyed by caller IP (or "device" for the single
    device token), single-process is enough for this app.
    """

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def retry_after(self, key: str) -> int:
        """Record one request; seconds until the next is allowed, else 0."""
        s = get_settings()
        limit = s.paid_calls_per_minute
        if limit <= 0:
            return 0
        now = time.monotonic()
        async with self._lock(key):
            hits = self._hits.get(key)
            if hits is None:
                hits = deque()
                self._hits[key] = hits
            cutoff = now - 60
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= limit:
                return max(1, int(math.ceil(60 - (now - hits[0]))))
            hits.append(now)
            return 0

    def reset_all(self) -> None:
        self._hits.clear()


login_limiter = LoginRateLimiter()
paid_limiter = RequestRateLimiter()


def reset_paid_rate_limit() -> None:
    """Test hook: drop all paid-call buckets between tests."""
    paid_limiter.reset_all()
