"""Postgres schema + helpers. Mirrors Pala's BrainMemory struct.

Embeddings are stored as REAL[] (no pgvector extension required) and cosine
similarity is computed in SQL. Fine for a personal archive up to ~50k notes.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .config import get_settings
from .recurrence import normalise_recurrence

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id              BIGSERIAL PRIMARY KEY,
    created_utc     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_utc     TIMESTAMPTZ NOT NULL DEFAULT now(),
    source          TEXT NOT NULL DEFAULT 'device',
    transcript      TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL DEFAULT '',
    summary         TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL DEFAULT 'thought',
    language        TEXT NOT NULL DEFAULT 'en',
    importance      SMALLINT NOT NULL DEFAULT 1,
    topics          TEXT[] NOT NULL DEFAULT '{}',
    people          TEXT[] NOT NULL DEFAULT '{}',
    projects        TEXT[] NOT NULL DEFAULT '{}',
    decisions       TEXT[] NOT NULL DEFAULT '{}',
    facts           TEXT[] NOT NULL DEFAULT '{}',
    questions       TEXT[] NOT NULL DEFAULT '{}',
    schema_version  SMALLINT NOT NULL DEFAULT 1,
    raw_memory      JSONB,
    embedding       REAL[],
    search_tsv      tsvector
);
CREATE INDEX IF NOT EXISTS notes_created_idx ON notes (created_utc DESC);
CREATE INDEX IF NOT EXISTS notes_kind_idx ON notes (kind);
CREATE INDEX IF NOT EXISTS notes_tsv_idx ON notes USING gin (search_tsv);

CREATE TABLE IF NOT EXISTS tasks (
    id              BIGSERIAL PRIMARY KEY,
    note_id         BIGINT REFERENCES notes(id) ON DELETE CASCADE,
    title           TEXT NOT NULL,
    due_utc         TIMESTAMPTZ,
    date_precision  TEXT NOT NULL DEFAULT 'none',
    original_time   TEXT NOT NULL DEFAULT '',
    confidence      SMALLINT NOT NULL DEFAULT 0,
    type            TEXT NOT NULL DEFAULT 'todo',
    status          TEXT NOT NULL DEFAULT 'open',
    recurrence      TEXT NOT NULL DEFAULT '',
    notified_at     TIMESTAMPTZ,
    device_notified_at TIMESTAMPTZ,
    device_unacked_warned_at TIMESTAMPTZ,
    created_utc     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS tasks_due_idx ON tasks (due_utc)
    WHERE status = 'open' AND due_utc IS NOT NULL;
CREATE INDEX IF NOT EXISTS tasks_note_idx ON tasks (note_id);
CREATE INDEX IF NOT EXISTS tasks_title_tsv_idx ON tasks
    USING gin (to_tsvector('simple', title));

CREATE TABLE IF NOT EXISTS idempotency_keys (
    key             TEXT PRIMARY KEY,
    endpoint        TEXT NOT NULL,
    response        JSONB NOT NULL,
    created_utc     TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_utc     TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idempotency_expires_idx ON idempotency_keys (expires_utc);

CREATE TABLE IF NOT EXISTS settings_kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS device_health (
    id                  BIGSERIAL PRIMARY KEY,
    received_utc        TIMESTAMPTZ NOT NULL DEFAULT now(),
    firmware            TEXT NOT NULL DEFAULT '',
    battery_pct         SMALLINT,
    rssi                SMALLINT,
    wake_cause          TEXT NOT NULL DEFAULT '',
    wake_cause_code     INTEGER,
    next_reminder       TIMESTAMPTZ,
    sleep_next_reminder TIMESTAMPTZ,
    sleep_wait_sec      INTEGER,
    sleep_arm           TEXT NOT NULL DEFAULT '',
    free_heap           INTEGER,
    uptime_ms           BIGINT,
    raw                 JSONB
);
CREATE INDEX IF NOT EXISTS device_health_received_idx
    ON device_health (received_utc DESC);
"""

# Public note columns (never expose the embedding, raw model output or tsvector).
NOTE_COLUMNS = """
    n.id, n.created_utc, n.updated_utc, n.source, n.transcript, n.title, n.summary,
    n.kind, n.language, n.importance, n.topics, n.people, n.projects,
    n.decisions, n.facts, n.questions, n.schema_version
"""

TASKS_JSON = """
    COALESCE((
        SELECT json_agg(t.* ORDER BY t.due_utc NULLS LAST, t.id)
        FROM tasks t WHERE t.note_id = n.id
    ), '[]'::json) AS tasks
"""

_NOTE_FIELD_TO_COLUMN = {
    "title": "title",
    "summary": "summary",
    "kind": "kind",
    "importance": "importance",
    "topics": "topics",
    "people": "people",
    "projects": "projects",
    "decisions": "decisions",
    "facts": "facts",
    "questions": "questions",
}

_TASK_FIELD_TO_COLUMN = {
    "status": "status",
    "title": "title",
    "due_utc": "due_utc",
    "date_precision": "date_precision",
    "original_time": "original_time",
    "recurrence": "recurrence",
    "confidence": "confidence",
}


def fix_dsn(url: str) -> str:
    """Normalise the SQLAlchemy 'postgres' alias to a psycopg DSN."""
    prefix = "postgres" + "://"
    if url.startswith(prefix):
        return "postgresql" + "://" + url[len(prefix):]
    return url


# Lazily created connection pool. Bound to the event loop that first touches
# it; tests that run each call in a fresh asyncio.run() get a new pool per
# loop instead of a stale cross-loop connection.
_pool: AsyncConnectionPool | None = None
_pool_loop: asyncio.AbstractEventLoop | None = None
# Locks are created per event loop: a single import-time asyncio.Lock binds to
# the first loop that acquires it and breaks every later asyncio.run() loop.
_pool_locks: dict[asyncio.AbstractEventLoop, asyncio.Lock] = {}


async def _get_pool() -> AsyncConnectionPool:
    global _pool, _pool_loop
    loop = asyncio.get_running_loop()
    if _pool is not None and _pool_loop is loop:
        return _pool
    lock = _pool_locks.get(loop)
    if lock is None:
        lock = _pool_locks[loop] = asyncio.Lock()
    async with lock:
        if _pool is None or _pool_loop is not loop:
            s = get_settings()
            pool = AsyncConnectionPool(
                conninfo=fix_dsn(s.database_url),
                min_size=1,
                max_size=s.db_pool_max_size,
                open=False,
                # Keep API timestamps (created_utc, due_utc, JSON task
                # timestamps) deterministically UTC regardless of the
                # Postgres server timezone.
                kwargs={
                    "row_factory": dict_row,
                    "autocommit": False,
                    "options": "-c timezone=UTC",
                },
            )
            await pool.open(wait=True)
            _pool = pool
            _pool_loop = loop
    return _pool


async def close_pool() -> None:
    """Drain the pool at shutdown (called from the app lifespan)."""
    global _pool, _pool_loop
    pool, _pool, _pool_loop = _pool, None, None
    if pool is not None:
        await pool.close()


@asynccontextmanager
async def get_conn():
    pool = await _get_pool()
    async with pool.connection() as conn:
        yield conn


async def init_db() -> None:
    s = get_settings()
    conn = await psycopg.AsyncConnection.connect(
        fix_dsn(s.database_url), options="-c timezone=UTC"
    )
    try:
        async with conn.cursor() as cur:
            await cur.execute(SCHEMA)
            # Idempotent column migrations for tables that predate the column.
            # CREATE TABLE IF NOT EXISTS does NOT add columns to existing tables.
            await cur.execute(
                "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS "
                "device_notified_at TIMESTAMPTZ"
            )
            await cur.execute(
                "ALTER TABLE notes ADD COLUMN IF NOT EXISTS "
                "updated_utc TIMESTAMPTZ NOT NULL DEFAULT now()"
            )
            await cur.execute(
                "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS "
                "recurrence TEXT NOT NULL DEFAULT ''"
            )
            await cur.execute(
                "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS "
                "device_unacked_warned_at TIMESTAMPTZ"
            )
        await conn.commit()
    finally:
        await conn.close()
    log.info("schema ready")


def _vec(embedding: list[float] | None) -> str | None:
    """PostgreSQL REAL[] literal ({a,b,c}); cast in the query."""
    if not embedding:
        return None
    return "{" + ",".join(f"{x:.6f}" for x in embedding) + "}"


def _tsv_source(transcript: str, memory: dict[str, Any]) -> str:
    return " ".join(
        filter(
            None,
            [
                memory.get("title", ""),
                memory.get("summary", ""),
                transcript,
                " ".join(memory.get("topics") or []),
                " ".join(memory.get("people") or []),
                " ".join(memory.get("projects") or []),
            ],
        )
    )


def _norm_title(title: str | None) -> str:
    return " ".join((title or "").lower().split())


def _prefix_tsquery(q: str) -> str:
    """Build a safe AND-of-prefixes tsquery for typeahead-style matching.

    Only word characters survive, so this cannot inject tsquery operators.
    Keep it short so a pathological query can't blow up the parser.
    """
    tokens = re.findall(r"\w+", q.lower(), flags=re.UNICODE)[:8]
    tokens = [t[:64] for t in tokens if t]
    return " & ".join(f"{t}:*" for t in tokens)


async def insert_note(
    *,
    transcript: str,
    memory: dict[str, Any],
    source: str = "device",
    embedding: list[float] | None = None,
    raw_memory: dict | None = None,
    search_text: str | None = None,
) -> int:
    """Insert one note plus its tasks atomically. Returns the new note id."""
    tsv_src = search_text if search_text is not None else _tsv_source(transcript, memory)
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO notes (
                    source, transcript, title, summary, kind, language, importance,
                    topics, people, projects, decisions, facts, questions,
                    schema_version, raw_memory, embedding, search_tsv
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s::real[], to_tsvector('simple', %s)
                ) RETURNING id
                """,
                (
                    source,
                    transcript,
                    (memory.get("title") or "")[:500],
                    memory.get("summary") or "",
                    memory.get("kind") or "thought",
                    memory.get("language") or "en",
                    int(memory.get("importance") or 1),
                    memory.get("topics") or [],
                    memory.get("people") or [],
                    memory.get("projects") or [],
                    memory.get("decisions") or [],
                    memory.get("facts") or [],
                    memory.get("questions") or [],
                    int(memory.get("schemaVersion") or 1),
                    json.dumps(raw_memory if raw_memory is not None else memory),
                    _vec(embedding),
                    tsv_src,
                ),
            )
            row = await cur.fetchone()
            note_id = row["id"]

            for t in memory.get("tasks") or []:
                await cur.execute(
                    """
                    INSERT INTO tasks
                        (note_id, title, due_utc, date_precision,
                         original_time, confidence, type, recurrence)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        note_id,
                        (t.get("title") or "")[:500],
                        t.get("dueUtc") or None,
                        t.get("datePrecision") or "none",
                        t.get("originalTimeText") or "",
                        int(t.get("confidence") or 0),
                        t.get("type") or "todo",
                        normalise_recurrence(t.get("recurrence")),
                    ),
                )
        await conn.commit()
    return note_id


async def set_embedding(note_id: int, embedding: list[float]) -> None:
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE notes SET embedding = %s::real[] WHERE id = %s",
                (_vec(embedding), note_id),
            )
        await conn.commit()


async def recent_notes_page(limit: int = 50, offset: int = 0) -> tuple[list[dict], bool]:
    """Return (page, has_more) using limit+1 to avoid a count query."""
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                SELECT {NOTE_COLUMNS}, {TASKS_JSON}
                FROM notes n
                ORDER BY n.created_utc DESC, n.id DESC
                LIMIT %s OFFSET %s
                """,
                (limit + 1, offset),
            )
            rows = await cur.fetchall()
    return rows[:limit], len(rows) > limit


async def recent_notes(limit: int = 50, offset: int = 0):
    rows, _ = await recent_notes_page(limit=limit, offset=offset)
    return rows


async def get_note(note_id: int):
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                SELECT {NOTE_COLUMNS}, {TASKS_JSON}
                FROM notes n WHERE n.id = %s
                """,
                (note_id,),
            )
            return await cur.fetchone()


async def update_note(
    note_id: int,
    fields: dict[str, Any],
    *,
    embedding: list[float] | None = None,
    search_text: str,
) -> bool:
    """Apply editable note fields; refresh full-text index and optionally embedding."""
    sets: list[str] = []
    params: list[Any] = []
    for name, value in fields.items():
        column = _NOTE_FIELD_TO_COLUMN.get(name)
        if column is None:
            raise ValueError(f"unsupported note field: {name}")
        sets.append(f"{column} = %s")
        params.append(value)
    sets.append("search_tsv = to_tsvector('simple', %s)")
    params.append(search_text)
    sets.append("updated_utc = now()")
    sets.append("raw_memory = COALESCE(raw_memory, '{}'::jsonb) || %s::jsonb")
    params.append(json.dumps(fields))
    if embedding is not None:
        sets.append("embedding = %s::real[]")
        params.append(_vec(embedding))
    params.append(note_id)
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"UPDATE notes SET {', '.join(sets)} WHERE id = %s",
                params,
            )
            updated = cur.rowcount > 0
        await conn.commit()
    return updated


async def delete_note(note_id: int) -> bool:
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute("DELETE FROM notes WHERE id = %s RETURNING id", (note_id,))
            row = await cur.fetchone()
        await conn.commit()
    return row is not None


async def reclassify_note(
    note_id: int,
    memory: dict[str, Any],
    *,
    embedding: list[float] | None = None,
    search_text: str,
) -> bool:
    """Replace note fields and open tasks; keep completed tasks.

    Completed tasks survive reclassification (history is not lost). If the new
    memory contains a task with the same normalised title as a completed task,
    it is not inserted again.
    """
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT id FROM notes WHERE id = %s FOR UPDATE", (note_id,))
            if await cur.fetchone() is None:
                await conn.rollback()
                return False

            await cur.execute(
                "SELECT title FROM tasks WHERE note_id = %s AND status = 'done'",
                (note_id,),
            )
            done_titles = {_norm_title(r["title"]) for r in await cur.fetchall()}

            await cur.execute(
                "DELETE FROM tasks WHERE note_id = %s AND status = 'open'",
                (note_id,),
            )
            for t in memory.get("tasks") or []:
                title = (t.get("title") or "").strip()
                if not title:
                    continue
                if _norm_title(title) in done_titles:
                    continue
                await cur.execute(
                    """
                    INSERT INTO tasks
                        (note_id, title, due_utc, date_precision,
                         original_time, confidence, type, recurrence)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        note_id,
                        title[:500],
                        t.get("dueUtc") or None,
                        t.get("datePrecision") or "none",
                        t.get("originalTimeText") or "",
                        int(t.get("confidence") or 0),
                        t.get("type") or "todo",
                        normalise_recurrence(t.get("recurrence")),
                    ),
                )

            sets = [
                "title = %s", "summary = %s", "kind = %s", "language = %s",
                "importance = %s", "topics = %s", "people = %s", "projects = %s",
                "decisions = %s", "facts = %s", "questions = %s",
                "schema_version = %s", "raw_memory = %s::jsonb",
                "search_tsv = to_tsvector('simple', %s)",
                "updated_utc = now()",
            ]
            params: list[Any] = [
                (memory.get("title") or "")[:500],
                memory.get("summary") or "",
                memory.get("kind") or "thought",
                memory.get("language") or "en",
                int(memory.get("importance") or 1),
                memory.get("topics") or [],
                memory.get("people") or [],
                memory.get("projects") or [],
                memory.get("decisions") or [],
                memory.get("facts") or [],
                memory.get("questions") or [],
                int(memory.get("schemaVersion") or 1),
                json.dumps(memory),
                search_text,
            ]
            if embedding is not None:
                sets.append("embedding = %s::real[]")
                params.append(_vec(embedding))
            params.append(note_id)
            await cur.execute(
                f"UPDATE notes SET {', '.join(sets)} WHERE id = %s",
                params,
            )
        await conn.commit()
    return True


async def get_task(task_id: int):
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT t.*, n.title AS note_title, n.summary AS note_summary
                FROM tasks t LEFT JOIN notes n ON n.id = t.note_id
                WHERE t.id = %s
                """,
                (task_id,),
            )
            return await cur.fetchone()


async def update_task(task_id: int, fields: dict[str, Any]) -> bool:
    sets: list[str] = []
    params: list[Any] = []
    for name, value in fields.items():
        column = _TASK_FIELD_TO_COLUMN.get(name)
        if column is None:
            raise ValueError(f"unsupported task field: {name}")
        sets.append(f"{column} = %s")
        params.append(value)
    if "due_utc" in fields:
        # A moved due time is a fresh delivery window: clear both notification
        # channels and re-arm the watchdog so the new time is delivered and can
        # be warned about. A same-value PATCH must not reset delivery state (it
        # would duplicate reminders / watchdog follow-ups for the same due).
        # PostgreSQL evaluates all UPDATE right-hand sides against the old row,
        # so `due_utc IS DISTINCT FROM %s` compares the previous due to the new.
        sets.extend(
            [
                "notified_at = CASE WHEN due_utc IS DISTINCT FROM %s "
                "THEN NULL ELSE notified_at END",
                "device_notified_at = CASE WHEN due_utc IS DISTINCT FROM %s "
                "THEN NULL ELSE device_notified_at END",
                "device_unacked_warned_at = CASE WHEN due_utc IS DISTINCT FROM %s "
                "THEN NULL ELSE device_unacked_warned_at END",
            ]
        )
        params.extend([fields["due_utc"], fields["due_utc"], fields["due_utc"]])
    if not sets:
        return False
    params.append(task_id)
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"UPDATE tasks SET {', '.join(sets)} WHERE id = %s",
                params,
            )
            updated = cur.rowcount > 0
        await conn.commit()
    return updated


async def due_tasks(limit: int = 100):
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT t.*, n.title AS note_title, n.summary AS note_summary
                FROM tasks t JOIN notes n ON n.id = t.note_id
                WHERE t.status = 'open'
                  AND t.due_utc IS NOT NULL
                  AND t.due_utc <= now()
                  AND t.notified_at IS NULL
                ORDER BY t.due_utc ASC, t.id ASC
                LIMIT %s
                """,
                (limit,),
            )
            return await cur.fetchall()


async def all_tasks(status: str = "open", limit: int = 200):
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT t.*, n.title AS note_title, n.summary AS note_summary
                FROM tasks t JOIN notes n ON n.id = t.note_id
                WHERE t.status = %s
                ORDER BY t.due_utc NULLS LAST, t.created_utc DESC, t.id DESC
                LIMIT %s
                """,
                (status, limit),
            )
            return await cur.fetchall()


async def mark_notified(task_id: int):
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE tasks SET notified_at = now() WHERE id = %s", (task_id,)
            )
        await conn.commit()


async def set_task_status(task_id: int, status: str):
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE tasks SET status = %s WHERE id = %s", (status, task_id)
            )
        await conn.commit()


async def pending_for_device(limit: int = 20):
    """Reminders due now that the ESP32 has not yet been handed.

    Deliberately independent of `notified_at`: Telegram delivery and device
    delivery are separate channels. A task counts as pending for the device
    until `device_notified_at` is set, even if Telegram already pushed it.
    """
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT t.id, t.title, t.type, t.date_precision,
                       t.due_utc, t.original_time, t.confidence, t.recurrence
                FROM tasks t
                WHERE t.status = 'open'
                  AND t.due_utc IS NOT NULL
                  AND t.due_utc <= now()
                  AND t.device_notified_at IS NULL
                ORDER BY t.due_utc ASC, t.id ASC
                LIMIT %s
                """,
                (limit,),
            )
            return await cur.fetchall()


async def next_due_task_for_device():
    """Earliest future due task not yet handed to the device, with id/title.

    Same filter as `next_due_for_device`; used to tell the device what its
    next wake is about so it can show the reminder before any network call.
    """
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT id, title, due_utc
                FROM tasks
                WHERE status = 'open'
                  AND due_utc IS NOT NULL
                  AND device_notified_at IS NULL
                  AND due_utc > now()
                ORDER BY due_utc ASC, id ASC
                LIMIT 1
                """
            )
            row = await cur.fetchone()
            return dict(row) if row else None


async def next_due_for_device():
    """Earliest future due task not yet handed to the device (wake timer)."""
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT min(due_utc) AS next_due
                FROM tasks
                WHERE status = 'open'
                  AND due_utc IS NOT NULL
                  AND device_notified_at IS NULL
                  AND due_utc > now()
                """
            )
            row = await cur.fetchone()
            return row["next_due"] if row else None


async def mark_device_notified(task_id: int) -> bool:
    """Ack that the device has shown this reminder. Returns False if unknown id."""
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE tasks SET device_notified_at = now() "
                "WHERE id = %s AND device_notified_at IS NULL RETURNING id",
                (task_id,),
            )
            row = await cur.fetchone()
        await conn.commit()
    return row is not None


async def delete_task(task_id: int) -> bool:
    """Hard-delete a task row (open task, or the just-closed old occurrence)."""
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "DELETE FROM tasks WHERE id = %s RETURNING id",
                (task_id,),
            )
            row = await cur.fetchone()
        await conn.commit()
    return row is not None


async def delete_overdue_acknowledged_tasks() -> int:
    """Remove stale non-event task rows that were already handed to the device.

    Only non-recurring, open, non-event tasks whose due date is in the past and
    which the device already acknowledged are removed. Unacknowledged due
    reminders are left pending so the device can still show them; recurring
    tasks advance to their next occurrence instead of being deleted.
    """
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                DELETE FROM tasks
                WHERE status = 'open'
                  AND COALESCE(type, 'todo') <> 'event'
                  AND COALESCE(recurrence, '') = ''
                  AND due_utc IS NOT NULL
                  AND due_utc < now()
                  AND device_notified_at IS NOT NULL
                RETURNING id
                """
            )
            rows = await cur.fetchall()
        await conn.commit()
    return len(rows or [])


async def unacked_device_reminders(min_age_seconds: int, limit: int = 20):
    """Due reminders still not acked by the device after the grace period.

    Only tasks whose Telegram notification is at least the grace period old are
    considered: the watchdog is a follow-up to a notification the user already
    received, never a second "first" message. The sentinel column keeps it from
    firing twice for the same due time.
    """
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT t.id, t.title, t.type, t.due_utc, t.recurrence,
                       n.title AS note_title, n.summary AS note_summary
                FROM tasks t JOIN notes n ON n.id = t.note_id
                WHERE t.status = 'open'
                  AND t.due_utc IS NOT NULL
                  AND t.notified_at IS NOT NULL
                  AND t.device_notified_at IS NULL
                  AND t.device_unacked_warned_at IS NULL
                  AND t.due_utc <= now() - (%s * interval '1 second')
                  AND t.notified_at <= now() - (%s * interval '1 second')
                ORDER BY t.due_utc ASC, t.id ASC
                LIMIT %s
                """,
                (min_age_seconds, min_age_seconds, limit),
            )
            return await cur.fetchall()


async def mark_device_unacked_warned(task_id: int) -> bool:
    """Record that the Telegram 'device hasn't picked it up' follow-up was sent."""
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE tasks SET device_unacked_warned_at = now() "
                "WHERE id = %s AND device_unacked_warned_at IS NULL RETURNING id",
                (task_id,),
            )
            row = await cur.fetchone()
        await conn.commit()
    return row is not None


async def insert_device_health(fields: dict[str, Any]) -> int:
    """Store one device health snapshot (one row per wake)."""
    try:
        raw_json = json.dumps(fields.get("raw") or {})
    except (TypeError, ValueError, RecursionError):
        # Never let odd telemetry raw data break the insert; parsed columns win.
        raw_json = "{}"
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO device_health
                    (firmware, battery_pct, rssi, wake_cause, wake_cause_code,
                     next_reminder, sleep_next_reminder, sleep_wait_sec, sleep_arm,
                     free_heap, uptime_ms, raw)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                RETURNING id
                """,
                (
                    fields.get("firmware") or "",
                    fields.get("battery_pct"),
                    fields.get("rssi"),
                    fields.get("wake_cause") or "",
                    fields.get("wake_cause_code"),
                    fields.get("next_reminder"),
                    fields.get("sleep_next_reminder"),
                    fields.get("sleep_wait_sec"),
                    fields.get("sleep_arm") or "",
                    fields.get("free_heap"),
                    fields.get("uptime_ms"),
                    raw_json,
                ),
            )
            row = await cur.fetchone()
        await conn.commit()
    return row["id"]


async def latest_device_health():
    """Most recent device health snapshot, or None before the first wake."""
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT * FROM device_health "
                "ORDER BY received_utc DESC, id DESC LIMIT 1"
            )
            return await cur.fetchone()


async def device_health_history(limit: int = 20):
    """Recent device health snapshots, newest first (PWA history table)."""
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT * FROM device_health "
                "ORDER BY received_utc DESC, id DESC LIMIT %s",
                (limit,),
            )
            return list(await cur.fetchall())


async def complete_occurrence(
    task_id: int,
    *,
    next_due: datetime | None,
    device_ack: bool = False,
    telegram_sent: bool = False,
) -> dict[str, int | None] | None:
    """Mark an open task done and, when recurring, create the next occurrence.

    Used by web "done", device acknowledgement and Telegram delivery. The old
    row is kept as history (status=done); the new row is open with no
    notifications. Returns None if the task is missing or not open.
    """
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT * FROM tasks WHERE id = %s FOR UPDATE", (task_id,))
            row = await cur.fetchone()
            if row is None or row["status"] != "open":
                await conn.rollback()
                return None

            sets = ["status = 'done'"]
            if device_ack:
                sets.append("device_notified_at = now()")
            if telegram_sent:
                sets.append("notified_at = now()")
            await cur.execute(
                f"UPDATE tasks SET {', '.join(sets)} WHERE id = %s", (task_id,)
            )

            new_id: int | None = None
            recurrence = row.get("recurrence") or ""
            if next_due is not None and recurrence:
                precision = "day" if (row.get("date_precision") or "") == "day" else "time"
                await cur.execute(
                    """
                    INSERT INTO tasks
                        (note_id, title, due_utc, date_precision, original_time,
                         confidence, type, recurrence, status)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'open')
                    RETURNING id
                    """,
                    (
                        row.get("note_id"),
                        row["title"],
                        next_due,
                        precision,
                        row.get("original_time") or "",
                        int(row.get("confidence") or 0),
                        row.get("type") or "todo",
                        recurrence,
                    ),
                )
                inserted = await cur.fetchone()
                new_id = inserted["id"] if inserted else None
        await conn.commit()
    return {"old_id": task_id, "new_id": new_id}


async def snooze_task(task_id: int, due_utc: datetime) -> bool:
    """Move an open task's due time into the future and clear both channels."""
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE tasks
                SET due_utc = %s,
                    date_precision = 'time',
                    status = 'open',
                    notified_at = NULL,
                    device_notified_at = NULL,
                    device_unacked_warned_at = NULL
                WHERE id = %s AND status = 'open'
                """,
                (due_utc, task_id),
            )
            updated = cur.rowcount > 0
        await conn.commit()
    return updated


async def search_lexical(q: str, limit: int = 20):
    """FTS over notes and task titles, with prefix matching for typeahead."""
    preq = _prefix_tsquery(q)
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                WITH p AS (
                    SELECT websearch_to_tsquery('simple', %s) AS webq,
                           CASE WHEN %s <> '' THEN to_tsquery('simple', %s) ELSE NULL END AS preq
                )
                SELECT {NOTE_COLUMNS},
                       {TASKS_JSON},
                       (COALESCE(ts_rank_cd(n.search_tsv, p.webq), 0)
                        + COALESCE(ts_rank_cd(n.search_tsv, p.preq), 0)) AS rank
                FROM notes n CROSS JOIN p
                WHERE (p.preq IS NOT NULL AND n.search_tsv @@ p.preq)
                   OR (numnode(p.webq) > 0 AND n.search_tsv @@ p.webq)
                   OR (p.preq IS NOT NULL AND EXISTS (
                        SELECT 1 FROM tasks tt
                        WHERE tt.note_id = n.id
                          AND to_tsvector('simple', tt.title) @@ p.preq))
                   OR (numnode(p.webq) > 0 AND EXISTS (
                        SELECT 1 FROM tasks tt
                        WHERE tt.note_id = n.id
                          AND to_tsvector('simple', tt.title) @@ p.webq))
                ORDER BY rank DESC, n.created_utc DESC, n.id DESC
                LIMIT %s
                """,
                (q, preq, preq, limit),
            )
            return await cur.fetchall()


async def search_semantic(embedding: list[float], limit: int = 20):
    """Cosine similarity computed in SQL over REAL[] — no pgvector needed.

    Vectors are L2-normalised by `ai.embed`, so the dot product IS cosine
    similarity (higher = closer). Do not subtract from 1: that is distance and
    would rank the least-similar notes first.
    """
    if not embedding:
        return []
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                SELECT {NOTE_COLUMNS},
                       {TASKS_JSON},
                       (
                           SELECT COALESCE(SUM(a * b), 0)
                           FROM unnest(n.embedding, %s::real[]) AS t(a, b)
                       ) AS similarity
                FROM notes n
                WHERE n.embedding IS NOT NULL
                ORDER BY similarity DESC, n.created_utc DESC, n.id DESC
                LIMIT %s
                """,
                (_vec(embedding), limit),
            )
            return await cur.fetchall()


async def search_hybrid(q: str, embedding: list[float] | None, limit: int = 20):
    """Merge lexical and semantic candidates with reciprocal-rank fusion."""
    candidate_limit = min(max(limit * 3, 30), 200)
    if embedding:
        lex_rows, sem_rows = await asyncio.gather(
            search_lexical(q, candidate_limit),
            search_semantic(embedding, candidate_limit),
        )
    else:
        lex_rows, sem_rows = await search_lexical(q, candidate_limit), []

    scores: dict[int, float] = {}
    merged: dict[int, dict] = {}
    for rows in (lex_rows, sem_rows):
        for rank, row in enumerate(rows, start=1):
            note_id = row["id"]
            scores[note_id] = scores.get(note_id, 0.0) + 1.0 / (60 + rank)
            merged.setdefault(note_id, row)

    def sort_key(row: dict) -> tuple[float, float]:
        created = row.get("created_utc")
        stamp = created.timestamp() if created is not None else 0.0
        return (-scores[row["id"]], -stamp)

    return sorted(merged.values(), key=sort_key)[:limit]


# ─────────────────────── idempotency replay cache ───────────────────────

async def get_idempotency(key: str) -> dict | None:
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT response FROM idempotency_keys "
                "WHERE key = %s AND expires_utc > now()",
                (key,),
            )
            row = await cur.fetchone()
    return row["response"] if row else None


async def put_idempotency(
    key: str, endpoint: str, response: dict, ttl_seconds: int
) -> None:
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "DELETE FROM idempotency_keys WHERE expires_utc < now() - interval '1 day'"
            )
            await cur.execute(
                """
                INSERT INTO idempotency_keys (key, endpoint, response, created_utc, expires_utc)
                VALUES (%s, %s, %s::jsonb, now(), now() + (%s * interval '1 second'))
                ON CONFLICT (key) DO UPDATE SET
                    endpoint = EXCLUDED.endpoint,
                    response = EXCLUDED.response,
                    created_utc = now(),
                    expires_utc = EXCLUDED.expires_utc
                """,
                (key, endpoint, json.dumps(response), ttl_seconds),
            )
        await conn.commit()


@asynccontextmanager
async def advisory_lock(key: str):
    """Serialize work for a key across async tasks and processes."""
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,)
            )
        try:
            yield
        except BaseException:
            await conn.rollback()
            raise
        else:
            await conn.commit()


# ─────────────────────── backfill helpers ───────────────────────

async def notes_for_backfill(force: bool = False):
    """Rows needed to (re)compute embeddings; `force` includes embedded notes."""
    where = "" if force else "WHERE embedding IS NULL"
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                SELECT id, transcript, title, summary, topics, people, projects
                FROM notes n {where}
                ORDER BY id ASC
                """
            )
            return await cur.fetchall()
