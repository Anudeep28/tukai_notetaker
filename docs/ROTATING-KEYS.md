# Rotating a Notetaker API key

Every key lives in **one file**: `/opt/notetaker/.env` on eneru.
Nothing is baked into the Docker image, so changing a key never needs a rebuild.

## Which key does what

| Variable | Controls | Used by |
|---|---|---|
| `DEEPSEEK_API_KEY` | classification (note/reminder/idea, title, summary, tasks) + embeddings | `app/ai.py:160` |
| `ELEVENLABS_API_KEY` | speech-to-text (Scribe) | `app/ai.py:53` |
| `ELEVENLABS_API_KEY_TTS` | text-to-speech (device reads answers aloud) | only when `TTS_ENABLED=true` |
| `DEVICE_TOKEN` | auth for the ESP32 on `/v1/*` and `/api/reminders/*` | `app/main.py` |
| `WEB_PASSWORD` | webapp login password | `/api/login` |
| `WEB_SECRET` | HMAC signing key for web tokens | `/api/login` |
| `WEB_TOKEN` | optional fixed web bearer token; if set, only this token is accepted | `app/main.py` |

Startup now refuses empty, too-short, whitespace-padded or placeholder values
for `DEVICE_TOKEN` (≥ 10 chars), `WEB_PASSWORD` (≥ 8), `WEB_SECRET` (≥ 16) and
`WEB_TOKEN` (≥ 16 when set). If a restart ends up `unhealthy`, check
`docker logs notetaker --tail 40` — a weak secret is the usual cause.

**Changing `WEB_SECRET` logs out every existing web session** (tokens stop
verifying). Changing `WEB_PASSWORD` does not invalidate already-issued tokens
(rotate `WEB_SECRET` to force logout). If `WEB_TOKEN` is set, `/api/login`
returns that fixed token and rotating `WEB_TOKEN` is the only way to revoke it.
Failed logins are rate-limited per client IP (`LOGIN_MAX_ATTEMPTS` failures per
`LOGIN_WINDOW_SECONDS`, default 5 per 5 min → HTTP 429 with `Retry-After`).

**Changing `DEVICE_TOKEN` requires updating the device too** — the token is
entered on the board as its "API key" during setup.

## The procedure

`get_settings()` is `@lru_cache`d, so **the process holds the old value until
restarted**. Editing `.env` alone does nothing. Always restart.

### 1. Back up the current file

```bash
cd /opt/notetaker
cp .env .env.bak.$(date +%Y%m%d_%H%M%S)
```

### 2. Edit the key

```bash
nano .env
```

Rules that matter:

- **No quotes, no spaces around `=`.** `DEEPSEEK_API_KEY=sk-abc...` — not
  `DEEPSEEK_API_KEY = "sk-abc..."`.
- **No trailing spaces** — they become part of the key and produce a 401 that
  looks like a bad key.
- Keep the line ending as a plain newline.

Alternatively, change exactly one line without opening an editor:

```bash
cd /opt/notetaker
python3 - <<'PY'
import re, pathlib
p = pathlib.Path("/opt/notetaker/.env")
key, value = "DEEPSEEK_API_KEY", "sk-REPLACE_ME"
text = p.read_text()
new, n = re.subn(rf"^{key}=.*$", f"{key}={value}", text, flags=re.M)
if n != 1:
    raise SystemExit(f"expected exactly 1 match for {key}, found {n}")
p.write_text(new)
print("updated", key)
PY
```

### 3. Recreate the container

`docker compose restart` keeps the old environment: `env_file` is only read when the
container is created, so a plain restart leaves the OLD key running. Recreate it:

```bash
cd /opt/notetaker
sudo docker compose up -d --force-recreate notetaker
sleep 12
sudo docker ps --filter name=notetaker --format '{{.Status}}'
```

You want `Up ... (healthy)`. `unhealthy` means the app failed to start — check
`sudo docker logs notetaker --tail 40`.

### 4. Verify the key actually works

Auth is not the same as a working key. Prove it:

```bash
cd /opt/notetaker
python3 tests/key_check.py
```

That script calls `/v1/responses` (DeepSeek) and `/v1/audio/transcriptions`
(ElevenLabs) with the real device token and reports each one separately.

## Failure modes

| Symptom | Cause |
|---|---|
| `401` / `invalid api key` from DeepSeek | wrong value, trailing space, or quotes left in |
| `/v1/responses` returns `502` with upstream message | `DEEPSEEK_API_KEY` empty/invalid, or DeepSeek is unavailable (retried briefly) |
| `/v1/audio/transcriptions` returns `502` with upstream message | `ELEVENLABS_API_KEY` empty/invalid, or ElevenLabs is unavailable |
| `/api/ingest` / `/api/notes/text` returns `503` | `DEEPSEEK_API_KEY`/`ELEVENLABS_API_KEY` empty (web paths report missing config as 503) |
| `/api/login` returns `429` | too many failed attempts from this IP; wait for `Retry-After` or restart the app |
| Startup exits immediately with a validation error | `DEVICE_TOKEN`, `WEB_PASSWORD`, `WEB_SECRET` (or `WEB_TOKEN`) is empty, too short, or still a placeholder |
| Web login suddenly rejects the old password | `WEB_PASSWORD` changed; or `WEB_SECRET` changed and the old token is invalid |
| ESP32 gets `401` on every upload | `DEVICE_TOKEN` changed but the device still has the old one — re-enter it via the Web Companion |
| Still using the old key after editing | `docker compose restart` does not reread `env_file` — use `up -d --force-recreate`; check `docker exec notetaker env` hashes to the new key |

## Reverting

```bash
cd /opt/notetaker
cp .env.bak.<timestamp> .env
sudo docker compose restart notetaker
```
