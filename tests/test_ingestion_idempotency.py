"""Unified ingestion, embeddings, idempotency/dedupe, upload limits & MIME tests.

Covers the Sprint 1 ingestion, idempotency and upload-limit contract:
  * web text ingest, web audio ingest, device /v1/audio/transcriptions,
    device /v1/responses (envelope, schema filtering, Ask path)
  * classify -> schema filter (device only) -> embed -> store; embedding failure
    degrades gracefully (note stored, embedded=false)
  * content-hash dedupe + explicit Idempotency-Key semantics, replay, TTL
  * upload size limit (413), MIME/filename forwarded to ai.transcribe
  * concurrent duplicate requests serialized in-process
"""
from __future__ import annotations

import asyncio
import copy
import time

import httpx
import pytest

import verify_helpers as vh

DUE_PAST = "2020-01-01T00:00:00Z"
DUE_FUTURE = "2030-01-02T10:00:00Z"


def _note_count() -> int:
    return vh.db_scalar("SELECT count(*) FROM notes")


def _task_count() -> int:
    return vh.db_scalar("SELECT count(*) FROM tasks")


def _get_note_row(note_id: int) -> dict:
    row = vh.db_row("SELECT * FROM notes WHERE id = %s", (note_id,))
    assert row is not None, f"note {note_id} not found in DB"
    return row


# ---------------------------------------------------------------------------
# Unified pipeline: text ingest
# ---------------------------------------------------------------------------


def test_text_ingest_runs_unified_pipeline(client, fake_ai):
    headers = vh.web_headers(client)
    text = f"Book dentist appointment next week ({vh.uid()})"
    mem = vh.make_memory(
        title="Dentist follow-up",
        summary="Call the clinic about the molar",
        kind="task",
        importance=2,
        topics=["dentistry"],
        people=["Dr. Rao"],
        projects=["Health"],
        tasks=[
            vh.make_task(
                "Call dentist",
                due_utc=DUE_FUTURE,
                date_precision="time",
                original_time="Jan 2 at 10",
            )
        ],
    )
    fake_ai.set_memory_for(text, mem)

    resp = vh.ingest_text(client, headers, text)
    assert resp.status_code == 200, resp.text[:500]
    body = resp.json()
    assert {"id", "memory", "embedded"} <= set(body), f"response shape: {body.keys()}"
    assert body["embedded"] is True
    assert body["memory"]["title"] == "Dentist follow-up"
    assert isinstance(body["id"], int)

    # classify got the transcript and the configured now/timezone
    assert len(fake_ai.classify_calls) == 1
    assert fake_ai.classify_calls[0]["transcript"] == text

    # embedding input covered title + summary + transcript + tags
    joined = fake_ai.embed_texts_joined()
    for needle in (
        "Dentist follow-up",
        "Call the clinic about the molar",
        text,
        "dentistry",
    ):
        assert needle in joined, (
            f"unified embedding did not include {needle!r}; embed inputs: {fake_ai.embed_calls!r}"
        )

    # DB row: note + embedding + tsv + task inserted atomically
    row = _get_note_row(body["id"])
    assert row["title"] == "Dentist follow-up"
    assert row["summary"] == "Call the clinic about the molar"
    assert row["kind"] == "task"
    assert row["importance"] == 2
    assert list(row["topics"]) == ["dentistry"]
    assert row["transcript"] == text
    assert row["embedding"] is not None, "embedding not stored on notes row"
    assert len(row["embedding"]) == 256
    assert row["search_tsv"] is not None, "search_tsv not populated on insert"
    assert row["source"] == "text"
    assert _task_count() == 1

    # API detail exposes contract fields + tasks, never internal columns
    detail = client.get(f"/api/notes/{body['id']}", headers=headers)
    assert detail.status_code == 200, detail.text[:300]
    note = detail.json()["note"]
    vh.assert_note_shape(note)
    assert note["transcript"] == text
    assert note["title"] == "Dentist follow-up"
    assert len(note["tasks"]) == 1
    assert note["tasks"][0]["title"] == "Call dentist"
    assert note["tasks"][0]["note_id"] == body["id"]


def test_text_ingest_embedding_failure_still_stores_note(client, fake_ai):
    """Contract: embedding failure never fails capture; embedded=false, note stored."""
    headers = vh.web_headers(client)
    text = f"Embedding outage note about quokka {vh.uid()}"
    mem = vh.make_memory(title=f"Quokka note {vh.uid()}", summary="Still captured")
    fake_ai.set_memory_for(text, mem)
    fake_ai.embed_error = RuntimeError("embedding model unavailable")

    resp = vh.ingest_text(client, headers, text)
    assert resp.status_code == 200, (
        f"embedding failure must not fail capture; got {resp.status_code}: {resp.text[:400]}"
    )
    body = resp.json()
    assert body["embedded"] is False
    assert body["id"] > 0

    row = _get_note_row(body["id"])
    assert row["transcript"] == text
    assert row["embedding"] is None, "embedding should be NULL when embedding failed"
    assert _note_count() == 1

    # The note is still readable through the workspace API.
    detail = client.get(f"/api/notes/{body['id']}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["note"]["transcript"] == text


def test_text_ingest_embed_returning_none_still_stores_note(client, fake_ai):
    headers = vh.web_headers(client)
    text = f"Embedding returns None note {vh.uid()}"
    fake_ai.set_memory_for(text, vh.make_memory(title="None embed"))
    fake_ai.embed_handler = lambda _text: None

    resp = vh.ingest_text(client, headers, text)
    assert resp.status_code == 200, resp.text[:400]
    assert resp.json()["embedded"] is False
    assert _get_note_row(resp.json()["id"])["embedding"] is None


def test_text_ingest_empty_or_missing_text_422(client, fake_ai):
    headers = vh.web_headers(client)
    for bad in ("", "   ", "\n\t"):
        resp = vh.ingest_text(client, headers, bad)
        assert resp.status_code == 422, f"text={bad!r}: expected 422, got {resp.status_code}"
    resp = client.post("/api/notes/text", json={}, headers=headers)
    assert resp.status_code == 422
    assert _note_count() == 0


# ---------------------------------------------------------------------------
# Unified pipeline: web audio ingest + MIME/filename forwarding
# ---------------------------------------------------------------------------


AUDIO_CASES = [
    ("memo.webm", "audio/webm"),
    ("memo.m4a", "audio/mp4"),
    ("memo.ogg", "audio/ogg"),
]


@pytest.mark.parametrize(
    "filename,content_type",
    AUDIO_CASES,
    ids=[f"{name}:{mime}" for name, mime in AUDIO_CASES],
)
def test_web_audio_ingest_forwards_mime_and_runs_pipeline(
    client, fake_ai, filename, content_type
):
    headers = vh.web_headers(client)
    audio = b"RIFF-web-audio-" + vh.uid().encode()
    transcript = f"Audio memo about project planning {vh.uid()}"
    fake_ai.transcribe_text = transcript
    fake_ai.set_memory_for(
        transcript,
        vh.make_memory(
            title="Audio memo",
            summary="Recorded note",
            tasks=[vh.make_task("Follow up on the memo")],
        ),
    )

    resp = vh.ingest_audio(
        client, headers, audio, filename=filename, content_type=content_type
    )
    assert resp.status_code == 200, resp.text[:500]
    body = resp.json()
    assert {"id", "transcript", "memory", "embedded"} <= set(body)
    assert body["transcript"] == transcript
    assert body["embedded"] is True

    assert len(fake_ai.transcribe_calls) == 1, (
        f"expected exactly one STT call, got {fake_ai.transcribe_calls!r}"
    )
    call = fake_ai.transcribe_calls[0]
    assert call["filename"] == filename, (
        f"filename not forwarded to ai.transcribe: {call!r}"
    )
    assert call["content_type"] == content_type, (
        f"MIME not forwarded to ai.transcribe: expected {content_type!r}, call={call!r}"
    )
    assert call["audio"] == audio, "audio bytes altered before STT"

    row = _get_note_row(body["id"])
    assert row["source"] == "web"
    assert row["transcript"] == transcript
    assert row["embedding"] is not None
    assert row["search_tsv"] is not None
    assert _task_count() == 1


def test_web_audio_ingest_forwards_explicit_source(client, fake_ai):
    headers = vh.web_headers(client)
    transcript = f"Telegram-forwarded memo {vh.uid()}"
    fake_ai.transcribe_text = transcript
    fake_ai.set_memory_for(transcript, vh.make_memory(title="Forwarded memo"))
    resp = vh.ingest_audio(
        client,
        headers,
        b"RIFF-source-" + vh.uid().encode(),
        filename="memo.webm",
        content_type="audio/webm",
        source="telegram",
    )
    assert resp.status_code == 200, resp.text[:400]
    row = _get_note_row(resp.json()["id"])
    assert row["source"] == "telegram", (
        f"optional source form field not persisted; source={row['source']!r}"
    )


def test_web_audio_ingest_embedding_failure_still_stores_note(client, fake_ai):
    headers = vh.web_headers(client)
    transcript = f"Audio embed outage {vh.uid()}"
    fake_ai.transcribe_text = transcript
    fake_ai.set_memory_for(transcript, vh.make_memory(title="Audio embed outage"))
    fake_ai.embed_error = RuntimeError("embed down")
    resp = vh.ingest_audio(
        client, headers, b"RIFF-embed-fail-" + vh.uid().encode(), filename="memo.webm"
    )
    assert resp.status_code == 200, resp.text[:400]
    body = resp.json()
    assert body["embedded"] is False
    assert _get_note_row(body["id"])["embedding"] is None


def test_web_audio_ingest_transcribe_failure_returns_502_503(client, fake_ai):
    headers = vh.web_headers(client)
    fake_ai.transcribe_error = RuntimeError("STT unavailable")
    resp = vh.ingest_audio(
        client, headers, b"RIFF-stt-fail-" + vh.uid().encode(), filename="memo.webm"
    )
    assert resp.status_code in (502, 503), (
        f"expected 502/503 when STT fails, got {resp.status_code}: {resp.text[:300]}"
    )
    assert _note_count() == 0


# ---------------------------------------------------------------------------
# Device /v1/audio/transcriptions
# ---------------------------------------------------------------------------


def test_device_transcription_returns_text_and_forwards_mime(client, fake_ai):
    fake_ai.transcribe_text = "device transcript text"
    audio = b"RIFF-device-audio-" + vh.uid().encode()
    resp = vh.transcribe_device(
        client, audio, filename="clip.m4a", content_type="audio/mp4"
    )
    assert resp.status_code == 200, resp.text[:400]
    assert resp.json()["text"] == "device transcript text"
    assert len(fake_ai.transcribe_calls) == 1
    call = fake_ai.transcribe_calls[0]
    assert call["filename"] == "clip.m4a"
    assert call["content_type"] == "audio/mp4", (
        f"MIME not forwarded to ai.transcribe: {call!r}"
    )
    assert call["audio"] == audio
    assert _note_count() == 0, "transcription endpoint must not store notes"


def test_device_transcription_content_hash_idempotency(client, fake_ai):
    fake_ai.transcribe_text = "cached device transcript"
    audio = b"RIFF-device-dedupe-" + vh.uid().encode()
    r1 = vh.transcribe_device(client, audio, filename="clip.wav", content_type="audio/wav")
    assert r1.status_code == 200, r1.text[:300]
    fake_ai.transcribe_text = "SHOULD NOT BE USED (content-hash replay)"
    r2 = vh.transcribe_device(client, audio, filename="clip.wav", content_type="audio/wav")
    assert r2.status_code == 200, r2.text[:300]
    assert r1.json() == r2.json() == {"text": "cached device transcript"}, (
        f"content-hash replay did not return the cached result: {r1.json()} vs {r2.json()}"
    )
    assert len(fake_ai.transcribe_calls) == 1, (
        f"content-hash replay re-ran STT ({len(fake_ai.transcribe_calls)} calls)"
    )


def test_device_transcription_explicit_idempotency_key_overrides_content_hash(
    client, fake_ai
):
    audio = b"RIFF-device-keyed-" + vh.uid().encode()
    key = "stt-" + vh.uid()
    fake_ai.transcribe_text = "first transcript"
    r1 = vh.transcribe_device(
        client, audio, filename="clip.wav", idempotency_key=key
    )
    assert r1.status_code == 200, r1.text[:300]
    assert r1.json()["text"] == "first transcript"

    # Same key -> cached first response even though STT would now return something else.
    fake_ai.transcribe_text = "second transcript"
    r2 = vh.transcribe_device(
        client, audio, filename="clip.wav", idempotency_key=key
    )
    assert r2.status_code == 200, r2.text[:300]
    assert r2.json() == r1.json()
    assert len(fake_ai.transcribe_calls) == 1

    # Different explicit key for the same bytes is a distinct capture
    # (explicit Idempotency-Key overrides content-hash dedupe).
    r3 = vh.transcribe_device(
        client, audio, filename="clip.wav", idempotency_key=key + "-b"
    )
    assert r3.status_code == 200, r3.text[:300]
    assert r3.json()["text"] == "second transcript", (
        "distinct Idempotency-Key should bypass content-hash dedupe"
    )
    assert len(fake_ai.transcribe_calls) == 2


# ---------------------------------------------------------------------------
# Upload size limits (413)
# ---------------------------------------------------------------------------


def test_web_ingest_upload_size_limit_413(client, fake_ai, set_env):
    set_env(MAX_AUDIO_UPLOAD_BYTES="2048")
    headers = vh.web_headers(client)

    # Over the limit: rejected before STT / classify / DB.
    r = vh.ingest_audio(
        client, headers, b"x" * 4096, filename="big.webm", content_type="audio/webm"
    )
    assert r.status_code == 413, (
        f"expected 413 for 4096-byte upload with limit 2048, got {r.status_code}: {r.text[:300]}"
    )
    assert fake_ai.transcribe_calls == [], "STT must not run for oversized uploads"
    assert _note_count() == 0

    # Exactly at the limit is allowed.
    fake_ai.transcribe_text = "small upload"
    fake_ai.set_memory_for("small upload", vh.make_memory(title="Small upload"))
    r = vh.ingest_audio(
        client, headers, b"y" * 2048, filename="small.webm", content_type="audio/webm"
    )
    assert r.status_code == 200, (
        f"upload of exactly MAX_AUDIO_UPLOAD_BYTES (2048) should be accepted, "
        f"got {r.status_code}: {r.text[:300]}"
    )
    assert _note_count() == 1


def test_device_transcription_upload_size_limit_413(client, fake_ai, set_env):
    set_env(MAX_AUDIO_UPLOAD_BYTES="2048")

    r = vh.transcribe_device(client, b"z" * 4096, filename="big.wav")
    assert r.status_code == 413, (
        f"expected 413 for 4096-byte upload with limit 2048, got {r.status_code}: {r.text[:300]}"
    )
    assert fake_ai.transcribe_calls == [], "STT must not run for oversized uploads"

    fake_ai.transcribe_text = "ok"
    r = vh.transcribe_device(client, b"w" * 2048, filename="ok.wav")
    assert r.status_code == 200, (
        f"upload of exactly MAX_AUDIO_UPLOAD_BYTES (2048) should be accepted, "
        f"got {r.status_code}: {r.text[:300]}"
    )
    assert r.json()["text"] == "ok"


# ---------------------------------------------------------------------------
# Explicit Idempotency-Key: text ingest
# ---------------------------------------------------------------------------


def test_text_content_hash_dedupe_returns_cached_result(client, fake_ai):
    headers = vh.web_headers(client)
    text = f"Repeat capture about the dentist {vh.uid()}"
    mem = vh.make_memory(
        title="Dentist reminder",
        tasks=[vh.make_task("Call dentist"), vh.make_task("Book cleaning")],
    )
    fake_ai.set_memory_for(text, mem)

    r1 = vh.ingest_text(client, headers, text)
    r2 = vh.ingest_text(client, headers, text)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json() == r2.json(), (
        f"repeat content should return the cached result; {r1.json()} vs {r2.json()}"
    )
    assert r1.json()["id"] == r2.json()["id"]
    assert _note_count() == 1, "duplicate note created for repeated content"
    assert _task_count() == 2, "tasks duplicated for repeated content"
    assert len(fake_ai.classify_calls) == 1, "replay re-ran classify"
    assert len(fake_ai.embed_calls) == 1, "replay re-ran embedding"


def test_text_content_dedupe_normalizes_surrounding_whitespace(client, fake_ai):
    headers = vh.web_headers(client)
    text = f"Whitespace-normalized note {vh.uid()}"
    fake_ai.set_memory_for(text, vh.make_memory(title="Whitespace note"))
    r1 = vh.ingest_text(client, headers, text)
    r2 = vh.ingest_text(client, headers, "  " + text + "\n")
    assert r1.status_code == 200 and r2.status_code == 200
    assert r2.json()["id"] == r1.json()["id"], (
        "content hash should normalize surrounding whitespace"
    )
    assert _note_count() == 1


def test_text_explicit_idempotency_key_replay_and_distinct_keys(client, fake_ai):
    headers = vh.web_headers(client)
    text = f"Keyed capture note {vh.uid()}"
    fake_ai.set_memory_for(text, vh.make_memory(title="Keyed note"))
    key = "text-key-" + vh.uid()

    r1 = vh.ingest_text(client, headers, text, idempotency_key=key)
    r2 = vh.ingest_text(client, headers, text, idempotency_key=key)
    assert r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text)
    assert r1.json() == r2.json()
    assert _note_count() == 1
    assert len(fake_ai.classify_calls) == 1

    # Same content, DIFFERENT explicit key -> separate capture.
    r3 = vh.ingest_text(client, headers, text, idempotency_key=key + "-second")
    assert r3.status_code == 200, r3.text[:300]
    assert r3.json()["id"] != r1.json()["id"], (
        "distinct Idempotency-Key values must create separate captures for the same content"
    )
    assert _note_count() == 2
    assert len(fake_ai.classify_calls) == 2


def test_text_explicit_key_same_key_different_content_returns_cached_first(
    client, fake_ai
):
    headers = vh.web_headers(client)
    key = "text-key-same-" + vh.uid()
    text1 = f"First content for key {vh.uid()}"
    text2 = f"Second content for same key {vh.uid()}"
    fake_ai.set_memory_for(text1, vh.make_memory(title="First cached"))
    fake_ai.set_memory_for(text2, vh.make_memory(title="Second should not happen"))

    r1 = vh.ingest_text(client, headers, text1, idempotency_key=key)
    assert r1.status_code == 200, r1.text[:300]
    r2 = vh.ingest_text(client, headers, text2, idempotency_key=key)
    assert r2.status_code == 200, r2.text[:300]
    assert r2.json() == r1.json(), (
        "same Idempotency-Key with different content must replay the first response"
    )
    assert _note_count() == 1
    assert len(fake_ai.classify_calls) == 1


def test_text_idempotency_key_scoped_per_endpoint(client, fake_ai):
    headers = vh.web_headers(client)
    key = "shared-key-" + vh.uid()
    text = f"Text endpoint note {vh.uid()}"
    fake_ai.set_memory_for(text, vh.make_memory(title="Text endpoint note"))
    transcript = f"Device endpoint note {vh.uid()}"
    fake_ai.set_memory_for(transcript, vh.make_memory(title="Device endpoint note", tasks=[]))

    r_text = vh.ingest_text(client, headers, text, idempotency_key=key)
    assert r_text.status_code == 200, r_text.text[:300]
    r_dev = vh.post_responses(client, transcript, idempotency_key=key)
    assert r_dev.status_code == 200, r_dev.text[:400]
    parsed = vh.responses_memory(r_dev.json())
    assert parsed["title"] == "Device endpoint note", (
        "Idempotency-Key must be scoped per endpoint; /v1/responses replayed a "
        "/api/notes/text response"
    )
    assert _note_count() == 2


def test_idempotency_key_validation_200_boundary(client, fake_ai):
    headers = vh.web_headers(client)

    # 201 chars -> rejected with 400; nothing stored.
    text = f"Too long key note {vh.uid()}"
    fake_ai.set_memory_for(text, vh.make_memory(title="Too long key"))
    r = vh.ingest_text(client, headers, text, idempotency_key="k" * 201)
    assert r.status_code == 400, (
        f"Idempotency-Key > 200 chars should be 400, got {r.status_code}: {r.text[:300]}"
    )
    assert _note_count() == 0

    # 200 chars -> accepted and replayed.
    key = "k" * 200
    r1 = vh.ingest_text(client, headers, text, idempotency_key=key)
    r2 = vh.ingest_text(client, headers, text, idempotency_key=key)
    assert r1.status_code == 200 and r2.status_code == 200, (r1.text[:300], r2.text[:300])
    assert r1.json() == r2.json()
    assert _note_count() == 1


def test_blank_idempotency_key_is_ignored_and_content_dedupe_applies(client, fake_ai):
    headers = vh.web_headers(client)
    text = f"Blank key note {vh.uid()}"
    fake_ai.set_memory_for(text, vh.make_memory(title="Blank key note"))
    r1 = vh.ingest_text(client, headers, text, idempotency_key="")
    r2 = vh.ingest_text(client, headers, text, idempotency_key="")
    assert r1.status_code == 200 and r2.status_code == 200, (r1.text[:300], r2.text[:300])
    assert r2.json()["id"] == r1.json()["id"], (
        "a blank Idempotency-Key header should be ignored, leaving content-hash dedupe in effect"
    )
    assert _note_count() == 1


def test_text_dedupe_window_expiry(client, fake_ai, set_env):
    set_env(DEDUPE_WINDOW_SECONDS="1")
    headers = vh.web_headers(client)
    text = f"Windowed content note {vh.uid()}"
    fake_ai.set_memory_for(text, vh.make_memory(title="Windowed note"))

    r1 = vh.ingest_text(client, headers, text)
    assert r1.status_code == 200, r1.text[:300]
    time.sleep(1.25)
    r2 = vh.ingest_text(client, headers, text)
    assert r2.status_code == 200, r2.text[:300]
    assert r2.json()["id"] != r1.json()["id"], (
        "content-hash dedupe should expire after DEDUPE_WINDOW_SECONDS"
    )
    assert _note_count() == 2


def test_explicit_idempotency_key_ttl_expiry(client, fake_ai, set_env):
    """Explicit keys are honored for IDEMPOTENCY_TTL_SECONDS, then expire."""
    set_env(IDEMPOTENCY_TTL_SECONDS="1", DEDUPE_WINDOW_SECONDS="600")
    headers = vh.web_headers(client)
    text = f"Key TTL note {vh.uid()}"
    fake_ai.set_memory_for(text, vh.make_memory(title="Key TTL note"))
    key = "ttl-key-" + vh.uid()

    r1 = vh.ingest_text(client, headers, text, idempotency_key=key)
    assert r1.status_code == 200, r1.text[:300]
    time.sleep(1.3)
    r2 = vh.ingest_text(client, headers, text, idempotency_key=key)
    assert r2.status_code == 200, r2.text[:300]
    assert r2.json()["id"] != r1.json()["id"], (
        "explicit Idempotency-Key should expire after IDEMPOTENCY_TTL_SECONDS "
        "(and, being explicit, does not fall back to content-hash dedupe)"
    )
    assert _note_count() == 2


def test_failed_capture_is_not_cached(client, fake_ai):
    """Only successful responses are idempotent; a 5xx must not poison the key."""
    headers = vh.web_headers(client)
    text = f"Retry after failure note {vh.uid()}"
    fake_ai.set_memory_for(text, vh.make_memory(title="Retry note"))

    fake_ai.classify_error = RuntimeError("classifier down")
    r1 = vh.ingest_text(client, headers, text)
    assert r1.status_code in (502, 503), (
        f"expected 502/503 on classify failure, got {r1.status_code}: {r1.text[:300]}"
    )
    assert _note_count() == 0

    fake_ai.classify_error = None
    r2 = vh.ingest_text(client, headers, text)
    assert r2.status_code == 200, (
        f"failed capture must not be cached; retry got {r2.status_code}: {r2.text[:300]}"
    )
    assert _note_count() == 1


# ---------------------------------------------------------------------------
# Idempotency: audio ingest
# ---------------------------------------------------------------------------


def test_audio_ingest_content_hash_dedupe_uses_audio_bytes(client, fake_ai):
    headers = vh.web_headers(client)
    audio = b"RIFF-audio-dedupe-" + vh.uid().encode()
    transcript = f"Audio dedupe transcript {vh.uid()}"
    fake_ai.transcribe_text = transcript
    fake_ai.set_memory_for(
        transcript, vh.make_memory(title="Audio dedupe", tasks=[vh.make_task("One")])
    )

    r1 = vh.ingest_audio(client, headers, audio, filename="memo.webm", content_type="audio/webm")
    # Same bytes, different browser filename/MIME -> still the same content hash.
    r2 = vh.ingest_audio(client, headers, audio, filename="memo.m4a", content_type="audio/mp4")
    assert r1.status_code == 200 and r2.status_code == 200, (r1.text[:300], r2.text[:300])
    assert r1.json() == r2.json(), (
        f"repeat audio bytes should return cached result; {r1.json()} vs {r2.json()}"
    )
    assert _note_count() == 1
    assert _task_count() == 1
    assert len(fake_ai.transcribe_calls) == 1, "audio content-hash replay re-ran STT"


def test_audio_ingest_explicit_idempotency_key(client, fake_ai):
    headers = vh.web_headers(client)
    audio = b"RIFF-audio-keyed-" + vh.uid().encode()
    transcript = f"Audio keyed transcript {vh.uid()}"
    fake_ai.transcribe_text = transcript
    fake_ai.set_memory_for(transcript, vh.make_memory(title="Audio keyed"))
    key = "audio-key-" + vh.uid()

    r1 = vh.ingest_audio(
        client, headers, audio, filename="memo.webm", idempotency_key=key
    )
    r2 = vh.ingest_audio(
        client, headers, audio, filename="memo.webm", idempotency_key=key
    )
    assert r1.status_code == 200 and r2.status_code == 200, (r1.text[:300], r2.text[:300])
    assert r1.json() == r2.json()
    assert _note_count() == 1
    assert len(fake_ai.transcribe_calls) == 1, "explicit-key replay re-ran STT"

    # Distinct explicit key + same bytes -> separate capture.
    r3 = vh.ingest_audio(
        client, headers, audio, filename="memo.webm", idempotency_key=key + "-b"
    )
    assert r3.status_code == 200, r3.text[:300]
    assert r3.json()["id"] != r1.json()["id"], (
        "distinct Idempotency-Key should bypass audio content-hash dedupe"
    )
    assert _note_count() == 2
    assert len(fake_ai.transcribe_calls) == 2


# ---------------------------------------------------------------------------
# Device /v1/responses: unified pipeline, schema filtering, Ask path
# ---------------------------------------------------------------------------


def test_responses_full_schema_preserves_fields_and_unified_pipeline(client, fake_ai):
    transcript = f"Remind me to call the dentist tomorrow at 5pm ({vh.uid()})"
    mem = vh.make_memory(
        title="Call the dentist",
        summary="Call the dentist tomorrow at 5pm",
        kind="task",
        importance=2,
        topics=["health"],
        people=["Dr. Rao"],
        projects=["Health"],
        decisions=["Call before lunch"],
        facts=["Dentist office closes at 6pm"],
        questions=["Which dentist?"],
        tasks=[
            vh.make_task(
                "Call the dentist",
                due_utc=DUE_FUTURE,
                date_precision="time",
                original_time="tomorrow at 5pm",
                type="reminder",
            )
        ],
    )
    fake_ai.set_memory_for(transcript, mem)

    resp = vh.post_responses(client, transcript, schema=vh.FULL_DEVICE_SCHEMA)
    assert resp.status_code == 200, resp.text[:500]
    envelope = resp.json()
    assert envelope["object"] == "response"
    assert envelope["status"] == "completed"
    assert isinstance(envelope["id"], str) and envelope["id"]
    assert envelope["output"][0]["content"][0]["type"] == "output_text"

    parsed = vh.responses_memory(envelope)
    for field in (
        "title",
        "summary",
        "kind",
        "language",
        "importance",
        "topics",
        "people",
        "projects",
        "tasks",
        "decisions",
        "facts",
        "questions",
    ):
        assert field in parsed, f"device memory missing {field!r}: {parsed!r}"
    assert parsed["title"] == "Call the dentist"
    assert parsed["kind"] == "task"
    assert parsed["tasks"][0]["title"] == "Call the dentist"

    # Transcript extraction + classification + storage + embedding.
    assert len(fake_ai.classify_calls) == 1
    assert fake_ai.classify_calls[0]["transcript"] == transcript, (
        f"device transcript not extracted correctly: {fake_ai.classify_calls[0]!r}"
    )
    assert _note_count() == 1
    row = vh.db_row("SELECT * FROM notes")
    assert row["source"] == "device"
    assert row["transcript"] == transcript
    assert row["embedding"] is not None, "device memory notes must get embeddings"
    assert row["search_tsv"] is not None
    assert _task_count() == 1
    assert fake_ai.embed_calls, "device memory note was not embedded"


def test_responses_schema_filtering_drops_unknown_keys(client, fake_ai):
    transcript = f"Device schema filter note {vh.uid()}"
    mem = vh.make_memory(
        title="Filtered memory",
        summary="Full summary kept",
        kind="thought",
        language="en",
        importance=3,
        topics=["secret-topic"],
        people=["Secret Person"],
        projects=["Secret Project"],
        tasks=[vh.make_task("Kept task")],
        sneaky_extra="must-not-reach-device",
    )
    fake_ai.set_memory_for(transcript, mem)

    small_schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "summary": {"type": "string"},
            "kind": {"type": "string"},
            "language": {"type": "string"},
            "tasks": {"type": "array"},
        },
    }
    resp = vh.post_responses(client, transcript, schema=small_schema)
    assert resp.status_code == 200, resp.text[:400]
    parsed = vh.responses_memory(resp.json())

    allowed = {"title", "summary", "kind", "language", "tasks"}
    extra = set(parsed) - allowed
    assert not extra, (
        f"device response leaked keys not in the supplied schema: {sorted(extra)}; "
        f"parsed={parsed!r}"
    )
    for field in ("title", "summary", "kind", "language", "tasks"):
        assert field in parsed
    assert "topics" not in parsed and "people" not in parsed
    assert "sneaky_extra" not in parsed
    assert parsed["tasks"][0]["title"] == "Kept task"

    # Note still stored with embedding; schema filter is device-only on the payload.
    assert _note_count() == 1
    row = vh.db_row("SELECT * FROM notes")
    assert row["transcript"] == transcript
    assert row["embedding"] is not None


def test_responses_without_schema_returns_full_memory(client, fake_ai):
    transcript = f"Device no-schema note {vh.uid()}"
    mem = vh.make_memory(
        title="No schema note",
        summary="Full memory returned",
        topics=["alpha"],
        sneaky_extra="kept-when-no-schema",
    )
    fake_ai.set_memory_for(transcript, mem)
    payload = {"input": f"Transcript: {transcript}"}
    resp = client.post("/v1/responses", json=payload, headers=vh.device_headers())
    assert resp.status_code == 200, resp.text[:400]
    parsed = vh.responses_memory(resp.json())
    assert parsed["title"] == "No schema note"
    assert parsed["topics"] == ["alpha"]
    assert parsed["sneaky_extra"] == "kept-when-no-schema", (
        "with no schema supplied, /v1/responses should return the full memory object"
    )
    assert _note_count() == 1


def test_responses_ask_action_path_stores_no_note_and_is_not_deduped(client, fake_ai):
    answer = {
        "answer": "You planned to call the dentist tomorrow.",
        "action": "none",
        "taskIds": [],
        "found": True,
        "sourceNoteIds": [7],
    }
    fake_ai.answer_result = answer
    question = f"What did I plan for the dentist? ({vh.uid()})"
    payload = {
        "input": question,
        "instructions": "You are Pala. Answer from the supplied memories.",
        "text": {
            "format": {
                "type": "json_schema",
                "name": "pala_action_response",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "answer": {"type": "string"},
                        "action": {"type": "string"},
                        "taskIds": {"type": "array"},
                        "found": {"type": "boolean"},
                        "sourceNoteIds": {"type": "array"},
                    },
                },
            }
        },
    }

    r1 = vh.post_responses(client, "", payload=payload)
    assert r1.status_code == 200, r1.text[:500]
    assert r1.json()["status"] == "completed"
    assert vh.responses_memory(r1.json()) == answer
    assert len(fake_ai.answer_calls) == 1
    assert question in fake_ai.answer_calls[0]["prompt"]
    assert _note_count() == 0, "Ask path must not store a note"
    assert fake_ai.classify_calls == [], "Ask path must not classify/store a memory note"
    assert _task_count() == 0

    # Ask is not deduped: the same question is answered again.
    r2 = vh.post_responses(client, "", payload=payload)
    assert r2.status_code == 200, r2.text[:400]
    assert len(fake_ai.answer_calls) == 2, "Ask path should not be idempotency-cached"
    assert _note_count() == 0


def test_responses_embedding_failure_still_stores_note(client, fake_ai):
    transcript = f"Device embed outage note {vh.uid()}"
    fake_ai.set_memory_for(transcript, vh.make_memory(title="Device embed outage"))
    fake_ai.embed_error = RuntimeError("embed down")
    resp = vh.post_responses(client, transcript, schema=vh.FULL_DEVICE_SCHEMA)
    assert resp.status_code == 200, (
        f"embedding failure must not fail device capture; got {resp.status_code}: {resp.text[:400]}"
    )
    parsed = vh.responses_memory(resp.json())
    assert parsed["title"] == "Device embed outage"
    assert _note_count() == 1
    row = vh.db_row("SELECT * FROM notes")
    assert row["transcript"] == transcript
    assert row["embedding"] is None


def test_responses_classify_failure_returns_502_503(client, fake_ai):
    transcript = f"Device classify outage note {vh.uid()}"
    fake_ai.classify_error = RuntimeError("deepseek down")
    resp = vh.post_responses(client, transcript, schema=vh.FULL_DEVICE_SCHEMA)
    assert resp.status_code in (502, 503), (
        f"expected 502/503 on classifier failure, got {resp.status_code}: {resp.text[:300]}"
    )
    assert _note_count() == 0


def test_responses_content_hash_dedupe(client, fake_ai):
    transcript = f"Device dedupe note {vh.uid()}"
    fake_ai.set_memory_for(
        transcript,
        vh.make_memory(title="Device dedupe", tasks=[vh.make_task("Dedupe task")]),
    )
    r1 = vh.post_responses(client, transcript, schema=vh.FULL_DEVICE_SCHEMA)
    r2 = vh.post_responses(client, transcript, schema=vh.FULL_DEVICE_SCHEMA)
    assert r1.status_code == 200 and r2.status_code == 200, (r1.text[:300], r2.text[:300])
    assert vh.responses_memory(r1.json()) == vh.responses_memory(r2.json())
    assert _note_count() == 1, "device content-hash dedupe created a duplicate note"
    assert _task_count() == 1
    assert len(fake_ai.classify_calls) == 1, "device replay re-ran classify"

    # Different transcript -> new note.
    transcript2 = f"Device dedupe note other {vh.uid()}"
    fake_ai.set_memory_for(transcript2, vh.make_memory(title="Device dedupe other"))
    r3 = vh.post_responses(client, transcript2, schema=vh.FULL_DEVICE_SCHEMA)
    assert r3.status_code == 200, r3.text[:300]
    assert _note_count() == 2


def test_responses_replay_returns_same_envelope(client, fake_ai):
    """Contract: repeated request returns the same envelope (not just the same note)."""
    transcript = f"Device envelope replay {vh.uid()}"
    fake_ai.set_memory_for(transcript, vh.make_memory(title="Envelope replay"))
    r1 = vh.post_responses(client, transcript, schema=vh.FULL_DEVICE_SCHEMA)
    r2 = vh.post_responses(client, transcript, schema=vh.FULL_DEVICE_SCHEMA)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json() == r2.json(), (
        "content-hash replay should return the cached envelope unchanged; "
        f"r1.id={r1.json().get('id')!r} r2.id={r2.json().get('id')!r}"
    )
    assert _note_count() == 1


def test_responses_explicit_idempotency_key(client, fake_ai):
    transcript = f"Device keyed note {vh.uid()}"
    fake_ai.set_memory_for(transcript, vh.make_memory(title="Device keyed"))
    key = "resp-key-" + vh.uid()

    r1 = vh.post_responses(
        client, transcript, schema=vh.FULL_DEVICE_SCHEMA, idempotency_key=key
    )
    assert r1.status_code == 200, r1.text[:400]
    r2 = vh.post_responses(
        client, transcript, schema=vh.FULL_DEVICE_SCHEMA, idempotency_key=key
    )
    assert r2.status_code == 200, r2.text[:400]
    assert r1.json() == r2.json(), "same key should replay the first envelope"
    assert _note_count() == 1
    assert len(fake_ai.classify_calls) == 1

    # Same key + different content -> first cached response (key is the identity).
    transcript2 = f"Device keyed note different {vh.uid()}"
    fake_ai.set_memory_for(transcript2, vh.make_memory(title="Should not be stored"))
    r3 = vh.post_responses(
        client, transcript2, schema=vh.FULL_DEVICE_SCHEMA, idempotency_key=key
    )
    assert r3.status_code == 200, r3.text[:400]
    assert r3.json() == r1.json(), (
        "same Idempotency-Key with different device content must replay the first envelope"
    )
    assert _note_count() == 1
    assert len(fake_ai.classify_calls) == 1

    # Different explicit key + same content -> separate capture (bypasses content hash).
    r4 = vh.post_responses(
        client,
        transcript,
        schema=vh.FULL_DEVICE_SCHEMA,
        idempotency_key=key + "-second",
    )
    assert r4.status_code == 200, r4.text[:400]
    assert r4.json()["id"] != r1.json()["id"]
    assert _note_count() == 2
    assert len(fake_ai.classify_calls) == 2


# ---------------------------------------------------------------------------
# Concurrency: duplicate requests in the same process are serialized
# ---------------------------------------------------------------------------


def test_concurrent_duplicate_text_ingest_is_serialized(client, fake_ai):
    from app.main import app

    headers = vh.web_headers(client)
    text = f"Concurrent duplicate capture {vh.uid()}"
    mem = vh.make_memory(
        title="Concurrent note", tasks=[vh.make_task("Only once", due_utc="")]
    )

    async def slow_classify(transcript, now_iso, tz):
        await asyncio.sleep(0.15)
        return copy.deepcopy(mem)

    fake_ai.classify_handler = slow_classify
    ip = vh.next_client_ip()

    async def run():
        transport = httpx.ASGITransport(app=vh.ClientIPWrap(app, ip))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as ac:
            return await asyncio.gather(
                ac.post("/api/notes/text", json={"text": text}, headers=headers),
                ac.post("/api/notes/text", json={"text": text}, headers=headers),
            )

    r1, r2 = asyncio.run(run())
    assert r1.status_code == 200 and r2.status_code == 200, (
        f"concurrent capture failed: {r1.status_code}/{r2.status_code} "
        f"{r1.text[:200]} / {r2.text[:200]}"
    )
    assert r1.json()["id"] == r2.json()["id"], (
        "concurrent duplicate requests returned different note ids (not serialized): "
        f"{r1.json()['id']} vs {r2.json()['id']}"
    )
    assert _note_count() == 1, "concurrent duplicate requests created 2 notes"
    assert _task_count() == 1, "concurrent duplicate requests duplicated tasks"
    assert len(fake_ai.classify_calls) == 1, (
        f"concurrent duplicate requests were not serialized: classify ran "
        f"{len(fake_ai.classify_calls)} times"
    )
