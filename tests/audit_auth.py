#!/usr/bin/env python3
"""Post-deploy auth audit for notetaker. Read-only. No shell quoting games."""
import json
import os
import subprocess
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8099"


def env(key):
    for line in open("/opt/notetaker/.env"):
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip()
    return ""


def req(path, method="GET", headers=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, resp.read()[:200]
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:200]
    except Exception as e:
        return -1, str(e).encode()


results = []


def check(name, got, want):
    ok = got == want
    results.append(ok)
    print(f"  {'PASS' if ok else 'FAIL'}  {name}: got {got}, want {want}")


print("=== public-surface auth audit ===")
check("healthz open", req("/healthz")[0], 200)
check("/api/notes no token", req("/api/notes")[0], 401)
check("/api/tasks no token", req("/api/tasks")[0], 401)
check("/api/search no token", req("/api/search?q=x")[0], 401)
check("/api/ingest no token", req("/api/ingest", "POST")[0], 401)
check("/api/notes/text no token", req("/api/notes/text", "POST")[0], 401)
check("/v1/embeddings no token", req("/v1/embeddings", "POST", {"Content-Type": "application/json"}, {"input": "x"})[0], 401)
check("/api/reminders/pending no token", req("/api/reminders/pending")[0], 401)

print("=== login flow ===")
bad = req("/api/login", "POST", {"Content-Type": "application/json"}, {"password": "definitely-wrong"})
check("wrong password", bad[0], 401)

pw = env("WEB_PASSWORD")
good = req("/api/login", "POST", {"Content-Type": "application/json"}, {"password": pw})
check("correct password", good[0], 200)
try:
    payload = json.loads(good[1])
    token = payload["token"]
    print(f"  token len={len(token)}")
except Exception:
    token = ""
    print("  FAIL  could not parse token")

if token:
    exp = int(token.split(".")[0])
    delta_days = (exp - int(time.time())) / 86400
    ok = 29.9 < delta_days < 30.1
    results.append(ok)
    print(f"  {'PASS' if ok else 'FAIL'}  token TTL: {delta_days:.2f} days (want 30)")

    ah = {"Authorization": "Bearer " + token}
    check("/api/notes with token", req("/api/notes?limit=1", headers=ah)[0], 200)
    check("/api/tasks with token", req("/api/tasks", headers=ah)[0], 200)
    check("/api/search with token", req("/api/search?q=x", headers=ah)[0], 200)

    # device token must NOT work on web endpoints
    dh = {"Authorization": "Bearer " + env("DEVICE_TOKEN")}
    check("device token rejected on /api/notes", req("/api/notes", headers=dh)[0], 401)

print("=== forged token ===")
forged = {"Authorization": "Bearer 9999999999.deadbeef"}
check("forged signature", req("/api/notes", headers=forged)[0], 401)
badexp = {"Authorization": "Bearer 1000000000." + (token.split(".")[1] if token else "x")}
check("expired token", req("/api/notes", headers=badexp)[0], 401)

print("=" * 40)
p = sum(results)
print(f"  PASS: {p}   FAIL: {len(results) - p}")
print("  ALL GOOD" if p == len(results) else "  PROBLEMS FOUND")
