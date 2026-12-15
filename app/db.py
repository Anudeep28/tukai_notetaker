"""Postgres schema + helpers. Mirrors Pala's BrainMemory struct.

Embeddings are stored as REAL[] (no pgvector extension required) and cosine
similarity is computed in SQL. Fine for a personal archive up to ~50k notes.
"""
import json
import logging
from contextlib import asynccontextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row

from .config import get_settings

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id              BIGSERIAL PRIMARY KEY,
    created_utc     TIMESTAMPTZ NOT NULL DEFAULT now(),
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
    notified_at     TIMESTAMPTZ,
    device_notified_at TIMESTAMPTZ,
    created_utc     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS tasks_due_idx ON tasks (due_utc)
    WHERE status = 'open' AND due_utc IS NOT NULL;
CREATE INDEX IF NOT EXISTS tasks_note_idx ON tasks (note_id);

CREATE TABLE IF NOT EXISTS settings_kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def fix_dsn(url: str) -> str:
    """Normalise the SQLAlchemy 'postgres' alias to a psycopg DSN."""
    prefix = "postgres" + "://"
    if url.startswith(prefix):
        return "postgresql" + "://" + url[len(prefix):]
    return url


@asynccontextmanager
async def get_conn():
    s = get_settings()
    conn = await psycopg.AsyncConnection.connect(
        fix_dsn(s.database_url), row_factory=dict_row, autocommit=False
    )
    try:
        yield conn
    finally:
        await conn.close()


async def init_db() -> None:
    s = get_settings()
    conn = await psycopg.AsyncConnection.connect(fix_dsn(s.database_url))
    try:
        async with conn.cursor() as cur:
            await cur.execute(SCHEMA)
            # Idempotent column migrations for tables that predate the column.
            # CREATE TABLE IF NOT EXISTS does NOT add columns to existing tables.
            await cur.execute(
                "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS "
                "device_notified_at TIMESTAMPTZ"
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


async def insert_note(
    *,
    transcript: str,
    memory: dict[str, Any],
    source: str = "device",
    embedding: list[float] | None = None,
    raw_memory: dict | None = None,
) -> int:
    """Insert one note plus its tasks atomically. Returns the new note id."""
    tsv_src = " ".join(
        filter(
            None,
            [
                memory.get("title", ""),
                memory.get("summary", ""),
                transcript,
                " ".join(memory.get("topics") or []),
                " ".join(memory.get("people") or []),
            ],
        )
    )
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
                         original_time, confidence, type)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        note_id,
                        (t.get("title") or "")[:500],
                        t.get("dueUtc") or None,
                        t.get("datePrecision") or "none",
                        t.get("originalTimeText") or "",
                        int(t.get("confidence") or 0),
                        t.get("type") or "todo",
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


async def recent_notes(limit: int = 50, offset: int = 0):
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT n.*, COALESCE(
                    json_agg(t.* ORDER BY t.due_utc NULLS LAST)
                    FILTER (WHERE t.id IS NOT NULL), '[]') AS tasks
                FROM notes n LEFT JOIN tasks t ON t.note_id = n.id
                GROUP BY n.id
                ORDER BY n.created_utc DESC
                LIMIT %s OFFSET %s
                """,
                (limit, offset),
            )
            return await cur.fetchall()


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
                ORDER BY t.due_utc ASC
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
                ORDER BY t.due_utc NULLS LAST, t.created_utc DESC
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
                       t.due_utc, t.original_time, t.confidence
                FROM tasks t
                WHERE t.status = 'open'
                  AND t.due_utc IS NOT NULL
                  AND t.due_utc <= now()
                  AND t.device_notified_at IS NULL
                ORDER BY t.due_utc ASC
                LIMIT %s
                """,
                (limit,),
            )
            return await cur.fetchall()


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


async def search_lexical(q: str, limit: int = 20):
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT n.*, ts_rank(n.search_tsv, plainto_tsquery('simple', %s)) AS rank
                FROM notes n
                WHERE n.search_tsv @@ plainto_tsquery('simple', %s)
                ORDER BY rank DESC, n.created_utc DESC
                LIMIT %s
                """,
                (q, q, limit),
            )
            return await cur.fetchall()


async def search_semantic(embedding: list[float], limit: int = 20):
    """Cosine similarity computed in SQL over REAL[] — no pgvector needed."""
    async with get_conn() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT n.*,
                       1 - (
                           SELECT SUM(a * b)
                           FROM unnest(n.embedding, %s::real[]) AS t(a, b)
                       ) AS similarity
                FROM notes n
                WHERE n.embedding IS NOT NULL
                ORDER BY similarity DESC
                LIMIT %s
                """,
                (_vec(embedding), limit),
            )
            return await cur.fetchall()
