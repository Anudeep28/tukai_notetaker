"""Static checks for the split device.js module (device card + wake history)."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "web"


def test_device_js_is_linked_before_app_js_and_precached():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert '<script src="/device.js" defer></script>' in html
    assert html.index("/device.js") < html.index("/app.js")
    sw = (WEB / "sw.js").read_text(encoding="utf-8")
    assert "'/device.js'" in sw
    app = (WEB / "app.js").read_text(encoding="utf-8")
    assert "NTDevice" in app
    assert "historyHtml" in app
    dev = (WEB / "device.js").read_text(encoding="utf-8")
    assert "window.NTDevice" in dev
    assert "historyHtml" in dev
    assert "rtc_alarm" in dev  # wake-cause label for the RTC alarm wake


def test_device_js_parses_with_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not on PATH; cannot run node --check")
    proc = subprocess.run(
        [node, "--check", str(WEB / "device.js")],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
