"""AI layer: ElevenLabs STT -> DeepSeek classify -> local sentence-transformers embed."""
import asyncio
import json
import logging
import random
import re
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .config import get_settings
from .recurrence import first_occurrence, normalise_recurrence

log = logging.getLogger(__name__)

KINDS = ["thought", "idea", "task", "event", "decision", "question", "reference"]

# Transient upstream failures worth retrying. 4xx other than 429 are permanent.
_RETRY_STATUS = {429, 500, 502, 503, 504}
_MAX_ATTEMPTS = 3


async def _sleep_before_retry(attempt: int, resp: httpx.Response | None = None) -> None:
    delay = min(4.0, 0.5 * (2**attempt))
    if resp is not None:
        retry_after = resp.headers.get("retry-after")
        if retry_after:
            try:
                delay = min(4.0, max(0.0, float(retry_after)))
            except ValueError:
                pass
    await asyncio.sleep(delay + random.uniform(0, 0.15))


async def _post_with_retry(
    client: httpx.AsyncClient, url: str, **kwargs: Any
) -> httpx.Response:
    """POST with bounded retries for network errors, 429 and 5xx."""
    last_exc: Exception | None = None
    for attempt in range(_MAX_ATTEMPTS):
        try:
            resp = await client.post(url, **kwargs)
        except httpx.TransportError as exc:
            last_exc = exc
            if attempt == _MAX_ATTEMPTS - 1:
                raise
            await _sleep_before_retry(attempt)
            continue
        if resp.status_code not in _RETRY_STATUS or attempt == _MAX_ATTEMPTS - 1:
            return resp
        await _sleep_before_retry(attempt, resp)
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("upstream request failed without a response")

# --- lazy-loaded local embedding model (no API cost, fully private) ---
_embedder = None
_embed_lock = asyncio.Lock()


def _load_embedder():
    global _embedder
    if _embedder is None:
        from sentence_transformers import SentenceTransformer

        s = get_settings()
        log.info("loading embedding model %s", s.embedding_model)
        _embedder = SentenceTransformer(s.embedding_model)
        log.info("embedding model ready (dim=%d)", _embedder.get_sentence_embedding_dimension())
    return _embedder


async def embed(text: str) -> list[float] | None:
    """256-dim embedding. all-MiniLM-L6-v2 is 384-dim; we truncate to 256
    so the vector column matches the device's expected dimension, then
    L2-renormalise so cosine similarity stays meaningful."""
    if not text.strip():
        return None
    async with _embed_lock:
        model = await asyncio.to_thread(_load_embedder)
        vec = await asyncio.to_thread(
            lambda: model.encode(text, normalize_embeddings=True).tolist()
        )
    s = get_settings()
    v = vec[: s.embedding_dim]
    norm = sum(x * x for x in v) ** 0.5 or 1.0
    return [x / norm for x in v]


def memory_text(transcript: str, memory: dict[str, Any]) -> str:
    """Text used for both full-text indexing and semantic embeddings."""
    parts = [
        memory.get("title") or "",
        memory.get("summary") or "",
        transcript or "",
        " ".join(memory.get("topics") or []),
        " ".join(memory.get("people") or []),
        " ".join(memory.get("projects") or []),
    ]
    return "\n".join(p for p in parts if p).strip()


# --- ElevenLabs speech-to-text ---
async def transcribe(
    audio: bytes,
    filename: str = "note.wav",
    content_type: str | None = None,
) -> str:
    s = get_settings()
    if not s.elevenlabs_api_key:
        raise RuntimeError("ELEVENLABS_API_KEY not configured")

    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await _post_with_retry(
            client,
            "https://api.elevenlabs.io/v1/speech-to-text",
            headers={"xi-api-key": s.elevenlabs_api_key},
            files={"file": (filename, audio, content_type or "audio/wav")},
            data={"model_id": s.elevenlabs_stt_model},
        )
    if resp.status_code >= 300:
        log.error("elevenlabs %s: %s", resp.status_code, resp.text[:400])
        raise RuntimeError(f"ElevenLabs HTTP {resp.status_code}")
    payload = resp.json()
    return (payload.get("text") or "").strip()


# --- DeepSeek classification ---
CLASSIFY_SYSTEM = """You convert a spoken voice memo into structured JSON.

Rules:
- "kind" must be exactly one of: thought, idea, task, event, decision, question, reference
- "title": specific, short, max 60 chars
- "summary": 1-2 compact factual sentences
- "importance": integer 0-3 (0 trivial, 3 critical)
- "topics"/"people"/"projects": short lowercase keyword arrays, max 5 each, [] if none
- "tasks": ONLY for real actionable items, max 8. Empty array if none.
  Each task: title, dueUtc (ISO-8601 Zulu or "" if no date), type (todo|event|reminder),
  datePrecision (none|day|time), originalTimeText (the phrase the user actually said,
  e.g. "tomorrow at 5"), confidence (0-100),
  recurrence (none|daily|weekdays|weekly|monthly)
- Resolve relative dates against the supplied "Now" timestamp and the supplied timezone.
- If a due date has a time, datePrecision="time". If only a day, "day".
- "recurrence": "daily" for every day, "weekdays" for every weekday/Mon-Fri,
  "weekly" for every week or every named weekday ("every Monday"), "monthly" for
  every month; "none" when the task does not repeat.
- Recurring tasks need dueUtc for their first occurrence. If a recurring phrase
  has no explicit time, use datePrecision="day" and resolve the first local date.
- For date-only tasks, set datePrecision="day"; the server applies the user's
  default reminder hour (given in the user message).
- Never invent dates that were not stated or clearly implied.

Return ONLY the JSON object, no prose, no markdown fences."""


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if not m:
            raise
        return json.loads(m.group(0))


def _normalise(
    mem: dict[str, Any],
    transcript: str,
    *,
    tz: str = "Asia/Kolkata",
    default_hour: int = 9,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    kind = (mem.get("kind") or "thought").strip().lower()
    if kind not in KINDS:
        kind = "thought"

    def slist(v, cap=8):
        if not isinstance(v, list):
            return []
        out = [str(x).strip() for x in v if str(x).strip()]
        return out[:cap]

    mem["kind"] = kind
    mem["title"] = (mem.get("title") or transcript[:60] or "Untitled").strip()[:200]
    mem["summary"] = (mem.get("summary") or transcript).strip()[:2000]
    try:
        imp = int(mem.get("importance", 1))
    except (TypeError, ValueError):
        imp = 1
    mem["importance"] = max(0, min(3, imp))
    mem["language"] = (mem.get("language") or "en").strip()[:8] or "en"
    for f in ("topics", "people", "projects", "decisions", "facts", "questions"):
        mem[f] = slist(mem.get(f))

    try:
        zone = ZoneInfo(tz)
    except Exception:
        zone = timezone.utc
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    tasks = []
    for t in mem.get("tasks") or []:
        if not isinstance(t, dict) or not (t.get("title") or "").strip():
            continue
        ttype = (t.get("type") or "todo").strip().lower()
        if ttype not in ("todo", "event", "reminder"):
            ttype = "todo"
        prec = (t.get("datePrecision") or "none").strip().lower()
        if prec not in ("none", "day", "time"):
            prec = "none"
        rec = normalise_recurrence(t.get("recurrence"))
        due = (t.get("dueUtc") or "").strip()
        due_dt: datetime | None = None
        if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", due):
            try:
                due_dt = datetime.strptime(due, "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=timezone.utc
                )
            except ValueError:
                due_dt = None
        if due_dt is None:
            due = ""
        elif prec == "day":
            # Date-only reminders should fire at the configured local hour, not
            # whatever UTC instant the model happened to pick.
            local = due_dt.astimezone(zone).replace(
                hour=default_hour, minute=0, second=0, microsecond=0
            )
            due_dt = local.astimezone(timezone.utc)
            due = due_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        elif prec == "none":
            prec = "time"

        # Recurring phrase with no resolved first date: fall back to the first
        # local occurrence at the default hour so it can still remind.
        if not due_dt and rec:
            fallback = first_occurrence(
                rec, after=now, timezone_name=tz, hour=default_hour
            )
            if fallback is not None:
                due_dt = fallback
                due = fallback.strftime("%Y-%m-%dT%H:%M:%SZ")
                if prec == "none":
                    prec = "day"
        if not due_dt:
            due = ""
            prec = "none"
            rec = ""

        try:
            conf = int(t.get("confidence") or 0)
        except (TypeError, ValueError):
            conf = 0
        tasks.append(
            {
                "title": t["title"].strip()[:300],
                "dueUtc": due,
                "type": ttype,
                "datePrecision": prec,
                "originalTimeText": (t.get("originalTimeText") or "").strip()[:100],
                "confidence": max(0, min(100, conf)),
                "recurrence": rec,
            }
        )
    mem["tasks"] = tasks[:8]
    mem["schemaVersion"] = 1
    return mem


async def classify(transcript: str, now_iso: str, tz: str) -> dict[str, Any]:
    s = get_settings()
    if not s.deepseek_api_key:
        raise RuntimeError("DEEPSEEK_API_KEY not configured")

    user = (
        f"Now (UTC): {now_iso}\n"
        f"User timezone: {tz}\n"
        f"Default reminder hour (local): {s.default_reminder_hour:02d}:00\n"
        f"Voice memo transcript:\n{transcript}"
    )
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await _post_with_retry(
            client,
            f"{s.deepseek_base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {s.deepseek_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": s.deepseek_model,
                "messages": [
                    {"role": "system", "content": CLASSIFY_SYSTEM},
                    {"role": "user", "content": user},
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0.2,
                "max_tokens": 2000,
            },
        )
    if resp.status_code >= 300:
        log.error("deepseek %s: %s", resp.status_code, resp.text[:400])
        raise RuntimeError(f"DeepSeek HTTP {resp.status_code}")

    content = resp.json()["choices"][0]["message"]["content"]
    try:
        now = datetime.strptime(now_iso, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except (TypeError, ValueError):
        now = datetime.now(timezone.utc)
    return _normalise(
        _extract_json(content),
        transcript,
        tz=tz,
        default_hour=s.default_reminder_hour,
        now_utc=now,
    )


# --- Ask: answer the device's knowledge question from supplied memories ---
ACTION_TYPES = ("none", "complete_task", "complete_today", "complete_all", "clarify")

ACTION_RETURN_INSTRUCTION = (
    "\n\nReturn ONLY one JSON object with exactly these keys: "
    '{"answer": string, "action": "none|complete_task|complete_today|complete_all|clarify", '
    '"taskIds": string[], "found": boolean, "sourceNoteIds": number[]}'
)


async def answer_action(instructions: str, prompt: str) -> dict[str, Any]:
    s = get_settings()
    if not s.deepseek_api_key:
        raise RuntimeError("DEEPSEEK_API_KEY not configured")
    system = (instructions or "").strip() + ACTION_RETURN_INSTRUCTION
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await _post_with_retry(
            client,
            f"{s.deepseek_base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {s.deepseek_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": s.deepseek_model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0.2,
                "max_tokens": 1200,
            },
        )
    if resp.status_code >= 300:
        log.error("deepseek %s: %s", resp.status_code, resp.text[:400])
        raise RuntimeError(f"DeepSeek HTTP {resp.status_code}")
    data = _extract_json(resp.json()["choices"][0]["message"]["content"])
    action = str(data.get("action") or "none").strip().lower()
    if action not in ACTION_TYPES:
        action = "none"
    task_ids: list[str] = []
    raw_tasks = data.get("taskIds") if isinstance(data.get("taskIds"), list) else []
    for x in raw_tasks[:20]:
        if isinstance(x, (str, int)):
            task_ids.append(str(x))
    sources: list[int] = []
    raw_src = data.get("sourceNoteIds") if isinstance(data.get("sourceNoteIds"), list) else []
    for x in raw_src[:6]:
        try:
            sources.append(int(x))
        except (TypeError, ValueError):
            continue
    return {
        "answer": str(data.get("answer") or "").strip(),
        "action": action,
        "taskIds": task_ids,
        "found": bool(data.get("found")),
        "sourceNoteIds": sources,
    }


async def complete_text(instructions: str, prompt: str) -> str:
    """Plain chat completion for firmware briefings/recaps (not a note capture).

    The model's answer is returned as text in a Responses envelope. Nothing is
    classified or stored in the notes/tasks database.
    """
    s = get_settings()
    if not s.deepseek_api_key:
        raise RuntimeError("DEEPSEEK_API_KEY not configured")
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await _post_with_retry(
            client,
            f"{s.deepseek_base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {s.deepseek_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": s.deepseek_model,
                "messages": [
                    {"role": "system", "content": (instructions or "").strip()},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.4,
                "max_tokens": 1200,
            },
        )
    if resp.status_code >= 300:
        log.error("deepseek %s: %s", resp.status_code, resp.text[:400])
        raise RuntimeError(f"DeepSeek HTTP {resp.status_code}")
    choices = resp.json().get("choices") or []
    if not choices:
        raise RuntimeError("DeepSeek returned no choices")
    return str((choices[0].get("message") or {}).get("content") or "").strip()


# --- TTS for spoken Ask answers (ElevenLabs, 24 kHz mono s16le PCM) ---
async def speak(text: str, response_format: str = "pcm") -> bytes:
    import struct

    s = get_settings()
    key = s.elevenlabs_api_key_tts or s.elevenlabs_api_key
    if not key:
        raise RuntimeError("ELEVENLABS_API_KEY_TTS not configured")
    voice = s.elevenlabs_voice_id or "21m00Tcm4TlvDq8ikWAM"
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await _post_with_retry(
            client,
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice}",
            params={"output_format": "pcm_24000"},
            headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/pcm"},
            json={"text": text, "model_id": s.elevenlabs_tts_model},
        )
    if resp.status_code >= 300:
        log.error("elevenlabs tts %s: %s", resp.status_code, resp.text[:300])
        raise RuntimeError(f"ElevenLabs TTS HTTP {resp.status_code}")
    pcm = resp.content
    if (response_format or "pcm").lower() == "pcm":
        return pcm
    # The firmware's WAV fallback path wants a RIFF container.
    header = (
        b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, 24000, 48000, 2, 16)
        + b"data" + struct.pack("<I", len(pcm))
    )
    return header + pcm
