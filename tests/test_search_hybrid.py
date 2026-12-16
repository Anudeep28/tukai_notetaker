"""Hybrid search contract tests.

Contract (Search section):
  * GET /api/search?q=...&limit=20 -> {"notes": [...], "mode": "hybrid"|"keyword"}
  * Hybrid = prefix-capable lexical (note content + task titles) merged with
    semantic vector similarity via RRF; falls back to keyword-only if the query
    embedding is unavailable.
  * empty/whitespace q -> {"notes": [], "mode": "keyword"}
  * prefix matching ("dent" finds "dentist"); task-title matches surface the
    parent note; semantic matches work with no lexical overlap; results include
    tasks and never expose internal columns.
"""
from __future__ import annotations

import pytest

import verify_helpers as vh

NO_EMBED = lambda _text: None  # noqa: E731  (forces keyword-only mode)


def _search(client, headers, q, **params):
    return client.get("/api/search", params={"q": q, **params}, headers=headers)


def _ids(notes):
    return [n["id"] for n in notes]


# ---------------------------------------------------------------------------
# Empty query / parameter handling
# ---------------------------------------------------------------------------


def test_search_empty_or_whitespace_query_returns_empty_keyword(client, fake_ai):
    headers = vh.web_headers(client)
    for q in ("", "   ", "\t\n"):
        resp = _search(client, headers, q)
        assert resp.status_code == 200, f"q={q!r}: {resp.status_code} {resp.text[:200]}"
        assert resp.json() == {"notes": [], "mode": "keyword"}, (
            f"q={q!r}: expected empty keyword result, got {resp.json()!r}"
        )
    # q is required
    resp = client.get("/api/search", headers=headers)
    assert resp.status_code == 422


def test_search_requires_web_token(client):
    assert client.get("/api/search?q=dent").status_code == 401
    assert client.get("/api/search?q=dent", headers=vh.device_headers()).status_code == 401


def test_search_punctuation_only_query_returns_empty(client, fake_ai):
    """Punctuation-only queries behave like an empty query (no semantic hits)."""
    headers = vh.web_headers(client)
    vh.create_note(
        client,
        headers,
        fake_ai,
        f"Punctuation robustness note {vh.uid()}",
        vh.make_memory(title="Dentist visit", summary="See the dentist"),
    )
    for q in ("!!!", "---", "???", "()", "& |", "...", "***"):
        resp = _search(client, headers, q)
        assert resp.status_code == 200, f"q={q!r}: {resp.status_code} {resp.text[:300]}"
        assert resp.json() == {"notes": [], "mode": "keyword"}, (
            f"q={q!r} should be treated as empty, got {resp.json()!r}"
        )


def test_search_tsquery_operator_like_input_never_500s(client, fake_ai):
    """User input with tsquery/websearch operators must not blow up the SQL."""
    headers = vh.web_headers(client)
    fake_ai.embed_handler = NO_EMBED
    vh.create_note(
        client,
        headers,
        fake_ai,
        f"Book dentist appointment for next week {vh.uid()}",
        vh.make_memory(title="Dentist visit", summary="See the dentist"),
    )
    weird_queries = (
        "dent & | !",
        "dent OR",
        '"dentist"',
        "dent:*",
        "(",
        "dent -appointment",
        "dent / appointment",
        "dentist') OR 1=1 --",
        "dent\\",
        "a" * 199 + "!",
    )
    for q in weird_queries:
        resp = _search(client, headers, q)
        assert resp.status_code == 200, (
            f"q={q!r}: expected 200 (never 500), got {resp.status_code}: {resp.text[:300]}"
        )
        body = resp.json()
        assert "notes" in body and body["mode"] in ("keyword", "hybrid")


# ---------------------------------------------------------------------------
# Lexical: prefix matching on note content
# ---------------------------------------------------------------------------


def test_search_prefix_matching_finds_dentist(client, fake_ai):
    headers = vh.web_headers(client)
    fake_ai.embed_handler = NO_EMBED  # isolate lexical behaviour; no embeddings stored
    text = f"Book dentist appointment for next week ref {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title="Dentist visit",
            summary="See the dentist and book a cleaning",
            topics=["health"],
        ),
    )

    # Prefix queries must match the token "dentist".
    for q in ("dent", "dentis", "Dent", "DENT", "appointm"):
        resp = _search(client, headers, q)
        assert resp.status_code == 200, f"q={q!r}: {resp.text[:200]}"
        body = resp.json()
        assert body["mode"] == "keyword", f"q={q!r}: expected keyword mode, got {body['mode']!r}"
        found = [n for n in body["notes"] if n["id"] == note_id]
        assert found, (
            f"prefix query q={q!r} did not find note containing 'dentist'; "
            f"results={body['notes']!r}"
        )
        vh.assert_note_shape(found[0])
        assert found[0]["transcript"] == text

    # A non-matching token must not match.
    body = _search(client, headers, "dentistx").json()
    assert body["mode"] == "keyword"
    assert note_id not in _ids(body["notes"])


# ---------------------------------------------------------------------------
# Lexical: task titles surface the parent note
# ---------------------------------------------------------------------------


def test_search_task_title_prefix_surfaces_parent_note(client, fake_ai):
    headers = vh.web_headers(client)
    fake_ai.embed_handler = NO_EMBED  # keyword-only: result must come from FTS
    text = f"Plan the week ahead and organize paperwork ref {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title="Weekly planning",
            summary="Plan the week ahead",
            tasks=[vh.make_task("Renew passport application")],
        ),
    )
    # Sanity: "passport"/"pass" only appears in the task title, not note content.
    assert "pass" not in text.lower()
    assert "passport" not in text.lower()

    for q in ("pass", "passp", "passport", "Renew"):
        resp = _search(client, headers, q)
        assert resp.status_code == 200, f"q={q!r}: {resp.text[:200]}"
        body = resp.json()
        assert body["mode"] == "keyword"
        found = [n for n in body["notes"] if n["id"] == note_id]
        assert found, (
            f"task-title query q={q!r} did not surface parent note; "
            f"results={body['notes']!r}"
        )
        note = found[0]
        vh.assert_note_shape(note)
        assert any(t["title"] == "Renew passport application" for t in note["tasks"]), (
            f"parent note result is missing the matching task: {note['tasks']!r}"
        )

    body = _search(client, headers, "passzzz").json()
    assert note_id not in _ids(body["notes"])


# ---------------------------------------------------------------------------
# Semantic-only match via deterministic fake embeddings
# ---------------------------------------------------------------------------


def test_search_semantic_only_match_hybrid_rrf(client, fake_ai):
    """Query has zero lexical overlap with the note; only embeddings connect them."""
    headers = vh.web_headers(client)
    fake_ai.embed_handler = vh.keyword_embedding

    dental_text = f"Book dentist appointment for next week ref {vh.uid()}"
    dental_id = vh.create_note(
        client,
        headers,
        fake_ai,
        dental_text,
        vh.make_memory(
            title="Dentist visit",
            summary="See the dentist about the molar",
            topics=["health"],
            tasks=[vh.make_task("Bring insurance card")],
        ),
    )
    finance_text = f"Pay the invoice and tax bill ref {vh.uid()}"
    finance_id = vh.create_note(
        client,
        headers,
        fake_ai,
        finance_text,
        vh.make_memory(
            title="Invoice payment",
            summary="Settle the tax invoice",
            topics=["finance"],
        ),
    )

    query = "oral hygiene"
    resp = _search(client, headers, query)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body["mode"] == "hybrid", (
        f"available embeddings should yield hybrid mode, got {body['mode']!r}"
    )
    ids = _ids(body["notes"])
    assert dental_id in ids, (
        f"semantic-only query {query!r} did not return the dentist note; ids={ids}, "
        f"titles={[n['title'] for n in body['notes']]}"
    )
    assert ids[0] == dental_id, (
        f"RRF should rank the semantically matching dentist note first; ids={ids}, "
        f"titles={[n['title'] for n in body['notes']]}"
    )
    # The returned note carries its tasks and full contract shape.
    top = body["notes"][0]
    vh.assert_note_shape(top)
    assert any(t["title"] == "Bring insurance card" for t in top["tasks"])
    # Query embedding was computed from the query text.
    assert fake_ai.embed_calls[-1] == query, (
        f"query embedding should be ai.embed(q); last embed call was {fake_ai.embed_calls[-1]!r}"
    )
    assert finance_id in ids or True  # finance note may be included by semantic rank


def test_search_hybrid_lexical_hit_includes_tasks(client, fake_ai):
    headers = vh.web_headers(client)
    # default hash_embedding: embeddings exist -> hybrid mode.
    text = f"Notes about the zoo and the zebra enclosure ref {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title=f"Zebra project {vh.uid()}",
            summary="Zoo planning",
            tasks=[vh.make_task("Buy zebra feed")],
        ),
    )
    resp = _search(client, headers, "zebra")
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body["mode"] == "hybrid", f"expected hybrid mode when embeddings exist, got {body['mode']!r}"
    assert note_id in _ids(body["notes"])
    top = next(n for n in body["notes"] if n["id"] == note_id)
    vh.assert_note_shape(top)
    assert any(t["title"] == "Buy zebra feed" for t in top["tasks"]), (
        f"search result missing tasks: {top['tasks']!r}"
    )
    assert top["tasks"][0]["note_id"] == note_id


# ---------------------------------------------------------------------------
# Fallback to keyword-only when the query embedding is unavailable
# ---------------------------------------------------------------------------


def test_search_falls_back_to_keyword_when_query_embedding_unavailable(client, fake_ai):
    headers = vh.web_headers(client)
    token = "kangaroo"
    text = f"Note about a {token} sighting ref {vh.uid()}"
    note_id = vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(title=f"Kangaroo sighting {vh.uid()}", summary="Wildlife"),
    )
    # Embeddings exist from ingest, so only the *query* embedding fails.
    assert vh.db_scalar("SELECT embedding IS NOT NULL FROM notes WHERE id = %s", (note_id,)) is True

    # Case 1: ai.embed returns None for the query.
    fake_ai.embed_handler = NO_EMBED
    body = _search(client, headers, token).json()
    assert body["mode"] == "keyword", (
        f"embed returning None should fall back to keyword mode, got {body['mode']!r}"
    )
    assert note_id in _ids(body["notes"]), "lexical fallback did not find the note"

    # Case 2: ai.embed raises for the query.
    fake_ai.embed_handler = None
    fake_ai.embed_error = RuntimeError("embedding service down")
    resp = _search(client, headers, token)
    assert resp.status_code == 200, (
        f"query embedding failure must not fail search: {resp.status_code} {resp.text[:300]}"
    )
    body = resp.json()
    assert body["mode"] == "keyword", (
        f"embed raising should fall back to keyword mode, got {body['mode']!r}"
    )
    assert note_id in _ids(body["notes"]), "lexical fallback did not find the note"


def test_search_no_match_keyword_only_returns_empty(client, fake_ai):
    headers = vh.web_headers(client)
    fake_ai.embed_handler = NO_EMBED
    vh.create_note(
        client,
        headers,
        fake_ai,
        f"Grocery list with apples and bread ref {vh.uid()}",
        vh.make_memory(title="Grocery list", summary="Shopping"),
    )
    body = _search(client, headers, "xylophone").json()
    assert body["mode"] == "keyword"
    assert body["notes"] == []


# ---------------------------------------------------------------------------
# Limits & payload hygiene
# ---------------------------------------------------------------------------


def test_search_limit_caps_results(client, fake_ai):
    headers = vh.web_headers(client)
    fake_ai.embed_handler = NO_EMBED  # keyword-only, deterministic
    marker = "zebra" + vh.uid()[:4]
    ids = []
    for i in range(3):
        ids.append(
            vh.create_note(
                client,
                headers,
                fake_ai,
                f"Group note {i} about the {marker} herd ref {vh.uid()}",
                vh.make_memory(title=f"{marker} note {i}", summary="Herd"),
            )
        )

    body = _search(client, headers, marker, limit=2).json()
    assert body["mode"] == "keyword"
    assert len(body["notes"]) == 2, f"limit=2 returned {len(body['notes'])} notes"
    assert set(_ids(body["notes"])) <= set(ids)

    body = _search(client, headers, marker, limit=1).json()
    assert len(body["notes"]) == 1

    body = _search(client, headers, marker, limit=50).json()
    assert len(body["notes"]) == 3


def test_search_results_never_expose_internal_fields(client, fake_ai):
    headers = vh.web_headers(client)
    text = f"Internal field leak check {vh.uid()}"
    vh.create_note(
        client,
        headers,
        fake_ai,
        text,
        vh.make_memory(
            title="Leak check",
            summary="Should not leak internals",
            tasks=[vh.make_task("Check fields")],
        ),
    )
    body = _search(client, headers, "leak").json()
    assert body["notes"], "expected the leak-check note"
    for note in body["notes"]:
        vh.assert_note_shape(note)
        for internal in ("embedding", "raw_memory", "search_tsv"):
            assert internal not in note, f"internal field {internal!r} leaked in search result"
        for task in note["tasks"]:
            assert task["note_id"] == note["id"]
