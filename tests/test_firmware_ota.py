"""OTA firmware channel tests.

Covers:
  * GET /api/firmware/latest is device-token gated (web token / no token -> 401)
  * manifest shape: version/size/sha256/url/notes; sha256 computed from file
    when the manifest omits it
  * GET /api/firmware/download/<file> serves the image bytes, device-gated,
    404 for unknown / non-.bin / traversal names
  * missing manifest -> 404; broken json -> 500; manifest naming a missing
    file -> 404
"""
from __future__ import annotations

import hashlib
import json

import verify_helpers as vh


def _use_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("FIRMWARE_OTA_DIR", str(tmp_path))
    vh.clear_settings_cache()


def _publish(tmp_path, *, version="2.0.0-rc99", name=None, body=b"\xe9" * 4096,
             extra=None):
    name = name or f"pala_note-{version}.bin"
    (tmp_path / name).write_bytes(body)
    manifest = {"version": version, "file": name, "notes": "test build"}
    if extra:
        manifest.update(extra)
    (tmp_path / "latest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return name, body


def test_firmware_latest_requires_device_token(client, tmp_path, monkeypatch):
    _use_dir(monkeypatch, tmp_path)
    _publish(tmp_path)

    assert client.get("/api/firmware/latest").status_code == 401
    assert client.get(
        "/api/firmware/latest", headers=vh.web_headers(client)
    ).status_code == 401
    ok = client.get("/api/firmware/latest", headers=vh.device_headers())
    assert ok.status_code == 200, ok.text[:300]


def test_firmware_latest_manifest_shape_and_sha(client, tmp_path, monkeypatch):
    _use_dir(monkeypatch, tmp_path)
    name, body = _publish(tmp_path)

    resp = client.get("/api/firmware/latest", headers=vh.device_headers())
    assert resp.status_code == 200
    data = resp.json()
    assert data["version"] == "2.0.0-rc99"
    assert data["file"] == name
    assert data["size"] == len(body)
    assert data["sha256"] == hashlib.sha256(body).hexdigest()
    assert data["md5"] == hashlib.md5(body).hexdigest()
    assert data["url"] == f"/api/firmware/download/{name}"
    assert data["notes"] == "test build"


def test_firmware_latest_uses_manifest_sha_when_given(client, tmp_path, monkeypatch):
    _use_dir(monkeypatch, tmp_path)
    _publish(tmp_path, extra={"sha256": "ab" * 32})
    data = client.get("/api/firmware/latest", headers=vh.device_headers()).json()
    assert data["sha256"] == "ab" * 32


def test_firmware_download_serves_the_image(client, tmp_path, monkeypatch):
    _use_dir(monkeypatch, tmp_path)
    name, body = _publish(tmp_path)

    assert client.get(f"/api/firmware/download/{name}").status_code == 401
    assert client.get(
        f"/api/firmware/download/{name}", headers=vh.web_headers(client)
    ).status_code == 401

    r = client.get(f"/api/firmware/download/{name}", headers=vh.device_headers())
    assert r.status_code == 200
    assert r.content == body
    assert r.headers["content-type"].startswith("application/octet-stream")


def test_firmware_download_unknown_and_traversal_are_404(client, tmp_path, monkeypatch):
    _use_dir(monkeypatch, tmp_path)
    _publish(tmp_path)
    for bad in ("nope.bin", "latest.json", "x.txt", "..%2F..%2Flatest.json"):
        r = client.get(f"/api/firmware/download/{bad}", headers=vh.device_headers())
        assert r.status_code == 404, bad


def test_firmware_latest_missing_or_broken_manifest(client, tmp_path, monkeypatch):
    _use_dir(monkeypatch, tmp_path)

    r = client.get("/api/firmware/latest", headers=vh.device_headers())
    assert r.status_code == 404

    (tmp_path / "latest.json").write_text("{not json", encoding="utf-8")
    assert client.get("/api/firmware/latest", headers=vh.device_headers()).status_code == 500

    (tmp_path / "latest.json").write_text(
        json.dumps({"version": "2.0.0-rc99", "file": "missing-file.bin"}),
        encoding="utf-8",
    )
    r = client.get("/api/firmware/latest", headers=vh.device_headers())
    assert r.status_code == 404

    (tmp_path / "latest.json").write_text(
        json.dumps({"version": "2.0.0-rc99", "file": "../evil.bin"}), encoding="utf-8"
    )
    assert client.get("/api/firmware/latest", headers=vh.device_headers()).status_code == 500


def test_firmware_latest_tolerates_utf8_bom_manifest(client, tmp_path, monkeypatch):
    """PowerShell's Set-Content -Encoding UTF8 prepends a BOM; the manifest
    must still parse (the release-ota.ps1 publisher produces such files)."""
    _use_dir(monkeypatch, tmp_path)
    _publish(tmp_path)
    raw = (tmp_path / "latest.json").read_bytes()
    (tmp_path / "latest.json").write_bytes(b"\xef\xbb\xbf" + raw)

    resp = client.get("/api/firmware/latest", headers=vh.device_headers())
    assert resp.status_code == 200, resp.text[:200]
    assert resp.json()["version"] == "2.0.0-rc99"
