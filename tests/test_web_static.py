"""Static checks for the web/ PWA (CSP-readiness, split assets, no CDN).

These are not a substitute for browser testing, but they cover the mechanical
parts of the Frontend contract that can be verified without a browser:
  * CSS/JS split into /styles.css and /app.js, no inline <script>/<style> blocks
    and no inline on*= handlers (the backend sends CSP script-src 'self')
  * no external CDN/dependencies
  * manifest link + viewport meta retained
  * app.js parses (`node --check`) and references the Sprint 1 endpoints /
    Idempotency-Key
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "web"

pytestmark = pytest.mark.skipif(
    not (WEB / "app.js").is_file() or not (WEB / "styles.css").is_file(),
    reason="frontend Sprint 1 assets (web/app.js, web/styles.css) not landed yet",
)

INLINE_HANDLER_RE = re.compile(
    r"\son(?:click|change|submit|input|load|error|keydown|keyup|keypress|focus|blur|"
    r"touchend|touchstart|mousedown|mouseup|mouseover|mouseout|dragstart|drop|"
    r"play|pause|ended|reset|select)\s*=",
    re.IGNORECASE,
)
EXTERNAL_URL_RE = re.compile(r"""(?:src|href)\s*=\s*["']\s*(?:https?:)?//""", re.IGNORECASE)
SCRIPT_RE = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.IGNORECASE | re.DOTALL)


def _index() -> str:
    return (WEB / "index.html").read_text(encoding="utf-8")


def _js() -> str:
    return (WEB / "app.js").read_text(encoding="utf-8")


def _css() -> str:
    return (WEB / "styles.css").read_text(encoding="utf-8")


def test_index_references_split_assets_and_has_no_inline_scripts_or_handlers():
    html = _index()
    assert "/app.js" in html or "app.js" in html, "index.html does not reference app.js"
    assert "/styles.css" in html or "styles.css" in html, "index.html does not reference styles.css"

    scripts = SCRIPT_RE.findall(html)
    assert scripts, "index.html has no <script src=...> tag"
    for attrs, body in scripts:
        assert "src=" in attrs, f"inline <script> block found (CSP would block it): {attrs!r}"
        assert not body.strip(), f"script tag with src also has inline body: {body[:80]!r}"
        assert not re.search(r"""src\s*=\s*["']\s*(?:https?:)?//""", attrs, re.I), (
            f"external script dependency found: {attrs!r}"
        )

    assert not re.search(r"<style\b", html, re.I), (
        "inline <style> block should be removed (CSS lives in styles.css)"
    )
    inline_handlers = INLINE_HANDLER_RE.findall(html)
    assert not inline_handlers, (
        f"inline event handler attributes found (CSP script-src 'self' blocks them): {inline_handlers[:5]}"
    )
    assert "javascript:" not in html.lower(), "javascript: URL found in index.html"
    external = EXTERNAL_URL_RE.findall(html)
    assert not external, f"external CDN/resource URLs found in index.html: {external[:5]}"

    # PWA basics kept.
    assert re.search(r'<meta[^>]+name=["\']viewport["\']', html, re.I), "viewport meta lost"
    assert re.search(r'<link[^>]+rel=["\']manifest["\']', html, re.I), "manifest link lost"


def test_app_js_parses_with_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not on PATH; cannot run node --check")
    proc = subprocess.run(
        [node, "--check", str(WEB / "app.js")],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, (
        f"node --check web/app.js failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )


def test_app_js_is_csp_safe_and_covers_sprint1_flows():
    js = _js()
    assert not re.search(r"\beval\s*\(", js), "eval() is blocked by CSP and must not be used"
    assert not re.search(r"\bnew\s+Function\s*\(", js), "new Function() is blocked by CSP"
    assert "document.write" not in js, "document.write should not be used"

    # If innerHTML is used, an escaping helper must exist (user data must be escaped).
    if "innerHTML" in js:
        assert re.search(
            r"(?:function\s+\w*esc\w*|(?:const|let|var)\s+\w*esc\w*\s*=|\bescape\w*\s*\()",
            js,
            re.IGNORECASE,
        ), "app.js uses innerHTML without an escaping helper (user data must be escaped)"

    # Sprint 1 flows the UI must talk to.
    for needle in (
        "/api/login",
        "/api/notes",
        "/api/search",
        "/api/tasks",
        "reclassify",
        "Idempotency-Key",
        "/api/ingest",
    ):
        assert needle in js, f"app.js does not reference {needle!r}"
    # Lock/logout clears the stored token client-side.
    assert re.search(r"localStorage\.(?:removeItem|setItem)", js), (
        "app.js does not manage the stored web token via localStorage"
    )


def test_styles_are_local_and_non_trivial():
    css = _css()
    assert len(css.strip()) > 500, "styles.css looks empty/trivial"
    assert not re.search(r"@import\s+(?:url\()?\s*['\"]?https?://", css, re.I), (
        "styles.css imports an external stylesheet"
    )
    assert not re.search(r"url\(\s*['\"]?https?://", css, re.I), (
        "styles.css references an external URL"
    )
