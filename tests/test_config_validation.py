"""Fail-closed configuration tests.

Contract: "Startup must fail if DEVICE_TOKEN, WEB_PASSWORD, or WEB_SECRET are
empty/placeholder/too weak."  config.py validates these in a pydantic
model_validator, so ``get_settings()`` raises; the subprocess test additionally
proves a real app startup refuses to come up with a weak secret.
"""
from __future__ import annotations

import pytest

import verify_helpers as vh

# Values below are all empty / short / obvious placeholders.  Length limits
# implemented by app.config: DEVICE_TOKEN >= 10, WEB_PASSWORD >= 8,
# WEB_SECRET >= 16.
WEAK_CASES = [
    ("DEVICE_TOKEN", "", "empty"),
    ("DEVICE_TOKEN", "short", "too short"),
    ("DEVICE_TOKEN", "changeme", "placeholder"),
    ("DEVICE_TOKEN", "change-me", "placeholder"),
    ("DEVICE_TOKEN", "pala-device-token-change-me", "shipped default placeholder"),
    ("DEVICE_TOKEN", "change-me-to-a-long-random-device-token", "env.example placeholder"),
    ("WEB_PASSWORD", "", "empty"),
    ("WEB_PASSWORD", "short", "too short"),
    ("WEB_PASSWORD", "1234567", "too short"),
    ("WEB_PASSWORD", "changeme", "placeholder"),
    ("WEB_PASSWORD", "password", "placeholder"),
    ("WEB_PASSWORD", "change-me", "placeholder"),
    ("WEB_SECRET", "", "empty"),
    ("WEB_SECRET", "short", "too short"),
    ("WEB_SECRET", "123456789012345", "too short"),
    ("WEB_SECRET", "change-me-to-a-long-random-string", "shipped default placeholder"),
    ("WEB_SECRET", "secret", "placeholder"),
]


def _get_settings_or_raise():
    from app.config import get_settings

    return get_settings()


@pytest.mark.parametrize(
    "env_name,value,why",
    WEAK_CASES,
    ids=[f"{name}={value!r} ({why})" for name, value, why in WEAK_CASES],
)
def test_weak_or_placeholder_secret_rejected(monkeypatch, env_name, value, why):
    monkeypatch.setenv(env_name, value)
    vh.clear_settings_cache()
    with pytest.raises(Exception) as excinfo:
        _get_settings_or_raise()
    vh.assert_config_error(excinfo.value)
    assert env_name in str(excinfo.value), (
        f"error for {env_name}={value!r} should name the offending setting, "
        f"got: {excinfo.value}"
    )


def test_shipped_defaults_are_rejected_without_env(monkeypatch):
    """No env/.env at all must fail closed, not silently use sample defaults."""
    for name in ("DEVICE_TOKEN", "WEB_PASSWORD", "WEB_SECRET", "WEB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    vh.clear_settings_cache()
    with pytest.raises(Exception) as excinfo:
        _get_settings_or_raise()
    vh.assert_config_error(excinfo.value)


def test_strong_secrets_accepted():
    vh.clear_settings_cache()
    s = _get_settings_or_raise()
    assert s.device_token == vh.STRONG_DEVICE_TOKEN
    assert s.web_password == vh.STRONG_WEB_PASSWORD
    assert s.web_secret == vh.STRONG_WEB_SECRET
    assert s.web_token == ""


def test_new_sprint1_settings_defaults(monkeypatch):
    """Contract defaults when the new Sprint 1 env vars are not set."""
    for name in (
        "CORS_ORIGINS",
        "ENABLE_DOCS",
        "MAX_AUDIO_UPLOAD_BYTES",
        "MAX_UPLOAD_BYTES",
        "DEDUPE_WINDOW_SECONDS",
        "IDEMPOTENCY_TTL_SECONDS",
        "LOGIN_MAX_ATTEMPTS",
        "LOGIN_WINDOW_SECONDS",
        "DEFAULT_REMINDER_HOUR",
    ):
        monkeypatch.delenv(name, raising=False)
    vh.clear_settings_cache()
    s = _get_settings_or_raise()
    assert s.cors_origin_list == []
    assert s.cors_origins == ""
    assert s.enable_docs is False
    assert s.max_audio_upload_bytes == 25_000_000
    assert s.dedupe_window_seconds == 600
    assert s.idempotency_ttl_seconds == 86_400
    assert s.login_max_attempts == 5
    assert s.login_window_seconds == 300
    assert s.default_reminder_hour == 9
    # Default is "true" per contract; tests set SCHEDULER_ENABLED=false.
    monkeypatch.delenv("SCHEDULER_ENABLED", raising=False)
    vh.clear_settings_cache()
    assert _get_settings_or_raise().scheduler_enabled is True


def test_env_example_documents_sprint1_settings():
    """The contract's new .env keys must be documented in .env.example."""
    text = (vh.REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    for key in (
        "CORS_ORIGINS=",
        "ENABLE_DOCS=",
        "MAX_AUDIO_UPLOAD_BYTES=",
        "DEDUPE_WINDOW_SECONDS=",
        "IDEMPOTENCY_TTL_SECONDS=",
        "LOGIN_MAX_ATTEMPTS=",
        "LOGIN_WINDOW_SECONDS=",
        "SCHEDULER_ENABLED=",
        "DEFAULT_REMINDER_HOUR=9",
        "DEVICE_UNACKED_AFTER_SECONDS=300",
        "FIRMWARE_OTA_DIR=firmware/ota",
    ):
        assert key in text, f".env.example does not document {key.rstrip('=')}"


def test_timezone_accepts_valid_iana_names(set_env):
    for tz in ("Asia/Kolkata", "Asia/Kathmandu", "America/New_York"):
        set_env(TIMEZONE=tz)
        assert _get_settings_or_raise().timezone == tz


@pytest.mark.parametrize(
    "bad_value",
    ["Not/AZone", "IST", "Mars/Olympus"],
    ids=["unknown-area", "not-iana", "unknown-planet"],
)
def test_invalid_timezone_rejected(monkeypatch, bad_value):
    monkeypatch.setenv("TIMEZONE", bad_value)
    vh.clear_settings_cache()
    with pytest.raises(Exception) as excinfo:
        _get_settings_or_raise()
    vh.assert_config_error(excinfo.value)


def test_device_unacked_after_seconds_env_and_validation(monkeypatch, set_env):
    monkeypatch.delenv("DEVICE_UNACKED_AFTER_SECONDS", raising=False)
    vh.clear_settings_cache()
    assert _get_settings_or_raise().device_unacked_after_seconds == 300

    for value in (1, 60, 86400):
        set_env(DEVICE_UNACKED_AFTER_SECONDS=str(value))
        assert _get_settings_or_raise().device_unacked_after_seconds == value


@pytest.mark.parametrize(
    "bad_value",
    ["0", "-1", "abc", "1.5"],
    ids=["zero", "negative", "non-numeric", "fractional"],
)
def test_device_unacked_after_seconds_invalid_rejected(monkeypatch, bad_value):
    monkeypatch.setenv("DEVICE_UNACKED_AFTER_SECONDS", bad_value)
    vh.clear_settings_cache()
    with pytest.raises(Exception) as excinfo:
        _get_settings_or_raise()
    vh.assert_config_error(excinfo.value)


def test_default_reminder_hour_env_and_validation(monkeypatch, set_env):
    # Default is 9 when unset.
    monkeypatch.delenv("DEFAULT_REMINDER_HOUR", raising=False)
    vh.clear_settings_cache()
    assert _get_settings_or_raise().default_reminder_hour == 9

    for value in (0, 7, 23):
        set_env(DEFAULT_REMINDER_HOUR=str(value))
        assert _get_settings_or_raise().default_reminder_hour == value


@pytest.mark.parametrize(
    "bad_value",
    ["-1", "24", "99", "abc", "9.5"],
    ids=["negative", "24", "99", "non-numeric", "fractional"],
)
def test_default_reminder_hour_out_of_range_rejected(monkeypatch, bad_value):
    monkeypatch.setenv("DEFAULT_REMINDER_HOUR", bad_value)
    vh.clear_settings_cache()
    with pytest.raises(Exception) as excinfo:
        _get_settings_or_raise()
    vh.assert_config_error(excinfo.value)


def test_max_audio_upload_bytes_env_is_honored(set_env):
    """413 tests rely on MAX_AUDIO_UPLOAD_BYTES (contract env name) being read."""
    set_env(MAX_AUDIO_UPLOAD_BYTES="2048")
    s = _get_settings_or_raise()
    assert s.max_audio_upload_bytes == 2048


def test_login_limits_and_dedupe_env_are_honored(set_env):
    set_env(
        LOGIN_MAX_ATTEMPTS="3",
        LOGIN_WINDOW_SECONDS="120",
        DEDUPE_WINDOW_SECONDS="2",
        IDEMPOTENCY_TTL_SECONDS="60",
    )
    s = _get_settings_or_raise()
    assert s.login_max_attempts == 3
    assert s.login_window_seconds == 120
    assert s.dedupe_window_seconds == 2
    assert s.idempotency_ttl_seconds == 60


@pytest.mark.parametrize(
    "env_name,bad_value",
    [
        ("DEVICE_TOKEN", "changeme"),
        ("WEB_PASSWORD", "changeme"),
        ("WEB_SECRET", "change-me-to-a-long-random-string"),
    ],
    ids=["DEVICE_TOKEN", "WEB_PASSWORD", "WEB_SECRET"],
)
def test_app_startup_fails_closed_with_weak_secret(env_name, bad_value):
    """A real fresh app import + lifespan startup must refuse weak secrets."""
    code = r'''
import json
try:
    from starlette.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        print("RESULT=" + json.dumps({"started": True}))
except Exception as e:
    print("RESULT=" + json.dumps({"started": False, "error": type(e).__name__, "msg": str(e)[:400]}))
'''
    proc = vh.run_subprocess(code, env_overrides={env_name: bad_value})
    result = vh.subprocess_result(proc)
    assert result["started"] is False, (
        f"app started despite {env_name}={bad_value!r}: {result}"
    )
