"""Sprint 2 PWA / platform tests.

Covers tmp/sprint2-contract.md §3 (Backend / Manifest / Service worker / Share
target + offline queue static wiring):
  * GET /share + /share/ serve the PWA shell without auth, with CSP/security headers
  * CSP includes worker-src 'self' (existing headers preserved)
  * manifest share_target + local PNG icons (192/512, any/maskable), PWA basics
  * icon files are real local PNGs of the declared dimensions; all precache URLs serve
  * /sw.js served; static checks: versioned cache, precache shell list,
    skipWaiting/clients.claim, navigation fallback, never caches /api or /v1
  * behavioral service-worker harness (Node VM): /api + /v1 + non-GET bypass,
    offline navigation fallback (incl. /share), cache-first shell + refresh
  * frontend wiring: SW registration, /api/ask, offline queue key, /share handling
"""
from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

import verify_helpers as vh

WEB = vh.REPO_ROOT / "web"
SHARE_ORIGIN = "https://share.example.test"

PWA_FILES = ["manifest.json", "sw.js", "icon-192.png", "icon-512.png", "favicon.svg"]
PWA_READY = all((WEB / name).is_file() for name in PWA_FILES)
FRONTEND_READY = (WEB / "app.js").is_file() and (WEB / "index.html").is_file()

REQUIRED_PRECACHE = {
    "/",
    "/index.html",
    "/app.js",
    "/styles.css",
    "/manifest.json",
    "/favicon.svg",
    "/icon-192.png",
    "/icon-512.png",
}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _read(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def _manifest() -> dict:
    return json.loads(_read("manifest.json"))


def _png_dimensions(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"{path.name} is not a PNG"
    assert data[12:16] == b"IHDR", f"{path.name} has no IHDR chunk"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def _headers(client):
    return vh.web_headers(client)


# ===========================================================================
# Backend: /share route, CSP, static serving
# ===========================================================================


def test_share_route_serves_pwa_shell_without_auth(client):
    root = client.get("/")
    assert root.status_code == 200, root.text[:200]

    for path in ("/share", "/share/"):
        resp = client.get(
            path,
            params={
                "title": "Shared title",
                "text": "Shared body text",
                "url": "https://example.com/article",
            },
        )
        assert resp.status_code == 200, f"GET {path}: {resp.status_code} {resp.text[:200]}"
        assert "text/html" in resp.headers.get("content-type", "").lower(), (
            f"GET {path} should return HTML, got {resp.headers.get('content-type')!r}"
        )
        assert resp.text == root.text, f"GET {path} should serve the PWA index.html shell"
        assert "<html" in resp.text.lower()
        assert "/app.js" in resp.text and "/styles.css" in resp.text
        # Security headers still apply to /share (middleware).
        csp = resp.headers.get("content-security-policy") or ""
        assert "worker-src 'self'" in csp, f"/share CSP missing worker-src 'self': {csp!r}"
        assert "script-src 'self'" in csp
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert resp.headers.get("x-frame-options") == "DENY"

    # /share is public (no web/device token needed) and not gated by web_auth.
    no_auth = client.get("/share?text=hello", headers={"Authorization": ""})
    assert no_auth.status_code == 200


def test_csp_worker_src_on_shell_and_health(client):
    for path in ("/", "/healthz", "/manifest.json", "/app.js"):
        resp = client.get(path)
        assert resp.status_code == 200, f"GET {path}: {resp.status_code}"
        csp = resp.headers.get("content-security-policy") or ""
        assert "default-src 'self'" in csp, f"{path}: CSP default-src missing: {csp!r}"
        assert "script-src 'self'" in csp, f"{path}: CSP script-src missing: {csp!r}"
        assert "worker-src 'self'" in csp, (
            f"{path}: Sprint 2 CSP must include worker-src 'self': {csp!r}"
        )
        assert "object-src 'none'" in csp
        assert "frame-ancestors 'none'" in csp


@pytest.mark.skipif(not PWA_READY, reason="PWA assets (sw.js/manifest/icons) not landed yet")
def test_pwa_assets_are_served(client):
    for path in (
        "/manifest.json",
        "/sw.js",
        "/icon-192.png",
        "/icon-512.png",
        "/favicon.svg",
        "/app.js",
        "/styles.css",
    ):
        resp = client.get(path)
        assert resp.status_code == 200, f"GET {path}: {resp.status_code}"
    assert "javascript" in client.get("/sw.js").headers.get("content-type", "").lower()
    assert "image/png" in client.get("/icon-192.png").headers.get("content-type", "").lower()
    assert "image/png" in client.get("/icon-512.png").headers.get("content-type", "").lower()
    assert "json" in client.get("/manifest.json").headers.get("content-type", "").lower()

    # Every URL in the SW precache list must resolve to a real asset (and `/` to the shell).
    sw = _read("sw.js")
    match = re.search(r"PRECACHE_URLS\s*=\s*\[([^\]]*)\]", sw, re.S)
    assert match, "sw.js has no PRECACHE_URLS list"
    precache = set(re.findall(r"['\"]([^'\"]+)['\"]", match.group(1)))
    assert REQUIRED_PRECACHE <= precache, f"precache list missing: {sorted(REQUIRED_PRECACHE - precache)}"
    for url in sorted(precache):
        resp = client.get(url)
        assert resp.status_code == 200, f"precached URL {url} does not resolve (HTTP {resp.status_code})"


# ===========================================================================
# Manifest: share_target + local icons + PWA basics
# ===========================================================================


@pytest.mark.skipif(not PWA_READY, reason="PWA assets (sw.js/manifest/icons) not landed yet")
def test_manifest_share_target_exact():
    manifest = _manifest()
    share = manifest.get("share_target")
    assert share == {
        "action": "/share",
        "method": "GET",
        "params": {"title": "title", "text": "text", "url": "url"},
    }, f"manifest share_target mismatch: {share!r}"


@pytest.mark.skipif(not PWA_READY, reason="PWA assets (sw.js/manifest/icons) not landed yet")
def test_manifest_icons_are_local_pngs_with_declared_sizes():
    manifest = _manifest()
    icons = manifest.get("icons")
    assert isinstance(icons, list) and icons, "manifest has no icons[]"

    expected = {
        "/icon-192.png": (192, 192),
        "/icon-512.png": (512, 512),
    }
    seen = {}
    for icon in icons:
        assert isinstance(icon, dict) and icon.get("src"), f"bad icon entry: {icon!r}"
        src = icon["src"]
        assert not src.startswith(("http://", "https://", "data:")), (
            f"icon must be a local file, not external/data URI: {src!r}"
        )
        assert src.startswith("/"), f"icon src should be root-relative: {src!r}"
        assert icon.get("type") == "image/png", f"icon type should be image/png: {icon!r}"
        if src in expected:
            seen[src] = icon
            assert icon.get("sizes") == f"{expected[src][0]}x{expected[src][1]}", (
                f"{src}: sizes mismatch: {icon.get('sizes')!r}"
            )

    for src, (width, height) in expected.items():
        assert src in seen, f"manifest icons missing {src}; got {[i.get('src') for i in icons]}"
        purposes = (seen[src].get("purpose") or "").split()
        assert "any" in purposes or "maskable" in purposes, (
            f"{src}: purpose should include any or maskable, got {seen[src].get('purpose')!r}"
        )
        path = WEB / src.lstrip("/")
        assert path.is_file(), f"icon file missing on disk: {path}"
        dims = _png_dimensions(path)
        assert dims == (width, height), f"{src}: actual PNG size {dims}, manifest says {width}x{height}"
        assert path.stat().st_size > 1000, f"{src}: suspiciously small icon file"

    # PWA basics retained.
    for key in ("name", "short_name", "start_url", "display", "theme_color", "background_color"):
        assert manifest.get(key), f"manifest lost PWA field {key!r}"
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/"
    assert manifest["name"] and manifest["short_name"]


# ===========================================================================
# Service worker: static checks
# ===========================================================================


@pytest.mark.skipif(not PWA_READY, reason="PWA assets (sw.js/manifest/icons) not landed yet")
def test_sw_static_safety_and_strategy_markers():
    sw = _read("sw.js")
    assert len(sw.strip()) > 500

    # No imports / CDN / dynamic code.
    assert "importScripts" not in sw, "SW must not import scripts (no imports/CDN)"
    assert not re.search(r"https?://", sw), "SW must not reference external URLs"
    assert not re.search(r"\beval\s*\(", sw), "SW must not use eval()"
    assert not re.search(r"\bnew\s+Function\s*\(", sw), "SW must not use new Function()"
    assert "fetch(" in sw, "SW must handle fetch"

    # Versioned cache.
    assert re.search(r"CACHE_VERSION\s*=\s*['\"][^'\"]+['\"]", sw), "SW cache must be versioned"
    assert "CACHE_PREFIX" in sw or "notetaker" in sw.lower()

    # Precache shell: required assets only, no API/device paths.
    match = re.search(r"PRECACHE_URLS\s*=\s*\[([^\]]*)\]", sw, re.S)
    assert match, "SW has no PRECACHE_URLS list"
    precache = set(re.findall(r"['\"]([^'\"]+)['\"]", match.group(1)))
    assert REQUIRED_PRECACHE <= precache, f"precache list missing: {sorted(REQUIRED_PRECACHE - precache)}"
    for url in precache:
        assert not url.startswith(("/api", "/v1")), f"SW must never precache API/device path {url!r}"

    # Lifecycle: install precache + skipWaiting; activate clean old caches + clients.claim.
    assert "skipWaiting" in sw, "install must call skipWaiting"
    assert "clients.claim" in sw, "activate must call clients.claim"
    assert "caches.open" in sw and ("addAll" in sw or ".add(" in sw), "install must precache into a cache"
    assert "caches.keys" in sw and "caches.delete" in sw, "activate must clean old caches"

    # Fetch routing: same-origin GET only; /api and /v1 are bypassed; navigation fallback.
    assert "request.method !== 'GET'" in sw or 'request.method !== "GET"' in sw, (
        "SW must pass non-GET requests through"
    )
    assert "url.origin !== self.location.origin" in sw, "SW must ignore cross-origin requests"
    assert ("'/api'" in sw or '"/api"' in sw) and ("'/v1'" in sw or '"/v1"' in sw), (
        "SW must explicitly bypass /api and /v1"
    )
    assert "startsWith('/api/')" in sw or 'startsWith("/api/")' in sw, "SW must match /api/* paths"
    assert "startsWith('/v1/')" in sw or 'startsWith("/v1/")' in sw, "SW must match /v1/* paths"
    assert "navigate" in sw, "SW must special-case navigations"
    assert "/index.html" in sw, "SW must fall back to /index.html for offline navigations"
    assert "OFFLINE_FALLBACK" in sw or "caches.match" in sw, "SW must serve a cached shell fallback"


def test_sw_behaves_correctly_in_node_harness():
    """Run the real sw.js in a mocked ServiceWorkerGlobalScope (Node VM)."""
    harness = vh.REPO_ROOT / "tests" / "sw_harness.mjs"
    assert harness.is_file(), "tests/sw_harness.mjs is missing"
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not on PATH; cannot run the service-worker harness")
    if not (WEB / "sw.js").is_file():
        pytest.skip("web/sw.js not landed yet")

    proc = subprocess.run(
        [node, str(harness)],
        cwd=str(vh.REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    result = None
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith("RESULT="):
            result = json.loads(line[len("RESULT="):])
            break
    assert result is not None, (
        f"SW harness produced no RESULT (exit {proc.returncode})\n"
        f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    assert result.get("ok") is True, (
        f"SW harness failures ({len(result.get('failures', []))}):\n"
        + "\n".join(f"  - {f}" for f in result.get("failures", []))
    )
    assert result.get("checks", 0) >= 40, f"SW harness ran unexpectedly few checks: {result.get('checks')}"
    assert proc.returncode == 0, f"SW harness exit code {proc.returncode}"


# ===========================================================================
# Frontend static wiring: Ask, offline queue, share target, SW registration
# ===========================================================================


@pytest.mark.skipif(not FRONTEND_READY, reason="frontend app.js/index.html not landed yet")
def test_app_js_sprint2_wiring():
    js = _read("app.js")
    index = _read("index.html")

    # Ask view + /api/ask.
    assert "/api/ask" in js, "app.js does not call POST /api/ask"
    assert re.search(r"data-view=[\"']ask[\"']", index), "index.html has no Ask nav item (data-view=ask)"
    assert "Ask" in index, "index.html has no Ask view/label"
    assert re.search(r'id=["\']view-ask["\']', index), "index.html has no Ask view section"

    # Service worker registration (guarded, graceful).
    assert re.search(r"serviceWorker\.register\(\s*['\"]\/sw\.js['\"]\s*\)", js), (
        "app.js does not register /sw.js"
    )
    assert "'serviceWorker' in navigator" in js or '"serviceWorker" in navigator' in js, (
        "SW registration should be guarded by 'serviceWorker' in navigator"
    )
    assert "catch" in js, "SW registration failure must be handled gracefully"

    # Share target handling: /share path -> query params -> prefill -> strip URL.
    assert "/share" in js, "app.js does not handle the /share share-target path"
    assert "history.replaceState" in js, "share target should strip query params via history.replaceState"
    assert "URLSearchParams" in js or "searchParams" in js, "share target should read title/text/url params"

    # Offline queue: exact localStorage key, online/offline handling, per-item key reuse.
    assert "nt_offline_queue_v1" in js, "app.js does not use the nt_offline_queue_v1 storage key"
    assert "navigator.onLine" in js, "app.js does not check navigator.onLine for offline queueing"
    assert re.search(r"addEventListener\(\s*['\"]online['\"]", js), (
        "app.js must flush the offline queue on the 'online' event"
    )
    assert "Idempotency-Key" in js, "offline queue should reuse Idempotency-Key on retries"
    assert "localStorage" in js

    # No inline scripts/handlers in the shell (CSP script-src 'self'); existing
    # test_web_static.py checks this too, repeated here for the Sprint 2 shell.
    assert not re.search(r"<script\b[^>]*>(?!\s*</script>)", index, re.I), "inline script found in index.html"
    assert not re.search(
        r"\son(?:click|change|submit|input|load|error|keydown|keyup|keypress|focus|blur)\s*=",
        index,
        re.I,
    ), "inline event handler found in index.html"

    # Offline/sync banner element exists for the queue state.
    assert "offline" in index.lower(), "index.html has no offline/sync banner"

    # Reminders 2.0 UI wiring: confidence review, snooze, recurrence controls.
    assert "Needs review" in js, "app.js has no 'Needs review' section for low-confidence dates"
    assert "Looks right" in js, "app.js has no 'Looks right' confirm action"
    assert "confidence: 100" in js, "'Looks right' should PATCH confidence to 100"
    assert "/snooze" in js, "app.js does not call POST /api/tasks/{id}/snooze"
    assert "original_time" in js, "task original wording should be shown in the reminders UI"
    assert "RECURRENCE" in js.upper(), "app.js has no recurrence controls"
    assert "/api/tasks/" in js and "PATCH" in js.upper(), "task edits should use PATCH /api/tasks/{id}"
