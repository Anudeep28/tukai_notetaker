"""Grounded Ask: retrieve notes/tasks and answer through DeepSeek.

Device Ask keeps the firmware's `pala_action_response` contract untouched; the
retrieved server context is additive and device-returned ids are not rewritten
(firmware may supply its own memory context). Web Ask validates citations and
task ids against what was actually retrieved.
"""
from __future__ import annotations

import logging
from typing import Any

from . import ai, db
from .config import get_settings

log = logging.getLogger("notetaker.ask")

ASK_NOTE_LIMIT = 5
ASK_TASK_LIMIT = 12
ASK_ACTION_TYPES = ("none", "complete_task", "complete_today", "complete_all", "clarify")

WEB_ASK_INSTRUCTIONS = """You are the user's private notetaker. Answer the question using ONLY the supplied Server notes and open tasks (and any context included in the question). If the archive does not contain the answer, say you couldn't find it and set found=false. Do not invent facts, dates, tasks or note ids.

When the user clearly asks to complete work:
- use "complete_task" with the matching taskIds for one specific task,
- "complete_today" for tasks due today,
- "complete_all" for all open tasks,
- use "clarify" when the request is ambiguous or no valid task is listed.
Only use task ids that appear under Server tasks. Cite the server note ids you relied on in sourceNoteIds. Keep the answer concise and speakable."""


def extract_query(prompt: str) -> str:
    """Best-effort extraction of the user's question from a device prompt."""
    text = (prompt or "").strip()
    if not text:
        return ""
    # Device Ask prompts use "User utterance:" and then append open-task and
    # memory sections. Stop at those sections so the retrieval query is the
    # spoken question, not the tail of the prompt.
    for marker in ("User utterance:", "Question:", "User question:", "question:", "Ask:", "ASK:"):
        if marker in text:
            candidate = text.split(marker, 1)[1].strip()
            for terminator in (
                "\nOPEN TASKS (authoritative):",
                "\nRelevant memories:",
                "\n\n",
            ):
                candidate = candidate.split(terminator, 1)[0].strip()
            if candidate:
                return candidate[:500]
    lines = [line.strip() for line in text.splitlines() if "?" in line and line.strip()]
    if lines:
        return lines[-1][:500]
    return text[-500:].strip()


def _iso_z(value: Any) -> str | None:
    from datetime import datetime, timezone

    if value is None:
        return None
    if isinstance(value, str):
        return value
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def retrieve(question: str) -> dict[str, Any]:
    """Hybrid-retrieve notes + open tasks for grounding. Never raises."""
    question = (question or "").strip()
    if not question:
        return {"notes": [], "tasks": [], "note_ids": [], "task_ids": [], "context": ""}

    embedding: list[float] | None = None
    try:
        embedding = await ai.embed(question)
    except Exception:
        log.warning("ask retrieval embedding failed; falling back to keyword search", exc_info=True)

    notes: list[dict[str, Any]] = []
    try:
        notes = await db.search_hybrid(question, embedding, limit=ASK_NOTE_LIMIT)
    except Exception:
        log.warning("ask note retrieval failed", exc_info=True)

    try:
        open_tasks = await db.all_tasks(status="open", limit=ASK_TASK_LIMIT)
    except Exception:
        log.warning("ask task retrieval failed", exc_info=True)
        open_tasks = []

    # Prefer tasks belonging to the retrieved notes, then fill with the
    # soonest open tasks so action ids and "what's due" questions have context.
    task_map: dict[int, dict[str, Any]] = {}
    for note in notes:
        for task in note.get("tasks") or []:
            if task.get("status") == "open":
                task_map.setdefault(task["id"], task)
    for task in open_tasks:
        task_map.setdefault(task["id"], task)
    tasks = list(task_map.values())[:ASK_TASK_LIMIT]
    task_ids = [str(t["id"]) for t in tasks]
    note_ids = [int(n["id"]) for n in notes]

    lines: list[str] = []
    if notes:
        lines.append("Server notes (cite ids in sourceNoteIds):")
        for n in notes:
            summary = str(n.get("summary") or "").replace("\n", " ")[:280]
            lines.append(
                f"- [note {n['id']} | {n.get('kind') or 'thought'}] "
                f"{n.get('title') or 'Untitled'} — {summary}"
            )
    if tasks:
        lines.append("Server tasks (use only these ids in taskIds):")
        for t in tasks:
            due = _iso_z(t.get("due_utc")) or "no due date"
            said = str(t.get("original_time") or "").replace("\n", " ")[:80]
            lines.append(
                f"- [task {t['id']} | {t.get('type') or 'todo'}] {t.get('title') or 'Untitled'} "
                f"(due {due}{'; said: ' + said if said else ''})"
            )
    context = "\n".join(lines)
    return {
        "notes": notes,
        "tasks": tasks,
        "note_ids": note_ids,
        "task_ids": task_ids,
        "context": context,
    }


def augment_prompt(prompt: str, context: dict[str, Any]) -> str:
    """Append server context to a prompt; unchanged when there is nothing to add."""
    context_text = (context or {}).get("context") or ""
    if not context_text:
        return prompt
    return (
        f"{prompt}\n\n"
        "--- Server context retrieved from the user's archive ---\n"
        f"{context_text}\n"
        "--- End server context ---\n"
        "Use the server context above when it is relevant to the question. "
        "Cite server note ids in sourceNoteIds and only use listed Server task ids in taskIds."
    )


def validate_web_answer(raw: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Filter citations/actions to retrieved ids and compute `found`."""
    allowed_notes = {int(i) for i in context.get("note_ids") or []}
    allowed_tasks = {str(i) for i in context.get("task_ids") or []}

    sources: list[int] = []
    raw_sources = raw.get("sourceNoteIds") if isinstance(raw.get("sourceNoteIds"), list) else []
    for item in raw_sources:
        try:
            note_id = int(item)
        except (TypeError, ValueError):
            continue
        if note_id in allowed_notes and note_id not in sources:
            sources.append(note_id)
        if len(sources) >= 6:
            break

    task_ids: list[str] = []
    raw_tasks = raw.get("taskIds") if isinstance(raw.get("taskIds"), list) else []
    for item in raw_tasks:
        if not isinstance(item, (str, int)):
            continue
        task_id = str(item)
        if task_id in allowed_tasks and task_id not in task_ids:
            task_ids.append(task_id)
        if len(task_ids) >= 20:
            break

    action = str(raw.get("action") or "none").strip().lower()
    if action not in ASK_ACTION_TYPES:
        action = "none"
    if action in ("complete_task", "complete_today", "complete_all") and not task_ids:
        action = "clarify"

    answer = str(raw.get("answer") or "").strip()
    if not answer:
        answer = "I couldn't find anything about that in your notes."
        if action != "clarify":
            action = "none"
        found = False
    else:
        found = bool(sources or task_ids)

    note_map = {int(n["id"]): n for n in context.get("notes") or []}
    source_payload = [
        {
            "id": note_id,
            "title": note_map[note_id].get("title") or "Untitled",
            "kind": note_map[note_id].get("kind") or "thought",
            "summary": note_map[note_id].get("summary") or "",
        }
        for note_id in sources
        if note_id in note_map
    ]
    return {
        "answer": answer,
        "action": action,
        "taskIds": task_ids,
        "found": found,
        "sourceNoteIds": sources,
        "sources": source_payload,
    }


async def answer_device(instructions: str, prompt: str) -> dict[str, Any]:
    """Device Ask: additive server context; response shape and ids untouched."""
    query = extract_query(prompt)
    context = await retrieve(query)
    augmented = augment_prompt(prompt, context)
    return await ai.answer_action(instructions or "", augmented)


async def answer_web(question: str) -> dict[str, Any]:
    """Web Ask: retrieve, answer, validate citations/tasks."""
    context = await retrieve(question)
    augmented = augment_prompt(question, context)
    raw = await ai.answer_action(WEB_ASK_INSTRUCTIONS, augmented)
    return validate_web_answer(raw, context)
