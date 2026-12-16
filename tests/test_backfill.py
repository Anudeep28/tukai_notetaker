"""Backfill tests: python -m app.backfill embeds notes missing embeddings / --all."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys

import verify_helpers as vh


def _headers(client):
    return vh.web_headers(client)


def test_backfill_embeds_only_missing_notes_by_default(client, fake_ai):
    from app import ingest

    headers = _headers(client)

    # Note 1: embedding fails during capture -> stored with embedding NULL.
    text1 = f"Backfill me about quokkas {vh.uid()}"
    fake_ai.set_memory_for(text1, vh.make_memory(title="Backfill target"))
    fake_ai.embed_error = RuntimeError("embed down")
    r1 = vh.ingest_text(client, headers, text1)
    assert r1.status_code == 200 and r1.json()["embedded"] is False
    assert vh.db_scalar("SELECT embedding FROM notes WHERE id = %s", (r1.json()["id"],)) is None

    # Note 2: normal capture, already embedded.
    fake_ai.embed_error = None
    text2 = f"Already embedded note {vh.uid()}"
    fake_ai.set_memory_for(text2, vh.make_memory(title="Already embedded"))
    r2 = vh.ingest_text(client, headers, text2)
    assert r2.status_code == 200 and r2.json()["embedded"] is True
    emb2_before = vh.db_scalar("SELECT embedding FROM notes WHERE id = %s", (r2.json()["id"],))

    calls_before = len(fake_ai.embed_calls)
    count = asyncio.run(ingest.backfill_embeddings())
    assert count == 1, f"backfill should embed exactly the 1 missing note; embedded {count}"
    assert len(fake_ai.embed_calls) == calls_before + 1

    emb1 = vh.db_scalar("SELECT embedding FROM notes WHERE id = %s", (r1.json()["id"],))
    assert emb1 is not None and len(emb1) == 256, "missing note still has no embedding after backfill"
    emb2_after = vh.db_scalar("SELECT embedding FROM notes WHERE id = %s", (r2.json()["id"],))
    assert list(emb2_after) == list(emb2_before), "backfill touched an already-embedded note"

    # Nothing missing -> second run is a no-op.
    count2 = asyncio.run(ingest.backfill_embeddings())
    assert count2 == 0
    assert len(fake_ai.embed_calls) == calls_before + 1

    # --all / force=True re-embeds every note.
    count3 = asyncio.run(ingest.backfill_embeddings(force=True))
    assert count3 == 2, f"--all should re-embed both notes; embedded {count3}"
    assert len(fake_ai.embed_calls) == calls_before + 3


def test_backfill_cli_help_and_module_importable():
    """`python -m app.backfill --help` must work without live API keys/torch."""
    env = os.environ.copy()
    env.update(vh.BASE_ENV)
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    proc = subprocess.run(
        [sys.executable, "-m", "app.backfill", "--help"],
        cwd=str(vh.REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, (
        f"python -m app.backfill --help failed ({proc.returncode}):\n"
        f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    assert "--all" in proc.stdout, f"--all flag missing from backfill help:\n{proc.stdout}"
