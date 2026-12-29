# Tukai Notetaker

Self-hosted backend for **Tukai Notetaker** — a pocket-sized, Wi-Fi-connected e-paper voice note taker (ESP32-S3 + Waveshare 1.54″ e-Paper).

Record a thought, a task, or a reminder into the device; the backend transcribes it, turns it into structured memory (tasks, reminders, events, ideas), and serves it back through a private web app, Telegram notifications, and the device's own e-paper screen.

## What it does

1. **Record & transcribe** — the device uploads a WAV; `POST /v1/audio/transcriptions` forwards it to ElevenLabs Scribe.
2. **Understand** — DeepSeek classifies the transcript into a structured memory: `title`, `summary`, `kind` (`thought` / `idea` / `task` / `event` / `decision` / `question` / `reference`), `tasks` with due times, `people`, `projects`, `topics`.
3. **Store & search** — notes and tasks go into Postgres. Every capture (device or web) is embedded with a local `all-MiniLM-L6-v2` model (CPU, private); `/api/search` blends keyword and semantic results (reciprocal-rank fusion) and also matches task titles.
4. **Review & correct** — a login-gated PWA at `/` shows notes, tasks and search. The note workspace has the full transcript, editable fields, task done/reopen, reclassify, delete, and load-more. Reminders are grouped by due window, with a **Needs review** queue for low-confidence dates, snooze presets, and recurring-task controls.
5. **Reminders 2.0** — a 60 s scheduler pushes due tasks/reminders to Telegram; independently, the device pulls `GET /api/reminders/pending` on wake, displays a `REMINDER` screen and — when `TTS_ENABLED=true` — speaks it aloud via `/v1/audio/speech`, acknowledges delivery, and sets an RTC wake timer. Tasks can repeat (`daily`, `weekdays`, `weekly`, `monthly`): finishing or acknowledging an occurrence creates the next one, and the device's next wake time includes it. Date-only reminders fire at a configurable local hour (`DEFAULT_REMINDER_HOUR`, 9am by default) instead of arbitrary UTC midnight.
6. **Ask** — a long press on the device asks a question about your notes. The backend now retrieves relevant server notes/tasks and adds them as context before asking DeepSeek, while preserving the firmware's `pala_action_response` contract. The web app has an **Ask** tab that answers from your archive with validated note citations and task ids; Ask never stores a note. Device answers can still be spoken via ElevenLabs TTS.
7. **Capture once** — capture endpoints are idempotent: explicit `Idempotency-Key` headers are honored for 24 h, and without a header identical content is treated as a retry for a short window. That makes device/network retries safe without duplicating notes.
8. **Offline & share** — the PWA registers a service worker, caches its shell for offline use, accepts shared text via the manifest share target (`/share`), and queues quick-text notes offline in `localStorage` (idempotent flush on reconnect). Web Push and Telegram inline callback buttons are not part of this release yet; the e-paper reminder channel and Telegram messages remain the notification paths.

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
| `app/ai.py` | ElevenLabs STT & TTS, DeepSeek classify / ask, local sentence-transformers embeddings, upstream retries, default-hour/recurrence normalisation |
| `app/recurrence.py` | Local-time recurrence math (`daily`/`weekdays`/`weekly`/`monthly`) and fallback first-occurrence helpers |
| `app/tasks.py` | Task lifecycle helpers: complete/repeat, device ack, Telegram delivery, recurring next-wake calculation |
| `app/ask.py` | Grounded Ask: hybrid retrieval, context formatting, device/web answer validation |
| `app/ingest.py` | Shared capture pipeline: classify → schema filter → embed → store; note edit/reclassify/backfill |
| `app/idempotency.py` | Explicit-key + content-hash capture dedupe, backed by Postgres + advisory locks |
| `app/db.py` | Postgres schema + queries (notes, tasks, recurrence, hybrid search, idempotency, backfill) |
| `app/schemas.py` | Pydantic request models for note/task edits, snooze, Ask and login |
| `app/ratelimit.py` | Per-IP failed-login limiter |
| `app/scheduler.py` | APScheduler job (every 60 s) pushing due reminders to Telegram |
| `app/backfill.py` | CLI to embed notes captured before Sprint 1 |
| `app/config.py` | Pydantic settings — everything comes from env / `.env`; fail-closed secret validation |
| `web/` | Login-gated PWA (notes workspace, reminders, record, Ask), service worker `sw.js`, manifest/icons, share target |
| `tests/` | Pytest integration suite (`test_*.py`) plus operator scripts (`key_check.py`, `audit_auth.py`, `e2e.sh`, …) |
| `docs/ROTATING-KEYS.md` | How to rotate keys and recreate the container |
| `docs/crm-digest-bridge.md` | Optional Eneru-CRM → device daily digest bridge (Tier 1): design, install, limits |
| `scripts/crm_digest_bridge.cjs`, `scripts/systemd/` | CRM bridge script + its systemd service/timer units |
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
Upgrading from Sprint 1 to Sprint 2 needs no backfill: the `recurrence` column is
added automatically on startup. Optionally set `DEFAULT_REMINDER_HOUR` (default
`9`) before restarting. A fresh PWA install may require a hard reload so the new
service worker and manifest are picked up.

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
| `DEFAULT_REMINDER_HOUR` | no | local hour 0–23 for date-only reminders and recurring tasks with no explicit time (default `9`) |
| `ELEVENLABS_API_KEY_TTS` | no | text-to-speech for spoken ask answers |
| `ELEVENLABS_VOICE_ID` | no | ElevenLabs voice id for TTS |
| `TTS_ENABLED` | no | `true` to enable `/v1/audio/speech` (default `false` → 204) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | no | push due reminders to Telegram; if unset, dispatch is a no-op |
| `DEVICE_UNACKED_AFTER_SECONDS` | no | Telegram follow-up when a due, open (non-recurring) reminder still has no device ack after this many seconds (default 300, minimum 1; requires Telegram) |
| `TIMEZONE` | no | IANA timezone for reminder times and the offset sent to the device for its clock (default `Asia/Kolkata`) |
| `DEEPSEEK_MODEL`, `DEEPSEEK_BASE_URL` | no | default `deepseek-chat`, `https://api.deepseek.com` |
| `ELEVENLABS_STT_MODEL`, `ELEVENLABS_TTS_MODEL` | no | defaults `scribe_v1`, `eleven_flash_v2_5` |
| `EMBEDDING_MODEL`, `EMBEDDING_DIM` | no | defaults `sentence-transformers/all-MiniLM-L6-v2`, `256` |
| `PUBLIC_BASE_URL` | no | informational |
| `FIRMWARE_OTA_DIR` | no | directory holding OTA firmware images + `latest.json` (default `firmware/ota`; mounted at `/srv/firmware/ota` in the container) |

Secrets are read once at startup (`get_settings()` is cached and compose reads `env_file` at container creation), so after editing `.env` run
`docker compose up -d --force-recreate notetaker` — a plain `restart` keeps the old environment. See `docs/ROTATING-KEYS.md`.

## API surface

### Device / OpenAI-compatible — `Authorization: Bearer <DEVICE_TOKEN>`

| Endpoint | What it does |
|---|---|
| `POST /v1/audio/transcriptions` | WAV/audio in → transcript text out (ElevenLabs Scribe). Upload cap enforced; idempotent by audio hash or `Idempotency-Key`. |
| `POST /v1/responses` | OpenAI Responses-style envelope. The device sends a JSON schema in `text.format`; if `name == "pala_action_response"` the backend answers an Ask question (`{answer, action, taskIds, found, sourceNoteIds}`), now with relevant server notes/tasks added as context (response contract and returned ids unchanged); otherwise it classifies the transcript into a memory, embeds it and stores a note (`recurrence` is stored server-side but stripped from the device-visible task objects). Returns `status=completed` with the JSON as `output_text`. Content-hash/explicit-key idempotent. |
| `POST /v1/embeddings` | 256-dim embedding of the input (local MiniLM, truncated + L2-normalised). Contract unchanged for firmware. |
| `POST /v1/audio/speech` | TTS (ElevenLabs PCM 24 kHz mono s16le). Returns `204` when `TTS_ENABLED=false`. |
| `GET /api/reminders/pending` | Due reminders not yet shown on the device, plus `nextDueUtc` for the device's wake timer (includes the next occurrence of pending recurring tasks) with `nextId`/`nextTitle` naming the task behind it, and `timezone`/`utcOffsetMinutes` for the device's local clock |
| `POST /api/reminders/{id}/delivered` | Device acknowledges that a reminder was displayed; recurring tasks advance to the next open occurrence |
| `POST /api/reminders/{id}/snooze` | Device-side snooze from the reminder screen (REC button; optional `{minutes}`, default 10): moves `due_utc` forward, clears both notification channels and the watchdog sentinel |
| `POST /api/device/health` | Device pushes a health snapshot on every wake (`firmware`, `batteryPct`, `rssi`, `wakeCause`, `wakeCauseCode`, `nextReminderEpoch`, `sleepWaitSec`, `sleepArm`, `sleepNextReminderEpoch`, `freeHeap`, `uptimeMs`); lenient, unknown/missing fields are ignored. Response: `{ok, id, timezone, utcOffsetMinutes}` |
| `GET /api/firmware/latest` | OTA manifest from `<FIRMWARE_OTA_DIR>/latest.json` plus computed `size`, `sha256`, `md5` and the download `url`; 404 until a build is published |
| `GET /api/firmware/download/{name}` | OTA firmware image (`.bin` names only, no path separators) |

### Web app — `Authorization: Bearer <token from POST /api/login>`

| Endpoint | What it does |
|---|---|
| `POST /api/login` | `{password}` → `{token}` (30-day HMAC token, or the fixed `WEB_TOKEN` when configured); rate-limited per IP |
| `GET /api/notes?limit=&offset=` | Recent notes with tasks; returns `{notes, has_more}` (default 50, max 200) |
| `GET /api/notes/{id}` | Note detail including transcript and all tasks |
| `PATCH /api/notes/{id}` | Edit `title`, `summary`, `kind`, `importance`, `topics`, `people`, `projects`, `decisions`, `facts`, `questions`; refreshes search + embedding |
| `DELETE /api/notes/{id}` | Delete a note (tasks cascade) |
| `POST /api/notes/{id}/reclassify` | Re-run classification on the stored transcript; replaces open tasks, keeps completed tasks |
| `GET /api/tasks` | Tasks filtered by `status` (`open` default, or `done`); includes `recurrence` and `confidence` |
| `PATCH /api/tasks/{id}` | Update `status`, `title`, `dueUtc`, `datePrecision`, `originalTimeText`, `recurrence`, `confidence`; completing a recurring task returns `{task, nextTask}` |
| `POST /api/tasks/{id}/snooze` | `{minutes}` or aware ISO `{until}`; moves an open task into the future, clears both notification channels; 404/409/422 |
| `POST /api/tasks/{id}/done` | Mark a task done (legacy; recurring tasks also return `nextTask`) |
| `GET /api/tasks/due` | Due, not-yet-notified tasks |
| `POST /api/ask` | Grounded question answering (`{question}`) → `{answer, action, taskIds, found, sourceNoteIds, sources}`; citations/tasks validated against retrieved notes/tasks |
| `GET /api/device/health` | Latest device health snapshot for the PWA Device card (`{health}` or `{health: null}` before the first wake) |
| `GET /api/device/health/history?limit=` | Recent wake snapshots, newest first (`{items}`, default 20, clamped 1–100) for the PWA Recent wakes table |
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

### Recurring reminders, snooze and review

- Task `recurrence` is one of `daily`, `weekdays`, `weekly`, `monthly` (or empty). Completion, device acknowledgement and successful Telegram delivery each close the current occurrence and create the next open occurrence (the old row is kept as done history). Recurrence follows local wall-clock time in `TIMEZONE`; monthly dates clamp to month end and advance iteratively.
- `POST /api/tasks/{id}/snooze` takes exactly one of `minutes` (1–43200) or an aware ISO `until`; it moves an open task forward, sets precision to `time`, clears `notified_at`/`device_notified_at`, and keeps the recurrence. The device picks up the new due time through its normal pending/next-due pulls. Snoozing an occurrence of a recurring task re-anchors the series: the next occurrence is calculated from the snoozed due time (web and device snooze behave the same).
- Date-only tasks are normalised to `DEFAULT_REMINDER_HOUR` in local time. Recurring tasks with no date get their first occurrence at the next interval boundary at that hour.
- Tasks carry a `confidence` (0–100). The Reminders UI puts dated tasks below 70 into a **Needs review** section with their original wording; **Looks right** sets confidence to 100. The task PATCH API accepts `confidence` too.
- `GET /api/reminders/pending` keeps its device-facing shape; `nextDueUtc` now also considers the next occurrence of currently pending recurring reminders, so the ESP32's RTC wake timer keeps ticking across repeats.

### Device health & unacked-reminder watchdog

- The firmware posts `POST /api/device/health` on every wake (firmware version, battery %, Wi-Fi RSSI, wake cause, last sleep decision: target, wait seconds, timer-arm result, free heap, uptime). The latest row is shown in the PWA Reminders view as a **Device** card (last seen / battery / firmware / last wake); below it a **Recent wakes** table lists the last 12 snapshots (`GET /api/device/health/history?limit=12`). Its rendering lives in `web/device.js` (`window.NTDevice`), split out of `app.js`.
- If a due, open (non-recurring) reminder was pushed to Telegram but still has no `device_notified_at` acknowledgement `DEVICE_UNACKED_AFTER_SECONDS` after its due time, the scheduler sends ONE Telegram follow-up ("device hasn't picked it up yet") and records `tasks.device_unacked_warned_at`. Changing a task's due time to a different instant clears both delivery channels and re-arms the whole delivery window (a same-value `PATCH dueUtc` does not reset delivery state, so it cannot duplicate reminders); snoozing does the same.
- Recurring occurrences delivered to Telegram are closed and advanced to the next occurrence (see Recurring reminders), so they are not watchdog-eligible: the device pulls the next occurrence when it is due, and no "device hasn't picked it up" follow-up is sent for the advanced occurrence. With Telegram enabled, the first channel to handle an occurrence also advances it.
- `device_health` holds one row per wake (no automatic pruning); `tasks.device_unacked_warned_at` is added automatically on startup.

### Device reminder controls (snooze / dismiss)

- On the REMINDER screen: **REC** (upper button) = snooze → `POST /api/reminders/{id}/snooze` (device auth) — a tap sends 10 min, holding REC (~0.6 s) sends 30 min; the device re-reads `nextDueUtc` and arms its wake timer for the new time; **PWR** (lower button) = dismiss (acknowledge now); no press = acknowledged after the 20 s window. PWR also interrupts the reminder audio immediately.
- **rc58 acknowledgement (`?discard=1`):** since firmware rc58, `POST /api/reminders/{id}/delivered?discard=1` deletes a non-recurring non-event task, advances a recurring task to its next occurrence and removes the old row, and leaves events in place (only marks them device-notified). A recurring "Remind me daily at 2 PM" therefore creates the next day's task instead of being deleted. Older firmware without the flag keeps the legacy mark-device-notified behavior.
- `GET /api/device/tasks` prunes already-acknowledged overdue non-event, non-recurring tasks (for example rows left by older firmware). Unacknowledged due reminders stay pending so the device can still deliver them.
- Daily/weekly briefings and memory recaps call `/v1/responses` with no schema; the server proxies them as plain completions and never stores a note, task or event. Legacy no-schema note captures (`Transcript: ...`) still classify.

### Device wake scheduling (firmware rc48+)

- A reminder captured by voice on the device arms the RTC wake timer immediately from the local task due time, before the next `GET /api/reminders/pending` poll. That poll's `nextDueUtc` then confirms/replaces the target; an earlier still-future server target is kept.
- The post-capture refresh is only consumed after a successful pending poll. If Wi-Fi or the poll fails, it stays pending for the 30 s retry; if the device still sleeps, it arms from the local task due as a fallback. On wake, due reminders are checked before background semantic indexing, and a shown reminder screen is kept.
- **The server cannot wake a sleeping ESP32.** A reminder created only in the PWA/quick-text (or any server client) while the device is asleep is picked up on the device's next wake (including a manual button press), not at its due time. Create the reminder by voice on the device for an exact wake. Firmware rc48+ logs `[Reminder] local wake target ...`, `[Reminder] pending check failed; refresh kept for retry`, and the `[Sleep]` arm/result lines for diagnosis.
- **Local reminder display (firmware rc49+).** `GET /api/reminders/pending` also returns `nextId` and `nextTitle` for the task behind `nextDueUtc`. The device stores them (RTC memory) and, on a due wake, draws the REMINDER screen before Wi-Fi or any server call; the pending sync then speaks it and handles ack/snooze. Reminders created outside the device are therefore visible immediately at their wake too. The server change is additive: older firmware ignores the fields.

### Time zones and the device clock

- The backend standard is **UTC** for storage and wire data (`dueUtc`, `nextDueUtc`, health epochs). `TIMEZONE` (default `Asia/Kolkata`) is the local zone used for date-only default times, recurrence wall-clock rules, Telegram reminders and watchdog text. It is validated as an IANA name at startup.
- `GET /api/reminders/pending` and the `POST /api/device/health` response also return `timezone` and `utcOffsetMinutes` (the server's current offset). Firmware rc47+ stores that offset and uses it for all local display, so the e-paper clock/agenda follow the server without a rebuild; older firmware ignores the additive fields and keeps its built-in IST default. RTC, NTP, wake timers and health epochs stay UTC on the device.
- The PWA displays in the browser's local timezone. After changing `TIMEZONE`, restart the server and let the device wake once (reminder check or health report) to pick up the new offset. For DST zones, the current offset is sent; a clock crossing a DST change updates on the next sync.

### Firmware OTA updates

- After each wake (Wi-Fi up, battery ≥ 30 %, no reminder screen pending) the firmware calls `GET /api/firmware/latest` with the device token. The manifest is `<FIRMWARE_OTA_DIR>/latest.json` (`{"version": "2.0.0-rc45", "file": "pala_note-2.0.0-rc45.bin", "notes": "…"}`); the server adds `size`, `sha256`, `md5` (computed from the file when absent) and the `url` of `GET /api/firmware/download/{name}`.
- If `version` differs from the firmware's compiled `PALA_NOTE_VERSION`, the device downloads the image over HTTPS, verifies the MD5, flashes the inactive OTA slot and reboots into it (a failed boot falls back to the other slot). Pointing `latest.json` at an older file is the rollback path.
- Images live in `FIRMWARE_OTA_DIR` (`firmware/ota` by default) on the host and are mounted read-only at `/srv/firmware/ota` by `docker-compose.yml`, so publishing a build needs no container rebuild. See `firmware/ota/README.md` for the publishing steps.

### Grounded Ask

- Device Ask (`/v1/responses`, `pala_action_response`): the server retrieves up to 5 notes (hybrid search) and 12 open tasks, injects them into the prompt as server context, and asks DeepSeek. When the archive has no notes/tasks to add, the device prompt is passed through unchanged. The response keys and returned ids are not rewritten, so existing firmware and any device-supplied memory context still work.
- Web Ask (`POST /api/ask`): answers from the same retrieval, then validates the result — cited note ids are limited to retrieved notes (with `sources` metadata), task ids are limited to open tasks included in context, and `complete_*` actions with no valid task id become `clarify`. Actions are *not* executed server-side; use the reminders UI. An empty answer falls back to a not-found sentence with `found=false`.
- Ask never stores a note and is not idempotency-cached. Retrieval failures fall back gracefully; DeepSeek failures return 503/502.

### PWA offline, share target and icons

- `web/sw.js` caches the app shell and serves it when offline. Navigations are network-first with a cached `/index.html` fallback; static assets are cache-first/stale-while-revalidate. `/api/*` and `/v1/*` are never cached.
- `GET /share` (and `/share/`) serves the PWA for the manifest share target: shared `title`/`text`/`url` is composed and prefilled into the Record quick-text box, then the URL is reset to `/`.
- Saving quick text while offline (or on a network error) queues it in `localStorage` under `nt_offline_queue_v1` using the same idempotency key; the queue flushes on login and on reconnect. Notes/reminders can't be browsed offline; audio recording still needs a connection.
- The manifest now references local PNG icons (`/icon-192.png`, `/icon-512.png`) and declares the share target. Web Push notifications and Telegram inline callback buttons are not included yet.

### Open

- `GET /healthz` → `{"ok": true, "service": "notetaker"}`
- `GET /` → the PWA
- `GET /share` → the PWA shell for the share target

## The device

The ESP32 firmware that talks to this backend is **not part of this repository**. It is a patched build of Pala Note 2.0 (by Paul Lagier / plagier) for the Waveshare ESP32-S3-ePaper-1.54 (8 MB flash / 8 MB PSRAM), used under its own personal-use terms, connected to this backend with:

- a `DEVICE_TOKEN` entered as the device's "API key" during setup,
- the HTTPS host of this server (TLS CA baked in at build time — changing the hostname means rebuilding the firmware),
- Wi-Fi 2.4 GHz only (ESP32-S3 limitation).

The firmware speaks the OpenAI-style endpoints above; see `app/main.py` for the exact contracts (`_responses_envelope`, `pala_action_response`). Sprint 1 and Sprint 2 keep those contracts backward compatible — no firmware update is required for Ask grounding, recurrence, snooze, the new default reminder hour or offline/share support. Server-side recurrence is stripped from the task objects returned to the device, so its capture schema is unchanged.

When upgrading an existing Sprint 1 install, Sprint 2 adds the `recurrence` column automatically on startup (`ALTER TABLE ... ADD COLUMN IF NOT EXISTS`); no backfill is required. Optionally set `DEFAULT_REMINDER_HOUR` before restarting.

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
  fake when absent); Node is optional and only used for syntax/static checks of
  the frontend/service-worker assets.
- CI: `.github/workflows/ci.yml` runs the pytest suite (including the Node
  service-worker harness) against a Postgres 18 service on every push to `main`
  and every pull request.
- `tests/key_check.py` — proves the configured DeepSeek / ElevenLabs keys actually work (it hits the live `/v1/responses` and `/v1/audio/transcriptions`).
- `tests/audit_auth.py` — read-only auth audit of every public route (expects 401 without a token).
- `tests/e2e.sh` — end-to-end smoke test (creates a note, searches it). Reads `DEVICE_TOKEN` / `WEB_PASSWORD` from the environment or `/opt/notetaker/.env`.
- Backfill embeddings: `python -m app.backfill` (missing only) or `python -m app.backfill --all`.
- Some operator scripts assume they run on the deployment host with the repo at `/opt/notetaker` — adjust paths or set `ENV_FILE`.
- Optional CRM bridge: `scripts/crm_digest_bridge.cjs` mirrors the Eneru CRM's daily due/lead digest into one device reminder per day (Node 22 + `pg`; unit files in `scripts/systemd/`; install and limits in `docs/crm-digest-bridge.md`).

## License

**Source-available, non-commercial.** This project is released under the [PolyForm Noncommercial License 1.0.0](LICENSE) — free to use for personal, hobby, research, and other non-commercial purposes.

**Commercial use — including selling a device or service that bundles this software, or using it in a commercial product — requires a separate commercial license.** For licensing enquiries, open an issue or contact the copyright holder.

Required Notice: Copyright (c) 2026 Anudeep Patil
