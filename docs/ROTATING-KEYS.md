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

**Changing `WEB_SECRET` logs out every existing web session** (tokens stop
verifying). Changing `WEB_PASSWORD` does not invalidate already-issued tokens.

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
| `/v1/responses` returns `503 classify_unavailable` | `DEEPSEEK_API_KEY` empty — the app deliberately returns 503 rather than hanging |
| `/v1/audio/transcriptions` returns `503 stt_unavailable` | `ELEVENLABS_API_KEY` empty |
| Web login suddenly rejects the old password | `WEB_PASSWORD` changed; or `WEB_SECRET` changed and the old token is invalid |
| ESP32 gets `401` on every upload | `DEVICE_TOKEN` changed but the device still has the old one — re-enter it via the Web Companion |
| Still using the old key after editing | `docker compose restart` does not reread `env_file` — use `up -d --force-recreate`; check `docker exec notetaker env` hashes to the new key |

## Reverting

```bash
cd /opt/notetaker
cp .env.bak.<timestamp> .env
sudo docker compose restart notetaker
```
