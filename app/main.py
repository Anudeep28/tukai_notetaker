"""FastAPI app. Two surfaces:
   1. /v1/*  OpenAI-compatible endpoints the Pala firmware calls (shim)
   2. /api/* endpoints the webapp calls
"""
import json
import logging
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import ai, db
from .config import get_settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("notetaker")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init_db()
    from .scheduler import start_scheduler

    sched = start_scheduler()
    log.info("notetaker up")
    yield
    sched.shutdown(wait=False)


app = FastAPI(title="Notetaker", lifespan=lifespan)

# ─────────────────────────── auth ───────────────────────────

def device_auth(request: Request) -> None:
    """The Pala firmware sends `Authorization: Bearer <device-token>`.
    We only check it is non-trivial; the real gate is that only the device
    knows the token."""
    s = get_settings()
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    # firmware refuses keys shorter than 10 chars, so accept anything >= 10
    if len(token) < 10:
        raise HTTPException(401, {"error": {"message": "missing api key", "type": "auth"}})
    if s.device_token and token != s.device_token:
        log.warning("device token mismatch (got %s...)", token[:6])
        raise HTTPException(401, {"error": {"message": "bad api key", "type": "auth"}})


WEB_TOKEN_TTL = 30 * 24 * 3600  # 30 days


def _web_sig(exp: int) -> str:
    """HMAC over the expiry stamp, keyed with WEB_SECRET. The token IS the
    signature + expiry, so there is no server-side session store to lose."""
    import hashlib
    import hmac

    secret = get_settings().web_secret
    return hmac.new(secret.encode(), str(exp).encode(), hashlib.sha256).hexdigest()


def make_web_token() -> str:
    exp = int(time.time()) + WEB_TOKEN_TTL
    return f"{exp}.{_web_sig(exp)}"


def web_auth(request: Request) -> None:
    """Gate for every /api/* endpoint EXCEPT /api/login. Without this the
    whole notes database is readable by anyone who finds the hostname."""
    import hashlib
    import hmac

    jwt = get_settings().web_token
    if jwt:
        return  # explicit override token configured in .env
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    exp_s, _, sig = token.partition(".")
    if not exp_s.isdigit() or not sig:
        raise HTTPException(401, {"error": {"message": "missing web token",
                                            "type": "auth"}})
    if not hmac.compare_digest(sig, _web_sig(int(exp_s))):
        raise HTTPException(401, {"error": {"message": "bad web token", "type": "auth"}})
    if int(exp_s) < int(time.time()):
        raise HTTPException(401, {"error": {"message": "web token expired",
                                            "type": "auth"}})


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
async def transcriptions(file: UploadFile = File(...), model: str = Form(default="")):
    audio = await file.read()
    log.info("[stt] %s bytes=%d model=%s", file.filename, len(audio), model)
    if not audio:
        return JSONResponse({"text": ""})
    try:
        text = await ai.transcribe(audio, file.filename or "note.wav")
    except Exception as e:
        log.exception("transcription failed")
        raise HTTPException(502, {"error": {"message": str(e), "type": "upstream"}})
    log.info("[stt] -> %d chars", len(text))
    return {"text": text}


@app.post("/v1/responses", dependencies=[Depends(device_auth)])
async def responses(request: Request):
    """The firmware POSTs an OpenAI Responses-API payload whose `text.format`
    carries a JSON schema. We must honour whatever schema it sends, because the
    device validates the returned object strictly on its side."""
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
    log.info("[responses] prompt=%d chars schema=%s", len(prompt), bool(schema))

    if (fmt.get("name") or "") == "pala_action_response":
        # Device Ask: the firmware sends its own instructions + input asking for
        # a pala_action_response JSON object (answer/action/taskIds/found/
        # sourceNoteIds). Forward that contract to DeepSeek; do NOT store a note.
        try:
            action = await ai.answer_action(payload.get("instructions") or "", prompt)
        except Exception as e:
            log.exception("answer_action failed")
            raise HTTPException(502, {"error": {"message": str(e), "type": "upstream"}})
        log.info("[ask] answer=%d chars action=%s found=%s sources=%s",
                 len(action["answer"]), action["action"], action["found"], action["sourceNoteIds"])
        return _responses_envelope(json.dumps(action, ensure_ascii=False))

    transcript = _extract_transcript(prompt)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    try:
        memory = await ai.classify(transcript, now_iso, get_settings().timezone)
    except Exception as e:
        log.exception("classify failed")
        raise HTTPException(502, {"error": {"message": str(e), "type": "upstream"}})

    # if the device supplied a schema, drop unknown keys so its strict
    # deserializer cannot reject us
    if isinstance(schema, dict):
        allowed = set((schema.get("properties") or {}).keys())
        if allowed:
            memory = {k: v for k, v in memory.items() if k in allowed}

    note_id = await db.insert_note(transcript=transcript, memory=memory, source="device")
    log.info("[responses] stored note #%d kind=%s tasks=%d",
             note_id, memory.get("kind"), len(memory.get("tasks") or []))

    return _responses_envelope(json.dumps(memory, ensure_ascii=False))


def _extract_transcript(prompt: str) -> str:
    """The firmware composes 'Transcript: <text>' at the end of its prompt."""
    for marker in ("Transcript:", "transcript:"):
        if marker in prompt:
            return prompt.split(marker, 1)[1].strip()
    return prompt.strip()


@app.post("/v1/embeddings", dependencies=[Depends(device_auth)])
async def embeddings(request: Request):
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
    if not s.tts_enabled:
        return Response(status_code=204)
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(422, {"error": {"message": "invalid json", "type": "request"}})
    text = (payload.get("input") or "").strip()
    if not text:
        raise HTTPException(422, {"error": {"message": "empty input", "type": "request"}})
    want = (payload.get("response_format") or "pcm").lower()
    try:
        audio = await ai.speak(text, want)
    except Exception as e:
        log.exception("tts failed")
        raise HTTPException(502, {"error": {"message": str(e), "type": "upstream"}})
    media = "audio/pcm" if want == "pcm" else "audio/wav"
    log.info("[tts] %d chars -> %d bytes (%s)", len(text), len(audio), want)
    return Response(content=audio, media_type=media)


# ─────────────────────── webapp API ───────────────────────
# Every route below is gated by web_auth EXCEPT /api/login. Those endpoints
# read/write the whole notes database, so an open port on a public hostname
# means anyone who guesses the URL can read every transcript.

@app.post("/api/login")
async def api_login(payload: dict = Body(...)):
    import hmac as _hmac

    pw = (payload.get("password") or "").strip()
    expected = get_settings().web_password
    if not expected or not _hmac.compare_digest(pw, expected):
        log.warning("web login failed")
        raise HTTPException(401, {"error": {"message": "bad password", "type": "auth"}})
    return {"ok": True, "token": make_web_token(), "expires_in": WEB_TOKEN_TTL}


@app.get("/api/notes", dependencies=[Depends(web_auth)])
async def api_notes(limit: int = 50, offset: int = 0):
    rows = await db.recent_notes(limit=min(limit, 200), offset=offset)
    return {"notes": [_ser(r) for r in rows]}


@app.get("/api/tasks", dependencies=[Depends(web_auth)])
async def api_tasks(status: str = "open", limit: int = 200):
    rows = await db.all_tasks(status=status, limit=min(limit, 500))
    return {"tasks": [_ser(r) for r in rows]}


@app.post("/api/tasks/{task_id}/done", dependencies=[Depends(web_auth)])
async def api_task_done(task_id: int):
    await db.set_task_status(task_id, "done")
    return {"ok": True}


@app.get("/api/tasks/due", dependencies=[Depends(web_auth)])
async def api_due():
    rows = await db.due_tasks()
    return {"tasks": [dict(r) for r in rows]}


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
    rows = await db.pending_for_device(limit=min(limit, 50))
    out = []
    for r in rows:
        d = dict(r)
        due = d.get("due_utc")
        out.append({
            "id": d["id"],
            "title": d["title"],
            "type": d.get("type") or "todo",
            "datePrecision": d.get("date_precision") or "none",
            "dueUtc": due.isoformat().replace("+00:00", "Z") if due else None,
            "originalTime": d.get("original_time") or "",
            # ready-made spoken/display line for the firmware
            "say": f"Reminder: {d['title']}",
        })
    nxt = await db.next_due_for_device()
    return {
        "count": len(out),
        "reminders": out,
        "nextDueUtc": nxt.isoformat().replace("+00:00", "Z") if nxt else None,
    }


@app.post("/api/reminders/{task_id}/delivered", dependencies=[Depends(device_auth)])
async def api_reminder_delivered(task_id: int):
    """Ack that the device has displayed (and optionally spoken) a reminder."""
    ok = await db.mark_device_notified(task_id)
    if not ok:
        raise HTTPException(404, {"error": {"message": "reminder not pending",
                                            "type": "not_found"}})
    return {"ok": True, "id": task_id}


@app.get("/api/search", dependencies=[Depends(web_auth)])
async def api_search(q: str, limit: int = 20):
    if not q.strip():
        return {"notes": []}
    rows = await db.search_lexical(q, limit=limit)
    return {"notes": [_ser(r) for r in rows]}


@app.post("/api/ingest", dependencies=[Depends(web_auth)])
async def api_ingest(
    file: UploadFile = File(...), source: str = Form(default="web")
):
    """Webapp / Telegram path: audio -> STT -> classify -> store."""
    audio = await file.read()
    try:
        text = await ai.transcribe(audio, file.filename or "note.wav")
    except RuntimeError as e:
        raise HTTPException(503, {"error": "stt_unavailable", "message": str(e)})
    if not text:
        raise HTTPException(422, "no speech detected")
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        memory = await ai.classify(text, now_iso, get_settings().timezone)
    except RuntimeError as e:
        raise HTTPException(503, {"error": "classify_unavailable", "message": str(e)})
    note_id = await db.insert_note(transcript=text, memory=memory, source=source)
    vec = await ai.embed(memory.get("summary") or text)
    if vec:
        await db.set_embedding(note_id, vec)
    return {"id": note_id, "transcript": text, "memory": memory, "embedded": bool(vec)}


@app.post("/api/notes/text", dependencies=[Depends(web_auth)])
async def api_ingest_text(payload: dict):
    """Quick capture without audio - handy for testing."""
    text = (payload.get("text") or "").strip()
    if not text:
        raise HTTPException(422, "empty text")
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        memory = await ai.classify(text, now_iso, get_settings().timezone)
    except RuntimeError as e:
        raise HTTPException(503, {"error": "classify_unavailable", "message": str(e)})
    note_id = await db.insert_note(transcript=text, memory=memory, source="text")
    vec = await ai.embed(memory.get("summary") or text)
    if vec:
        await db.set_embedding(note_id, vec)
    return {"id": note_id, "memory": memory, "embedded": bool(vec)}


@app.get("/healthz")
async def healthz():
    return {"ok": True, "service": "notetaker"}


def _ser(row: dict) -> dict:
    out = dict(row)
    for k, v in list(out.items()):
        if isinstance(v, datetime):
            out[k] = v.isoformat()
    if "embedding" in out:
        out.pop("embedding", None)
    return out


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# serve the PWA at / (mounted last so /api and /v1 win)
_WEB = Path(__file__).resolve().parent.parent / "web"
if _WEB.is_dir():
    app.mount("/", StaticFiles(directory=str(_WEB), html=True), name="web")
