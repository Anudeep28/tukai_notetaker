"""Sprint 2 Ask RAG tests: device Ask context, web POST /api/ask grounding.

Covers tmp/sprint2-contract.md §2:
  * retrieval query extraction (device) and augmentation (additive "Server
    notes/tasks" context; byte-identical prompt when nothing is retrieved)
  * device Ask: exact answer/action/taskIds/sourceNoteIds returned untouched,
    no note stored, no idempotency cache, retrieval failure non-fatal
  * web Ask: citations filtered to retrieved notes (dedupe/order/max 6),
    sources metadata in cited order, taskIds filtered to gathered open tasks
    (dedupe/max 20), action downgraded to clarify, found formula, empty-answer
    fallback, no action executed, no note stored, 422/503/502, retrieval
    failure non-fatal
  * ai.embed / ai.answer_action monkeypatched throughout (no live AI calls)
"""
from __future__ import annotations

import pytest

import verify_helpers as vh
from app.ask import augment_prompt, extract_query, validate_web_answer

FALLBACK = "I couldn't find anything about that in your notes."
ASK_RESPONSE_KEYS = {"answer", "action", "taskIds", "found", "sourceNoteIds", "sources"}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _headers(client):
    return vh.web_headers(client)


def _ask(client, headers, question, *, idempotency_key=None):
    h = dict(headers)
    if idempotency_key is not None:
        h["Idempotency-Key"] = idempotency_key
    return client.post("/api/ask", json={"question": question}, headers=h)


def _device_ask(client, prompt, *, instructions="You are Pala. Answer from memories."):
    payload = {
        "input": prompt,
        "instructions": instructions,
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
    return client.post("/v1/responses", json=payload, headers=vh.device_headers())


def _open_tasks(client, headers):
    return client.get("/api/tasks", params={"status": "open"}, headers=headers).json()["tasks"]


def _task(client, headers, note_id, title, status="open"):
    tasks = client.get("/api/tasks", params={"status": status}, headers=headers).json()["tasks"]
    found = [t for t in tasks if t["note_id"] == note_id and t["title"] == title]
    assert len(found) == 1, f"expected one {status} task {title!r} on note {note_id}, got {tasks!r}"
    return found[0]


def _mark_done(client, headers, task_id):
    resp = client.patch(f"/api/tasks/{task_id}", json={"status": "done"}, headers=headers)
    assert resp.status_code == 200, f"mark done failed: {resp.status_code} {resp.text[:300]}"
    return resp


def _seed_dentist_and_invoice(client, fake_ai):
    """Two notes; only the dentist note matches 'dentist appointment' lexically.

    Returns ids/tasks needed by web Ask tests. Embedding is forced to fail after
    ingest so retrieval uses the lexical fallback deterministically.
    """
    headers = _headers(client)
    a_text = f"Book dentist appointment for next week {vh.uid()}"
    a_id = vh.create_note(
        client,
        headers,
        fake_ai,
        a_text,
        vh.make_memory(
            title="Dentist visit",
            summary="See the dentist about the molar",
            kind="task",
            tasks=[
                vh.make_task(
                    "Call the dentist",
                    due_utc=vh.future_due_iso(1),
                    date_precision="time",
                    original_time="tomorrow at 5",
                ),
                vh.make_task("Buy floss"),
            ],
        ),
    )
    b_text = f"Pay the invoice and tax bill {vh.uid()}"
    b_id = vh.create_note(
        client,
        headers,
        fake_ai,
        b_text,
        vh.make_memory(
            title="Invoice payment",
            summary="Settle the tax invoice",
            kind="thought",
            tasks=[vh.make_task("Pay invoice", due_utc=vh.future_due_iso(2), date_precision="time")],
        ),
    )
    a_open = _task(client, headers, a_id, "Call the dentist", "open")
    a_done = _task(client, headers, a_id, "Buy floss", "open")
    _mark_done(client, headers, a_done["id"])
    b_open = _task(client, headers, b_id, "Pay invoice", "open")

    # Retrieval-time embedding fails -> lexical fallback for deterministic retrieval.
    fake_ai.embed_error = RuntimeError("embedding service down")
    return {
        "headers": headers,
        "a_id": a_id,
        "b_id": b_id,
        "a_open": a_open,
        "a_done": a_done,
        "b_open": b_open,
    }


# ===========================================================================
# Unit: extract_query / augment_prompt / validate_web_answer
# ===========================================================================


def test_extract_query_markers_and_precedence():
    assert (
        extract_query("You are Pala.\nQuestion: What did I plan for the dentist?\n\nBe brief.")
        == "What did I plan for the dentist?"
    )
    assert extract_query("User question: When is rent due?\n\nContext") == "When is rent due?"
    assert extract_query("Ask: Which task is first?") == "Which task is first?"
    assert extract_query("ASK: uppercase marker") == "uppercase marker"
    assert extract_query("lowercase question: is this used?") == "is this used?"
    # "Question:" wins over a later "Ask:" marker.
    assert extract_query("Question: first\n\nAsk: second") == "first"
    # "User question:" wins over "Ask:" (marker candidate stops at a blank line).
    assert extract_query("User question: user one\n\nAsk: ask one") == "user one"
    # Marker candidate is cut at the first blank line and capped at 500 chars.
    assert extract_query("Ask: line one\nline two\n\nfooter") == "line one\nline two"
    long_q = extract_query("Question: " + "x" * 600)
    assert len(long_q) == 500 and long_q == "x" * 500


def test_extract_query_device_user_utterance():
    prompt = (
        "Local time: 2026-12-25T22:30:00+05:30\n"
        "User utterance: with whom is the meeting tomorrow\n"
        "OPEN TASKS (authoritative):\n"
        "[t1] type=reminder due=2026-12-26T09:00:00Z title=Set up a meeting with Hemant\n"
        "Relevant memories:\n"
        "[Note #12] Title: Meeting with Hemant"
    )
    assert extract_query(prompt) == "with whom is the meeting tomorrow"
    assert (
        extract_query("User utterance: When is the meeting?\nOPEN TASKS (authoritative):\n- x")
        == "When is the meeting?"
    )


def test_extract_query_fallbacks():
    # No marker: last line containing '?' wins.
    assert extract_query("System prompt\nWhat is due today?\nThanks") == "What is due today?"
    assert extract_query("line one?\nline two?\nno q") == "line two?"
    # No marker, no '?': last 500 chars.
    assert extract_query("just some text\nno question here") == "just some text\nno question here"
    assert extract_query("a" * 600) == "a" * 500
    assert extract_query("") == ""
    assert extract_query("   ") == ""


def test_augment_prompt_no_context_is_byte_identical():
    assert augment_prompt("Q?", {"context": ""}) == "Q?"
    assert augment_prompt("Q?", {}) == "Q?"
    assert augment_prompt("Q?", None) == "Q?"


def test_augment_prompt_with_context_is_additive():
    prompt = "Original device prompt"
    ctx = {"context": "Server notes (cite ids in sourceNoteIds):\n- [note 1 | task] T — S"}
    out = augment_prompt(prompt, ctx)
    assert out.startswith(prompt + "\n\n"), "context must be appended to the original prompt"
    assert "--- Server context retrieved from the user's archive ---" in out
    assert "--- End server context ---" in out
    assert ctx["context"] in out
    assert "Server notes" in out


def _validate_context():
    notes = [
        {
            "id": i,
            "title": f"Note {i}",
            "kind": "task" if i == 1 else "thought",
            "summary": f"Summary {i}",
        }
        for i in range(1, 9)
    ]
    return {
        "notes": notes,
        "note_ids": [1, 2, 3, 4, 5, 6, 7, 8],
        "task_ids": ["10", "11", "12"],
    }


def test_validate_web_answer_filters_dedupes_and_builds_sources():
    ctx = _validate_context()
    raw = {
        "answer": "  You planned to call the dentist.  ",
        "action": "complete_task",
        "taskIds": [11, "11", "10", 999, "x", "12"],
        "sourceNoteIds": ["2", 2, 1, 999, "bad", 3, 4, 5, 6, 7, 8],
        "found": False,  # ignored for web: recomputed
    }
    out = validate_web_answer(raw, ctx)
    assert set(out) == ASK_RESPONSE_KEYS
    assert out["answer"] == "You planned to call the dentist."
    assert out["sourceNoteIds"] == [2, 1, 3, 4, 5, 6], (
        "citations must be filtered to retrieved notes, deduped, order preserved, max 6"
    )
    assert [s["id"] for s in out["sources"]] == [2, 1, 3, 4, 5, 6]
    for source in out["sources"]:
        assert set(source) == {"id", "title", "kind", "summary"}, f"source keys: {sorted(source)}"
    by_id = {s["id"]: s for s in out["sources"]}
    assert by_id[1] == {"id": 1, "title": "Note 1", "kind": "task", "summary": "Summary 1"}
    assert by_id[2] == {"id": 2, "title": "Note 2", "kind": "thought", "summary": "Summary 2"}
    assert out["taskIds"] == ["11", "10", "12"], (
        "taskIds must be filtered to allowed open tasks, stringified, deduped, order preserved"
    )
    assert out["action"] == "complete_task"
    assert out["found"] is True


def test_validate_web_answer_action_downgrade_and_found_rules():
    ctx = {
        "notes": [{"id": 1, "title": "N1", "kind": "thought", "summary": "S1"}],
        "note_ids": [1],
        "task_ids": ["10"],
    }

    # complete_* with only invalid task ids -> clarify, found False (no valid citations).
    for action in ("complete_task", "complete_today", "complete_all"):
        out = validate_web_answer(
            {"answer": "Doing it.", "action": action, "taskIds": ["999", "x"], "sourceNoteIds": []},
            ctx,
        )
        assert out["action"] == "clarify", f"{action} with no valid taskIds should become clarify"
        assert out["taskIds"] == []
        assert out["found"] is False

    # complete_all with a valid task id keeps the action; found True from task_ids alone.
    out = validate_web_answer(
        {"answer": "All done.", "action": "complete_all", "taskIds": [10], "sourceNoteIds": []},
        ctx,
    )
    assert out["action"] == "complete_all"
    assert out["taskIds"] == ["10"]
    assert out["sources"] == []
    assert out["found"] is True, "valid task ids alone make found True for a non-empty answer"

    # clarify is preserved; no citations -> found False.
    out = validate_web_answer(
        {"answer": "Which one?", "action": "clarify", "taskIds": [], "sourceNoteIds": []}, ctx
    )
    assert out["action"] == "clarify"
    assert out["found"] is False

    # action none with a valid citation -> found True; action unchanged.
    out = validate_web_answer(
        {"answer": "From your notes.", "action": "none", "taskIds": [], "sourceNoteIds": [1]}, ctx
    )
    assert out["action"] == "none"
    assert out["sourceNoteIds"] == [1]
    assert out["found"] is True

    # Unknown action normalises to none.
    out = validate_web_answer(
        {"answer": "Hmm.", "action": "delete_everything", "taskIds": [], "sourceNoteIds": []}, ctx
    )
    assert out["action"] == "none"
    assert out["found"] is False

    # Invalid-only citations -> sources empty, found False, answer preserved.
    out = validate_web_answer(
        {"answer": "Cited wrong.", "action": "none", "taskIds": [], "sourceNoteIds": [999, "1x"]},
        ctx,
    )
    assert out["sourceNoteIds"] == []
    assert out["sources"] == []
    assert out["found"] is False
    assert out["answer"] == "Cited wrong."


def test_validate_web_answer_empty_answer_fallback_rules():
    ctx = {
        "notes": [{"id": 1, "title": "N1", "kind": "thought", "summary": "S1"}],
        "note_ids": [1],
        "task_ids": ["10"],
    }

    # Empty answer + none -> fallback sentence, found False, action none.
    out = validate_web_answer(
        {"answer": "   ", "action": "none", "taskIds": [], "sourceNoteIds": []}, ctx
    )
    assert out["answer"] == FALLBACK
    assert out["found"] is False
    assert out["action"] == "none"
    assert out["sourceNoteIds"] == [] and out["sources"] == [] and out["taskIds"] == []

    # Empty answer + clarify -> clarify preserved (contract: none unless clarify).
    out = validate_web_answer(
        {"answer": "", "action": "clarify", "taskIds": [], "sourceNoteIds": []}, ctx
    )
    assert out["answer"] == FALLBACK
    assert out["found"] is False
    assert out["action"] == "clarify"

    # Empty answer + complete_task -> action none; filtered ids are still returned.
    out = validate_web_answer(
        {"answer": "", "action": "complete_task", "taskIds": [10, 999], "sourceNoteIds": [1, 99]},
        ctx,
    )
    assert out["answer"] == FALLBACK
    assert out["found"] is False
    assert out["action"] == "none"
    assert out["taskIds"] == ["10"], "filtered taskIds should still be returned"
    assert out["sourceNoteIds"] == [1]
    assert [s["id"] for s in out["sources"]] == [1]

    # Non-empty answer is trimmed, not replaced.
    out = validate_web_answer(
        {"answer": "  Real answer  ", "action": "none", "taskIds": [], "sourceNoteIds": []}, ctx
    )
    assert out["answer"] == "Real answer"
    assert out["found"] is False


def test_validate_web_answer_task_ids_cap_20():
    ctx = {
        "notes": [],
        "note_ids": [],
        "task_ids": [str(i) for i in range(1, 31)],
    }
    out = validate_web_answer(
        {"answer": "ok", "action": "complete_all", "taskIds": list(range(1, 31)), "sourceNoteIds": []},
        ctx,
    )
    assert out["taskIds"] == [str(i) for i in range(1, 21)], "taskIds must be capped at 20, order preserved"
    assert out["action"] == "complete_all"
    assert out["found"] is True


# ===========================================================================
# Device Ask (/v1/responses pala_action_response)
# ===========================================================================


def test_device_ask_no_context_prompt_byte_identical(client, fake_ai):
    """Empty archive: prompt passed to ai.answer_action is unchanged; answer returned verbatim."""
    exact = {
        "answer": "Exact device answer.",
        "action": "complete_task",
        "taskIds": ["task-42"],
        "found": True,
        "sourceNoteIds": [7],
        "extra_from_model": "kept",
    }
    fake_ai.answer_result = exact
    prompt = "What did I plan for the dentist?"
    instructions = "You are Pala. Answer from the supplied memories."

    resp = _device_ask(client, prompt, instructions=instructions)
    assert resp.status_code == 200, resp.text[:400]
    assert vh.responses_memory(resp.json()) == exact, (
        "device Ask must return the model answer/ids exactly (no filtering/rewriting)"
    )
    assert len(fake_ai.answer_calls) == 1
    call = fake_ai.answer_calls[0]
    assert call["prompt"] == prompt, "no-context prompt must be byte-identical (no context appended)"
    assert call["instructions"] == instructions
    assert "Server context" not in call["prompt"]
    assert vh.db_scalar("SELECT count(*) FROM notes") == 0
    assert vh.db_scalar("SELECT count(*) FROM tasks") == 0
    assert vh.db_scalar("SELECT count(*) FROM idempotency_keys") == 0

    # Ask is not idempotency-cached: the same request calls the model again.
    again = _device_ask(client, prompt, instructions=instructions)
    assert again.status_code == 200
    assert vh.responses_memory(again.json()) == exact
    assert len(fake_ai.answer_calls) == 2
    assert vh.db_scalar("SELECT count(*) FROM notes") == 0
    assert vh.db_scalar("SELECT count(*) FROM idempotency_keys") == 0


def test_device_ask_with_context_augments_prompt_but_returns_answer_untouched(client, fake_ai):
    seeded = _seed_dentist_and_invoice(client, fake_ai)
    headers = seeded["headers"]
    a_id = seeded["a_id"]
    a_open = seeded["a_open"]
    a_done = seeded["a_done"]
    b_id = seeded["b_id"]

    exact = {
        "answer": "Server says: call the dentist.",
        "action": "complete_task",
        "taskIds": ["9999"],
        "found": True,
        "sourceNoteIds": [424242],
    }
    fake_ai.answer_result = exact
    instructions = "You are Pala. Answer from the supplied memories."
    prompt = "You are Pala, the user's notetaker.\nQuestion: dentist appointment"

    before_notes = vh.db_scalar("SELECT count(*) FROM notes")
    before_tasks = vh.db_scalar("SELECT count(*) FROM tasks")
    before_idem = vh.db_scalar("SELECT count(*) FROM idempotency_keys")  # ingest dedupe rows

    resp = _device_ask(client, prompt, instructions=instructions)
    assert resp.status_code == 200, resp.text[:500]
    assert vh.responses_memory(resp.json()) == exact, (
        "device Ask must not filter or rewrite answer/action/taskIds/found/sourceNoteIds"
    )

    assert len(fake_ai.answer_calls) == 1
    call = fake_ai.answer_calls[0]
    assert call["instructions"] == instructions, "device instructions must be passed through unchanged"
    sent_prompt = call["prompt"]
    assert sent_prompt.startswith(prompt + "\n\n"), "context must be additive (original prompt kept first)"
    assert "--- Server context retrieved from the user's archive ---" in sent_prompt
    assert "--- End server context ---" in sent_prompt
    assert "Server notes (cite ids in sourceNoteIds):" in sent_prompt, (
        f"retrieved note context missing from device Ask prompt:\n{sent_prompt}"
    )
    assert f"[note {a_id} | task] Dentist visit" in sent_prompt
    assert "See the dentist about the molar" in sent_prompt
    assert "Server tasks (use only these ids in taskIds):" in sent_prompt
    assert f"[task {a_open['id']} |" in sent_prompt
    assert "Call the dentist" in sent_prompt
    assert "said: tomorrow at 5" in sent_prompt, "task original wording should be in the context"
    # Only the open task is offered; done task excluded; non-retrieved note not included.
    assert "Buy floss" not in sent_prompt, "done tasks must not be offered as open task context"
    assert "Invoice payment" not in sent_prompt, (
        "lexical fallback retrieval should not include the non-matching invoice note"
    )

    # No note stored, no action executed, no idempotency cache entry.
    assert vh.db_scalar("SELECT count(*) FROM notes") == before_notes
    assert vh.db_scalar("SELECT count(*) FROM tasks") == before_tasks
    assert vh.db_scalar("SELECT id FROM tasks WHERE id = %s AND status = 'open'", (a_open["id"],)) == a_open["id"]
    assert vh.db_scalar("SELECT status FROM tasks WHERE id = %s", (a_done["id"],)) == "done"
    assert vh.db_scalar("SELECT count(*) FROM idempotency_keys") == before_idem, (
        "Ask must not add idempotency cache rows"
    )

    # Repeat request: not cached; still no note; exact same answer.
    again = _device_ask(client, prompt, instructions=instructions)
    assert again.status_code == 200
    assert vh.responses_memory(again.json()) == exact
    assert len(fake_ai.answer_calls) == 2
    assert vh.db_scalar("SELECT count(*) FROM notes") == before_notes
    assert vh.db_scalar("SELECT count(*) FROM idempotency_keys") == before_idem

    # Sanity: the invoice note was not retrieved, but exists.
    assert vh.db_scalar("SELECT count(*) FROM notes WHERE id = %s", (b_id,)) == 1


def test_device_ask_query_fallback_last_question_line(client, fake_ai):
    """No Question:/Ask: marker: last line containing '?' drives retrieval."""
    headers = _headers(client)
    vh.create_note(
        client,
        headers,
        fake_ai,
        f"Book dentist appointment for next week {vh.uid()}",
        vh.make_memory(title="Dentist visit", summary="See the dentist about the molar"),
    )
    fake_ai.embed_error = RuntimeError("embed down")
    fake_ai.answer_result = {
        "answer": "device answer",
        "action": "none",
        "taskIds": [],
        "found": False,
        "sourceNoteIds": [],
    }
    prompt = "System preamble without a marker\nSome context line\ndentist appointment?"
    resp = _device_ask(client, prompt)
    assert resp.status_code == 200, resp.text[:400]
    sent = fake_ai.answer_calls[0]["prompt"]
    assert sent.startswith(prompt + "\n\n")
    assert "Server notes (cite ids in sourceNoteIds):" in sent
    assert "Dentist visit" in sent


def test_device_ask_user_utterance_retrieves_server_note(client, fake_ai):
    """The firmware prompt marker must drive retrieval of a web-created note."""
    headers = _headers(client)
    vh.create_note(
        client,
        headers,
        fake_ai,
        "remind me to setup a meeting tomorrow with Hemant",
        vh.make_memory(
            title="Meeting with Hemant",
            summary="Set up a meeting tomorrow with Hemant",
        ),
    )
    fake_ai.embed_error = RuntimeError("embed down")
    fake_ai.answer_result = {
        "answer": "You have a meeting with Hemant tomorrow.",
        "action": "none",
        "taskIds": [],
        "found": True,
        "sourceNoteIds": [],
    }
    prompt = (
        "Local time: 2026-12-25T22:30:00+05:30\n"
        "User utterance: meeting with Hemant tomorrow\n"
        "OPEN TASKS (authoritative):\n"
        "Relevant memories:"
    )
    resp = _device_ask(client, prompt)
    assert resp.status_code == 200, resp.text[:400]
    sent = fake_ai.answer_calls[0]["prompt"]
    assert sent.startswith(prompt + "\n\n")
    assert "Server notes (cite ids in sourceNoteIds):" in sent
    assert "Meeting with Hemant" in sent
    assert "Hemant" in sent


def test_device_ask_retrieval_failure_is_nonfatal(client, fake_ai, monkeypatch):
    headers = _headers(client)
    vh.create_note(
        client,
        headers,
        fake_ai,
        f"Book dentist appointment for next week {vh.uid()}",
        vh.make_memory(title="Dentist visit"),
    )
    from app import db as db_mod

    async def boom(*args, **kwargs):
        raise RuntimeError("retrieval backend down")

    monkeypatch.setattr(db_mod, "search_hybrid", boom)
    monkeypatch.setattr(db_mod, "all_tasks", boom)
    fake_ai.embed_error = RuntimeError("embed down")
    exact = {"answer": "Answered without context.", "action": "none", "taskIds": [], "found": False, "sourceNoteIds": []}
    fake_ai.answer_result = exact
    prompt = "Question: dentist appointment"

    resp = _device_ask(client, prompt)
    assert resp.status_code == 200, f"retrieval failure must not fail Ask: {resp.status_code} {resp.text[:400]}"
    assert vh.responses_memory(resp.json()) == exact
    assert len(fake_ai.answer_calls) == 1
    assert fake_ai.answer_calls[0]["prompt"] == prompt, (
        "with retrieval failed there is no context, so the prompt must be unchanged"
    )
    assert vh.db_scalar("SELECT count(*) FROM notes") == 1


def test_device_ask_answer_failure_returns_502_503(client, fake_ai):
    fake_ai.answer_error = RuntimeError("deepseek unavailable")
    resp = _device_ask(client, "What is due?")
    assert resp.status_code in (502, 503), (
        f"device Ask model failure should be 502/503, got {resp.status_code}: {resp.text[:300]}"
    )
    assert vh.db_scalar("SELECT count(*) FROM notes") == 0


# ===========================================================================
# Web Ask: POST /api/ask
# ===========================================================================


def test_web_ask_filters_citations_tasks_and_returns_sources(client, fake_ai):
    seeded = _seed_dentist_and_invoice(client, fake_ai)
    headers = seeded["headers"]
    a_id, b_id = seeded["a_id"], seeded["b_id"]
    a_open, a_done, b_open = seeded["a_open"], seeded["a_done"], seeded["b_open"]

    fake_ai.answer_result = {
        "answer": "You planned to call the dentist.",
        "action": "complete_task",
        "taskIds": [
            str(a_open["id"]),
            str(a_done["id"]),
            str(b_open["id"]),
            str(a_open["id"]),
            "9999",
            "abc",
        ],
        "found": False,  # ignored for web
        "sourceNoteIds": [b_id, a_id, a_id, 9999, str(a_id), "bad"],
    }
    question = "dentist appointment"
    before_notes = vh.db_scalar("SELECT count(*) FROM notes")
    before_tasks = vh.db_scalar("SELECT count(*) FROM tasks")
    before_idem = vh.db_scalar("SELECT count(*) FROM idempotency_keys")  # ingest dedupe rows

    resp = _ask(client, headers, question)
    assert resp.status_code == 200, f"web ask: {resp.status_code} {resp.text[:500]}"
    body = resp.json()
    assert set(body) == ASK_RESPONSE_KEYS, f"response keys: {sorted(body)}"
    assert body["answer"] == "You planned to call the dentist."

    # Citations: only retrieved notes (A), deduped, order preserved; B not retrieved.
    assert body["sourceNoteIds"] == [a_id], (
        f"citations must be filtered to retrieved notes; got {body['sourceNoteIds']} (A={a_id}, B={b_id})"
    )
    assert body["sources"] == [
        {
            "id": a_id,
            "title": "Dentist visit",
            "kind": "task",
            "summary": "See the dentist about the molar",
        }
    ]

    # Task ids: valid open tasks kept (A's open + B's open via earliest-open-task
    # gathering), done/unknown/non-str junk dropped, deduped, order preserved.
    assert body["taskIds"] == [str(a_open["id"]), str(b_open["id"])], (
        f"taskIds filtering wrong: {body['taskIds']}"
    )
    assert body["action"] == "complete_task", "action stays when valid task ids remain"
    assert body["found"] is True, "found = non-empty answer AND (sources or task_ids)"

    # Model call: server instructions + question + retrieved context.
    assert len(fake_ai.answer_calls) == 1
    call = fake_ai.answer_calls[0]
    assert call["instructions"].strip(), "web Ask must use non-empty server-side instructions"
    assert "taskIds" in call["instructions"] or "task ids" in call["instructions"].lower()
    assert call["prompt"].startswith(question + "\n\n"), "web prompt = question + additive context"
    assert "Server notes (cite ids in sourceNoteIds):" in call["prompt"]
    assert f"[note {a_id} | task] Dentist visit" in call["prompt"]
    assert "Invoice payment" not in call["prompt"], "non-retrieved note must not be in the prompt"
    # ai.embed was attempted for the question (and failed -> lexical fallback).
    assert fake_ai.embed_calls and fake_ai.embed_calls[-1] == question

    # No note stored, no action executed, no idempotency cache entry.
    assert vh.db_scalar("SELECT count(*) FROM notes") == before_notes
    assert vh.db_scalar("SELECT count(*) FROM tasks") == before_tasks
    assert vh.db_scalar("SELECT status FROM tasks WHERE id = %s", (a_open["id"],)) == "open", (
        "complete_task action must not be executed server-side"
    )
    assert vh.db_scalar("SELECT status FROM tasks WHERE id = %s", (a_done["id"],)) == "done"
    assert vh.db_scalar("SELECT status FROM tasks WHERE id = %s", (b_open["id"],)) == "open"
    assert vh.db_scalar("SELECT count(*) FROM idempotency_keys") == before_idem, (
        "Ask must not add idempotency cache rows"
    )

    # Ask is not cached even when an Idempotency-Key header is supplied.
    key = "ask-idem-" + vh.uid()
    r1 = _ask(client, headers, question, idempotency_key=key)
    r2 = _ask(client, headers, question, idempotency_key=key)
    assert r1.status_code == 200 and r2.status_code == 200
    assert len(fake_ai.answer_calls) == 3, "Ask must not be idempotency-cached"
    assert vh.db_scalar("SELECT count(*) FROM idempotency_keys") == before_idem
    assert vh.db_scalar("SELECT count(*) FROM notes") == before_notes


def test_web_ask_only_earliest_12_open_tasks_are_allowed(client, fake_ai):
    headers = _headers(client)
    # Retrieved note: matches 'dentist appointment', has no tasks.
    a_id = vh.create_note(
        client,
        headers,
        fake_ai,
        f"Book dentist appointment for next week {vh.uid()}",
        vh.make_memory(title="Dentist visit", summary="See the dentist"),
    )
    # Non-retrieved note with 13 open tasks due 1h..13h from now; only earliest 12 gathered.
    tasks = [
        vh.make_task(f"Invoice task {i:02d}", due_utc=vh.future_due_iso(i), date_precision="time")
        for i in range(1, 14)
    ]
    b_id = vh.create_note(
        client,
        headers,
        fake_ai,
        f"Pay the invoice and tax bill {vh.uid()}",
        vh.make_memory(title="Invoice payment", summary="Settle the tax invoice", tasks=tasks),
    )
    fake_ai.embed_error = RuntimeError("embed down")

    open_tasks = {t["title"]: t for t in _open_tasks(client, headers)}
    assert len(open_tasks) == 13, f"setup: expected 13 open tasks, got {len(open_tasks)}"
    t1 = open_tasks["Invoice task 01"]
    t13 = open_tasks["Invoice task 13"]
    before_idem = vh.db_scalar("SELECT count(*) FROM idempotency_keys")  # ingest dedupe rows

    calls = {"n": 0}

    def handler(instructions, prompt):
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "answer": "First answer.",
                "action": "complete_task",
                "taskIds": [str(t13["id"]), str(t1["id"]), "9999"],
                "found": True,
                "sourceNoteIds": [],
            }
        return {
            "answer": "Second answer.",
            "action": "complete_all",
            "taskIds": [str(t13["id"])],
            "found": True,
            "sourceNoteIds": [],
        }

    fake_ai.answer_handler = handler

    r1 = _ask(client, headers, "dentist appointment")
    assert r1.status_code == 200, r1.text[:500]
    b1 = r1.json()
    # t13 is the 13th earliest open task and its note is not retrieved -> filtered
    # out; t1 is within the earliest 12 -> allowed.
    assert b1["taskIds"] == [str(t1["id"])], (
        f"only the earliest 12 open tasks should be allowed; got taskIds={b1['taskIds']} "
        f"(t1={t1['id']}, t13={t13['id']})"
    )
    assert b1["action"] == "complete_task"
    assert b1["sourceNoteIds"] == [] and b1["sources"] == []
    assert b1["found"] is True, "valid task ids (even without note citations) make found True"

    r2 = _ask(client, headers, "dentist appointment")
    assert r2.status_code == 200, r2.text[:500]
    b2 = r2.json()
    assert b2["taskIds"] == [], "t13 is not an allowed open task id"
    assert b2["action"] == "clarify", "complete_all with no valid taskIds must downgrade to clarify"
    assert b2["sourceNoteIds"] == [] and b2["sources"] == []
    assert b2["found"] is False, "non-empty answer but no valid citations/tasks -> found False"
    assert b2["answer"] == "Second answer."

    # Nothing executed; no note created.
    assert vh.db_scalar("SELECT status FROM tasks WHERE id = %s", (t1["id"],)) == "open"
    assert vh.db_scalar("SELECT status FROM tasks WHERE id = %s", (t13["id"],)) == "open"
    assert vh.db_scalar("SELECT count(*) FROM notes") == 2
    assert vh.db_scalar("SELECT count(*) FROM tasks") == 13
    assert vh.db_scalar("SELECT count(*) FROM idempotency_keys") == before_idem
    # Prompt includes the retrieved note but not the non-retrieved one.
    assert "Dentist visit" in fake_ai.answer_calls[0]["prompt"]
    assert "Invoice payment" not in fake_ai.answer_calls[0]["prompt"]
    assert a_id and b_id


def test_web_ask_empty_answer_fallback(client, fake_ai):
    headers = _headers(client)
    a_id = vh.create_note(
        client,
        headers,
        fake_ai,
        f"Book dentist appointment for next week {vh.uid()}",
        vh.make_memory(
            title="Dentist visit",
            summary="See the dentist about the molar",
            tasks=[vh.make_task("Call the dentist")],
        ),
    )
    a_open = _task(client, headers, a_id, "Call the dentist", "open")
    fake_ai.embed_error = RuntimeError("embed down")

    answers = iter(
        [
            {"answer": "   ", "action": "none", "taskIds": [], "sourceNoteIds": []},
            {"answer": "", "action": "clarify", "taskIds": [], "sourceNoteIds": []},
            {
                "answer": "",
                "action": "complete_task",
                "taskIds": [str(a_open["id"]), "9999"],
                "sourceNoteIds": [a_id, 99999],
            },
        ]
    )
    fake_ai.answer_handler = lambda instructions, prompt: next(answers)

    # Empty answer + none -> fallback, found False, action none.
    b1 = _ask(client, headers, "dentist appointment").json()
    assert b1["answer"] == FALLBACK
    assert b1["found"] is False
    assert b1["action"] == "none"
    assert b1["sourceNoteIds"] == [] and b1["sources"] == [] and b1["taskIds"] == []

    # Empty answer + clarify -> clarify preserved.
    b2 = _ask(client, headers, "dentist appointment").json()
    assert b2["answer"] == FALLBACK
    assert b2["found"] is False
    assert b2["action"] == "clarify"

    # Empty answer + complete_task -> action none; filtered ids still returned.
    b3 = _ask(client, headers, "dentist appointment").json()
    assert b3["answer"] == FALLBACK
    assert b3["found"] is False
    assert b3["action"] == "none"
    assert b3["taskIds"] == [str(a_open["id"])]
    assert b3["sourceNoteIds"] == [a_id]
    assert [s["id"] for s in b3["sources"]] == [a_id]

    # No action executed / no note stored.
    assert vh.db_scalar("SELECT status FROM tasks WHERE id = %s", (a_open["id"],)) == "open"
    assert vh.db_scalar("SELECT count(*) FROM notes") == 1


@pytest.mark.parametrize("action", ["complete_task", "complete_today", "complete_all"])
def test_web_ask_action_downgraded_to_clarify_without_valid_tasks(client, fake_ai, action):
    """Empty archive: complete_* with no valid task ids -> clarify (and no citations)."""
    headers = _headers(client)
    fake_ai.answer_result = {
        "answer": "Doing it.",
        "action": action,
        "taskIds": ["1", "2"],
        "found": True,
        "sourceNoteIds": [1],
    }
    resp = _ask(client, headers, "anything at all")
    assert resp.status_code == 200, resp.text[:400]
    body = resp.json()
    assert body["action"] == "clarify", f"{action} with no allowed tasks must become clarify"
    assert body["taskIds"] == []
    assert body["sourceNoteIds"] == [] and body["sources"] == []
    assert body["found"] is False
    assert body["answer"] == "Doing it."


def test_web_ask_no_context_prompt_and_instructions(client, fake_ai):
    """Empty archive: model prompt is just the question; server instructions still sent."""
    headers = _headers(client)
    fake_ai.answer_result = {
        "answer": "Nothing found.",
        "action": "none",
        "taskIds": [],
        "found": True,
        "sourceNoteIds": [1],
    }
    question = "what is the meaning of life?"
    resp = _ask(client, headers, question)
    assert resp.status_code == 200, resp.text[:400]
    call = fake_ai.answer_calls[0]
    assert call["prompt"] == question, "with no context the web prompt is the bare question"
    assert call["instructions"].strip(), "server-side instructions must be used"
    body = resp.json()
    # No retrieved notes -> citation filtered; non-empty answer but nothing valid -> found False.
    assert body["answer"] == "Nothing found."
    assert body["sourceNoteIds"] == [] and body["sources"] == []
    assert body["found"] is False
    assert body["action"] == "none"


def test_web_ask_validation_422(client, fake_ai):
    headers = _headers(client)
    invalid_bodies = [
        ({}, "missing question"),
        ({"question": ""}, "empty question"),
        ({"question": "   "}, "whitespace question"),
        ({"question": "x" * 1001}, "question over 1000 chars"),
        ({"question": "ok", "bogus": 1}, "extra field"),
        ({"question": 123}, "wrong type"),
        ({"question": None}, "null question"),
    ]
    for payload, why in invalid_bodies:
        resp = client.post("/api/ask", json=payload, headers=headers)
        assert resp.status_code == 422, f"{why}: expected 422, got {resp.status_code}: {resp.text[:300]}"
    assert vh.db_scalar("SELECT count(*) FROM notes") == 0

    # Exactly 1000 chars is accepted.
    resp = client.post("/api/ask", json={"question": "x" * 1000}, headers=headers)
    assert resp.status_code == 200, f"1000-char question should be accepted, got {resp.status_code}: {resp.text[:300]}"


def test_web_ask_upstream_errors_503_502(client, fake_ai):
    headers = _headers(client)

    # RuntimeError (e.g. missing DeepSeek key) -> 503.
    fake_ai.answer_error = RuntimeError("DEEPSEEK_API_KEY not configured")
    resp = _ask(client, headers, "what is due?")
    assert resp.status_code == 503, f"RuntimeError should be 503, got {resp.status_code}: {resp.text[:300]}"
    assert vh.db_scalar("SELECT count(*) FROM notes") == 0
    assert vh.db_scalar("SELECT count(*) FROM idempotency_keys") == 0

    # Any other upstream failure -> 502.
    fake_ai.answer_error = ValueError("unexpected upstream payload")
    resp = _ask(client, headers, "what is due?")
    assert resp.status_code == 502, f"other errors should be 502, got {resp.status_code}: {resp.text[:300]}"
    assert vh.db_scalar("SELECT count(*) FROM notes") == 0
    assert vh.db_scalar("SELECT count(*) FROM idempotency_keys") == 0


def test_web_ask_retrieves_at_most_5_notes(client, fake_ai):
    """Retrieval gathers up to 5 notes; citations beyond that are filtered out."""
    headers = _headers(client)
    created = []
    for i in range(7):
        nid = vh.create_note(
            client,
            headers,
            fake_ai,
            f"Walrus sighting number {i} at the pier {vh.uid()}",
            vh.make_memory(
                title=f"Walrus note {i}",
                summary=f"Walrus summary {i}",
                kind="thought",
            ),
        )
        created.append(nid)
    fake_ai.embed_error = RuntimeError("embed down")
    fake_ai.answer_result = {
        "answer": "Cited everything.",
        "action": "none",
        "taskIds": [],
        "found": True,
        "sourceNoteIds": list(created),  # cites all 7
    }
    resp = _ask(client, headers, "walrus")
    assert resp.status_code == 200, resp.text[:400]
    body = resp.json()
    assert len(body["sourceNoteIds"]) == 5, (
        f"retrieval gathers at most 5 notes; citations must be filtered to them, got {body['sourceNoteIds']}"
    )
    assert set(body["sourceNoteIds"]) <= set(created)
    assert len(set(body["sourceNoteIds"])) == 5, "citation ids must be deduped"
    assert [s["id"] for s in body["sources"]] == body["sourceNoteIds"]
    for source in body["sources"]:
        assert source["title"].startswith("Walrus note")
        assert source["kind"] == "thought"
        assert source["summary"].startswith("Walrus summary")
    assert body["found"] is True
    assert body["action"] == "none"
    prompt = fake_ai.answer_calls[0]["prompt"]
    assert prompt.count("[note ") == 5, f"context should contain exactly 5 notes:\n{prompt}"
    # Citations beyond retrieved notes never appear.
    cited = set(body["sourceNoteIds"])
    for cid in created:
        if cid not in cited:
            assert f"[note {cid} |" not in prompt


def test_web_ask_retrieval_failure_is_nonfatal(client, fake_ai, monkeypatch):
    headers = _headers(client)
    a_id = vh.create_note(
        client,
        headers,
        fake_ai,
        f"Book dentist appointment for next week {vh.uid()}",
        vh.make_memory(title="Dentist visit", summary="See the dentist"),
    )
    from app import db as db_mod

    async def boom(*args, **kwargs):
        raise RuntimeError("retrieval backend down")

    monkeypatch.setattr(db_mod, "search_hybrid", boom)
    monkeypatch.setattr(db_mod, "all_tasks", boom)
    fake_ai.embed_error = RuntimeError("embed down")
    fake_ai.answer_result = {
        "answer": "Answered without context.",
        "action": "none",
        "taskIds": [],
        "found": True,
        "sourceNoteIds": [a_id],
    }
    question = "dentist appointment"
    before_idem = vh.db_scalar("SELECT count(*) FROM idempotency_keys")  # ingest dedupe rows
    resp = _ask(client, headers, question)
    assert resp.status_code == 200, f"retrieval failure must not fail web Ask: {resp.status_code} {resp.text[:300]}"
    body = resp.json()
    assert body["answer"] == "Answered without context."
    assert body["found"] is False, "unretrieved citations are filtered -> found False"
    assert body["sourceNoteIds"] == [] and body["sources"] == []
    assert body["action"] == "none"
    assert body["taskIds"] == []
    call = fake_ai.answer_calls[0]
    assert call["prompt"] == question, "no context retrieved -> prompt is the bare question"
    assert call["instructions"].strip()
    assert vh.db_scalar("SELECT count(*) FROM notes") == 1
    assert vh.db_scalar("SELECT count(*) FROM idempotency_keys") == before_idem
