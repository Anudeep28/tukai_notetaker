"""Request-level idempotency.

Successful responses are cached in Postgres (`idempotency_keys`) so retries do
not duplicate notes or re-run paid STT/LLM calls.  Explicit `Idempotency-Key`
headers are honored for 24h; without a header, identical content is treated as
a retry for a short window (`DEDUPE_WINDOW_SECONDS`).  In-process keyed locks
plus a Postgres advisory lock serialize concurrent duplicates.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from contextlib import asynccontextmanager
from typing import Any, Awaitable, Callable

from fastapi import HTTPException, Request

from . import db
from .config import get_settings

log = logging.getLogger(__name__)

MAX_KEY_LENGTH = 200

# key -> [asyncio.Lock, number of waiters/holders]
_locks: dict[str, list[Any]] = {}


@asynccontextmanager
async def _key_lock(key: str):
    entry = _locks.get(key)
    if entry is None:
        entry = [asyncio.Lock(), 0]
        _locks[key] = entry
    entry[1] += 1
    try:
        async with entry[0]:
            yield
    finally:
        entry[1] -= 1
        if entry[1] <= 0:
            _locks.pop(key, None)


def audio_hash(audio: bytes) -> str:
    return hashlib.sha256(audio).hexdigest()


def text_hash(text: str) -> str:
    normalised = " ".join(text.lower().split())
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


def _explicit_key(request: Request, endpoint: str) -> tuple[str, int] | None:
    raw = request.headers.get("idempotency-key")
    if raw is None:
        return None
    raw = raw.strip()
    if not raw:
        return None
    if len(raw) > MAX_KEY_LENGTH:
        raise HTTPException(
            400,
            {"error": {"message": "Idempotency-Key is too long", "type": "request"}},
        )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"idem:{endpoint}:{digest}", get_settings().idempotency_ttl_seconds


def _content_key(endpoint: str, content_hash: str | None) -> tuple[str, int] | None:
    window = get_settings().dedupe_window_seconds
    if not content_hash or window <= 0:
        return None
    return f"auto:{endpoint}:{content_hash}", window


def resolve_key(
    request: Request, endpoint: str, content_hash: str | None
) -> tuple[str, int] | None:
    """Explicit header wins; otherwise fall back to short-window content dedupe."""
    explicit = _explicit_key(request, endpoint)
    if explicit is not None:
        return explicit
    return _content_key(endpoint, content_hash)


async def run(
    request: Request,
    endpoint: str,
    content_hash: str | None,
    fn: Callable[[], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Run `fn` once per idempotency key and return the cached response on replay."""
    resolved = resolve_key(request, endpoint, content_hash)
    if resolved is None:
        return await fn()
    key, ttl = resolved

    cached = await db.get_idempotency(key)
    if cached is not None:
        return cached

    async with _key_lock(key):
        cached = await db.get_idempotency(key)
        if cached is not None:
            return cached
        # Advisory lock extends the guarantee across processes/event loops.
        async with db.advisory_lock(key):
            cached = await db.get_idempotency(key)
            if cached is not None:
                return cached
            result = await fn()
            try:
                await db.put_idempotency(key, endpoint, result, ttl)
            except Exception:
                # The capture itself succeeded; a failed cache write must not
                # turn it into an error for the caller.
                log.exception("could not store idempotency response (%s)", endpoint)
            return result
