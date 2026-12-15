#!/usr/bin/env python3
"""Check that the configured API keys actually work.

Distinguishes "key is set" from "key is valid" — the .env can contain a
plausible-looking string that the provider rejects. Read-only: does not insert
notes or spend meaningful credits (one short classification, one tiny STT call).

Usage:  python3 tests/key_check.py
"""
import json
import struct
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8099"
ENV_PATH = "/opt/notetaker/.env"

PASS = 0
FAIL = 0


def ok(msg):
    global PASS
    PASS += 1
    print(f"  PASS  {msg}")


def bad(msg):
    global FAIL
    FAIL += 1
    print(f"  FAIL  {msg}")


def env(key):
    for line in open(ENV_PATH):
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip()
    return ""


def post_json(path, payload, token):
    body = json.dumps(payload).encode()
    r = urllib.request.Request(
        BASE + path,
        data=body,
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
        method="POST",
    )
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return -1, str(e).encode()


def post_multipart(path, audio, token):
    bnd = "----PalaBoundary"
    pre = (
        f"--{bnd}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n"
        f"gpt-4o-mini-transcribe\r\n"
        f"--{bnd}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"note.wav\"\r\nContent-Type: audio/wav\r\n\r\n"
    ).encode()
    body = pre + audio + f"\r\n--{bnd}--\r\n".encode()
    r = urllib.request.Request(
        BASE + path,
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={bnd}",
            "Authorization": "Bearer " + token,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return -1, str(e).encode()


def tiny_wav():
    """0.5s of 440Hz — enough to exercise the STT path without much cost."""
    import io
    import math
    import wave

    buf = io.BytesIO()
    w = wave.open(buf, "wb")
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(16000)
    w.writeframes(b"".join(
        struct.pack("<h", int(6000 * math.sin(2 * math.pi * 440 * i / 16000)))
        for i in range(8000)
    ))
    w.close()
    return buf.getvalue()


token = env("DEVICE_TOKEN")

print("=== configured keys ===")
for k in ("DEEPSEEK_API_KEY", "ELEVENLABS_API_KEY", "ELEVENLABS_API_KEY_TTS", "DEVICE_TOKEN"):
    v = env(k)
    if not v:
        print(f"  {k:<26} EMPTY")
    else:
        print(f"  {k:<26} set, {len(v)} chars")

if not token:
    print("\nDEVICE_TOKEN is empty — cannot test the API path at all.")
    sys.exit(1)

print("\n=== 1. DeepSeek via /v1/responses ===")
payload = {
    "model": "gpt-4o-mini",
    "input": [{"role": "user", "content": [{"type": "input_text",
               "text": "Classify this memo: 'buy milk tomorrow'"}]}],
    "text": {"format": {"type": "json_schema", "name": "memory", "schema": {
        "type": "object",
        "properties": {"title": {"type": "string"},
                       "summary": {"type": "string"},
                       "kind": {"type": "string"}},
        "required": ["title", "summary", "kind"]}}},
}
code, raw = post_json("/v1/responses", payload, token)
if code == 200:
    try:
        d = json.loads(raw)
        text = d["output"][0]["content"][0]["text"]
        json.loads(text)  # must be valid JSON per the device contract
        ok(f"DeepSeek classified -> {text[:80]}")
    except Exception as e:
        bad(f"200 but unusable body: {e}: {raw[:160]}")
elif code in (502, 503):
    bad(f"key missing/invalid upstream ({code}): {raw[:160]}")
else:
    bad(f"HTTP {code}: {raw[:160]}")

print("\n=== 2. ElevenLabs via /v1/audio/transcriptions ===")
code, raw = post_multipart("/v1/audio/transcriptions", tiny_wav(), token)
if code == 200:
    try:
        d = json.loads(raw)
        ok(f"ElevenLabs transcribed -> {str(d.get('text'))[:60]!r}")
    except Exception as e:
        bad(f"200 but unusable body: {e}: {raw[:160]}")
elif code in (502, 503):
    bad(f"key missing/invalid upstream ({code}): {raw[:160]}")
else:
    bad(f"HTTP {code}: {raw[:160]}")

print("\n" + "-" * 40)
print(f"  PASS: {PASS}   FAIL: {FAIL}")
sys.exit(0 if FAIL == 0 else 1)
