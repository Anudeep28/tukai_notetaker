"""Configuration — all via environment, no hardcoded secrets."""
import os
from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Tests (or unusual deployments) can point at a different dotenv file or
# disable dotenv loading with NOTETAKER_ENV_FILE=none before importing the app.
_ENV_FILE = os.environ.get("NOTETAKER_ENV_FILE", ".env")
if _ENV_FILE.strip().lower() in {"", "none", "off", "false"}:
    _ENV_FILE = None

# Values shipped in .env.example / config defaults must never reach production.
_PLACEHOLDER_MARKERS = (
    "change-me",
    "changeme",
    "change_me",
    "replace-me",
    "replace_me",
    "replaceme",
    "your-secret",
    "your_secret",
    "placeholder",
    "example",
)
# UI languages supported by the device firmware (network.cpp configuredLanguageName).
_REMINDER_LANGUAGES = {
    "de", "en", "fr", "es", "it", "pl", "ru", "cs", "uk", "nl", "pt",
}

_PLACEHOLDER_EXACT = {
    "password",
    "secret",
    "test",
    "admin",
    "12345678",
    "1234567890",
    "changeit",
}


def _check_secret(name: str, value: str, *, min_len: int) -> None:
    """Reject empty, short, whitespace-padded, or sample secrets."""
    raw = value or ""
    if raw != raw.strip():
        raise ValueError(f"{name} must not have leading or trailing whitespace")
    if len(raw) < min_len:
        raise ValueError(f"{name} must be at least {min_len} characters")
    low = raw.lower()
    if low in _PLACEHOLDER_EXACT or any(m in low for m in _PLACEHOLDER_MARKERS):
        raise ValueError(
            f"{name} is still a placeholder/example value; set a real random secret"
        )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE, env_file_encoding="utf-8", extra="ignore"
    )

    # --- database (host Postgres on :5433; change for your deployment) ---
    database_url: str = "postgresql://notetaker:changeme@127.0.0.1:5433/notetaker"

    # --- external AI ---
    elevenlabs_api_key: str = ""
    elevenlabs_stt_model: str = "scribe_v1"
    elevenlabs_api_key_tts: str = ""
    elevenlabs_tts_model: str = "eleven_flash_v2_5"
    elevenlabs_voice_id: str = "21m00Tcm4TlvDq8ikWAM"
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"

    # --- local embeddings ---
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_dim: int = 256

    # --- server ---
    public_base_url: str = "http://127.0.0.1:8099"
    # directory holding OTA firmware images + latest.json manifest (relative to
    # the app root, or absolute)
    firmware_ota_dir: str = "firmware/ota"
    # token the ESP32 sends as its bearer; must be >=10 chars (firmware check)
    device_token: str = ""
    # webapp session password (simple gate for now)
    web_password: str = ""
    web_secret: str = ""
    # optional fixed web token; if set, web_auth accepts ONLY this value
    web_token: str = ""
    # optional comma-separated cross-origin allow-list; empty = same-origin only
    cors_origins: str = ""
    # /docs and /openapi.json are disabled unless explicitly enabled
    enable_docs: bool = False

    # --- notifications ---
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    timezone: str = "Asia/Kolkata"
    # Follow up on Telegram when a due reminder still has no device ack this
    # many seconds after its due time (the device may be asleep/offline).
    device_unacked_after_seconds: int = 300

    # --- tts (optional; device can read answers aloud) ---
    tts_enabled: bool = False

    # --- Sprint 1: ingestion, dedupe, limits, scheduling ---
    max_audio_upload_bytes: int = Field(
        default=25_000_000,
        validation_alias=AliasChoices("MAX_AUDIO_UPLOAD_BYTES", "MAX_UPLOAD_BYTES"),
    )
    dedupe_window_seconds: int = 600
    idempotency_ttl_seconds: int = 86_400
    login_max_attempts: int = 5
    login_window_seconds: int = 300
    # Cap on JSON request bodies (audio uploads use max_audio_upload_bytes).
    max_json_body_bytes: int = 1_000_000
    # Cost guard for endpoints that call paid upstreams (STT/LLM/TTS/embed),
    # counted per source per minute. 0 disables.
    paid_calls_per_minute: int = 30
    # Postgres connection pool ceiling.
    db_pool_max_size: int = 8
    # Language of the ready-made "say" line sent to the device; the firmware
    # speaks it verbatim. One of the firmware UI languages.
    reminder_language: str = "en"
    # Ambient temperature shown on the device Home screen, fetched from
    # Open-Meteo (no API key). Unset -> the device falls back to its die
    # temperature sensor instead.
    weather_latitude: float | None = None
    weather_longitude: float | None = None
    weather_cache_seconds: int = 900
    scheduler_enabled: bool = True
    # Date-only reminders ("tomorrow", "every Monday") fire at this local hour.
    default_reminder_hour: int = Field(default=9, ge=0, le=23)

    @model_validator(mode="after")
    def _validate_security(self) -> "Settings":
        _check_secret("DEVICE_TOKEN", self.device_token, min_len=10)
        _check_secret("WEB_PASSWORD", self.web_password, min_len=8)
        _check_secret("WEB_SECRET", self.web_secret, min_len=16)
        if self.web_token:
            _check_secret("WEB_TOKEN", self.web_token, min_len=16)
        if not self.database_url.strip():
            raise ValueError("DATABASE_URL must not be empty")
        if self.max_audio_upload_bytes < 1024:
            raise ValueError("MAX_AUDIO_UPLOAD_BYTES must be at least 1024")
        if self.dedupe_window_seconds < 0 or self.idempotency_ttl_seconds < 0:
            raise ValueError("dedupe/idempotency windows must not be negative")
        if self.login_max_attempts < 1 or self.login_window_seconds < 1:
            raise ValueError("login rate-limit settings must be positive")
        if self.max_json_body_bytes < 1024:
            raise ValueError("MAX_JSON_BODY_BYTES must be at least 1024")
        if self.paid_calls_per_minute < 0:
            raise ValueError("PAID_CALLS_PER_MINUTE must not be negative")
        if self.db_pool_max_size < 1:
            raise ValueError("DB_POOL_MAX_SIZE must be at least 1")
        if self.reminder_language.lower() not in _REMINDER_LANGUAGES:
            raise ValueError(
                "REMINDER_LANGUAGE must be one of: "
                + ", ".join(sorted(_REMINDER_LANGUAGES))
            )
        if self.device_unacked_after_seconds < 1:
            raise ValueError("DEVICE_UNACKED_AFTER_SECONDS must be at least 1 second")
        try:
            ZoneInfo(self.timezone)
        except Exception as exc:
            raise ValueError(
                "TIMEZONE must be a valid IANA timezone, e.g. Asia/Kolkata"
            ) from exc
        origins = self.cors_origin_list
        if any(origin == "*" for origin in origins):
            raise ValueError(
                "CORS_ORIGINS must list explicit origins; wildcard '*' is not allowed"
            )
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
