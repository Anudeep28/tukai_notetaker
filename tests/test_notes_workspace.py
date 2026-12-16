"""Note workspace contract tests: detail, PATCH, DELETE, reclassify.

Covers the Sprint 1 note-workspace contract:
  * GET detail includes transcript + all tasks; 404s
  * PATCH editable fields persists, refreshes tsv, recomputes embedding,
    bumps updated_utc; rejects invalid kind/importance/empty/null/unknown fields
  * DELETE cascades tasks
  * reclassify replaces open tasks, keeps completed tasks (no duplicate for a
    completed same-title task), updates note fields + embedding + tsv
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

import verify_helpers as vh

NO_EMBED = lambda _text: None  # noqa: E731
VALID_KINDS = ["thought", "idea", "task", "event", "decision", "question", "reference"]
DUE_FUTURE = "2030-01-02T10:00:00Z"


def _headers(client):
    return vh.web_headers(client)


def _note(client, headers, note_id):
    resp = client.get(f"/api/notes/{note_id}", headers=headers)
    assert resp.status_code == 200, f"GET note {note_id}: {resp.status_code} {resp.text[:300]}"
    return resp.json()["note"]


def _open_and_done(client, headers, note_id):
    note = _note(client, headers, note_id)
    open_tasks = [t for t in note["tasks"] if t["status"] == "open"]
    done_tasks = [t for t in note["tasks"] if t["status"] == "done"]
    return open_tasks, done_tasks


# ---------------------------------------------------------------------------
# GET detail
# ---------------------------------------------------------------------------


def test_note_detail_includes_transcript_and_all_tasks(client, fake_ai):
    headers = _headers(client)
    text = f"Detail test transcript about llamas {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title="Llama notes",
            summary="All about llamas",
            kind="reference",
            importance=2,
            topics=["animals"],
            people=["Ana"],
            projects=["Farm"],
            tasks=[
                vh.make_task("Feed llamas", due_utc=DUE_FUTURE, date_precision="time"),
                vh.make_task("Clean barn"),
            ],
        ),
    )

    resp = client.get(f"/api/notes/{note_id}", headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    note = resp.json()["note"]
    vh.assert_note_shape(note)
    assert note["id"] == note_id
    assert note["transcript"] == text
    assert note["title"] == "Llama notes"
    assert note["kind"] == "reference"
    assert note["importance"] == 2
    assert note["topics"] == ["animals"]
    assert note["people"] == ["Ana"]
    assert note["projects"] == ["Farm"]
    assert note["source"] == "text"
    assert note["language"] == "en"
    assert isinstance(note["schema_version"], int)
    assert note["created_utc"] and note["updated_utc"]
    # Timestamps are UTC instants (Z or +00:00) regardless of the DB session timezone.
    assert note["created_utc"].endswith(("Z", "+00:00")), f"created_utc not UTC: {note['created_utc']!r}"
    assert note["updated_utc"].endswith(("Z", "+00:00")), f"updated_utc not UTC: {note['updated_utc']!r}"

    # Both tasks (open, with due fields) are included and reference the note.
    assert len(note["tasks"]) == 2, f"expected both tasks in detail, got {note['tasks']!r}"
    titles = {t["title"] for t in note["tasks"]}
    assert titles == {"Feed llamas", "Clean barn"}
    for task in note["tasks"]:
        assert task["note_id"] == note_id
        assert task["status"] == "open"
        vh.assert_task_shape(task)
    feed = next(t for t in note["tasks"] if t["title"] == "Feed llamas")
    assert feed["due_utc"], "task due_utc missing in note detail"
    # Accept any ISO-8601 offset (PG session tz may not be UTC); compare the instant.
    assert datetime.fromisoformat(feed["due_utc"].replace("Z", "+00:00")) == datetime(
        2030, 1, 2, 10, 0, tzinfo=timezone.utc
    ), f"due_utc instant mismatch: {feed['due_utc']!r}"
    assert feed["date_precision"] == "time"
    clean = next(t for t in note["tasks"] if t["title"] == "Clean barn")
    assert clean["due_utc"] is None
    assert clean["date_precision"] == "none"

    # Missing note -> 404.
    assert client.get("/api/notes/999999", headers=headers).status_code == 404


# ---------------------------------------------------------------------------
# PATCH: persistence + updated_utc + tsv refresh + embedding recompute
# ---------------------------------------------------------------------------


def test_patch_updates_all_editable_fields(client, fake_ai):
    headers = _headers(client)
    text = f"Original capture about gardening {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title=f"Oldtoken initial {vh.uid()}",
            summary="Initial summary",
            kind="thought",
            importance=1,
            topics=["old"],
        ),
    )
    before = _note(client, headers, note_id)
    before_embed = vh.db_scalar("SELECT embedding FROM notes WHERE id = %s", (note_id,))
    embed_calls_before = len(fake_ai.embed_calls)

    patch = {
        "title": f"Updated quokka title {vh.uid()}",
        "summary": f"Updated summary about quokka {vh.uid()}",
        "kind": "task",
        "importance": 3,
        "topics": ["alpha", "beta"],
        "people": ["Dr. Rao"],
        "projects": ["Project X"],
        "decisions": ["Decide A"],
        "facts": ["Fact A"],
        "questions": ["Question A"],
    }
    resp = client.patch(f"/api/notes/{note_id}", json=patch, headers=headers)
    assert resp.status_code == 200, f"PATCH failed: {resp.status_code} {resp.text[:400]}"
    note = resp.json()["note"]
    vh.assert_note_shape(note)

    assert note["title"] == patch["title"]
    assert note["summary"] == patch["summary"]
    assert note["kind"] == "task"
    assert note["importance"] == 3
    assert note["topics"] == ["alpha", "beta"]
    assert note["people"] == ["Dr. Rao"]
    assert note["projects"] == ["Project X"]
    assert note["decisions"] == ["Decide A"]
    assert note["facts"] == ["Fact A"]
    assert note["questions"] == ["Question A"]
    # Transcript / source / created timestamp are not editable.
    assert note["transcript"] == text
    assert note["source"] == "text"
    assert note["created_utc"] == before["created_utc"]
    assert note["updated_utc"] != before["updated_utc"], "PATCH must bump updated_utc"

    # Persisted (read back through a fresh GET).
    again = _note(client, headers, note_id)
    for field in ("title", "summary", "kind", "importance", "topics", "people", "projects"):
        assert again[field] == patch[field], f"{field} not persisted"

    # Embedding recomputed from the updated content.
    after_embed = vh.db_scalar("SELECT embedding FROM notes WHERE id = %s", (note_id,))
    assert len(fake_ai.embed_calls) > embed_calls_before, "PATCH did not recompute the embedding"
    assert after_embed is not None
    assert list(after_embed) != list(before_embed or []), (
        "stored embedding did not change after editing title/summary"
    )

    # New content is searchable (search_tsv refreshed) and old title token is gone.
    body = client.get("/api/search", params={"q": "quokka"}, headers=headers).json()
    assert note_id in [n["id"] for n in body["notes"]], (
        "PATCHed title/summary not found via search (search_tsv not refreshed)"
    )
    tsv_has_new = vh.db_scalar(
        "SELECT search_tsv @@ to_tsquery('simple', %s) FROM notes WHERE id = %s",
        ("quokka", note_id),
    )
    tsv_has_old = vh.db_scalar(
        "SELECT search_tsv @@ to_tsquery('simple', %s) FROM notes WHERE id = %s",
        ("oldtoken", note_id),
    )
    assert tsv_has_new is True, "search_tsv does not contain the new title/summary tokens"
    assert tsv_has_old is False, "search_tsv still contains the replaced title token"


def test_patch_refreshes_search_index_keyword_isolation(client, fake_ai):
    """Keyword-only mode: new token searchable, replaced old token no longer matches."""
    headers = _headers(client)
    fake_ai.embed_handler = NO_EMBED
    text = f"Original capture about gardening {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(title=f"Oldtoken title {vh.uid()}", summary="Old summary"),
    )

    old_hits = client.get("/api/search", params={"q": "oldtoken"}, headers=headers).json()
    assert note_id in [n["id"] for n in old_hits["notes"]], "setup: old title token should be searchable"

    new_title = f"Fresh quokka title {vh.uid()}"
    resp = client.patch(
        f"/api/notes/{note_id}",
        json={"title": new_title, "summary": "Fresh summary"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text[:300]

    new_hits = client.get("/api/search", params={"q": "quokka"}, headers=headers).json()
    assert new_hits["mode"] == "keyword"
    assert note_id in [n["id"] for n in new_hits["notes"]], "PATCHed title not searchable"

    old_hits = client.get("/api/search", params={"q": "oldtoken"}, headers=headers).json()
    assert note_id not in [n["id"] for n in old_hits["notes"]], (
        "old title token still matches after PATCH (search_tsv not rebuilt)"
    )


def test_patch_partial_only_changes_given_fields(client, fake_ai):
    headers = _headers(client)
    text = f"Partial patch note {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title="Keep most fields",
            summary="Keep summary",
            kind="idea",
            importance=2,
            topics=["keep"],
            people=["Keep Person"],
        ),
    )
    resp = client.patch(f"/api/notes/{note_id}", json={"importance": 0}, headers=headers)
    assert resp.status_code == 200, resp.text[:300]
    note = resp.json()["note"]
    assert note["importance"] == 0
    assert note["title"] == "Keep most fields"
    assert note["summary"] == "Keep summary"
    assert note["kind"] == "idea"
    assert note["topics"] == ["keep"]
    assert note["people"] == ["Keep Person"]


def test_patch_valid_kinds_and_importance_bounds(client, fake_ai):
    headers = _headers(client)
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        f"Kinds and importance {vh.uid()}",
        vh.make_memory(title="Kinds test"),
    )
    for kind in VALID_KINDS:
        resp = client.patch(f"/api/notes/{note_id}", json={"kind": kind}, headers=headers)
        assert resp.status_code == 200, f"kind={kind!r}: {resp.status_code} {resp.text[:200]}"
        assert resp.json()["note"]["kind"] == kind
    for importance in (0, 1, 2, 3):
        resp = client.patch(
            f"/api/notes/{note_id}", json={"importance": importance}, headers=headers
        )
        assert resp.status_code == 200, f"importance={importance}: {resp.status_code} {resp.text[:200]}"
        assert resp.json()["note"]["importance"] == importance


# ---------------------------------------------------------------------------
# PATCH: validation (422) and 404
# ---------------------------------------------------------------------------


INVALID_PATCHES = [
    ({}, "empty patch"),
    ({"bogus": 1}, "unknown-only patch"),
    ({"kind": "banana"}, "invalid kind"),
    ({"kind": "note"}, "invalid kind"),
    ({"kind": None}, "null kind"),
    ({"importance": 4}, "importance above range"),
    ({"importance": -1}, "importance below range"),
    ({"importance": "high"}, "importance non-integer"),
    ({"importance": 1.5}, "importance fractional"),
    ({"importance": None}, "null importance"),
    ({"title": ""}, "empty title"),
    ({"title": "   "}, "whitespace title"),
    ({"title": None}, "null title"),
    ({"title": "x" * 201}, "title over max length"),
    ({"summary": ""}, "empty summary"),
    ({"summary": "x" * 5001}, "summary over max length"),
    ({"topics": "not-a-list"}, "topics wrong type"),
    ({"topics": [f"t{i}" for i in range(21)]}, "topics too many entries"),
    ({"people": "not-a-list"}, "people wrong type"),
]


@pytest.mark.parametrize(
    "payload,why",
    INVALID_PATCHES,
    ids=[why for _, why in INVALID_PATCHES],
)
def test_patch_invalid_payload_422_and_unchanged(client, fake_ai, payload, why):
    headers = _headers(client)
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        f"Patch validation note {vh.uid()}",
        vh.make_memory(title="Stable title", summary="Stable summary", kind="thought", importance=1),
    )
    before = _note(client, headers, note_id)

    resp = client.patch(f"/api/notes/{note_id}", json=payload, headers=headers)
    assert resp.status_code in (400, 422), (
        f"{why}: expected 422 (or 400), got {resp.status_code}: {resp.text[:300]}"
    )
    if payload not in ({}, {"bogus": 1}):
        assert resp.status_code == 422, f"{why}: contract says 422 on invalid fields"

    after = _note(client, headers, note_id)
    assert after["title"] == before["title"]
    assert after["summary"] == before["summary"]
    assert after["kind"] == before["kind"]
    assert after["importance"] == before["importance"]
    assert after["updated_utc"] == before["updated_utc"], "invalid PATCH must not touch the note"
    assert after["tasks"] == before["tasks"]


def test_patch_missing_note_404(client, fake_ai):
    headers = _headers(client)
    resp = client.patch("/api/notes/999999", json={"title": "Nope"}, headers=headers)
    assert resp.status_code == 404, f"expected 404, got {resp.status_code}: {resp.text[:200]}"


# ---------------------------------------------------------------------------
# DELETE
# ---------------------------------------------------------------------------


def test_delete_note_cascades_tasks_and_returns_ok(client, fake_ai):
    headers = _headers(client)
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        f"Delete cascade note {vh.uid()}",
        vh.make_memory(
            title="To be deleted",
            tasks=[vh.make_task("Task one"), vh.make_task("Task two")],
        ),
    )
    # Keep a second note/task to prove only the deleted note's tasks cascade.
    other_id = vh.create_note(
        client,
        headers,
        fake_ai,
        f"Survivor note {vh.uid()}",
        vh.make_memory(title="Survivor", tasks=[vh.make_task("Survivor task")]),
    )
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE note_id = %s", (note_id,)) == 2
    assert vh.db_scalar("SELECT count(*) FROM notes") == 2

    resp = client.delete(f"/api/notes/{note_id}", headers=headers)
    assert resp.status_code == 200, f"DELETE failed: {resp.status_code} {resp.text[:300]}"
    assert resp.json() == {"ok": True, "id": note_id}

    # Note + its tasks are gone; the survivor is untouched.
    assert vh.db_scalar("SELECT count(*) FROM notes WHERE id = %s", (note_id,)) == 0
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE note_id = %s", (note_id,)) == 0
    assert vh.db_scalar("SELECT count(*) FROM notes WHERE id = %s", (other_id,)) == 1
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE note_id = %s", (other_id,)) == 1

    assert client.get(f"/api/notes/{note_id}", headers=headers).status_code == 404
    open_tasks = client.get("/api/tasks?status=open", headers=headers).json()["tasks"]
    assert [t["note_id"] for t in open_tasks] == [other_id]
    assert client.delete(f"/api/notes/{note_id}", headers=headers).status_code == 404


# ---------------------------------------------------------------------------
# Reclassify
# ---------------------------------------------------------------------------


def test_reclassify_replaces_open_keeps_completed_and_duplicate_guard(client, fake_ai):
    headers = _headers(client)
    text = f"Reclassify capture about home admin {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title=f"Oldtoken initial {vh.uid()}",
            summary="Initial summary",
            kind="thought",
            importance=1,
            tasks=[vh.make_task("Call plumber"), vh.make_task("Buy milk")],
        ),
    )
    initial = _note(client, headers, note_id)
    to_done = next(t for t in initial["tasks"] if t["title"] == "Buy milk")
    resp = client.post(f"/api/tasks/{to_done['id']}/done", headers=headers)
    assert resp.status_code == 200, f"mark done failed: {resp.status_code} {resp.text[:200]}"

    before = _note(client, headers, note_id)
    before_embed = vh.db_scalar("SELECT embedding FROM notes WHERE id = %s", (note_id,))
    embed_calls_before = len(fake_ai.embed_calls)

    new_title = f"Reclassified quokka plan {vh.uid()}"
    new_summary = f"Reclassified summary about quokka {vh.uid()}"
    new_memory = vh.make_memory(
        title=new_title,
        summary=new_summary,
        kind="task",
        importance=3,
        topics=["home"],
        people=["Plumber"],
        projects=["House"],
        tasks=[
            vh.make_task("Call plumber"),
            vh.make_task("Buy milk"),  # same title as the completed task -> must not duplicate
            vh.make_task("Pay rent", due_utc=DUE_FUTURE, date_precision="time"),
        ],
    )
    fake_ai.set_memory_for(text, new_memory)

    resp = client.post(f"/api/notes/{note_id}/reclassify", headers=headers)
    assert resp.status_code == 200, f"reclassify failed: {resp.status_code} {resp.text[:500]}"
    body = resp.json()
    assert body["reclassified"] is True
    note = body["note"]
    vh.assert_note_shape(note)
    assert note["id"] == note_id
    assert note["title"] == new_title
    assert note["summary"] == new_summary
    assert note["kind"] == "task"
    assert note["importance"] == 3
    assert note["topics"] == ["home"]
    assert note["people"] == ["Plumber"]
    assert note["projects"] == ["House"]
    assert note["transcript"] == text
    assert note["created_utc"] == before["created_utc"]
    assert note["updated_utc"] != before["updated_utc"], "reclassify must bump updated_utc"

    # Task semantics: open tasks replaced, completed task preserved by id, no dup.
    tasks = note["tasks"]
    open_tasks = [t for t in tasks if t["status"] == "open"]
    done_tasks = [t for t in tasks if t["status"] == "done"]
    assert sorted(t["title"] for t in open_tasks) == ["Call plumber", "Pay rent"], (
        f"open tasks not replaced correctly: {[(t['id'], t['title'], t['status']) for t in tasks]!r}"
    )
    assert [t["title"] for t in done_tasks] == ["Buy milk"], (
        f"completed task not preserved / duplicated: {[(t['id'], t['title'], t['status']) for t in tasks]!r}"
    )
    assert done_tasks[0]["id"] == to_done["id"], "completed task row was replaced instead of kept"
    assert sum(1 for t in tasks if t["title"] == "Buy milk") == 1, "duplicate completed task title"
    assert sum(1 for t in tasks if t["title"] == "Call plumber") == 1, "duplicate open task title"
    assert sum(1 for t in tasks if t["title"] == "Pay rent") == 1
    for task in tasks:
        assert task["note_id"] == note_id
        vh.assert_task_shape(task)

    # DB agrees; no extra note created.
    assert vh.db_scalar("SELECT count(*) FROM notes") == 1
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE note_id = %s", (note_id,)) == 3
    assert (
        vh.db_scalar(
            "SELECT count(*) FROM tasks WHERE note_id = %s AND status = 'done'", (note_id,)
        )
        == 1
    )

    # GET detail returns the same task set.
    again = _note(client, headers, note_id)
    assert sorted((t["id"], t["title"], t["status"]) for t in again["tasks"]) == sorted(
        (t["id"], t["title"], t["status"]) for t in tasks
    )

    # Embedding recomputed; tsv refreshed (new token present, replaced old token gone).
    assert len(fake_ai.embed_calls) > embed_calls_before, "reclassify did not recompute embedding"
    after_embed = vh.db_scalar("SELECT embedding FROM notes WHERE id = %s", (note_id,))
    assert after_embed is not None and list(after_embed) != list(before_embed or []), (
        "reclassify did not update the stored embedding"
    )
    tsv_new = vh.db_scalar(
        "SELECT search_tsv @@ to_tsquery('simple', %s) FROM notes WHERE id = %s",
        ("quokka", note_id),
    )
    tsv_old = vh.db_scalar(
        "SELECT search_tsv @@ to_tsquery('simple', %s) FROM notes WHERE id = %s",
        ("oldtoken", note_id),
    )
    assert tsv_new is True, "reclassify did not refresh search_tsv with new content"
    assert tsv_old is False, "reclassify left the old title token in search_tsv"


def test_reclassify_with_no_tasks_removes_open_and_keeps_completed(client, fake_ai):
    headers = _headers(client)
    text = f"Reclassify to empty tasks {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title="Tasks initial",
            tasks=[vh.make_task("Open one"), vh.make_task("Done one")],
        ),
    )
    note = _note(client, headers, note_id)
    done = next(t for t in note["tasks"] if t["title"] == "Done one")
    assert client.post(f"/api/tasks/{done['id']}/done", headers=headers).status_code == 200

    fake_ai.set_memory_for(
        text, vh.make_memory(title="No tasks now", summary="Nothing actionable", tasks=[])
    )
    resp = client.post(f"/api/notes/{note_id}/reclassify", headers=headers)
    assert resp.status_code == 200, resp.text[:400]
    body = resp.json()
    open_tasks = [t for t in body["note"]["tasks"] if t["status"] == "open"]
    done_tasks = [t for t in body["note"]["tasks"] if t["status"] == "done"]
    assert open_tasks == [], f"open tasks should be replaced by none: {open_tasks!r}"
    assert [t["title"] for t in done_tasks] == ["Done one"]
    assert done_tasks[0]["id"] == done["id"]
    assert body["note"]["title"] == "No tasks now"
    assert vh.db_scalar("SELECT count(*) FROM tasks WHERE note_id = %s", (note_id,)) == 1


def test_reclassify_missing_note_404(client, fake_ai):
    headers = _headers(client)
    resp = client.post("/api/notes/999999/reclassify", headers=headers)
    assert resp.status_code == 404, f"expected 404, got {resp.status_code}: {resp.text[:200]}"


def test_reclassify_classifier_failure_leaves_note_unchanged(client, fake_ai):
    headers = _headers(client)
    text = f"Reclassify failure note {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title="Stable reclassify title",
            summary="Stable summary",
            kind="idea",
            importance=2,
            tasks=[vh.make_task("Keep me open")],
        ),
    )
    before = _note(client, headers, note_id)
    before_embed = vh.db_scalar("SELECT embedding FROM notes WHERE id = %s", (note_id,))

    fake_ai.classify_error = RuntimeError("classifier unavailable")
    resp = client.post(f"/api/notes/{note_id}/reclassify", headers=headers)
    assert resp.status_code in (502, 503), (
        f"classifier failure should be 502/503, got {resp.status_code}: {resp.text[:300]}"
    )

    after = _note(client, headers, note_id)
    assert after["title"] == before["title"]
    assert after["summary"] == before["summary"]
    assert after["kind"] == before["kind"]
    assert after["importance"] == before["importance"]
    assert after["updated_utc"] == before["updated_utc"], "failed reclassify touched updated_utc"
    assert [(t["id"], t["title"], t["status"]) for t in after["tasks"]] == [
        (t["id"], t["title"], t["status"]) for t in before["tasks"]
    ], "failed reclassify modified tasks"
    assert list(vh.db_scalar("SELECT embedding FROM notes WHERE id = %s", (note_id,)) or []) == list(
        before_embed or []
    )
    assert vh.db_scalar("SELECT count(*) FROM notes") == 1
