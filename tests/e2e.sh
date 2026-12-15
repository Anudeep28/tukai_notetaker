#!/usr/bin/env bash
# End-to-end verification for the notetaker backend.
# Run ON eneru:  bash /opt/notetaker/tests/e2e.sh
set -uo pipefail

BASE="${BASE:-http://127.0.0.1:8099}"
ENV_FILE="${ENV_FILE:-/opt/notetaker/.env}"
if [ -z "${DEVICE_TOKEN:-}" ] && [ -f "$ENV_FILE" ]; then
  DEVICE_TOKEN=$(grep '^DEVICE_TOKEN=' "$ENV_FILE" | cut -d= -f2-)
fi
[ -n "${DEVICE_TOKEN:-}" ] || { echo "set DEVICE_TOKEN (or put it in $ENV_FILE)"; exit 1; }
TOKEN="$DEVICE_TOKEN"
if [ -z "${WEB_PASSWORD:-}" ] && [ -f "$ENV_FILE" ]; then
  WEB_PASSWORD=$(grep '^WEB_PASSWORD=' "$ENV_FILE" | cut -d= -f2-)
fi
WEB_TOKEN=$(curl -s -X POST "$BASE/api/login" -H 'Content-Type: application/json' \
  -d "{\"password\": \"${WEB_PASSWORD:-}\"}" | \
  python3 -c 'import sys,json; print(json.load(sys.stdin).get("token",""))' 2>/dev/null)
PASS=0; FAIL=0

ok(){ echo "  ✅ $1"; PASS=$((PASS+1)); }
bad(){ echo "  ❌ $1"; FAIL=$((FAIL+1)); }

echo "=== 1. health ==="
if curl -fsS "$BASE/healthz" | grep -q '"ok":true'; then ok "service up"; else bad "service down"; exit 1; fi

echo "=== 2. auth rejection (no token) ==="
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/v1/embeddings" \
  -H 'Content-Type: application/json' -d '{"input":"x"}')
[ "$code" = "401" ] && ok "rejects missing token (401)" || bad "expected 401, got $code"

echo "=== 3. auth rejection (wrong token) ==="
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/v1/embeddings" \
  -H 'Content-Type: application/json' -H 'Authorization: Bearer wrongtoken123' -d '{"input":"x"}')
[ "$code" = "401" ] && ok "rejects bad token (401)" || bad "expected 401, got $code"

echo "=== 4. embeddings shape (device expects 256 floats) ==="
resp=$(curl -fsS -X POST "$BASE/v1/embeddings" \
  -H 'Content-Type: application/json' -H "Authorization: Bearer $TOKEN" \
  -d '{"input":"dentist appointment tomorrow","model":"text-embedding-3-small"}')
n=$(echo "$resp" | python3 -c 'import sys,json; d=json.load(sys.stdin); print(len(d["data"][0]["embedding"]))' 2>/dev/null)
[ "$n" = "256" ] && ok "embedding dim = 256" || bad "embedding dim = ${n:-parse-error} (want 256)"

echo "=== 5. /v1/responses envelope (memory_response.h contract) ==="
payload='{"input":"Transcript: Remind me to call the dentist tomorrow at 5pm","text":{"format":{"type":"json_schema","name":"pala_memory","strict":true,"schema":{"type":"object","properties":{"title":{"type":"string"},"summary":{"type":"string"},"kind":{"type":"string"},"language":{"type":"string"},"importance":{"type":"integer"},"topics":{"type":"array"},"people":{"type":"array"},"projects":{"type":"array"},"tasks":{"type":"array"},"decisions":{"type":"array"},"facts":{"type":"array"},"questions":{"type":"array"}}}}}}'
resp=$(curl -s -X POST "$BASE/v1/responses" \
  -H 'Content-Type: application/json' -H "Authorization: Bearer $TOKEN" -d "$payload")

echo "$resp" | python3 - <<'PY' && ok "envelope matches device contract" || bad "envelope INVALID"
import sys, json
d = json.load(sys.stdin)
assert d.get("status") == "completed", f"status={d.get('status')}"
items = d.get("output") or []
assert items, "no output[]"
txt = None
for it in items:
    for c in it.get("content", []):
        assert c.get("type") != "refusal", "refused"
        if c.get("type") == "output_text":
            txt = c.get("text")
assert txt, "no output_text"
mem = json.loads(txt)          # device does exactly this
for f in ("title","summary","kind"):
    assert mem.get(f), f"device would reject: {f} empty"
assert isinstance(mem.get("tasks"), list), "tasks not a list"
assert mem["kind"] in {"thought","idea","task","event","decision","question","reference"}
print(f"     kind={mem['kind']} tasks={len(mem['tasks'])} title={mem['title'][:40]!r}")
PY

echo "=== 6. text ingest writes to postgres ==="
resp=$(curl -fsS -X POST "$BASE/api/notes/text" -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $WEB_TOKEN" \
  -d '{"text":"Idea: add a weekly email digest of my open tasks"}')
id=$(echo "$resp" | python3 -c 'import sys,json; print(json.load(sys.stdin).get("id",""))' 2>/dev/null)
[ -n "$id" ] && ok "note created id=$id" || bad "no note id returned"

echo "=== 7. note appears in /api/notes ==="
curl -fsS -H "Authorization: Bearer $WEB_TOKEN" "$BASE/api/notes?limit=5" | python3 -c '
import sys,json
d=json.load(sys.stdin)
assert d["notes"], "empty"
print(f"     {len(d[\"notes\"])} notes, newest: {d[\"notes\"][0][\"title\"][:40]!r}")
' && ok "inbox lists notes" || bad "inbox empty"

echo "=== 8. search finds it ==="
curl -fsS -H "Authorization: Bearer $WEB_TOKEN" "$BASE/api/search?q=digest" | python3 -c '
import sys,json
d=json.load(sys.stdin)
assert d["notes"], "no match"
' && ok "full-text search works" || bad "search returned nothing"

echo "=== 9. webapp served at root ==="
curl -fsS "$BASE/" | grep -q 'Notetaker' && ok "PWA index served" || bad "index not served"

echo
echo "─────────────────────────────"
echo "  PASS: $PASS   FAIL: $FAIL"
[ "$FAIL" -eq 0 ] && echo "  ALL GOOD" || echo "  FAILURES PRESENT"
exit "$FAIL"
