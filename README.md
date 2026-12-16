# Tukai Notetaker

Self-hosted backend for **Tukai Notetaker** — a pocket-sized, Wi-Fi-connected e-paper voice note taker (ESP32-S3 + Waveshare 1.54″ e-Paper).

Record a thought, a task, or a reminder into the device; the backend transcribes it, turns it into structured memory (tasks, reminders, events, ideas), and serves it back through a private web app, Telegram notifications, and the device's own e-paper screen.

## What it does

1. **Record & transcribe** — the device uploads a WAV; `POST /v1/audio/transcriptions` forwards it to ElevenLabs Scribe.
2. **Understand** — DeepSeek classifies the transcript into a structured memory: `title`, `summary`, `kind` (`thought` / `idea` / `task` / `event` / `decision` / `question` / `reference`), `tasks` with due times, `people`, `projects`, `topics`.
3. **Store & search** — notes and tasks go into Postgres. Every capture (device or web) is embedded with a local `all-MiniLM-L6-v2` model (CPU, private); `/api/search` blends keyword and semantic results (reciprocal-rank fusion) and also matches task titles.
4. **Review & correct** — a login-gated PWA at `/` shows notes, tasks and search. Sprint 1 adds a note workspace: full transcript, editable fields, task done/reopen, reclassify, delete, load-more, and a reminders view.
5. **Reminders** — a 60 s scheduler pushes due tasks/reminders to Telegram; independently, the device pulls `GET /api/reminders/pending` on wake, displays a `REMINDER` screen and — when `TTS_ENABLED=true` — speaks it aloud via `/v1/audio/speech`, acknowledges delivery, and sets an RTC wake timer for the next due reminder so it wakes by itself even when asleep.
6. **Ask** — a long press on the device asks a question about your notes. The backend answers through DeepSeek (the firmware's `pala_action_response` JSON contract) and can read the answer aloud using ElevenLabs TTS (`POST /v1/audio/speech`, 24 kHz PCM).
7. **Capture once** — capture endpoints are idempotent: explicit `Idempotency-Key` headers are honored for 24 h, and without a header identical content is treated as a retry for a short window. That makes device/network retries safe without duplicating notes.

## Architecture

```
 ESP32-S3 e-paper device                          Your server
 ┌────────────────────────────┐   HTTPS   ┌────────────────────────────────────┐
 │ record  → /v1/audio/...    │──────────▶│ FastAPI — app/main.py  (:8099)     │
 │ classify→ /v1/responses    │◀──────────│   ├ ai.py          STT · LLM · embed
 │ ask     → /v1/responses    │◀─────────▶│   ├ ingest.py      shared pipeline  │
 │ spoken  → /v1/audio/speech │◀──────────│   ├ db.py          Postgres schema  │
 │ reminders→/api/reminders/… │◀─────────▶│   ├ scheduler.py   Telegram push    │
 └────────────────────────────┘           │   └ web/           PWA at /         │
                                          └──────────┬─────────────────────────┘
                                                     │
                              DeepSeek · ElevenLabs ─┴─ Postgres · Telegram
```

## Repository layout

| Path | What |
|---|---|
| `app/main.py` | FastAPI app: OpenAI-compatible `/v1/*` shim for the device + `/api/*` for the web app |
| `app/ai.py` | ElevenLabs STT & TTS, DeepSeek classify / ask, local sentence-transformers embeddings, upstream retries |
| `app/ingest.py` | Shared capture pipeline: classify → schema filter → embed → store; note edit/reclassify/backfill |
| `app/idempotency.py` | Explicit-key + content-hash capture dedupe, backed by Postgres + advisory locks |
| `app/db.py` | Postgres schema + queries (notes, tasks, hybrid search, idempotency, backfill) |
| `app/schemas.py` | Pydantic request models for note/task edits and login |
| `app/ratelimit.py` | Per-IP failed-login limiter |
| `app/scheduler.py` | APScheduler job (every 60 s) pushing due reminders to Telegram |
| `app/backfill.py` | CLI to embed notes captured before Sprint 1 |
| `app/config.py` | Pydantic settings — everything comes from env / `.env`; fail-closed secret validation |
| `web/` | Login-gated PWA (notes workspace, reminders, record) served at `/` |
| `tests/` | Pytest integration suite (`test_*.py`) plus operator scripts (`key_check.py`, `audit_auth.py`, `e2e.sh`, …) |
| `docs/ROTATING-KEYS.md` | How to rotate keys and recreate the container |
| `Dockerfile`, `docker-compose.yml` | Container image (bakes the embedding model) and compose file |

## Quick start

Requirements: Docker + Docker Compose, a reachable PostgreSQL, API keys for [DeepSeek](https://platform.deepseek.com) and [ElevenLabs](https://elevenlabs.io) (STT; TTS optional), optionally a Telegram bot for reminder pushes.

```bash
git clone https://github.com/Anudeep28/tukai_notetaker.git
cd tukai_notetaker
cp .env.example .env          # fill in DATABASE_URL and strong secrets/API keys
docker compose up -d --build  # builds the image, bakes the embedding model
curl -s http://127.0.0.1:8099/healthz
# {"ok":true,"service":"notetaker"}
```

Startup now **fails closed** if `DEVICE_TOKEN`, `WEB_PASSWORD`, `WEB_SECRET`
(or `WEB_TOKEN` when set) is empty, too short, or still the placeholder from
`.env.example`. See the Configuration table for minimum lengths.

**Upgrading an existing deployment:** update `.env` with strong secrets and any
new optional settings, rebuild/recreate the container, then backfill embeddings
so older notes join semantic search:

```bash
docker compose up -d --build --force-recreate notetaker
docker compose exec notetaker python -m app.backfill
```

`--all` re-embeds every note (for example after changing the embedding model).

Create the database/user first, e.g.:

```sql
CREATE ROLE notetaker LOGIN PASSWORD '…';
CREATE DATABASE notetaker OWNER notetaker;
```

Tables are created automatically on first start (`db.init_db()`).

Notes on the compose file:

- It uses `network_mode: host` so the container can reach a Postgres bound to `127.0.0.1` (the default `DATABASE_URL` uses port `5433`). Point `DATABASE_URL` at your own Postgres if it lives elsewhere.
- `env_file: .env` — every setting is read from the `.env` next to `docker-compose.yml`.
- The embedding model is baked into the image at build time (`EMBEDDING_MODEL`), so startup needs no model download.

## Configuration

All variables go in `.env` (see `.env.example`). The important ones:

| Variable | Required | Purpose |
|---|---|---|
| `DATABASE_URL` | yes | Postgres DSN |
| `DEEPSEEK_API_KEY` | yes | note classification, ask answers |
| `ELEVENLABS_API_KEY` | yes | speech-to-text (Scribe) |
| `DEVICE_TOKEN` | yes | bearer token the ESP32 sends on `/v1/*` and `/api/reminders/*` (≥ 10 chars, no placeholder) |
| `WEB_PASSWORD` | yes | web app login password (≥ 8 chars, no placeholder) |
| `WEB_SECRET` | yes | HMAC key that signs web session tokens, 30-day TTL (≥ 16 chars, no placeholder) |
| `WEB_TOKEN` | no | fixed web bearer token; if set (≥ 16 chars), `/api/*` accepts ONLY it and `/api/login` returns it |
| `CORS_ORIGINS` | no | comma-separated explicit origins for cross-origin API use; empty = same-origin PWA only; `*` rejected |
| `ENABLE_DOCS` | no | `true` to expose `/docs` + `/openapi.json` (default `false`) |
| `MAX_AUDIO_UPLOAD_BYTES` | no | upload cap for `/api/ingest` and `/v1/audio/transcriptions` (default 25,000,000) |
| `DEDUPE_WINDOW_SECONDS` | no | short-window content dedupe when no `Idempotency-Key` is sent (default 600) |
| `IDEMPOTENCY_TTL_SECONDS` | no | replay lifetime for explicit `Idempotency-Key` headers (default 86400) |
| `LOGIN_MAX_ATTEMPTS`, `LOGIN_WINDOW_SECONDS` | no | per-IP failed-login limit (defaults 5 per 300 s → 429 + `Retry-After`) |
| `SCHEDULER_ENABLED` | no | `false` disables the Telegram due-reminder dispatcher only (default `true`) |
| `ELEVENLABS_API_KEY_TTS` | no | text-to-speech for spoken ask answers |
| `ELEVENLABS_VOICE_ID` | no | ElevenLabs voice id for TTS |
| `TTS_ENABLED` | no | `true` to enable `/v1/audio/speech` (default `false` → 204) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | no | push due reminders to Telegram; if unset, dispatch is a no-op |
| `TIMEZONE` | no | IANA timezone used for reminder times (default `Asia/Kolkata`) |
| `DEEPSEEK_MODEL`, `DEEPSEEK_BASE_URL` | no | default `deepseek-chat`, `https://api.deepseek.com` |
| `ELEVENLABS_STT_MODEL`, `ELEVENLABS_TTS_MODEL` | no | defaults `scribe_v1`, `eleven_flash_v2_5` |
| `EMBEDDING_MODEL`, `EMBEDDING_DIM` | no | defaults `sentence-transformers/all-MiniLM-L6-v2`, `256` |
| `PUBLIC_BASE_URL` | no | informational |

Secrets are read once at startup (`get_settings()` is cached and compose reads `env_file` at container creation), so after editing `.env` run
`docker compose up -d --force-recreate notetaker` — a plain `restart` keeps the old environment. See `docs/ROTATING-KEYS.md`.

## API surface

### Device / OpenAI-compatible — `Authorization: Bearer <DEVICE_TOKEN>`

| Endpoint | What it does |
|---|---|
| `POST /v1/audio/transcriptions` | WAV/audio in → transcript text out (ElevenLabs Scribe). Upload cap enforced; idempotent by audio hash or `Idempotency-Key`. |
| `POST /v1/responses` | OpenAI Responses-style envelope. The device sends a JSON schema in `text.format`; if `name == "pala_action_response"` the backend answers an Ask question (`{answer, action, taskIds, found, sourceNoteIds}`), otherwise it classifies the transcript into a memory, embeds it and stores a note. Returns `status=completed` with the JSON as `output_text`. Content-hash/explicit-key idempotent. |
| `POST /v1/embeddings` | 256-dim embedding of the input (local MiniLM, truncated + L2-normalised). Contract unchanged for firmware. |
| `POST /v1/audio/speech` | TTS (ElevenLabs PCM 24 kHz mono s16le). Returns `204` when `TTS_ENABLED=false`. |
| `GET /api/reminders/pending` | Due reminders not yet shown on the device, plus `nextDueUtc` for the device's wake timer |
| `POST /api/reminders/{id}/delivered` | Device acknowledges that a reminder was displayed |

### Web app — `Authorization: Bearer <token from POST /api/login>`

| Endpoint | What it does |
|---|---|
| `POST /api/login` | `{password}` → `{token}` (30-day HMAC token, or the fixed `WEB_TOKEN` when configured); rate-limited per IP |
| `GET /api/notes?limit=&offset=` | Recent notes with tasks; returns `{notes, has_more}` (default 50, max 200) |
| `GET /api/notes/{id}` | Note detail including transcript and all tasks |
| `PATCH /api/notes/{id}` | Edit `title`, `summary`, `kind`, `importance`, `topics`, `people`, `projects`, `decisions`, `facts`, `questions`; refreshes search + embedding |
| `DELETE /api/notes/{id}` | Delete a note (tasks cascade) |
| `POST /api/notes/{id}/reclassify` | Re-run classification on the stored transcript; replaces open tasks, keeps completed tasks |
| `GET /api/tasks` | Tasks filtered by `status` (`open` default, or `done`) |
| `PATCH /api/tasks/{id}` | Update `status` (`open`/`done`), `title`, `dueUtc`, `datePrecision`, `originalTimeText` |
| `POST /api/tasks/{id}/done` | Mark a task done (kept for backward compatibility) |
| `GET /api/tasks/due` | Due, not-yet-notified tasks |
| `GET /api/search?q=&limit=` | Hybrid keyword + semantic search; returns `{notes, mode}` where mode is `"hybrid"` or `"keyword"`; results include tasks |
| `POST /api/ingest` | Upload audio from the web → STT → classify → store; upload cap + idempotency |
| `POST /api/notes/text` | Quick text capture (`{text}`); idempotent |
| `GET /healthz` | Service health (`{"ok": true, "service": "notetaker"}`) |

### Idempotency and limits

- Send `Idempotency-Key: <opaque value>` (≤ 200 chars) to make a capture retry-safe for 24 h. Same key returns the first successful response; different keys create separate notes even for identical content.
- Without a key, identical text/transcript/audio within `DEDUPE_WINDOW_SECONDS` returns the cached response and does not re-run STT/classification/embedding. This protects retries from the device firmware, which does not send keys.
- Keys are scoped per endpoint. Failed requests are not cached. `Idempotency-Key` longer than 200 chars → HTTP 400.
- Uploads larger than `MAX_AUDIO_UPLOAD_BYTES` → HTTP 413.
- The OpenAPI docs are off unless `ENABLE_DOCS=true`; CORS is off for cross-origin unless `CORS_ORIGINS` is set. Responses carry CSP and related security headers.

### Open

- `GET /healthz` → `{"ok": true, "service": "notetaker"}`
- `GET /` → the PWA

## The device

The ESP32 firmware that talks to this backend is **not part of this repository**. It is a patched build of Pala Note 2.0 (by Paul Lagier / plagier) for the Waveshare ESP32-S3-ePaper-1.54 (8 MB flash / 8 MB PSRAM), used under its own personal-use terms, connected to this backend with:

- a `DEVICE_TOKEN` entered as the device's "API key" during setup,
- the HTTPS host of this server (TLS CA baked in at build time — changing the hostname means rebuilding the firmware),
- Wi-Fi 2.4 GHz only (ESP32-S3 limitation).

The firmware speaks the OpenAI-style endpoints above; see `app/main.py` for the exact contracts (`_responses_envelope`, `pala_action_response`). Sprint 1 keeps those contracts backward compatible.

## Development & operations

- Run locally: `uvicorn app.main:app --reload --port 8099` (needs the Python deps from `requirements.txt`, Postgres, and a valid `.env`).
- Run the pytest integration suite (fake AI providers; no live API calls):

  ```bash
  pip install -r requirements.txt -r requirements-dev.txt
  createdb notetaker_verify
  VERIFY_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/notetaker_verify \
    python -m pytest
  ```

  The suite creates its schema, truncates all public tables between tests and
  injects deterministic DeepSeek/ElevenLabs fakes. Use a **disposable** database
  and never point `VERIFY_DATABASE_URL` at production. The default (when the
  variable is unset) is `postgresql://postgres@127.0.0.1:5432/notetaker_verify`.
  The suite ignores any `.env` in the working directory (`NOTETAKER_ENV_FILE` is
  disabled for tests); APScheduler is not required (the suite injects a small
  fake when absent); Node is optional and only used for the `web/app.js` syntax
  check.
- `tests/key_check.py` — proves the configured DeepSeek / ElevenLabs keys actually work (it hits the live `/v1/responses` and `/v1/audio/transcriptions`).
- `tests/audit_auth.py` — read-only auth audit of every public route (expects 401 without a token).
- `tests/e2e.sh` — end-to-end smoke test (creates a note, searches it). Reads `DEVICE_TOKEN` / `WEB_PASSWORD` from the environment or `/opt/notetaker/.env`.
- Backfill embeddings: `python -m app.backfill` (missing only) or `python -m app.backfill --all`.
- Some operator scripts assume they run on the deployment host with the repo at `/opt/notetaker` — adjust paths or set `ENV_FILE`.

## License

**Source-available, non-commercial.** This project is released under the [PolyForm Noncommercial License 1.0.0](LICENSE) — free to use for personal, hobby, research, and other non-commercial purposes.

**Commercial use — including selling a device or service that bundles this software, or using it in a commercial product — requires a separate commercial license.** For licensing enquiries, open an issue or contact the copyright holder.

Required Notice: Copyright (c) 2026 Anudeep Patil
