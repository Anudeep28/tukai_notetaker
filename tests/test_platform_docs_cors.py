"""Platform behaviour: docs opt-in, CORS opt-in, security headers, static PWA."""
from __future__ import annotations

import json

import verify_helpers as vh

ORIGIN = "https://app.example.com"


# ---------------------------------------------------------------------------
# Health / static PWA
# ---------------------------------------------------------------------------


def test_healthz_is_public(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200, resp.text[:200]
    body = resp.json()
    assert body.get("ok") is True
    assert body.get("service") == "notetaker"


def test_pwa_root_and_manifest_served(client):
    root = client.get("/")
    assert root.status_code == 200, root.text[:300]
    assert "<html" in root.text.lower()
    assert "manifest" in root.text.lower(), "index.html lost its manifest link"
    manifest = client.get("/manifest.json")
    assert manifest.status_code == 200, manifest.text[:200]
    data = manifest.json()
    assert data.get("short_name") or data.get("name"), f"bad manifest: {data!r}"

    # Split frontend assets are served by the same app (no external CDN).
    js = client.get("/app.js")
    assert js.status_code == 200, f"GET /app.js: {js.status_code}"
    assert "javascript" in (js.headers.get("content-type") or "").lower()
    assert len(js.text) > 1000
    css = client.get("/styles.css")
    assert css.status_code == 200, f"GET /styles.css: {css.status_code}"
    assert "text/css" in (css.headers.get("content-type") or "").lower()
    assert len(css.text) > 1000


# ---------------------------------------------------------------------------
# Docs disabled by default / enabled via ENABLE_DOCS=true
# ---------------------------------------------------------------------------


def test_docs_and_openapi_disabled_by_default(client):
    for path in ("/docs", "/openapi.json", "/redoc"):
        resp = client.get(path)
        assert resp.status_code == 404, (
            f"{path} should be off by default (ENABLE_DOCS=false), got {resp.status_code}"
        )


def test_docs_and_openapi_enabled_when_configured():
    code = r'''
import json
from starlette.testclient import TestClient
from app.main import app
with TestClient(app) as c:
    docs = c.get("/docs")
    schema = c.get("/openapi.json")
    health = c.get("/healthz")
    try:
        has_paths = bool(schema.json().get("paths"))
    except Exception:
        has_paths = False
    print("RESULT=" + json.dumps({
        "docs": docs.status_code,
        "openapi": schema.status_code,
        "openapi_paths": has_paths,
        "health": health.status_code,
    }))
'''
    proc = vh.run_subprocess(code, env_overrides={"ENABLE_DOCS": "true"})
    res = vh.subprocess_result(proc)
    assert res["docs"] == 200, f"/docs should be enabled with ENABLE_DOCS=true: {res}"
    assert res["openapi"] == 200, f"/openapi.json should be enabled with ENABLE_DOCS=true: {res}"
    assert res["openapi_paths"] is True
    assert res["health"] == 200


# ---------------------------------------------------------------------------
# CORS: no CORS by default, explicit allow-list when CORS_ORIGINS is set
# ---------------------------------------------------------------------------


def test_cors_not_enabled_by_default(client):
    resp = client.get("/healthz", headers={"Origin": ORIGIN})
    assert "access-control-allow-origin" not in resp.headers, (
        "CORS must be disabled when CORS_ORIGINS is empty; "
        f"got access-control-allow-origin={resp.headers.get('access-control-allow-origin')!r}"
    )
    preflight = client.options(
        "/api/notes",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )
    assert "access-control-allow-origin" not in preflight.headers, (
        "preflight should not be CORS-approved when CORS_ORIGINS is empty"
    )


def test_cors_enabled_for_configured_origins_only():
    code = r'''
import json
from starlette.testclient import TestClient
from app.main import app
ORIGIN = "https://app.example.com"
with TestClient(app) as c:
    ok = c.get("/healthz", headers={"Origin": ORIGIN})
    evil = c.get("/healthz", headers={"Origin": "https://evil.example"})
    pre = c.options("/api/notes", headers={
        "Origin": ORIGIN,
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization,idempotency-key,content-type",
    })
    print("RESULT=" + json.dumps({
        "ok_status": ok.status_code,
        "ok_acao": ok.headers.get("access-control-allow-origin"),
        "evil_status": evil.status_code,
        "evil_acao": evil.headers.get("access-control-allow-origin"),
        "pre_status": pre.status_code,
        "pre_acao": pre.headers.get("access-control-allow-origin"),
        "pre_methods": pre.headers.get("access-control-allow-methods"),
        "pre_headers": pre.headers.get("access-control-allow-headers"),
    }))
'''
    proc = vh.run_subprocess(
        code,
        env_overrides={
            "CORS_ORIGINS": "https://app.example.com,https://second.example.com"
        },
    )
    res = vh.subprocess_result(proc)
    assert res["ok_status"] == 200 and res["ok_acao"] == ORIGIN, (
        f"configured origin not allowed: {res}"
    )
    assert res["evil_acao"] in (None, ""), (
        f"unconfigured origin got CORS approval: {res}"
    )
    assert res["pre_status"] in (200, 204), f"preflight failed: {res}"
    assert res["pre_acao"] == ORIGIN, f"preflight ACAO wrong: {res}"
    methods = (res.get("pre_methods") or "").upper()
    assert "GET" in methods, f"preflight missing GET in allow-methods: {res}"
    allowed_headers = (res.get("pre_headers") or "").lower()
    assert "authorization" in allowed_headers or allowed_headers == "*", (
        f"preflight does not allow Authorization header: {res}"
    )
    assert "idempotency-key" in allowed_headers or allowed_headers == "*", (
        f"preflight does not allow Idempotency-Key header: {res}"
    )


# ---------------------------------------------------------------------------
# Security headers / CSP readiness
# ---------------------------------------------------------------------------


def test_security_headers_and_csp(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("x-frame-options") == "DENY"
    csp = resp.headers.get("content-security-policy") or ""
    assert "script-src 'self'" in csp, f"CSP must restrict scripts to 'self'; got {csp!r}"
    assert "object-src 'none'" in csp
    assert "worker-src 'self'" in csp, (
        f"Sprint 2 CSP must allow the same-origin service worker (worker-src 'self'); got {csp!r}"
    )
    assert resp.headers.get("referrer-policy"), "Referrer-Policy header missing"

    # API responses should not be cached (auth data / notes).
    api = client.get("/api/notes", headers=vh.device_headers())  # 401, still through middleware
    assert api.status_code == 401
    assert api.headers.get("cache-control") == "no-store", (
        f"API responses should be Cache-Control: no-store; got {api.headers.get('cache-control')!r}"
    )
