"""FastAPI app. Two surfaces:
   1. /v1/*  OpenAI-compatible endpoints the Pala firmware calls (shim)
   2. /api/* endpoints the webapp calls
"""
from __future__ import annotations

import hmac
import hashlib
import json
import logging
import math
import mimetypes
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, NoReturn
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import ai, ask, db, idempotency, ingest, tasks, weather
from .config import get_settings
from .ratelimit import login_limiter, paid_limiter
from .schemas import (
    AskRequest,
    LoginRequest,
    NoteUpdate,
    SnoozeRequest,
    TaskUpdate,
    TextIngestRequest,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("notetaker")

_INITIAL_SETTINGS = get_settings()
_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "worker-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


def _is_loopback(host: str) -> bool:
    return host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if settings.public_base_url.startswith("http://") and not _is_loopback(
        settings.public_base_url.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0]
    ):
        log.warning(
            "PUBLIC_BASE_URL is plain HTTP on a non-loopback host: DEVICE_TOKEN, "
            "WEB_TOKEN and all note audio travel in cleartext. Put the shim "
            "behind TLS (Caddy/nginx) — the firmware only does HTTPS."
        )
    await db.init_db()
    sched = None
    if settings.scheduler_enabled:
        # Imported lazily so tests (and API-only deployments) can run without
        # APScheduler installed.
        from .scheduler import start_scheduler

        sched = start_scheduler()
    log.info("notetaker up")
    yield
    if sched is not None:
        sched.shutdown(wait=False)
    await db.close_pool()


app = FastAPI(
    title="Notetaker",
    lifespan=lifespan,
    docs_url="/docs" if _INITIAL_SETTINGS.enable_docs else None,
    redoc_url=None,
    openapi_url="/openapi.json" if _INITIAL_SETTINGS.enable_docs else None,
)


# ─────────────────────────── auth ───────────────────────────

def _bearer(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    return auth[7:].strip() if auth.lower().startswith("bearer ") else ""


def _auth_error(message: str) -> HTTPException:
    return HTTPException(401, {"error": {"message": message, "type": "auth"}})


def device_auth(request: Request) -> None:
    """The Pala firmware sends `Authorization: Bearer <device-token>`."""
    s = get_settings()
    token = _bearer(request)
    if not token:
        raise _auth_error("missing api key")
    if not s.device_token or not hmac.compare_digest(
        token.encode("utf-8"), s.device_token.encode("utf-8")
    ):
        log.warning("device auth failed")
        raise _auth_error("bad api key")


WEB_TOKEN_TTL = 30 * 24 * 3600  # 30 days


def _web_signing_key() -> bytes:
    """HMAC key derived from WEB_SECRET *and* the current WEB_PASSWORD, so a
    password change automatically invalidates every issued session token."""
    s = get_settings()
    pw = hashlib.sha256(s.web_password.encode("utf-8")).digest()
    return hmac.new(s.web_secret.encode(), b"webtoken:" + pw, hashlib.sha256).digest()


def _web_sig(exp: int) -> str:
    """HMAC over the expiry stamp, keyed with WEB_SECRET. The token IS the
    signature + expiry, so there is no server-side session store to lose."""
    return hmac.new(_web_signing_key(), str(exp).encode(), hashlib.sha256).hexdigest()


def make_web_token() -> str:
    exp = int(time.time()) + WEB_TOKEN_TTL
    return f"{exp}.{_web_sig(exp)}"


def web_auth(request: Request) -> None:
    """Gate for every /api/* endpoint EXCEPT /api/login. Without this the
    whole notes database is readable by anyone who finds the hostname."""
    s = get_settings()
    token = _bearer(request)

    # Fixed-token mode: ONLY the configured token is accepted. (Sprint 1 fix:
    # earlier code returned immediately here, leaving /api/* open.)
    if s.web_token:
        if not token or not hmac.compare_digest(
            token.encode("utf-8"), s.web_token.encode("utf-8")
        ):
            raise _auth_error("bad web token")
        return

    exp_s, _, sig = token.partition(".")
    if not exp_s.isdigit() or not sig:
        raise _auth_error("missing web token")
    if len(exp_s) > 20 or not hmac.compare_digest(sig, _web_sig(int(exp_s))):
        raise _auth_error("bad web token")
    if int(exp_s) < int(time.time()):
        raise _auth_error("web token expired")


def reset_login_rate_limit() -> None:
    """Clear per-IP failed-login counters (tests / operational reset)."""
    login_limiter.reset_all()


# ───────────────────────── helpers ─────────────────────────

def _http_error(
    status: int, message: str, type_: str = "request", headers: dict[str, str] | None = None
) -> NoReturn:
    raise HTTPException(
        status_code=status,
        detail={"error": {"message": message, "type": type_}},
        headers=headers,
    )


async def _paid_call_budget(request: Request, scope: str) -> None:
    """Cost guard for endpoints that call paid upstreams. Keyed by source IP;
    the device is a single token so "device" collapses to one bucket."""
    ip = request.client.host if request.client else "unknown"
    key = scope if scope == "device" else f"{scope}:{ip}"
    wait = await paid_limiter.retry_after(key)
    if wait > 0:
        _http_error(
            429,
            f"too many requests; try again in {wait}s",
            "rate_limit",
            headers={"Retry-After": str(wait)},
        )


async def _read_upload(file: UploadFile) -> bytes:
    """Read an upload with an explicit cap; returns 413 instead of buffering forever."""
    s = get_settings()
    data = await file.read(s.max_audio_upload_bytes + 1)
    if len(data) > s.max_audio_upload_bytes:
        _http_error(
            413,
            f"audio exceeds the {s.max_audio_upload_bytes}-byte upload limit",
        )
    return data


def _audio_meta(file: UploadFile) -> tuple[str, str]:
    filename = file.filename or "note.wav"
    content_type = (file.content_type or "").strip().lower()
    if not content_type or content_type == "application/octet-stream":
        content_type = mimetypes.guess_type(filename)[0] or "audio/wav"
    return filename, content_type


def _source(value: str | None) -> str:
    return ((value or "web").strip() or "web")[:32]


def _iso_z(value: datetime | None) -> str | None:
    """Format a timestamp as UTC Zulu for the device contract."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _device_time_context() -> dict[str, Any]:
    """Server timezone + current UTC offset, sent with device payloads.

    The device keeps its RTC, NTP and wake math in UTC and only needs the
    server's offset for local display. Sending it with each wake lets the
    firmware follow TIMEZONE without a rebuild; older firmware ignores the
    additive fields and keeps its built-in default.
    """
    settings = get_settings()
    try:
        tz = ZoneInfo(settings.timezone)
        tz_name = settings.timezone
    except Exception:
        tz = timezone.utc
        tz_name = "UTC"
    offset = datetime.now(tz).utcoffset() or timedelta(0)
    return {
        "timezone": tz_name,
        "utcOffsetMinutes": int(round(offset.total_seconds() / 60)),
    }


# ─────────────────── OpenAI-compatible shim ───────────────────

def _responses_envelope(text: str) -> dict[str, Any]:
    """Exactly the shape memory_response.h expects:
    status=completed, output[].content[].type=output_text, text=<json string>"""
    return {
        "id": "resp_" + uuid.uuid4().hex[:24],
        "object": "response",
        "created_at": int(time.time()),
        "status": "completed",
        "model": "notetaker-shim",
        "output": [
            {
                "type": "message",
                "id": "msg_" + uuid.uuid4().hex[:24],
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        ],
        "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
    }


@app.post("/v1/audio/transcriptions", dependencies=[Depends(device_auth)])
async def transcriptions(
    request: Request,
    file: UploadFile = File(...),
    model: str = Form(default=""),
):
    await _paid_call_budget(request, "device")
    audio = await _read_upload(file)
    filename, content_type = _audio_meta(file)
    log.info(
        "[stt] %s bytes=%d type=%s model=%s", filename, len(audio), content_type, model
    )
    if not audio:
        return {"text": ""}

    async def _do() -> dict[str, Any]:
        text = await ai.transcribe(audio, filename, content_type=content_type)
        log.info("[stt] -> %d chars", len(text))
        return {"text": text}

    try:
        return await idempotency.run(
            request, "transcribe", idempotency.audio_hash(audio), _do
        )
    except HTTPException:
        raise
    except RuntimeError as e:
        log.exception("transcription failed")
        _http_error(502, str(e), "upstream")
    except Exception:
        log.exception("transcription failed")
        _http_error(502, "transcription failed", "upstream")


@app.post("/v1/responses", dependencies=[Depends(device_auth)])
async def responses(request: Request):
    """The firmware POSTs an OpenAI Responses-API payload whose `text.format`
    carries a JSON schema. We must honour whatever schema it sends, because the
    device validates the returned object strictly on its side."""
    await _paid_call_budget(request, "device")
    payload = await request.json()
    body = payload.get("input") or payload.get("messages") or ""
    if isinstance(body, list):
        text_parts = []
        for item in body:
            if isinstance(item, dict):
                c = item.get("content")
                if isinstance(c, str):
                    text_parts.append(c)
                elif isinstance(c, list):
                    text_parts.extend(x.get("text", "") for x in c if isinstance(x, dict))
        prompt = "\n".join(text_parts)
    else:
        prompt = str(body)

    fmt = ((payload.get("text") or {}).get("format") or {})
    schema = fmt.get("schema")
    format_name = fmt.get("name") or ""
    log.info("[responses] prompt=%d chars schema=%s name=%s", len(prompt), bool(schema), format_name)

    # Plain-text callers (daily/weekly briefings, memory recaps) use the
    # Responses contract without a JSON schema. They are not notes: proxy them
    # as a plain completion so they neither display a memory JSON blob nor
    # create tasks/events. Note captures are identified by the declared format
    # only — never by prompt text, which a briefing could legitimately contain.
    is_note_capture = format_name == "pala_memory" or schema is not None
    if format_name != "pala_action_response" and not is_note_capture:
        try:
            text = await ai.complete_text(payload.get("instructions") or "", prompt)
        except Exception as e:
            log.exception("plain completion failed")
            _http_error(502, str(e) or "completion failed", "upstream")
        return _responses_envelope(text)

    if format_name == "pala_action_response":
        # Device Ask: the firmware sends its own instructions + input asking for
        # a pala_action_response JSON object (answer/action/taskIds/found/
        # sourceNoteIds). Server notes/tasks are added as additive context when
        # available; the firmware contract and returned ids are left untouched.
        try:
            action = await ask.answer_device(payload.get("instructions") or "", prompt)
        except Exception as e:
            log.exception("answer_action failed")
            _http_error(502, str(e), "upstream")
        log.info("[ask] answer=%d chars action=%s found=%s sources=%s",
                 len(action["answer"]), action["action"], action["found"], action["sourceNoteIds"])
        return _responses_envelope(json.dumps(action, ensure_ascii=False))

    transcript = _extract_transcript(prompt)

    def _device_memory(memory: dict[str, Any]) -> dict[str, Any]:
        """Keep the firmware-visible memory shape unchanged: recurrence is a
        Sprint 2 server field and is not part of the existing Pala task schema."""
        client_memory = dict(memory)
        if isinstance(memory.get("tasks"), list):
            client_memory["tasks"] = [
                {k: v for k, v in t.items() if k != "recurrence"}
                if isinstance(t, dict) else t
                for t in memory["tasks"]
            ]
        return client_memory

    async def _do() -> dict[str, Any]:
        try:
            note_id, memory, embedded = await ingest.classify_and_store(
                transcript, source="device", schema=schema
            )
        except Exception as e:
            log.exception("classify failed")
            _http_error(502, str(e) if str(e) else "classification failed", "upstream")
        log.info(
            "[responses] stored note #%d kind=%s tasks=%d embedded=%s",
            note_id, memory.get("kind"), len(memory.get("tasks") or []), embedded,
        )
        return _responses_envelope(
            json.dumps(_device_memory(memory), ensure_ascii=False)
        )

    try:
        return await idempotency.run(
            request, "responses", idempotency.text_hash(transcript), _do
        )
    except HTTPException:
        raise
    except Exception as e:
        log.exception("responses failed")
        _http_error(502, str(e) or "classification failed", "upstream")


def _extract_transcript(prompt: str) -> str:
    """The firmware composes 'Transcript: <text>' at the end of its prompt."""
    for marker in ("Transcript:", "transcript:"):
        if marker in prompt:
            return prompt.split(marker, 1)[1].strip()
    return prompt.strip()


@app.post("/v1/embeddings", dependencies=[Depends(device_auth)])
async def embeddings(request: Request):
    await _paid_call_budget(request, "device")
    payload = await request.json()
    inp = payload.get("input", "")
    if isinstance(inp, list):
        inp = " ".join(str(x) for x in inp)
    vec = await ai.embed(str(inp))
    if vec is None:
        vec = [0.0] * get_settings().embedding_dim
    return {
        "object": "list",
        "data": [{"object": "embedding", "index": 0, "embedding": vec}],
        "model": payload.get("model", "local-minilm-256"),
        "usage": {"prompt_tokens": 0, "total_tokens": 0},
    }


@app.post("/v1/audio/speech", dependencies=[Depends(device_auth)])
async def speech(request: Request):
    """TTS for spoken Ask answers (ElevenLabs PCM 24 kHz mono s16le)."""
    s = get_settings()
    if s.tts_enabled:
        await _paid_call_budget(request, "device")
    if not s.tts_enabled:
        return Response(status_code=204)
    try:
        payload = await request.json()
    except Exception:
        _http_error(422, "invalid json")
    text = (payload.get("input") or "").strip()
    if not text:
        _http_error(422, "empty input")
    want = (payload.get("response_format") or "pcm").lower()
    try:
        audio = await ai.speak(text, want)
    except Exception as e:
        log.exception("tts failed")
        _http_error(502, str(e), "upstream")
    media = "audio/pcm" if want == "pcm" else "audio/wav"
    log.info("[tts] %d chars -> %d bytes (%s)", len(text), len(audio), want)
    return Response(content=audio, media_type=media)


# ─────────────────────── webapp API ───────────────────────
# Every route below is gated by web_auth EXCEPT /api/login and the device
# reminder channel. Those endpoints read/write the whole notes database.

@app.post("/api/login")
async def api_login(request: Request, payload: LoginRequest):
    s = get_settings()
    ip = request.client.host if request.client else "unknown"
    retry = await login_limiter.retry_after(ip)
    if retry > 0:
        log.warning("web login rate-limited from %s (retry in %ss)", ip, retry)
        _http_error(
            429,
            "too many failed attempts; try again shortly",
            "rate_limit",
            headers={"Retry-After": str(retry)},
        )

    pw = payload.password.strip()
    expected = s.web_password
    if not expected or not hmac.compare_digest(
        pw.encode("utf-8"), expected.encode("utf-8")
    ):
        await login_limiter.record_failure(ip)
        log.warning("web login failed from %s", ip)
        raise _auth_error("bad password")

    await login_limiter.reset(ip)
    if s.web_token:
        return {"ok": True, "token": s.web_token, "expires_in": None}
    return {"ok": True, "token": make_web_token(), "expires_in": WEB_TOKEN_TTL}


# ── notes: static paths before /api/notes/{note_id} ──

@app.get("/api/notes", dependencies=[Depends(web_auth)])
async def api_notes(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    rows, has_more = await db.recent_notes_page(limit=limit, offset=offset)
    return {"notes": [_ser(r) for r in rows], "has_more": has_more}


@app.post("/api/notes/text", dependencies=[Depends(web_auth)])
async def api_ingest_text(request: Request, payload: TextIngestRequest):
    """Quick capture without audio. Idempotent by header or short content window."""
    await _paid_call_budget(request, "web")
    text = payload.text

    async def _do() -> dict[str, Any]:
        try:
            note_id, memory, embedded = await ingest.classify_and_store(
                text, source="text"
            )
        except RuntimeError as e:
            log.exception("classify unavailable")
            _http_error(503, str(e), "upstream")
        except Exception:
            log.exception("classify failed")
            _http_error(502, "classification failed", "upstream")
        return {"id": note_id, "memory": memory, "embedded": embedded}

    return await idempotency.run(
        request, "note_text", idempotency.text_hash(text), _do
    )


@app.post("/api/ingest", dependencies=[Depends(web_auth)])
async def api_ingest(
    request: Request,
    file: UploadFile = File(...),
    source: str = Form(default="web"),
):
    """Webapp / Telegram path: audio -> STT -> classify -> store."""
    await _paid_call_budget(request, "web")
    audio = await _read_upload(file)
    filename, content_type = _audio_meta(file)
    if not audio:
        _http_error(422, "empty audio file")
    src = _source(source)

    async def _do() -> dict[str, Any]:
        try:
            text = await ai.transcribe(audio, filename, content_type=content_type)
        except RuntimeError as e:
            log.exception("stt unavailable")
            _http_error(503, str(e), "upstream")
        except Exception:
            log.exception("stt failed")
            _http_error(502, "transcription failed", "upstream")
        if not text:
            _http_error(422, "no speech detected")
        try:
            note_id, memory, embedded = await ingest.classify_and_store(
                text, source=src
            )
        except RuntimeError as e:
            log.exception("classify unavailable")
            _http_error(503, str(e), "upstream")
        except Exception:
            log.exception("classify failed")
            _http_error(502, "classification failed", "upstream")
        return {
            "id": note_id,
            "transcript": text,
            "memory": memory,
            "embedded": embedded,
        }

    return await idempotency.run(
        request, "ingest", idempotency.audio_hash(audio), _do
    )


@app.get("/api/notes/{note_id}", dependencies=[Depends(web_auth)])
async def api_note_detail(note_id: int):
    row = await db.get_note(note_id)
    if row is None:
        _http_error(404, "note not found", "not_found")
    return {"note": _ser(row)}


@app.patch("/api/notes/{note_id}", dependencies=[Depends(web_auth)])
async def api_note_update(note_id: int, payload: NoteUpdate):
    fields = payload.model_dump(exclude_unset=True)
    note = await ingest.update_note_fields(note_id, fields)
    if note is None:
        _http_error(404, "note not found", "not_found")
    return {"note": _ser(note)}


@app.delete("/api/notes/{note_id}", dependencies=[Depends(web_auth)])
async def api_note_delete(note_id: int):
    ok = await db.delete_note(note_id)
    if not ok:
        _http_error(404, "note not found", "not_found")
    return {"ok": True, "id": note_id}


@app.post("/api/notes/{note_id}/reclassify", dependencies=[Depends(web_auth)])
async def api_note_reclassify(note_id: int, request: Request):
    await _paid_call_budget(request, "web")
    try:
        note = await ingest.reclassify_note(note_id)
    except RuntimeError as e:
        log.exception("reclassify unavailable")
        _http_error(503, str(e), "upstream")
    except Exception:
        log.exception("reclassify failed")
        _http_error(502, "reclassification failed", "upstream")
    if note is None:
        _http_error(404, "note not found", "not_found")
    return {"note": _ser(note), "reclassified": True}


# ── search ──

@app.get("/api/search", dependencies=[Depends(web_auth)])
async def api_search(
    q: str = Query(min_length=0, max_length=200),
    limit: int = Query(default=20, ge=1, le=50),
):
    q = q.strip()
    if not q or not re.search(r"\w", q, flags=re.UNICODE):
        return {"notes": [], "mode": "keyword"}
    embedding: list[float] | None = None
    try:
        embedding = await ai.embed(q)
    except Exception:
        log.warning("query embedding failed; keyword search only", exc_info=True)
    mode = "hybrid" if embedding else "keyword"
    rows = await db.search_hybrid(q, embedding, limit=limit)
    return {"notes": [_ser(r) for r in rows], "mode": mode}


# ── grounded Ask ──

@app.post("/api/ask", dependencies=[Depends(web_auth)])
async def api_ask(payload: AskRequest, request: Request):
    """Answer from the user's notes/tasks with validated citations and actions."""
    await _paid_call_budget(request, "web")
    try:
        return await ask.answer_web(payload.question)
    except RuntimeError as e:
        log.exception("ask unavailable")
        _http_error(503, str(e), "upstream")
    except Exception:
        log.exception("ask failed")
        _http_error(502, "couldn't answer that right now", "upstream")


# ── tasks ──

@app.get("/api/tasks", dependencies=[Depends(web_auth)])
async def api_tasks(
    status: str = "open",
    limit: int = Query(default=200, ge=1, le=500),
):
    if status not in ("open", "done"):
        _http_error(422, "status must be 'open' or 'done'")
    rows = await db.all_tasks(status=status, limit=limit)
    return {"tasks": [_ser(r) for r in rows]}


# ── Device task sync ────────────────────────────────────────────────
# The device's local brain only knows notes it processed itself. These
# device-token endpoints let its task list follow the server archive (website
# edits, deletions, completions, web-created tasks) and report completions back.

@app.get("/api/device/tasks", dependencies=[Depends(device_auth)])
async def api_device_tasks(limit: int = Query(default=500, ge=1, le=1000)):
    # Drop stale tasks the device already acknowledged and which are past due
    # (non-event, non-recurring only). Safe here: the device polls pending and
    # acknowledges due reminders before requesting this snapshot.
    await tasks.cleanup_overdue_acknowledged()
    rows = await db.all_tasks(status="open", limit=limit)
    return {
        "count": len(rows),
        "tasks": [
            {
                "id": r["id"],
                "title": r["title"],
                "dueUtc": _iso_z(r.get("due_utc")),
                "createdUtc": _iso_z(r.get("created_utc")),
                "type": r.get("type") or "todo",
                "datePrecision": r.get("date_precision") or "none",
                "noteId": r.get("note_id"),
            }
            for r in rows
        ],
    }


@app.post("/api/device/tasks/{task_id}/done", dependencies=[Depends(device_auth)])
async def api_device_task_done(task_id: int):
    """Complete a server task from the device (used by synced device Ask)."""
    result = await tasks.mark_done(task_id)
    if result is None:
        _http_error(404, "task not found", "not_found")
    out: dict[str, Any] = {"ok": True}
    if result and result.get("nextTask") is not None:
        out["nextTask"] = _ser(result["nextTask"])
    return out


@app.get("/api/tasks/due", dependencies=[Depends(web_auth)])
async def api_due():
    rows = await db.due_tasks()
    return {"tasks": [_ser(r) for r in rows]}


@app.post("/api/tasks/{task_id}/done", dependencies=[Depends(web_auth)])
async def api_task_done(task_id: int):
    result = await tasks.mark_done(task_id)
    out: dict[str, Any] = {"ok": True}
    if result and result.get("nextTask") is not None:
        out["nextTask"] = _ser(result["nextTask"])
    return out


@app.post("/api/tasks/{task_id}/snooze", dependencies=[Depends(web_auth)])
async def api_task_snooze(task_id: int, payload: SnoozeRequest):
    existing = await db.get_task(task_id)
    if existing is None:
        _http_error(404, "task not found", "not_found")
    if existing["status"] != "open":
        _http_error(409, "task is already done", "conflict")

    now = datetime.now(timezone.utc)
    if payload.minutes is not None:
        due = now + timedelta(minutes=payload.minutes)
    else:
        due = payload.until
        if due is None or due <= now:
            _http_error(422, "until must be in the future")

    ok = await db.snooze_task(task_id, due)
    if not ok:
        current = await db.get_task(task_id)
        if current is None:
            _http_error(404, "task not found", "not_found")
        _http_error(409, "task is no longer open", "conflict")
    task = await db.get_task(task_id)
    return {"task": _ser(task)}


@app.patch("/api/tasks/{task_id}", dependencies=[Depends(web_auth)])
async def api_task_update(task_id: int, payload: TaskUpdate):
    existing = await db.get_task(task_id)
    if existing is None:
        _http_error(404, "task not found", "not_found")

    data = payload.model_dump(exclude_unset=True)
    updates: dict[str, Any] = {}
    mark_done = data.get("status") == "done"
    if "status" in data and data["status"] == "open":
        updates["status"] = "open"
    if "title" in data:
        updates["title"] = data["title"]
    if "originalTimeText" in data:
        updates["original_time"] = data["originalTimeText"]
    if "confidence" in data:
        updates["confidence"] = data["confidence"]

    due_given = "dueUtc" in data
    prec_given = "datePrecision" in data
    rec_given = "recurrence" in data
    if due_given:
        updates["due_utc"] = data["dueUtc"]
    if prec_given:
        updates["date_precision"] = data["datePrecision"]
    if rec_given:
        updates["recurrence"] = data["recurrence"]

    new_due = updates["due_utc"] if due_given else existing.get("due_utc")
    if new_due is None:
        if prec_given and data["datePrecision"] != "none":
            _http_error(422, "datePrecision must be 'none' when dueUtc is null")
        if not prec_given:
            updates["date_precision"] = "none"
    else:
        if prec_given and data["datePrecision"] == "none":
            _http_error(422, "datePrecision cannot be 'none' when dueUtc is set")
        if not prec_given and (existing.get("date_precision") or "none") == "none":
            updates["date_precision"] = "time"

    final_recurrence = updates["recurrence"] if rec_given else (existing.get("recurrence") or "")
    final_precision = updates.get("date_precision", existing.get("date_precision") or "none")
    if final_recurrence and new_due is None:
        _http_error(422, "recurrence requires a due date; set dueUtc or clear recurrence")
    if final_recurrence and new_due is not None and final_precision == "none":
        updates["date_precision"] = "time"

    if updates:
        ok = await db.update_task(task_id, updates)
        if not ok:
            _http_error(404, "task not found", "not_found")

    next_task = None
    if mark_done:
        result = await tasks.mark_done(task_id)
        if result is None:
            _http_error(404, "task not found", "not_found")
        task = result["task"]
        next_task = result.get("nextTask")
    else:
        task = await db.get_task(task_id)

    response: dict[str, Any] = {"task": _ser(task)}
    if next_task is not None:
        response["nextTask"] = _ser(next_task)
    return response


# Ready-made spoken prefix per device UI language (see REMINDER_LANGUAGE).
_REMINDER_SAY_PREFIX = {
    "en": "Reminder: ",
    "de": "Erinnerung: ",
    "fr": "Rappel : ",
    "es": "Recordatorio: ",
    "it": "Promemoria: ",
    "pl": "Przypomnienie: ",
    "ru": "Напоминание: ",
    "cs": "Připomínka: ",
    "uk": "Нагадування: ",
    "nl": "Herinnering: ",
    "pt": "Lembrete: ",
}


# ─────────────── device reminder channel (ESP32 pull) ───────────────
# The server cannot open a connection to the ESP32 (NAT, no public listener,
# device asleep). So the device pulls: it calls these on wake and acks what it
# displayed. Auth is the DEVICE_TOKEN bearer, same as /v1/*, not the web token.

@app.get("/api/reminders/pending", dependencies=[Depends(device_auth)])
async def api_reminders_pending(limit: int = 20):
    """Reminders that are due and not yet handed to the device.

    `title` is what should be BOTH displayed and spoken — never `summary`,
    which is DeepSeek's third-person classification note and reads badly
    aloud ("User wants a reminder to check X in 2 minutes from the memo time").
    """
    rows = await db.pending_for_device(limit=min(max(limit, 1), 50))
    say_prefix = _REMINDER_SAY_PREFIX.get(
        get_settings().reminder_language.lower(), _REMINDER_SAY_PREFIX["en"]
    )
    out = []
    for r in rows:
        d = dict(r)
        due = d.get("due_utc")
        out.append({
            "id": d["id"],
            "title": d["title"],
            "type": d.get("type") or "todo",
            "datePrecision": d.get("date_precision") or "none",
            "dueUtc": _iso_z(due),
            "originalTime": d.get("original_time") or "",
            # ready-made spoken/display line for the firmware
            "say": f"{say_prefix}{d['title']}",
        })
    # For recurring reminders still pending acknowledgement, the next wake
    # should be their *next* occurrence, not the already-due current one.
    nxt_row = await db.next_due_task_for_device()
    nxt, next_id, next_title = tasks.next_due_and_task(
        nxt_row, rows, get_settings().timezone
    )
    payload = {
        "count": len(out),
        "reminders": out,
        "nextDueUtc": _iso_z(nxt),
        "nextId": next_id,
        "nextTitle": next_title,
    }
    payload.update(_device_time_context())
    return payload


@app.post("/api/reminders/{task_id}/delivered", dependencies=[Depends(device_auth)])
async def api_reminder_delivered(task_id: int, discard: bool = False):
    """Ack that the device has displayed (and optionally spoken) a reminder.

    rc57+ firmware passes ?discard=1: the acknowledged task is deleted (or, if
    recurring, advanced to the next occurrence). Older firmware omits it and
    keeps the previous "mark device_notified" behavior.
    """
    ok = await tasks.ack_device(task_id, discard=discard)
    if not ok:
        _http_error(404, "reminder not pending", "not_found")
    if discard:
        await tasks.cleanup_overdue_acknowledged()
    return {"ok": True, "id": task_id}


@app.post("/api/reminders/{task_id}/snooze", dependencies=[Depends(device_auth)])
async def api_reminder_snooze(task_id: int, request: Request):
    """Device-side snooze from the reminder screen (REC button; +10 min default).

    Same semantics as the web snooze: moves due_utc forward, sets precision
    'time' and clears both notification channels plus the watchdog sentinel.
    The device then re-reads `nextDueUtc` from /api/reminders/pending to arm
    its wake timer for the new time.
    """
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    minutes = 10
    if isinstance(payload, dict) and payload.get("minutes") is not None:
        try:
            minutes = int(payload["minutes"])
        except (TypeError, ValueError, OverflowError):
            _http_error(422, "minutes must be an integer")
    if not (1 <= minutes <= 43_200):
        _http_error(422, "minutes must be between 1 and 43200")

    existing = await db.get_task(task_id)
    if existing is None:
        _http_error(404, "task not found", "not_found")
    if existing["status"] != "open":
        _http_error(409, "task is already done", "conflict")

    due = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    ok = await db.snooze_task(task_id, due)
    if not ok:
        _http_error(409, "task is no longer open", "conflict")
    task = await db.get_task(task_id)
    log.info("[device] snooze #%s +%s min -> %s", task_id, minutes, _iso_z(task["due_utc"]))
    return {"ok": True, "id": task_id, "dueUtc": _iso_z(task["due_utc"])}


# ─────────────── device health telemetry (ESP32 push) ───────────────
# The firmware posts a small snapshot on every wake (firmware, battery, RSSI,
# wake cause, last sleep decision). Web-auth reads the latest one for the
# PWA's Device card. The POST is deliberately lenient: telemetry from an
# older/newer firmware must never be rejected for an extra or missing field.

def _health_int(
    payload: dict[str, Any], key: str, lo: int | None = None, hi: int | None = None
) -> int | None:
    value = payload.get(key)
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if lo is not None and number < lo:
        return None
    if hi is not None and number > hi:
        return None
    return number


def _clean_text(value: str) -> str:
    """Make a string safe for PostgreSQL text/JSONB (no NUL, no lone surrogates)."""
    value = value.replace("\x00", "")
    try:
        return value.encode("utf-8", "replace").decode("utf-8")
    except Exception:
        return value.encode("ascii", "replace").decode("ascii")


def _json_safe(value: Any) -> Any:
    """Replace non-finite floats (NaN/Infinity, which JSONB rejects) with null
    and scrub strings PostgreSQL cannot store."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, dict):
        return {_clean_text(str(k)): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


def _health_epoch(payload: dict[str, Any], key: str) -> datetime | None:
    value = _health_int(payload, key)
    # Accept only plausible epoch seconds (2023 … 2100); 0/absent means none.
    if value is None or value < 1_700_000_000 or value > 4_102_444_800:
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc)


def _health_text(payload: dict[str, Any], key: str, limit: int) -> str:
    value = payload.get(key)
    if value is None or isinstance(value, (dict, list)):
        return ""
    try:
        return _clean_text(str(value))[:limit]
    except RecursionError:
        return ""


@app.post("/api/device/health", dependencies=[Depends(device_auth)])
async def api_device_health_report(request: Request):
    try:
        payload = await request.json()
    except Exception:
        _http_error(422, "invalid json")
    if not isinstance(payload, dict):
        _http_error(422, "json object expected")

    fields = {
        "firmware": _health_text(payload, "firmware", 64),
        "battery_pct": _health_int(payload, "batteryPct", 0, 100),
        "rssi": _health_int(payload, "rssi", -150, 0),
        "wake_cause": _health_text(payload, "wakeCause", 32),
        "wake_cause_code": _health_int(payload, "wakeCauseCode", -1, 100),
        "next_reminder": _health_epoch(payload, "nextReminderEpoch"),
        "sleep_next_reminder": _health_epoch(payload, "sleepNextReminderEpoch"),
        "sleep_wait_sec": _health_int(payload, "sleepWaitSec", 0, 30 * 24 * 3600),
        "sleep_arm": _health_text(payload, "sleepArm", 32),
        # Match the INTEGER/BIGINT columns so absurd values are ignored
        # instead of raising a DB overflow and 500ing telemetry.
        "free_heap": _health_int(payload, "freeHeap", 0, 2_147_483_647),
        "uptime_ms": _health_int(payload, "uptimeMs", 0, 9_223_372_036_854_775_807),
    }
    try:
        fields["raw"] = _json_safe(payload)
    except RecursionError:
        # Pathologically deep JSON: keep the parsed fields, drop the raw copy
        # (the DB layer stores {}). Telemetry must never 500 for a payload the
        # JSON parser accepted.
        fields["raw"] = None
    health_id = await db.insert_device_health(fields)
    log.info(
        "[health] #%d fw=%s battery=%s rssi=%s wake=%s(%s) wait=%s arm=%s",
        health_id, fields["firmware"], fields["battery_pct"], fields["rssi"],
        fields["wake_cause"], fields["wake_cause_code"],
        fields["sleep_wait_sec"], fields["sleep_arm"],
    )
    payload = {"ok": True, "id": health_id}
    payload.update(_device_time_context())
    # Ambient temperature for the Home screen (Open-Meteo, cached). Omitted
    # when unconfigured/unavailable — the device then uses its die sensor.
    temp_c = await weather.current_temp_c()
    if temp_c is not None:
        payload["tempC"] = round(temp_c, 1)
    return payload


@app.get("/api/device/health", dependencies=[Depends(web_auth)])
async def api_device_health_latest():
    row = await db.latest_device_health()
    return {"health": _ser(row) if row is not None else None}


@app.get("/api/device/health/history", dependencies=[Depends(web_auth)])
async def api_device_health_history(limit: int = 20):
    """Recent wake snapshots, newest first (the PWA history table)."""
    rows = await db.device_health_history(min(max(limit, 1), 100))
    return {"items": [_ser(row) for row in rows]}


# ─────────────── firmware OTA (device self-update) ───────────────

_OTA_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.bin$")


def _ota_dir() -> Path:
    base = Path(get_settings().firmware_ota_dir)
    if not base.is_absolute():
        base = Path(__file__).resolve().parent.parent / base
    return base


# path -> (mtime_ns, size, sha256, md5). The manifest can omit either digest;
# hashing a ~2 MB image on every device poll is wasted work.
_OTA_HASH_CACHE: dict[str, tuple[int, int, str, str]] = {}


def _ota_hashes(path: Path) -> tuple[str, str]:
    """(sha256, md5) for a firmware image, cached by file mtime+size."""
    stat = path.stat()
    key = str(path)
    cached = _OTA_HASH_CACHE.get(key)
    if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2], cached[3]
    sha256 = hashlib.sha256()
    md5 = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            sha256.update(chunk)
            md5.update(chunk)
    result = (sha256.hexdigest(), md5.hexdigest())
    _OTA_HASH_CACHE[key] = (stat.st_mtime_ns, stat.st_size, *result)
    return result


@app.get("/api/firmware/latest", dependencies=[Depends(device_auth)])
async def api_firmware_latest():
    """Latest OTA firmware manifest (the device checks this after each wake).

    Reads <firmware_ota_dir>/latest.json:
        {"version": "2.0.0-rc44", "file": "pala_note-2.0.0-rc44.bin",
         "sha256": "…", "notes": "…"}
    `sha256` is computed from the file when the manifest omits it.
    """
    manifest_path = _ota_dir() / "latest.json"
    if not manifest_path.is_file():
        _http_error(404, "no firmware published", "not_found")
    try:
        # utf-8-sig: the PowerShell publisher (Set-Content -Encoding UTF8)
        # writes a BOM; plain utf-8 makes json.loads reject the manifest.
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        _http_error(500, "firmware manifest unreadable")
    if not isinstance(manifest, dict):
        _http_error(500, "firmware manifest invalid")
    version = str(manifest.get("version") or "").strip()
    name = str(manifest.get("file") or "").strip()
    if not version or not _OTA_FILE_RE.fullmatch(name):
        _http_error(500, "firmware manifest invalid")
    blob = _ota_dir() / name
    if not blob.is_file():
        _http_error(404, "firmware file missing", "not_found")
    file_sha256, file_md5 = _ota_hashes(blob)
    return {
        "version": version,
        "file": name,
        "size": blob.stat().st_size,
        "sha256": str(manifest.get("sha256") or "").strip() or file_sha256,
        "md5": str(manifest.get("md5") or "").strip() or file_md5,
        "url": f"/api/firmware/download/{name}",
        "notes": str(manifest.get("notes") or ""),
    }


@app.get("/api/firmware/download/{name}", dependencies=[Depends(device_auth)])
async def api_firmware_download(name: str):
    """Serve a published firmware image (device-token gated)."""
    if not _OTA_FILE_RE.fullmatch(name):
        _http_error(404, "firmware not found", "not_found")
    blob = _ota_dir() / name
    if not blob.is_file():
        _http_error(404, "firmware not found", "not_found")
    return FileResponse(blob, media_type="application/octet-stream", filename=name)


@app.get("/share", include_in_schema=False)
@app.get("/share/", include_in_schema=False)
async def share_page():
    """Serve the PWA shell for the manifest share target (text arrives as query)."""
    index = Path(__file__).resolve().parent.parent / "web" / "index.html"
    if not index.is_file():
        _http_error(404, "web app not found", "not_found")
    return FileResponse(index, media_type="text/html")


@app.get("/healthz")
async def healthz():
    return {"ok": True, "service": "notetaker"}


def _ser(row: dict) -> dict:
    out = dict(row)
    for k, v in list(out.items()):
        if isinstance(v, datetime):
            out[k] = v.isoformat()
    for internal in ("embedding", "raw_memory", "search_tsv", "raw"):
        out.pop(internal, None)
    return out


# Make sure CORS is opt-in only; the PWA is served same-origin by default.
_cors_origins = _INITIAL_SETTINGS.cors_origin_list
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
        expose_headers=["Retry-After"],
    )


@app.middleware("http")
async def json_body_size_limit(request: Request, call_next):
    """Reject oversized JSON bodies before they are parsed into memory.

    Audio uploads are bounded separately by MAX_AUDIO_UPLOAD_BYTES; without
    this a multi-hundred-MB JSON payload would be fully buffered and parsed.
    """
    if request.method in ("POST", "PUT", "PATCH"):
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type.lower():
            try:
                length = int(request.headers.get("content-length") or 0)
            except ValueError:
                length = 0
            if length > get_settings().max_json_body_bytes:
                return JSONResponse(
                    status_code=413,
                    content={
                        "error": {
                            "message": "request body exceeds the "
                            f"{get_settings().max_json_body_bytes}-byte JSON limit",
                            "type": "request",
                        }
                    },
                )
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Permissions-Policy", "microphone=(self), camera=(), geolocation=()"
    )
    # Swagger UI (opt-in via ENABLE_DOCS) loads its assets from a CDN and uses
    # inline bootstrap code; don't send the strict app CSP on docs routes.
    if not (
        _INITIAL_SETTINGS.enable_docs
        and request.url.path.startswith(("/docs", "/redoc", "/openapi.json"))
    ):
        response.headers.setdefault("Content-Security-Policy", _CSP)
    if request.url.path.startswith(("/api/", "/v1/")):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


# serve the PWA at / (mounted last so /api and /v1 win)
_WEB = Path(__file__).resolve().parent.parent / "web"
if _WEB.is_dir():
    app.mount("/", StaticFiles(directory=str(_WEB), html=True), name="web")
