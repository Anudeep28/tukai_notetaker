"""Configuration — all via environment, no hardcoded secrets."""
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- database (host Postgres 18.6 on :5433, NOT CasaOS :5432) ---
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
    # token the ESP32 sends as its bearer; must be >=10 chars (firmware check)
    device_token: str = "pala-device-token-change-me"
    # webapp session password (simple gate for now)
    web_password: str = "changeme"
    web_secret: str = "change-me-to-a-long-random-string"
    # optional fixed web token; if set, web_auth accepts ONLY this value
    web_token: str = ""

    # --- notifications ---
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    timezone: str = "Asia/Kolkata"

    # --- tts (optional; device can read answers aloud) ---
    tts_enabled: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
