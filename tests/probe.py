#!/usr/bin/env python3
"""Direct probe of /v1/embeddings and /v1/responses. Runs ON eneru."""
import json
import os
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8099"
TK = os.environ.get("BEARER", "")
if not TK:
    sys.exit("set BEARER env var")

def post(path, payload, timeout=240):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + TK},
        method="POST",
    )
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read()), time.time() - t0
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:400], time.time() - t0


print("=== /v1/embeddings ===")
code, body, dt = post("/v1/embeddings", {"input": "dentist appointment tomorrow"})
print(f"HTTP {code} in {dt:.1f}s")
if code == 200:
    v = body["data"][0]["embedding"]
    norm = sum(x * x for x in v) ** 0.5
    print(f"dim={len(v)} (want 256)  norm={norm:.4f} (want ~1.0)")
    print("first3:", [round(x, 4) for x in v[:3]])
else:
    print(body)

print()
print("=== /v1/responses (needs DeepSeek key) ===")
payload = {
    "input": "Transcript: Remind me to call the dentist tomorrow at 5pm",
    "text": {
        "format": {
            "type": "json_schema",
            "name": "pala_memory",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    k: {"type": "string"}
                    for k in ("title", "summary", "kind", "language")
                }
                | {
                    "importance": {"type": "integer"},
                    "topics": {"type": "array"},
                    "people": {"type": "array"},
                    "projects": {"type": "array"},
                    "tasks": {"type": "array"},
                    "decisions": {"type": "array"},
                    "facts": {"type": "array"},
                    "questions": {"type": "array"},
                },
            },
        }
    },
}
code, body, dt = post("/v1/responses", payload)
print(f"HTTP {code} in {dt:.1f}s")
if code == 200:
    print("status:", body.get("status"))
    for item in body.get("output", []):
        for c in item.get("content", []):
            if c.get("type") == "output_text":
                mem = json.loads(c["text"])
                print("kind:", mem.get("kind"))
                print("title:", mem.get("title"))
                print("tasks:", json.dumps(mem.get("tasks"), indent=2)[:500])
else:
    print("body:", body)
