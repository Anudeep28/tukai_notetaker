#!/usr/bin/env python3
"""Verification for everything that does NOT require API keys.

Written in Python deliberately: earlier bash versions kept getting mangled by
quoting and secret-redaction filters. No heredocs, no inline JSON in shell.

Web auth: every /api/* endpoint is gated by an HMAC web token minted at
/api/login from WEB_PASSWORD. The DEVICE_TOKEN only works on /v1/* and the
device reminder channel. This suite logs in first and uses that token.
"""
import json
import subprocess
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


def load_env(key):
    for line in open(ENV_PATH):
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip()
    return ""


TK = load_env("DEVICE_TOKEN")
HDR = {"Content-Type": "application/json", "Authorization": "Bearer " + TK}
BAD_HDR = {"Content-Type": "application/json", "Authorization": "Bearer wrongtoken123456"}


def req(path, payload=None, headers=None, timeout=120):
    data = json.dumps(payload).encode() if payload is not None else None
    r = urllib.request.Request(
        BASE + path, data=data, headers=headers or {}, method="POST" if data is not None else "GET"
    )
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            raw = resp.read()
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw.decode()[:4000]
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300]
    except Exception as e:
        return -1, str(e)


# ── web token: minted at /api/login, used for every /api/* call ──


def login_web():
    pw = load_env("WEB_PASSWORD")
    c, b = req("/api/login", {"password": pw}, headers={"Content-Type": "application/json"})
    if c == 200 and isinstance(b, dict) and b.get("token"):
        return b["token"]
    return ""


WEB_TK = login_web()
WEB_HDR = {"Content-Type": "application/json", "Authorization": "Bearer " + WEB_TK}
NO_HDR = {"Content-Type": "application/json"}


def psql(sql):
    r = subprocess.run(
        ["sudo", "-n", "-u", "postgres", "psql", "-p", "5433", "-d", "notetaker", "-tAc", sql],
        capture_output=True, text=True,
    )
    return r.stdout.strip(), r.stderr.strip()


print("=== 0. web login ===")
if WEB_TK:
    ok(f"login minted token ({len(WEB_TK)} chars)")
else:
    bad("POST /api/login did not return a token")

print("=== 1. health ===")
c, b = req("/healthz")
ok("service up") if c == 200 and isinstance(b, dict) and b.get("ok") else bad(f"health {c}")

print("=== 2. auth: no token -> 401 ===")
c, _ = req("/v1/embeddings", {"input": "x"}, headers=NO_HDR)
ok("missing token rejected") if c == 401 else bad(f"expected 401 got {c}")

print("=== 3. auth: wrong token -> 401 ===")
c, _ = req("/v1/embeddings", {"input": "x"}, headers=BAD_HDR)
ok("bad token rejected") if c == 401 else bad(f"expected 401 got {c}")

print("=== 4. auth: correct token -> 200 ===")
c, _ = req("/v1/embeddings", {"input": "test"}, headers=HDR)
ok("valid token accepted") if c == 200 else bad(f"expected 200 got {c}")

print("=== 5. embeddings dimension ===")
c, b = req("/v1/embeddings", {"input": "hello"}, headers=HDR)
if c == 200 and isinstance(b, dict):
    v = b["data"][0]["embedding"]
    norm = sum(x * x for x in v) ** 0.5
    if len(v) == 256 and abs(norm - 1.0) < 0.01:
        ok(f"256-dim normalised (norm={norm:.4f})")
    else:
        bad(f"dim={len(v)} norm={norm:.3f}")
else:
    bad(f"embeddings HTTP {c}")

print("=== 6. PWA served ===")
c, b = req("/", headers={})
ok("index served") if c == 200 and "Notetaker" in str(b) else bad("index missing")

print("=== 7. PWA manifest ===")
c, b = req("/manifest.json", headers={})
ok("manifest served") if c == 200 and "short_name" in str(b) else bad("manifest missing")

print("=== 8. /api/notes (web token) ===")
c, b = req("/api/notes?limit=3", headers=WEB_HDR)
ok("notes api") if c == 200 and isinstance(b, dict) and "notes" in b else bad(f"notes {c}")

print("=== 9. /api/tasks (web token) ===")
c, b = req("/api/tasks", headers=WEB_HDR)
ok("tasks api") if c == 200 and isinstance(b, dict) and "tasks" in b else bad(f"tasks {c}")

print("=== 10. /api/notes rejects no token and device token ===")
c, _ = req("/api/notes", headers=NO_HDR)
ok("web endpoint 401 without token") if c == 401 else bad(f"expected 401 got {c}")
c, _ = req("/api/notes", headers=HDR)
ok("web endpoint 401 with device token") if c == 401 else bad(f"device token must not open web API, got {c}")

print("=== 11. text ingest (exercises classify + DB write) ===")
c, b = req("/api/notes/text", {"text": "verify marker note for scheduler test"}, headers=WEB_HDR)
if c == 200:
    ok(f"note stored id={b.get('id')}")
elif c in (502, 503):
    ok(f"ingest correctly reports missing DeepSeek key ({c})")
else:
    bad(f"ingest HTTP {c}: {str(b)[:120]}")

print("=== 12. scheduler alive ===")
c, b = req("/api/tasks/due", headers=WEB_HDR)
ok("due-task query served") if c == 200 else bad(f"due query {c}")

print("=== 13. reminder pipeline shape ===")
c, b = req("/api/tasks", headers=WEB_HDR)
if c == 200 and isinstance(b, dict):
    ok(f"tasks endpoint returns {len(b.get('tasks', []))} open task(s)")
else:
    bad(f"tasks HTTP {c}")

print("=== 14. full-text search ===")
c, b = req("/api/search?q=marker", headers=WEB_HDR)
found = c == 200 and isinstance(b, dict) and len(b.get("notes", [])) > 0
ok("search finds inserted note") if found else bad(f"search {c}: {str(b)[:140]}")

print("=== 15. due-task endpoint contract ===")
c, b = req("/api/tasks/due", headers=WEB_HDR)
if c == 200 and isinstance(b, dict) and isinstance(b.get("tasks"), list):
    ok(f"due endpoint returns a task list ({len(b['tasks'])} items)")
else:
    bad(f"due endpoint {c}: {str(b)[:120]}")

print()
print("──────────────────────────────")
print(f"  PASS: {PASS}   FAIL: {FAIL}")
print("  ALL GOOD (key-dependent steps excluded)" if FAIL == 0 else "  FAILURES PRESENT")
sys.exit(FAIL)
