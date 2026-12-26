"""Briefing/recap plain-text completions must not be captured as notes.

The firmware's daily/weekly briefing and recap requests use the Responses
contract without a JSON schema. Treating them as note classification showed a
memory JSON blob on the device and stored a new note/task/event.
"""
from __future__ import annotations

import verify_helpers as vh


def _post(client, payload):
    return client.post("/v1/responses", json=payload, headers=vh.device_headers())


def test_plain_briefing_completion_is_not_stored(client, fake_ai):
    fake_ai.complete_result = "Today: one meeting at 11:00 with Hemant."
    notes_before = vh.db_scalar("SELECT count(*) FROM notes")
    tasks_before = vh.db_scalar("SELECT count(*) FROM tasks")

    resp = _post(
        client,
        {
            "model": "gpt-4o-mini",
            "instructions": "You are Pala. Give a useful spoken daily briefing.",
            "input": "Local date: 2026-12-26\nAgenda:\nTASK 11:00: Meet Hemant",
            "max_output_tokens": 1024,
        },
    )
    assert resp.status_code == 200, resp.text[:400]
    assert vh.responses_text(resp.json()) == "Today: one meeting at 11:00 with Hemant."
    assert len(fake_ai.complete_calls) == 1
    assert fake_ai.classify_calls == []
    assert vh.db_scalar("SELECT count(*) FROM notes") == notes_before
    assert vh.db_scalar("SELECT count(*) FROM tasks") == tasks_before


def test_plain_recap_completion_is_not_stored(client, fake_ai):
    fake_ai.complete_result = "You made progress on the app."
    resp = _post(
        client,
        {
            "instructions": "Create a concise private second-brain recap.",
            "input": "Period: 2026-12-20 through 2026-12-26\nMemories:\nWorked on the app",
        },
    )
    assert resp.status_code == 200, resp.text[:400]
    assert vh.responses_text(resp.json()) == "You made progress on the app."
    assert len(fake_ai.complete_calls) == 1
    assert fake_ai.classify_calls == []


def test_legacy_transcript_without_schema_still_classifies(client, fake_ai):
    """No-schema firmware note captures (Transcript:) keep the old behaviour."""
    transcript = f"Legacy no-schema capture {vh.uid()}"
    fake_ai.set_memory_for(
        transcript,
        vh.make_memory(title="Legacy note", summary="Should still be stored"),
    )
    resp = _post(client, {"input": f"Transcript: {transcript}"})
    assert resp.status_code == 200, resp.text[:400]
    memory = vh.responses_memory(resp.json())
    assert memory["title"] == "Legacy note"
    assert len(fake_ai.classify_calls) == 1
    assert fake_ai.complete_calls == []
    assert vh.db_scalar("SELECT count(*) FROM notes WHERE transcript = %s", (transcript,)) == 1
