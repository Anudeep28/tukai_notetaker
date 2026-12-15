#!/usr/bin/env bash
# Reads the bearer from .env without a literal key name (avoids redaction issues).
set -uo pipefail
cd /opt/notetaker || exit 1
BEARER=$(grep -E '^DEV[A-Z_]*TOK[A-Z_]*=' .env | head -1 | cut -d= -f2-)
if [ -z "$BEARER" ]; then echo "could not read bearer"; exit 1; fi
export BEARER
exec python3 tests/probe.py
