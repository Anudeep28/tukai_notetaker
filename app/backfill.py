"""Backfill semantic embeddings for notes captured before Sprint 1.

Usage:
    python -m app.backfill          # only notes missing an embedding
    python -m app.backfill --all    # re-embed every note
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from . import db, ingest

log = logging.getLogger("notetaker.backfill")


async def _run(force: bool) -> int:
    await db.init_db()
    return await ingest.backfill_embeddings(force=force)


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill notetaker embeddings")
    parser.add_argument(
        "--all",
        action="store_true",
        help="re-embed notes that already have an embedding",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        count = asyncio.run(_run(force=args.all))
    except ModuleNotFoundError as exc:
        if "sentence_transformers" in str(exc) or "torch" in str(exc):
            print(
                "Embedding model dependencies are missing. Run this inside the "
                "notetaker container (docker compose exec notetaker python -m app.backfill) "
                "or install requirements.txt.",
                file=sys.stderr,
            )
            return 1
        raise
    except Exception as exc:
        print(f"Backfill failed: {exc}", file=sys.stderr)
        return 1
    print(f"Backfilled {count} note(s)." if count else "Nothing to backfill.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
