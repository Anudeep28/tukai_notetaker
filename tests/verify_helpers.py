"""Shared helpers for the Sprint 1 integration / verification suite.

No live AI APIs are ever called: tests monkeypatch ``app.ai.transcribe`` /
``classify`` / ``embed`` / ``answer_action`` with the fakes below.

The suite talks to a dedicated disposable Postgres database configured through
``VERIFY_DATABASE_URL`` (default: a local ``notetaker_verify`` database).  It
never drops a database: only rows in the public schema of that dedicated test
database are truncated between tests, and known non-test database names are
refused.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import itertools
import json
import os
import subprocess
import sys
import types
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------

DEFAULT_VERIFY_DATABASE_URL = "postgresql://postgres@127.0.0.1:5432/notetaker_verify"

#: Must point at a dedicated disposable test database.  Override with the
#: ``VERIFY_DATABASE_URL`` environment variable for your Postgres host/port.
VERIFY_DATABASE_URL = (
    os.environ.get("VERIFY_DATABASE_URL", "").strip() or DEFAULT_VERIFY_DATABASE_URL
)

#: Databases the suite must never truncate (production / shared / system DBs).
#: Put the suite's disposable database in VERIFY_DATABASE_URL; never point it
#: at the app's real database (usually ``notetaker``).
_FORBIDDEN_DATABASE_NAMES = {
    "notetaker",
    "postgres",
    "template0",
    "template1",
}


def verify_database_name() -> str:
    """Database name from VERIFY_DATABASE_URL."""
    return (urlparse(VERIFY_DATABASE_URL).path or "").lstrip("/")


def assert_safe_verify_database() -> None:
    """Refuse to run against production or someone else's test database."""
    name = verify_database_name()
    if not name:
        raise RuntimeError(
            "VERIFY_DATABASE_URL must include a database name, e.g. "
            "postgresql://postgres@127.0.0.1:5432/notetaker_verify"
        )
    if name in _FORBIDDEN_DATABASE_NAMES:
        raise RuntimeError(
            f"VERIFY_DATABASE_URL points at {name!r}, which is not the dedicated "
            "verification database. Point it at a disposable test database "
            "(e.g. notetaker_verify): this suite truncates all of its tables."
        )

# Strong, non-placeholder test secrets (lengths satisfy app.config rules:
# DEVICE_TOKEN >= 10, WEB_PASSWORD >= 8, WEB_SECRET >= 16, WEB_TOKEN >= 16).
STRONG_DEVICE_TOKEN = "verify-device-7f3a9c2e5b1d4a6f8e0c"
STRONG_WEB_PASSWORD = "verify-web-pass-9b2e4d6f8a1c"
STRONG_WEB_SECRET = "verify-web-secret-4c8e2a6f9d1b3e5a7c9f0b2d4e6a8c0e"
STRONG_WEB_TOKEN = "verify-fixed-web-token-7c1e9a3b5d2f"

BASE_ENV: dict[str, str] = {
    "DATABASE_URL": VERIFY_DATABASE_URL,
    "DEVICE_TOKEN": STRONG_DEVICE_TOKEN,
    "WEB_PASSWORD": STRONG_WEB_PASSWORD,
    "WEB_SECRET": STRONG_WEB_SECRET,
    "WEB_TOKEN": "",
    "ENABLE_DOCS": "false",
    "CORS_ORIGINS": "",
    "SCHEDULER_ENABLED": "false",
    "TELEGRAM_BOT_TOKEN": "",
    "TELEGRAM_CHAT_ID": "",
    "DEVICE_UNACKED_AFTER_SECONDS": "300",
    "ELEVENLABS_API_KEY": "",
    "ELEVENLABS_API_KEY_TTS": "",
    "DEEPSEEK_API_KEY": "",
    "TTS_ENABLED": "false",
    "MAX_AUDIO_UPLOAD_BYTES": "1048576",
    "DEDUPE_WINDOW_SECONDS": "600",
    "IDEMPOTENCY_TTL_SECONDS": "86400",
    "LOGIN_MAX_ATTEMPTS": "5",
    "LOGIN_WINDOW_SECONDS": "300",
    "DEFAULT_REMINDER_HOUR": "9",
    "TIMEZONE": "Asia/Kolkata",
    # Keep tests independent of a developer's/deployment's local .env file.
    "NOTETAKER_ENV_FILE": "none",
}


def apply_base_env() -> None:
    """Reset all contract-relevant env vars to the known-good test baseline."""
    os.environ.update(BASE_ENV)


def clear_settings_cache() -> None:
    """Clear the lru_cache on app.config.get_settings (config matrix tests)."""
    from app.config import get_settings

    cache_clear = getattr(get_settings, "cache_clear", None)
    if callable(cache_clear):
        cache_clear()


def uid() -> str:
    """Short unique token so in-memory caches from earlier tests never collide."""
    return uuid.uuid4().hex[:10]


# ---------------------------------------------------------------------------
# Postgres helpers (sync psycopg; the app itself uses async psycopg)
# ---------------------------------------------------------------------------


def _db_conn():
    import psycopg

    return psycopg.connect(VERIFY_DATABASE_URL, autocommit=True)


def db_rows(sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    from psycopg.rows import dict_row

    with _db_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            return cur.fetchall()


def db_row(sql: str, params: tuple = ()) -> dict[str, Any] | None:
    rows = db_rows(sql, params)
    return rows[0] if rows else None


def db_scalar(sql: str, params: tuple = ()):
    with _db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
            return row[0] if row else None


def db_exec(sql: str, params: tuple = ()) -> None:
    with _db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)


def ensure_schema() -> None:
    """Run the app's own init_db(); never drops anything."""
    assert_safe_verify_database()
    from app import db

    asyncio.run(db.init_db())


def truncate_all_tables() -> None:
    """Truncate every table in the dedicated test DB's public schema.

    This keeps tests isolated while surviving any new Sprint 1 tables the
    backend adds (idempotency cache, migrations, ...).  The database itself and
    all tables are kept: only rows are removed.
    """
    assert_safe_verify_database()
    with _db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            tables = [r[0] for r in cur.fetchall()]
            if not tables:
                return
            quoted = ", ".join('"' + t.replace('"', '""') + '"' for t in tables)
            cur.execute(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE")


def direct_insert_note(
    *,
    title: str,
    created_utc,
    source: str = "text",
    transcript: str = "",
    summary: str = "",
    kind: str = "thought",
) -> int:
    """Insert a note row directly (used only for the 200-row pagination test).

    Adapts to an optional ``updated_utc`` column so it works both before and
    after the Sprint 1 schema migration.
    """
    cols = {
        r["column_name"]
        for r in db_rows(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'notes'"
        )
    }
    fields = ["source", "transcript", "title", "summary", "kind", "created_utc"]
    params: list[Any] = [source, transcript or title, title, summary, kind, created_utc]
    if "updated_utc" in cols:
        fields.append("updated_utc")
        params.append(created_utc)
    placeholders = ", ".join(["%s"] * len(fields))
    sql = f"INSERT INTO notes ({', '.join(fields)}) VALUES ({placeholders}) RETURNING id"
    with _db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchone()[0]


# ---------------------------------------------------------------------------
# In-memory state reset helpers (rate limiter / replay cache)
# ---------------------------------------------------------------------------

_CLIENT_IP_COUNTER = itertools.count(1)


def next_client_ip() -> tuple[str, int]:
    """A unique loopback-ish client address per TestClient instance.

    Keeps per-IP login rate limiting isolated across tests even if the backend
    stores limiter state in memory and exposes no reset hook.
    """
    n = next(_CLIENT_IP_COUNTER)
    return (f"10.{(n // 62500) % 250}.{(n // 250) % 250}.{(n % 250) + 1}", 50000)


def _iter_app_modules():
    out = []
    for name, mod in list(sys.modules.items()):
        if mod is None:
            continue
        if name == "app" or name.startswith("app."):
            out.append((name, mod))
    return out


def _call_reset(predicate: Callable[[str], bool]) -> bool:
    """Find and call a zero-arg reset/clear helper exposed by the app.

    The lead was asked to expose e.g. ``reset_login_rate_limit()``; we accept
    any module-level ``reset_*``/``clear_*`` whose name matches ``predicate``
    so the exact symbol name can differ.  Returns True when one was called.
    """
    for _name, mod in _iter_app_modules():
        for attr in dir(mod):
            low = attr.lower()
            if not low.startswith(("reset", "clear")):
                continue
            if not predicate(low):
                continue
            fn = getattr(mod, attr, None)
            if not callable(fn):
                continue
            try:
                result = fn()
                if inspect.isawaitable(result):
                    asyncio.run(result)
            except Exception:
                continue
            return True
    return False


def reset_login_rate_limit() -> bool:
    return _call_reset(
        lambda low: "paid" not in low
        and ("login" in low or "rate" in low or "auth" in low)
        and ("limit" in low or "attempt" in low or "bucket" in low or "throttle" in low)
    )


def reset_idempotency_cache() -> bool:
    return _call_reset(
        lambda low: "idempoten" in low or "dedupe" in low or "replay" in low
    )


def reset_paid_rate_limit() -> bool:
    return _call_reset(
        lambda low: "paid" in low
        and ("rate" in low or "limit" in low or "bucket" in low)
    )


# ---------------------------------------------------------------------------
# Fake AI layer (deterministic; never touches the network)
# ---------------------------------------------------------------------------

EMBEDDING_DIM = 256  # app.config default; fake vectors match it

# Keyword buckets used by the semantic-search tests.  A note containing any
# word from a bucket and a query containing any word from the SAME bucket get
# the same one-hot vector, even when they share no lexical tokens.
SEMANTIC_BUCKETS: dict[str, tuple[str, ...]] = {
    "dental": ("dentist", "dental", "tooth", "teeth", "oral", "hygiene", "orthodont", "gums", "molar"),
    "finance": ("invoice", "tax", "billing", "payment", "receipt", "accountant", "ledger"),
    "travel": ("flight", "travel", "hotel", "trip", "airport", "itinerary"),
}

_ST_REQUIRED: dict[str, Any] = {
    "title": "",
    "summary": "",
    "kind": "thought",
    "language": "en",
    "importance": 1,
    "topics": [],
    "people": [],
    "projects": [],
    "decisions": [],
    "facts": [],
    "questions": [],
    "tasks": [],
    "schemaVersion": 1,
}


def memory_dim() -> int:
    """Embedding dimension the backend is configured to use."""
    try:
        from app.config import get_settings

        return int(get_settings().embedding_dim)
    except Exception:
        return EMBEDDING_DIM


def hash_embedding(text: str, dim: int | None = None) -> list[float]:
    """Deterministic pseudo-embedding: same text -> same unit vector."""
    dim = dim or memory_dim()
    vals: list[float] = []
    counter = 0
    raw = str(text)
    while len(vals) < dim:
        digest = hashlib.sha256(f"{counter}:{raw}".encode("utf-8", "replace")).digest()
        vals.extend((b / 127.5 - 1.0) for b in digest)
        counter += 1
    vals = vals[:dim]
    norm = sum(v * v for v in vals) ** 0.5 or 1.0
    return [v / norm for v in vals]


def keyword_embedding(text: str, dim: int | None = None) -> list[float]:
    """Keyword-bucket embedding used to prove semantic-only search matches."""
    dim = dim or memory_dim()
    low = str(text).lower()
    for idx, words in enumerate(SEMANTIC_BUCKETS.values()):
        if any(w in low for w in words):
            vec = [0.0] * dim
            if idx < dim:
                vec[idx] = 1.0
            return vec
    return hash_embedding(text, dim)


def make_memory(
    title: str = "Untitled note",
    summary: str | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    """Build a classify-shaped memory dict (camelCase keys, as ai.classify returns)."""
    mem = copy.deepcopy(_ST_REQUIRED)
    mem["title"] = title
    mem["summary"] = title if summary is None else summary
    mem.update(overrides)
    return mem


def make_task(
    title: str,
    *,
    due_utc: str = "",
    date_precision: str = "none",
    original_time: str = "",
    confidence: int = 60,
    type: str = "todo",
    recurrence: str = "",
) -> dict[str, Any]:
    """Build a task in the classify-output shape (camelCase keys)."""
    return {
        "title": title,
        "dueUtc": due_utc,
        "type": type,
        "datePrecision": date_precision,
        "originalTimeText": original_time,
        "confidence": confidence,
        "recurrence": recurrence,
    }


def parse_dt(value: str) -> datetime:
    """Parse an ISO-8601 instant from JSON (Z or numeric offset)."""
    assert value, f"expected an ISO-8601 timestamp, got {value!r}"
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def iso_z(value: datetime) -> str:
    """Format a datetime as Zulu ISO-8601 (second precision)."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def past_due_iso(hours_ago: float = 2, minute: int = 15) -> str:
    """A due instant safely in the past, at a wall-clock minute far from 'now'.

    Used to create due tasks for recurrence tests without tripping a
    "next occurrence" boundary while the test runs.  Rounding to `minute` can
    move the instant forward, so re-check and step back an hour if needed.
    """
    now = datetime.now(timezone.utc)
    dt = (now - timedelta(hours=hours_ago)).replace(minute=minute, second=0, microsecond=0)
    if dt >= now - timedelta(minutes=5):
        dt -= timedelta(hours=1)
    return iso_z(dt)


def future_due_iso(hours_ahead: float = 5) -> str:
    """A due instant safely in the future (at least ~15 minutes ahead).

    Rounding down to minute 15 can otherwise turn a small `hours_ahead` (e.g.
    0.5) into a time that is already due by the time the request runs; if the
    rounded instant is too close, add an hour so "future" stays future.
    """
    now = datetime.now(timezone.utc)
    dt = (now + timedelta(hours=hours_ahead)).replace(minute=15, second=0, microsecond=0)
    if dt < now + timedelta(minutes=10):
        dt += timedelta(hours=1)
    return iso_z(dt)


def reference_next_occurrence(
    due_iso: str,
    rule: str,
    *,
    after: datetime | None = None,
    timezone_name: str = "Asia/Kolkata",
) -> str:
    """Independent reference implementation of the Sprint 2 recurrence rules.

    Used by API tests to compute the expected next occurrence without calling
    the app's own recurrence helper (keeps the verification independent).
    """
    import calendar
    from zoneinfo import ZoneInfo

    due = parse_dt(due_iso)
    cutoff = after or datetime.now(timezone.utc)
    if cutoff.tzinfo is None:
        cutoff = cutoff.replace(tzinfo=timezone.utc)
    local = due.astimezone(ZoneInfo(timezone_name))
    for _ in range(100_000):
        if rule == "daily":
            local = local + timedelta(days=1)
        elif rule == "weekly":
            local = local + timedelta(days=7)
        elif rule == "weekdays":
            local = local + timedelta(days=1)
            while local.weekday() >= 5:
                local = local + timedelta(days=1)
        elif rule == "monthly":
            year = local.year + (1 if local.month == 12 else 0)
            month = 1 if local.month == 12 else local.month + 1
            last_day = calendar.monthrange(year, month)[1]
            local = local.replace(year=year, month=month, day=min(local.day, last_day))
        else:
            raise ValueError(f"unsupported recurrence: {rule!r}")
        candidate = local.astimezone(timezone.utc)
        if candidate > cutoff:
            return iso_z(candidate)
    raise AssertionError("reference_next_occurrence did not converge")


def default_memory(transcript: str) -> dict[str, Any]:
    title = (transcript or "Untitled")[:60]
    return make_memory(title=title, summary=transcript or title)


class FakeAI:
    """Deterministic stand-in for the AI layer; records every call."""

    def __init__(self) -> None:
        self.transcribe_text: str | Callable[..., str] = "Fake audio transcript"
        self.transcribe_calls: list[dict[str, Any]] = []
        self.classify_calls: list[dict[str, Any]] = []
        self.embed_calls: list[str] = []
        self.answer_calls: list[dict[str, Any]] = []
        self.complete_calls: list[dict[str, Any]] = []

        # Failure injection
        self.transcribe_error: BaseException | None = None
        self.classify_error: BaseException | None = None
        self.embed_error: BaseException | None = None
        self.answer_error: BaseException | None = None
        self.complete_error: BaseException | None = None

        # Behaviour overrides
        self.transcribe_handler: Callable[..., Any] | None = None
        self.classify_handler: Callable[..., Any] | None = None
        self.embed_handler: Callable[[str], Any] | None = None
        self.answer_handler: Callable[..., Any] | None = None
        self.answer_result: dict[str, Any] | None = None
        self.complete_handler: Callable[..., Any] | None = None
        self.complete_result: str = "Fake briefing."

        # Memory selection for classify(): exact transcript match wins, then
        # `memory` (fixed), then default_memory().
        self.memory: dict[str, Any] | None = None
        self.memory_by_transcript: dict[str, dict[str, Any]] = {}

    # -- configuration helpers ------------------------------------------------

    def set_memory(self, mem: dict[str, Any]) -> None:
        self.memory = mem

    def set_memory_for(self, transcript: str, mem: dict[str, Any]) -> None:
        self.memory_by_transcript[transcript] = mem

    def embed_texts_joined(self) -> str:
        """All texts passed to ai.embed so far, concatenated for assertions."""
        return " || ".join(self.embed_calls)

    # -- async callables installed on app.ai ---------------------------------

    async def transcribe(self, audio, filename="note.wav", content_type=None, *args, **kwargs):
        if self.transcribe_error is not None:
            raise self.transcribe_error
        mime = content_type
        for key in ("mime_type", "media_type", "mimetype", "contentType"):
            if mime is None and key in kwargs:
                mime = kwargs[key]
        if mime is None and args and isinstance(args[0], str):
            mime = args[0]
        self.transcribe_calls.append(
            {
                "audio": bytes(audio) if isinstance(audio, (bytes, bytearray)) else audio,
                "filename": filename,
                "content_type": mime,
                "args": args,
                "kwargs": kwargs,
            }
        )
        if self.transcribe_handler is not None:
            result = self.transcribe_handler(audio, filename, mime)
            if inspect.isawaitable(result):
                result = await result
            return result
        if callable(self.transcribe_text):
            result = self.transcribe_text(audio, filename, mime)
            if inspect.isawaitable(result):
                result = await result
            return result
        return self.transcribe_text

    async def classify(self, transcript=None, now_iso=None, tz=None, *args, **kwargs):
        text = transcript if isinstance(transcript, str) else ""
        if not text and isinstance(kwargs.get("transcript"), str):
            text = kwargs["transcript"]
        self.classify_calls.append(
            {
                "transcript": text,
                "now_iso": now_iso,
                "tz": tz,
                "args": args,
                "kwargs": {k: v for k, v in kwargs.items() if k != "transcript"},
            }
        )
        if self.classify_error is not None:
            raise self.classify_error
        if self.classify_handler is not None:
            result = self.classify_handler(text, now_iso, tz)
            if inspect.isawaitable(result):
                result = await result
            return copy.deepcopy(result)
        if text in self.memory_by_transcript:
            return copy.deepcopy(self.memory_by_transcript[text])
        if self.memory is not None:
            return copy.deepcopy(self.memory)
        return default_memory(text)

    async def embed(self, text="", *args, **kwargs):
        raw = text if isinstance(text, str) else str(text)
        self.embed_calls.append(raw)
        if self.embed_error is not None:
            raise self.embed_error
        if self.embed_handler is not None:
            result = self.embed_handler(raw)
            if inspect.isawaitable(result):
                result = await result
            return result
        return hash_embedding(raw)

    async def answer(self, instructions="", prompt="", *args, **kwargs):
        self.answer_calls.append({"instructions": instructions, "prompt": prompt})
        if self.answer_error is not None:
            raise self.answer_error
        if self.answer_handler is not None:
            result = self.answer_handler(instructions, prompt)
            if inspect.isawaitable(result):
                result = await result
            return copy.deepcopy(result)
        if self.answer_result is not None:
            return copy.deepcopy(self.answer_result)
        return {
            "answer": "fake answer",
            "action": "none",
            "taskIds": [],
            "found": False,
            "sourceNoteIds": [],
        }

    async def complete(self, instructions="", prompt="", *args, **kwargs):
        self.complete_calls.append({"instructions": instructions, "prompt": prompt})
        if self.complete_error is not None:
            raise self.complete_error
        if self.complete_handler is not None:
            result = self.complete_handler(instructions, prompt)
            if inspect.isawaitable(result):
                result = await result
            return result
        return self.complete_result


def install_fakes(monkeypatch, fake: FakeAI) -> None:
    """Install FakeAI on app.ai AND any module that from-imported its functions.

    Endpoints should call ``ai.classify(...)`` etc. via module attribute, but
    this also handles ``from .ai import classify`` style so the suite does not
    silently call live APIs.
    """
    import app.main  # noqa: F401  (force-load endpoint modules)
    from app import ai

    replacements = {
        "transcribe": fake.transcribe,
        "classify": fake.classify,
        "embed": fake.embed,
        "answer_action": fake.answer,
        "complete_text": fake.complete,
    }
    originals = {name: getattr(ai, name, None) for name in replacements}
    for name, fn in replacements.items():
        monkeypatch.setattr(ai, name, fn, raising=False)
    for _modname, mod in _iter_app_modules():
        for name, fn in replacements.items():
            orig = originals.get(name)
            if orig is not None and getattr(mod, name, None) is orig:
                monkeypatch.setattr(mod, name, fn)


# ---------------------------------------------------------------------------
# Fake APScheduler for the local test env (APScheduler is production-only)
# ---------------------------------------------------------------------------


class FakeAsyncIOScheduler:
    """Minimal AsyncIOScheduler stand-in, recording construction/start/jobs."""

    instances: list["FakeAsyncIOScheduler"] = []

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.jobs: list[tuple[Any, ...]] = []
        self.started = False
        self.shutdown_called = False
        FakeAsyncIOScheduler.instances.append(self)

    def add_job(self, func, trigger=None, **kwargs):
        self.jobs.append((func, trigger, kwargs))

    def start(self):
        self.started = True

    def shutdown(self, *args, **kwargs):
        self.shutdown_called = True

    @classmethod
    def reset(cls) -> None:
        cls.instances = []


def install_fake_apscheduler_if_missing() -> bool:
    """Put a tiny fake ``apscheduler`` in sys.modules if the real one is absent.

    APScheduler is a production-only dependency and may be absent from the
    verification environment, so any top-level ``import apscheduler`` would
    otherwise break collection.
    """
    import importlib.util

    if "apscheduler" in sys.modules:
        return True
    try:
        if importlib.util.find_spec("apscheduler") is not None:
            return False
    except (ImportError, ValueError):
        pass
    root = types.ModuleType("apscheduler")
    root.__verify_fake__ = True  # type: ignore[attr-defined]
    sched = types.ModuleType("apscheduler.schedulers")
    asyncio_mod = types.ModuleType("apscheduler.schedulers.asyncio")
    asyncio_mod.AsyncIOScheduler = FakeAsyncIOScheduler
    root.schedulers = sched  # type: ignore[attr-defined]
    sched.asyncio = asyncio_mod  # type: ignore[attr-defined]
    sys.modules["apscheduler"] = root
    sys.modules["apscheduler.schedulers"] = sched
    sys.modules["apscheduler.schedulers.asyncio"] = asyncio_mod
    return True


# ---------------------------------------------------------------------------
# ASGI wrapper: per-TestClient client address (rate-limit isolation)
# ---------------------------------------------------------------------------


class ClientIPWrap:
    """Override ``scope['client']`` so each test gets a distinct client IP.

    Starlette 0.41's TestClient has no ``client=`` argument; wrapping the ASGI
    app keeps per-IP login rate-limit buckets independent between tests.  The
    lifespan scope is forwarded untouched.
    """

    def __init__(self, app, ip: tuple[str, int]):
        self.app = app
        self.ip = ip

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            scope = dict(scope)
            scope["client"] = self.ip
        await self.app(scope, receive, send)


# ---------------------------------------------------------------------------
# HTTP / auth / response helpers
# ---------------------------------------------------------------------------


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def device_headers(token: str | None = None) -> dict[str, str]:
    return bearer(STRONG_DEVICE_TOKEN if token is None else token)


def login(client, password: str | None = None):
    pw = STRONG_WEB_PASSWORD if password is None else password
    return client.post("/api/login", json={"password": pw})


def web_token(client, password: str | None = None) -> str:
    resp = login(client, password)
    assert resp.status_code == 200, (
        f"login failed ({resp.status_code}): {resp.text[:300]}"
    )
    token = resp.json().get("token")
    assert token, f"login returned no token: {resp.text[:300]}"
    return token


def web_headers(client, password: str | None = None) -> dict[str, str]:
    return bearer(web_token(client, password))


def responses_text(payload: dict[str, Any]) -> str:
    """Concatenate output_text from an OpenAI Responses envelope."""
    texts: list[str] = []
    for item in payload.get("output") or []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content") or []:
            if isinstance(content, dict) and content.get("type") == "output_text":
                texts.append(content.get("text") or "")
    assert texts, f"no output_text in Responses envelope: {payload!r}"
    return "\n".join(texts)


def responses_memory(payload: dict[str, Any]) -> dict[str, Any]:
    return json.loads(responses_text(payload))


def responses_payload(
    transcript: str,
    *,
    schema: dict[str, Any] | None = None,
    name: str = "pala_memory",
    instructions: str | None = None,
) -> dict[str, Any]:
    """Build a firmware-shaped /v1/responses request body."""
    payload: dict[str, Any] = {
        "input": f"Transcript: {transcript}",
        "text": {
            "format": {
                "type": "json_schema",
                "name": name,
                "strict": True,
            }
        },
    }
    if schema is not None:
        payload["text"]["format"]["schema"] = schema
    if instructions is not None:
        payload["instructions"] = instructions
    return payload


FULL_DEVICE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "kind": {"type": "string"},
        "language": {"type": "string"},
        "importance": {"type": "integer"},
        "topics": {"type": "array"},
        "people": {"type": "array"},
        "projects": {"type": "array"},
        "tasks": {"type": "array"},
        "decisions": {"type": "array"},
        "facts": {"type": "array"},
        "questions": {"type": "array"},
    },
}


def post_responses(
    client,
    transcript: str,
    *,
    headers: dict[str, str] | None = None,
    schema: dict[str, Any] | None = None,
    name: str = "pala_memory",
    idempotency_key: str | None = None,
    payload: dict[str, Any] | None = None,
):
    h = dict(device_headers() if headers is None else headers)
    if idempotency_key is not None:
        h["Idempotency-Key"] = idempotency_key
    body = payload if payload is not None else responses_payload(transcript, schema=schema, name=name)
    return client.post("/v1/responses", json=body, headers=h)


def ingest_text(
    client,
    headers: dict[str, str],
    text: str,
    *,
    idempotency_key: str | None = None,
):
    h = dict(headers)
    if idempotency_key is not None:
        h["Idempotency-Key"] = idempotency_key
    return client.post("/api/notes/text", json={"text": text}, headers=h)


def create_note(
    client,
    headers: dict[str, str],
    fake: FakeAI,
    text: str,
    memory: dict[str, Any],
    *,
    idempotency_key: str | None = None,
) -> int:
    """Ingest a text note with a specific classify memory; returns note id."""
    fake.set_memory_for(text, memory)
    resp = ingest_text(client, headers, text, idempotency_key=idempotency_key)
    assert resp.status_code == 200, (
        f"text ingest failed ({resp.status_code}): {resp.text[:500]}"
    )
    return resp.json()["id"]


def ingest_audio(
    client,
    headers: dict[str, str],
    audio: bytes,
    *,
    filename: str = "memo.webm",
    content_type: str = "audio/webm",
    source: str | None = None,
    idempotency_key: str | None = None,
):
    h = dict(headers)
    if idempotency_key is not None:
        h["Idempotency-Key"] = idempotency_key
    data: dict[str, str] = {}
    if source is not None:
        data["source"] = source
    files = {"file": (filename, audio, content_type)}
    return client.post("/api/ingest", files=files, data=data, headers=h)


def transcribe_device(
    client,
    audio: bytes,
    *,
    filename: str = "clip.wav",
    content_type: str = "audio/wav",
    model: str = "scribe_v1",
    idempotency_key: str | None = None,
    headers: dict[str, str] | None = None,
    token: str | None = None,
):
    h = dict(device_headers(token) if headers is None else headers)
    if idempotency_key is not None:
        h["Idempotency-Key"] = idempotency_key
    files = {"file": (filename, audio, content_type)}
    data = {"model": model}
    return client.post("/v1/audio/transcriptions", files=files, data=data, headers=h)


# ---------------------------------------------------------------------------
# Shape assertions
# ---------------------------------------------------------------------------

NOTE_REQUIRED_FIELDS = {
    "id",
    "created_utc",
    "updated_utc",
    "source",
    "transcript",
    "title",
    "summary",
    "kind",
    "language",
    "importance",
    "topics",
    "people",
    "projects",
    "decisions",
    "facts",
    "questions",
    "schema_version",
    "tasks",
}
NOTE_INTERNAL_FIELDS = {"embedding", "raw_memory", "search_tsv"}

TASK_REQUIRED_FIELDS = {
    "id",
    "note_id",
    "title",
    "due_utc",
    "date_precision",
    "original_time",
    "confidence",
    "type",
    "status",
    "notified_at",
    "device_notified_at",
    "created_utc",
    "recurrence",
}
TASK_LIST_EXTRA_FIELDS = {"note_title", "note_summary"}
TASK_RECURRENCES = ("", "daily", "weekdays", "weekly", "monthly")


def assert_task_shape(task: dict[str, Any], *, with_note: bool = False) -> None:
    required = set(TASK_REQUIRED_FIELDS)
    if with_note:
        required |= TASK_LIST_EXTRA_FIELDS
    missing = required - set(task)
    assert not missing, f"task missing contract fields {sorted(missing)}: {task!r}"
    assert task["status"] in ("open", "done"), f"unexpected task status: {task!r}"
    assert task["recurrence"] in TASK_RECURRENCES, (
        f"unexpected task recurrence: {task['recurrence']!r}"
    )
    assert 0 <= int(task["confidence"]) <= 100, f"task confidence out of range: {task!r}"


def assert_note_shape(note: dict[str, Any]) -> None:
    missing = NOTE_REQUIRED_FIELDS - set(note)
    assert not missing, f"note missing contract fields {sorted(missing)}: {sorted(note)}"
    leaked = NOTE_INTERNAL_FIELDS & set(note)
    assert not leaked, f"internal fields leaked in note payload: {sorted(leaked)}"
    assert isinstance(note["tasks"], list), f"note.tasks is not a list: {note!r}"
    for task in note["tasks"]:
        assert_task_shape(task)


def assert_config_error(exc: BaseException) -> None:
    """Weak secrets should be rejected with a pydantic ValueError/ValidationError."""
    assert isinstance(exc, ValueError), f"expected ValueError/ValidationError, got {type(exc).__name__}: {exc}"


# ---------------------------------------------------------------------------
# Subprocess helpers (fresh app import for import-time settings: docs / CORS)
# ---------------------------------------------------------------------------

_SUBPROCESS_FAKE_APSCHEDULER = r'''
import importlib.util, sys, types
if importlib.util.find_spec("apscheduler") is None:
    _root = types.ModuleType("apscheduler")
    _sched = types.ModuleType("apscheduler.schedulers")
    _asyncio_mod = types.ModuleType("apscheduler.schedulers.asyncio")
    class _AsyncIOScheduler:
        def __init__(self, *a, **k): pass
        def add_job(self, *a, **k): pass
        def start(self): pass
        def shutdown(self, *a, **k): pass
    _asyncio_mod.AsyncIOScheduler = _AsyncIOScheduler
    _root.schedulers = _sched
    _sched.asyncio = _asyncio_mod
    sys.modules["apscheduler"] = _root
    sys.modules["apscheduler.schedulers"] = _sched
    sys.modules["apscheduler.schedulers.asyncio"] = _asyncio_mod
'''


def run_subprocess(
    code: str,
    *,
    env_overrides: dict[str, str] | None = None,
    fake_apscheduler: bool = True,
    timeout: int = 180,
) -> subprocess.CompletedProcess:
    """Run a Python snippet against a *fresh* import of the app.

    Needed for settings read at import/app-creation time (ENABLE_DOCS, CORS)
    and for proving app.main imports without APScheduler when the scheduler is
    disabled.  The subprocess inherits the verification env (the dedicated test
    DB and test secrets), never live AI keys.
    """
    env = os.environ.copy()
    env.update(BASE_ENV)
    if env_overrides:
        env.update({k: str(v) for k, v in env_overrides.items()})
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    prefix = _SUBPROCESS_FAKE_APSCHEDULER if fake_apscheduler else ""
    full = prefix + "\n" + code
    return subprocess.run(
        [sys.executable, "-c", full],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def subprocess_result(proc: subprocess.CompletedProcess) -> dict[str, Any]:
    """Parse the last ``RESULT=<json>`` line printed by a subprocess snippet."""
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith("RESULT="):
            return json.loads(line[len("RESULT=") :])
    raise AssertionError(
        "subprocess did not print RESULT=<json>\n"
        f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
