"""Auth & security contract tests.

Covers the Sprint 1 authentication and login-security contract:
  * login response contract + bad-password error shape
  * every /api/* route (except /api/login) requires a web token
  * device token does not unlock web routes; web token does not unlock device routes
  * WEB_TOKEN exact-token override (only the exact fixed token works; login returns it)
  * login rate limiting (429 + Retry-After), per-IP buckets, reset on success
"""
from __future__ import annotations

import pytest

import verify_helpers as vh

WRONG_TOKEN = "wrong-token-1234567890"
WRONG_PASSWORD = "definitely-not-the-password"

# (method, path, request kwargs).  Bodies are valid so the only reason for a
# rejection is the missing/invalid token.
WEB_ROUTE_CASES = [
    ("GET", "/api/notes", {}),
    ("GET", "/api/notes/999999", {}),
    ("GET", "/api/tasks", {}),
    ("GET", "/api/tasks/due", {}),
    ("GET", "/api/search?q=anything", {}),
    ("POST", "/api/notes/text", {"json": {"text": "hello world"}}),
    ("POST", "/api/tasks/999999/done", {}),
    ("POST", "/api/tasks/999999/snooze", {"json": {"minutes": 5}}),
    ("PATCH", "/api/tasks/999999", {"json": {"status": "done"}}),
    ("POST", "/api/ask", {"json": {"question": "what is due?"}}),
    ("POST", "/api/notes/999999/reclassify", {}),
    ("PATCH", "/api/notes/999999", {"json": {"title": "changed"}}),
    ("DELETE", "/api/notes/999999", {}),
]
_ID = "POST /api/ingest"


def _web_route_ids():
    return [f"{m} {p}" for m, p, _ in WEB_ROUTE_CASES] + [_ID]


def _send_web_route(client, method, path, kwargs):
    if (method, path) == ("POST", "/api/ingest"):
        files = {"file": ("memo.webm", b"fake-audio-bytes", "audio/webm")}
        return client.post(
            path,
            files=files,
            data={"source": "web"},
            headers=kwargs.get("headers"),
        )
    return client.request(method, path, **kwargs)


# ---------------------------------------------------------------------------
# Login contract
# ---------------------------------------------------------------------------


def test_login_success_returns_token_and_expiry(client):
    resp = vh.login(client)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body["ok"] is True
    assert isinstance(body["token"], str) and body["token"]
    assert body["expires_in"] == 2592000
    # The minted token unlocks web routes.
    assert client.get("/api/notes", headers=vh.bearer(body["token"])).status_code == 200


def test_login_wrong_password_401_error_shape(client):
    resp = vh.login(client, WRONG_PASSWORD)
    assert resp.status_code == 401, f"expected 401, got {resp.status_code}: {resp.text[:300]}"
    assert resp.json() == {
        "detail": {"error": {"message": "bad password", "type": "auth"}}
    }


def test_login_empty_password_401(client):
    resp = vh.login(client, "")
    assert resp.status_code == 401, f"expected 401, got {resp.status_code}"


# ---------------------------------------------------------------------------
# Web routes require the web token
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method,path,kwargs",
    WEB_ROUTE_CASES + [("POST", "/api/ingest", {})],
    ids=_web_route_ids(),
)
def test_web_routes_reject_missing_wrong_and_device_tokens(client, method, path, kwargs):
    # no Authorization header -> 401
    resp = _send_web_route(client, method, path, kwargs)
    assert resp.status_code == 401, f"no token: expected 401, got {resp.status_code}: {resp.text[:200]}"
    # unknown bearer token -> 401
    resp = _send_web_route(
        client, method, path, {**kwargs, "headers": vh.bearer(WRONG_TOKEN)}
    )
    assert resp.status_code == 401, f"wrong token: expected 401, got {resp.status_code}: {resp.text[:200]}"
    # device token must NOT unlock web routes
    resp = _send_web_route(
        client, method, path, {**kwargs, "headers": vh.device_headers()}
    )
    assert resp.status_code == 401, f"device token: expected 401, got {resp.status_code}: {resp.text[:200]}"


def test_unauthenticated_web_writes_create_nothing(client):
    resp = client.post("/api/notes/text", json={"text": "must not be stored"})
    assert resp.status_code == 401
    assert vh.db_scalar("SELECT count(*) FROM notes") == 0


def test_authenticated_web_routes_work(client):
    headers = vh.web_headers(client)
    assert client.get("/api/notes", headers=headers).status_code == 200
    assert client.get("/api/tasks", headers=headers).status_code == 200
    assert client.get("/api/search?q=", headers=headers).status_code == 200
    assert client.get("/api/tasks/due", headers=headers).status_code == 200


# ---------------------------------------------------------------------------
# Device routes require the device token; web tokens do not unlock them
# ---------------------------------------------------------------------------


DEVICE_ROUTE_CASES = [
    ("POST", "/v1/embeddings", {"json": {"input": "hello", "model": "text-embedding-3-small"}}),
    ("POST", "/v1/audio/speech", {"json": {"input": "hello"}}),
    ("POST", "/v1/responses", {"json": {"input": "Transcript: hello"}}),
    ("GET", "/api/reminders/pending", {}),
    ("POST", "/api/reminders/999999/delivered", {}),
]


@pytest.mark.parametrize(
    "method,path,kwargs",
    DEVICE_ROUTE_CASES,
    ids=[f"{m} {p}" for m, p, _ in DEVICE_ROUTE_CASES],
)
def test_device_routes_reject_missing_wrong_and_web_tokens(client, method, path, kwargs):
    web = vh.web_token(client)
    # Missing token -> 401
    resp = client.request(method, path, **kwargs)
    assert resp.status_code == 401, f"no token: expected 401, got {resp.status_code}: {resp.text[:200]}"
    # Wrong device token -> 401
    resp = client.request(method, path, headers=vh.bearer(WRONG_TOKEN), **kwargs)
    assert resp.status_code == 401, f"wrong token: expected 401, got {resp.status_code}: {resp.text[:200]}"
    # A valid *web* token must not unlock device routes.
    resp = client.request(method, path, headers=vh.bearer(web), **kwargs)
    assert resp.status_code == 401, f"web token: expected 401, got {resp.status_code}: {resp.text[:200]}"


def test_v1_transcriptions_requires_device_token(client):
    files = {"file": ("clip.wav", b"RIFF....WAVE", "audio/wav")}
    resp = client.post("/v1/audio/transcriptions", files=files, data={"model": "scribe_v1"})
    assert resp.status_code == 401
    web = vh.web_token(client)
    resp = client.post(
        "/v1/audio/transcriptions",
        files=files,
        data={"model": "scribe_v1"},
        headers=vh.bearer(web),
    )
    assert resp.status_code == 401


def test_successful_device_auth(client):
    # /v1/embeddings with the real device token works and calls the (fake) embedder.
    resp = client.post(
        "/v1/embeddings",
        json={"input": "hello", "model": "text-embedding-3-small"},
        headers=vh.device_headers(),
    )
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body["object"] == "list"
    assert len(body["data"][0]["embedding"]) == 256
    # Device reminder channel works with the device token.
    assert client.get("/api/reminders/pending", headers=vh.device_headers()).status_code == 200
    # TTS is disabled by default: authenticated /v1/audio/speech returns 204 (legacy contract).
    speech = client.post(
        "/v1/audio/speech", json={"input": "hello"}, headers=vh.device_headers()
    )
    assert speech.status_code == 204, f"TTS-disabled speech should be 204, got {speech.status_code}"


def test_short_device_token_rejected(client):
    resp = client.post(
        "/v1/embeddings", json={"input": "x"}, headers=vh.bearer("short")
    )
    assert resp.status_code == 401
    # 10+ chars but not the configured token
    resp = client.post(
        "/v1/embeddings", json={"input": "x"}, headers=vh.bearer("wrongtoken123")
    )
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# WEB_TOKEN: fixed token override must be exact
# ---------------------------------------------------------------------------


def test_web_token_configured_only_exact_token_works(client, set_env):
    # Mint a normal HMAC token *before* WEB_TOKEN is configured.
    hmac_token = vh.web_token(client)
    assert client.get("/api/notes", headers=vh.bearer(hmac_token)).status_code == 200

    set_env(WEB_TOKEN=vh.STRONG_WEB_TOKEN)

    # Login returns the fixed token, not a freshly minted HMAC token.
    resp = vh.login(client)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body["ok"] is True
    assert body["token"] == vh.STRONG_WEB_TOKEN
    assert body.get("expires_in") in (None, 2592000)

    # Exactly the fixed token works.
    assert client.get("/api/notes", headers=vh.bearer(vh.STRONG_WEB_TOKEN)).status_code == 200

    # The previously valid HMAC token is now rejected (no bypass).
    resp = client.get("/api/notes", headers=vh.bearer(hmac_token))
    assert resp.status_code == 401, f"HMAC token must be rejected when WEB_TOKEN is set, got {resp.status_code}"

    # Near-miss variants of the fixed token are rejected (exact match only).
    for bad in (
        vh.STRONG_WEB_TOKEN + "x",
        vh.STRONG_WEB_TOKEN[:-1],
        vh.STRONG_WEB_TOKEN.upper(),
        "x" + vh.STRONG_WEB_TOKEN,
    ):
        resp = client.get("/api/notes", headers=vh.bearer(bad))
        assert resp.status_code == 401, f"near-miss token {bad!r} accepted ({resp.status_code})"

    # The device token still cannot open web routes.
    resp = client.get("/api/notes", headers=vh.device_headers())
    assert resp.status_code == 401

    # The fixed web token still does not unlock device routes.
    resp = client.post(
        "/v1/embeddings",
        json={"input": "x"},
        headers=vh.bearer(vh.STRONG_WEB_TOKEN),
    )
    assert resp.status_code == 401

    # Wrong password still fails, even with WEB_TOKEN configured.
    resp = vh.login(client, WRONG_PASSWORD)
    assert resp.status_code == 401


def test_web_token_blank_falls_back_to_hmac_tokens(client, set_env):
    set_env(WEB_TOKEN="")
    token = vh.web_token(client)
    assert token != vh.STRONG_WEB_TOKEN
    assert client.get("/api/notes", headers=vh.bearer(token)).status_code == 200
    assert client.get("/api/notes", headers=vh.bearer(vh.STRONG_WEB_TOKEN)).status_code == 401


# ---------------------------------------------------------------------------
# Login rate limiting
# ---------------------------------------------------------------------------


def test_login_rate_limit_429_with_retry_after(client_factory, set_env):
    set_env(LOGIN_MAX_ATTEMPTS="3", LOGIN_WINDOW_SECONDS="300")
    client = client_factory()

    # First 3 failed attempts are plain 401s.
    for i in range(3):
        resp = vh.login(client, WRONG_PASSWORD)
        assert resp.status_code == 401, f"attempt {i + 1}: expected 401, got {resp.status_code}: {resp.text[:200]}"

    # 4th attempt exceeds the per-IP limit -> 429 + Retry-After.
    resp = vh.login(client, WRONG_PASSWORD)
    assert resp.status_code == 429, f"expected 429 after {3} failures, got {resp.status_code}: {resp.text[:200]}"
    retry_after = resp.headers.get("retry-after")
    assert retry_after is not None, "429 response missing Retry-After header"
    assert retry_after.isdigit() and 0 < int(retry_after) <= 300, f"bad Retry-After: {retry_after!r}"

    # Once the limit is exceeded the bucket is locked: even a correct password
    # is rejected with 429 until the window passes.
    resp = vh.login(client)
    assert resp.status_code == 429, f"locked bucket should reject even a good password, got {resp.status_code}: {resp.text[:200]}"

    # Per-IP: a different client address is unaffected by the first bucket.
    other = client_factory()
    resp = vh.login(other)
    assert resp.status_code == 200, f"rate limit leaked across IPs: {resp.status_code}: {resp.text[:200]}"


def test_login_rate_limit_resets_on_success(client_factory, set_env):
    set_env(LOGIN_MAX_ATTEMPTS="3", LOGIN_WINDOW_SECONDS="300")
    client = client_factory()

    # Two failures, then a success -> the failure counter must reset.
    assert vh.login(client, WRONG_PASSWORD).status_code == 401
    assert vh.login(client, WRONG_PASSWORD).status_code == 401
    assert vh.login(client).status_code == 200

    # Three fresh failures are 401s again (counter was reset), not 429.
    for i in range(3):
        resp = vh.login(client, WRONG_PASSWORD)
        assert resp.status_code == 401, (
            f"post-success attempt {i + 1}: expected 401 (counter reset), "
            f"got {resp.status_code}: {resp.text[:200]}"
        )

    # Only the 4th failure after the reset trips the limiter.
    resp = vh.login(client, WRONG_PASSWORD)
    assert resp.status_code == 429, f"expected 429 on the 4th post-reset failure, got {resp.status_code}"


def test_login_rate_limit_reset_helper_exists(client):
    """The suite relies on a reset hook for the in-memory limiter."""
    import app.main as main

    assert callable(getattr(main, "reset_login_rate_limit", None)), (
        "app.main.reset_login_rate_limit() not exposed (needed for test isolation)"
    )
