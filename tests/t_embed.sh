#!/usr/bin/env bash
set -uo pipefail
BASE=http://127.0.0.1:8099
TOKEN=$(grep '^DEVICE_TOKEN=' /opt/notetaker/.env | cut -d= -f2)

echo "=== embeddings (may take 30s on first call: model load) ==="
START=$(date +%s)
CODE=$(curl -sS -m 200 -X POST "$BASE/v1/embeddings" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"input":"dentist appointment tomorrow"}' \
  -o /tmp/emb.json -w '%{http_code}')
END=$(date +%s)
echo "HTTP $CODE in $((END-START))s"

if [ "$CODE" = "200" ]; then
  python3 - <<'PY'
import json
d = json.load(open("/tmp/emb.json"))
v = d["data"][0]["embedding"]
print("dim:", len(v), "(want 256)")
print("norm:", round(sum(x*x for x in v) ** 0.5, 4), "(want ~1.0)")
PY
else
  echo "--- body ---"; head -c 500 /tmp/emb.json
fi
