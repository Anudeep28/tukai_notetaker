"""Shared capture pipeline: classify -> optional schema filter -> embed -> store."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from . import ai, db
from .config import get_settings
from .recurrence import normalise_recurrence

log = logging.getLogger(__name__)


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalise_memory_tasks(memory: dict[str, Any]) -> dict[str, Any]:
    """Defensive normalisation for fake/provider memory that bypassed ai._normalise."""
    tasks = memory.get("tasks")
    if isinstance(tasks, list):
        for task in tasks:
            if isinstance(task, dict):
                task["recurrence"] = normalise_recurrence(task.get("recurrence"))
    return memory


def filter_to_schema(memory: dict[str, Any], schema: Any) -> dict[str, Any]:
    """Drop keys the device's strict JSON schema did not ask for."""
    if isinstance(schema, dict):
        allowed = set((schema.get("properties") or {}).keys())
        if allowed:
            return {k: v for k, v in memory.items() if k in allowed}
    return memory


async def _embed_memory(transcript: str, memory: dict[str, Any]) -> list[float] | None:
    text = ai.memory_text(transcript, memory)
    if not text:
        return None
    try:
        return await ai.embed(text)
    except Exception:
        log.exception("embedding failed; storing note without an embedding")
        return None


async def classify_and_store(
    transcript: str,
    *,
    source: str,
    schema: Any = None,
) -> tuple[int, dict[str, Any], bool]:
    """The single ingestion path shared by device and web captures."""
    s = get_settings()
    memory = await ai.classify(transcript, now_utc_iso(), s.timezone)
    if schema is not None:
        memory = filter_to_schema(memory, schema)
    memory = _normalise_memory_tasks(memory)
    vec = await _embed_memory(transcript, memory)
    note_id = await db.insert_note(
        transcript=transcript,
        memory=memory,
        source=source,
        embedding=vec,
        search_text=ai.memory_text(transcript, memory),
    )
    return note_id, memory, bool(vec)


def _merged_memory(note: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "title", "summary", "kind", "importance", "topics", "people",
        "projects", "decisions", "facts", "questions",
    )
    merged = {k: note.get(k) for k in keys}
    merged.update(fields)
    return merged


async def update_note_fields(
    note_id: int, fields: dict[str, Any]
) -> dict[str, Any] | None:
    """Apply an edit, refresh the full-text index and recompute the embedding."""
    note = await db.get_note(note_id)
    if note is None:
        return None
    merged = _merged_memory(note, fields)
    transcript = note.get("transcript") or ""
    search_text = ai.memory_text(transcript, merged)
    vec = await _embed_memory(transcript, merged)
    updated = await db.update_note(
        note_id, fields, embedding=vec, search_text=search_text
    )
    if not updated:
        return None
    return await db.get_note(note_id)


async def reclassify_note(note_id: int) -> dict[str, Any] | None:
    """Re-run classification on the stored transcript, keeping completed tasks."""
    note = await db.get_note(note_id)
    if note is None:
        return None
    s = get_settings()
    transcript = note.get("transcript") or ""
    memory = await ai.classify(transcript, now_utc_iso(), s.timezone)
    memory = _normalise_memory_tasks(memory)
    vec = await _embed_memory(transcript, memory)
    ok = await db.reclassify_note(
        note_id,
        memory,
        embedding=vec,
        search_text=ai.memory_text(transcript, memory),
    )
    if not ok:
        return None
    return await db.get_note(note_id)


async def backfill_embeddings(force: bool = False) -> int:
    """Embed notes missing an embedding (or all notes when force=True)."""
    rows = await db.notes_for_backfill(force=force)
    count = 0
    for row in rows:
        memory = {
            "title": row.get("title") or "",
            "summary": row.get("summary") or "",
            "topics": row.get("topics") or [],
            "people": row.get("people") or [],
            "projects": row.get("projects") or [],
        }
        text = ai.memory_text(row.get("transcript") or "", memory)
        if not text:
            log.warning("skipping note #%s: no text to embed", row["id"])
            continue
        vec = await ai.embed(text)
        if not vec:
            log.warning("skipping note #%s: empty embedding", row["id"])
            continue
        await db.set_embedding(row["id"], vec)
        count += 1
        if count % 25 == 0:
            log.info("backfilled %d/%d embedding(s)", count, len(rows))
    return count
