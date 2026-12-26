"""Pytest fixtures for the independent Sprint 1 verification suite.

Usage (from the repository root, with the backend's Python environment):

    VERIFY_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/notetaker_verify \
        python -m pytest

``VERIFY_DATABASE_URL`` must point at a dedicated, disposable Postgres database
that already exists (the schema is created by the app's own ``init_db``).  The
suite truncates all of its tables before every test, never drops the database,
and refuses known production/shared database names (see ``verify_helpers``).

Design notes
------------
* Environment (``DATABASE_URL`` -> the verification DB, strong test secrets,
  ``SCHEDULER_ENABLED=false``, ``ENABLE_DOCS=false``, ...) is applied *before*
  any ``app.*`` import and overrides ambient values, so the suite never talks
  to live AI APIs or the app's real database.
* APScheduler is production-only.  If it is not installed, a minimal fake is
  registered in ``sys.modules`` so imports/startup work; ``tests/
  test_scheduler.py`` still exercises the real ``app.scheduler.dispatch_due``
  DB/Telegram behaviour (with no Telegram configured).
* Every test runs against an empty schema: ``init_db`` creates tables once per
  session and all rows are truncated before each test (in-memory caches are
  reset too when the app exposes a helper).
* ``app.ai`` functions are replaced with deterministic fakes; no live AI API is
  ever called.  ``ai.embed`` defaults to a deterministic hash vector; semantic
  search tests override it with a keyword-bucket vector.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

_TESTS_DIR = Path(__file__).resolve().parent
if str(_TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(_TESTS_DIR))

import verify_helpers as vh  # noqa: E402

# Must run before any app.* import: baseline env + fake APScheduler if absent.
vh.apply_base_env()
vh.assert_safe_verify_database()
vh.install_fake_apscheduler_if_missing()


@pytest.fixture(scope="session", autouse=True)
def _schema():
    """Create the app schema once (never drops the DB or its tables)."""
    vh.ensure_schema()
    yield


@pytest.fixture(autouse=True)
def _reset_state():
    """Reset env, settings cache, limiter/replay state and all table rows."""
    vh.apply_base_env()
    vh.clear_settings_cache()
    vh.FakeAsyncIOScheduler.reset()
    vh.truncate_all_tables()
    vh.reset_login_rate_limit()
    vh.reset_paid_rate_limit()
    vh.reset_idempotency_cache()
    yield
    vh.clear_settings_cache()
    vh.apply_base_env()


@pytest.fixture
def set_env(monkeypatch):
    """Set env vars for the current test and clear the settings cache."""

    def _set(**overrides):
        for key, value in overrides.items():
            monkeypatch.setenv(key, str(value))
        vh.clear_settings_cache()

    return _set


@pytest.fixture
def fake_ai(monkeypatch):
    """Install deterministic fakes on app.ai and return the FakeAI recorder."""
    fake = vh.FakeAI()
    vh.install_fakes(monkeypatch, fake)
    return fake


@pytest.fixture
def client_factory(fake_ai):
    """Create TestClients (with unique client IPs) that run the app lifespan.

    Use this when a test needs to set env vars *before* app startup (rate-limit
    limits, scheduler enabled, ...).  Clients are closed after the test.
    """
    from starlette.testclient import TestClient

    from app.main import app

    clients = []

    def _make(*, ip: tuple[str, int] | None = None):
        wrapped = vh.ClientIPWrap(app, ip or vh.next_client_ip())
        test_client = TestClient(wrapped)
        test_client.__enter__()
        clients.append(test_client)
        return test_client

    yield _make

    for test_client in reversed(clients):
        try:
            test_client.__exit__(None, None, None)
        except Exception:
            pass


@pytest.fixture
def client(client_factory):
    """Default authenticated-capable TestClient; AI is mocked by ``fake_ai``."""
    return client_factory()
