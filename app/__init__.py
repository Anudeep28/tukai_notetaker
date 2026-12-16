"""Tukai Notetaker backend package."""
import asyncio
import sys

# psycopg's async driver cannot run on the default ProactorEventLoop on Windows.
# Select the selector loop before any connection is opened. (No-op on Linux /
# macOS and harmless for uvicorn; this keeps local Windows runs and tests sane.)
if sys.platform == "win32":
    try:
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    except AttributeError:  # pragma: no cover - future Python versions
        pass
