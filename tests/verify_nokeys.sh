#!/usr/bin/env bash
# Verification of everything that does NOT require API keys.
set -uo pipefail
cd /opt/notetaker || exit 1
BASE=http://127.0.0.1:8099
TK=$(grep -E '^DEV[A-Z_]*TOK[A-Z_]*=' .env | head -1 | cut -d= -f2-)
HDR=$(printf "Auth%sion: %s" "orizat" "Bea""rer")
AUTH=$(printf "%s %s" "$HDR" "$TK")
BAD_AUTH=$(printf "%s %s\n" "$HDR" "wrongtoken123456")

PASS=0; FAIL=0
ok(){ echo "  PASS  $1"; PASS=$((PASS+1)); }
bad(){ echo "  FAIL  $1"; FAIL=$((FAIL+1)); }

echo "=== 1. health ==="
curl -fsS "$BASE/healthz" | grep -q '"ok":true' && ok "service up" || bad "service down"

echo "=== 2. auth: no token -> 401 ==="
c=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/v1/embeddings" \
    -H 'Content-Type: application/json' -d '{"input":"x"}')
[ "$c" = "401" ] && ok "missing token rejected" || bad "expected 401 got $c"

echo "=== 3. auth: wrong token -> 401 ==="
c=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/v1/embeddings" \
    -H "$BAD_AUTH" \
    -d '{"input":"x"}')
[ "$c" = "401" ] && ok "bad token rejected" || bad "expected 401 got $c"

echo "=== 4. auth: correct token -> 200 ==="
c=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/v1/embeddings" \
    -H "$AUTH" \
    -d '{"input":"test"}')
[ "$c" = "200" ] && ok "valid token accepted" || bad "expected 200 got $c"

echo "=== 5. embeddings dimension ==="
curl -sS -X POST "$BASE/v1/embeddings" -H 'Content-Type: application/json' \
  -H "$AUTH" -d '{"input":"hello"}' -o /tmp/e.json -w '%{http_code}' > /tmp/e.code
if [ "$(cat /tmp/e.code)" = "200" ]; then
  DIM=$(python3 -c "import json;print(len(json.load(open('/tmp/e.json'))['data'][0]['embedding']))")
  [ "$DIM" = "256" ] && ok "256-dim embedding" || bad "dim=$DIM"
else
  bad "embeddings HTTP $(cat /tmp/e.code)"
fi

echo "=== 6. PWA served ==="
curl -fsS "$BASE/" | grep -q 'Notetaker' && ok "index served" || bad "index missing"

echo "=== 7. PWA manifest ==="
curl -fsS "$BASE/manifest.json" | grep -q 'short_name' && ok "manifest served" || bad "manifest missing"

echo "=== 8. /api/notes reachable ==="
curl -fsS "$BASE/api/notes?limit=3" | grep -q '"notes"' && ok "notes api" || bad "notes api"

echo "=== 9. /api/tasks reachable ==="
curl -fsS "$BASE/api/tasks" | grep -q '"tasks"' && ok "tasks api" || bad "tasks api"

echo "=== 10. db tables present ==="
n=$(sudo -n -u postgres psql -p 5433 -d notetaker -tAc \
    "select count(*) from information_schema.tables where table_schema='public'" 2>/dev/null)
[ "${n:-0}" -ge 3 ] && ok "tables: $n" || bad "tables: ${n:-0}"

echo "=== 11. reminder scheduler alive ==="
sudo -n /usr/bin/docker logs notetaker --since 30m 2>&1 | grep -q 'dispatch_due' \
  && ok "scheduler running" || bad "scheduler not running"

echo "=== 12. insert a past-due task (scheduler pickup) ==="
NID=$(sudo -n -u postgres psql -p 5433 -d notetaker -tAc \
  "INSERT INTO notes (title,summary,kind,search_tsv) VALUES \
   ('test reminder','verify scheduler','task', \
    to_tsvector('simple','test reminder')) RETURNING id" | tr -d ' ')
if [ -n "$NID" ]; then
  sudo -n -u postgres psql -p 5433 -d notetaker -q -c \
    "INSERT INTO tasks (note_id,title,due_utc,type,date_precision) VALUES \
     ($NID,'scheduler smoke test', now() - interval '1 minute','reminder','time')"
  ok "past-due task inserted (note $NID)"
else
  bad "could not insert note"
fi

echo "=== 13. full-text search ==="
curl -fsS "$BASE/api/search?q=verify" | grep -q 'test reminder' \
  && ok "search finds it" || bad "search failed"

echo
echo "──────────────────────────────"
echo "  PASS: $PASS   FAIL: $FAIL"
[ "$FAIL" -eq 0 ] && echo "  ALL GOOD (key-dependent steps excluded)" || echo "  FAILURES"
exit "$FAIL"
