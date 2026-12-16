"""Production configuration must fail closed on missing security settings."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


BACKEND_DIR = Path(__file__).resolve().parents[1]


def _production_env(**overrides):
    env = os.environ.copy()
    env.update(
        {
            "APP_ENV": "production",
            "DATABASE_URL": "postgresql+psycopg://quotivus_runtime@127.0.0.1/test",
            "SECRET_KEY": "test-only-key-with-more-than-thirty-two-bytes",
            "AUTH_RATE_LIMIT_HMAC_KEY": "independent-test-hmac-key-with-more-than-thirty-two-bytes",
            "SESSION_COOKIE_SECURE": "true",
            "SESSION_COOKIE_NAME": "__Host-quotivus_session",
            "SESSION_ALLOWED_ORIGINS": "https://example.invalid",
            "TRUSTED_PROXY_CIDRS": "127.0.0.1/32",
        }
    )
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    env["PYTHONPATH"] = str(BACKEND_DIR)
    return env


def _import(module, **overrides):
    return subprocess.run(
        [
            sys.executable,
            "-c",
            f"import {module}; print(getattr({module}, 'SESSION_ALLOWED_ORIGINS', ''))",
        ],
        cwd=BACKEND_DIR,
        env=_production_env(**overrides),
        capture_output=True,
        text=True,
        timeout=15,
    )


def test_production_requires_exact_https_origin():
    result = _import("session_config", SESSION_ALLOWED_ORIGINS="")
    assert result.returncode != 0
    assert "SESSION_ALLOWED_ORIGINS" in result.stderr


def test_production_rejects_http_origins():
    result = _import("session_config", SESSION_ALLOWED_ORIGINS="http://example.invalid")
    assert result.returncode != 0
    assert "must use HTTPS" in result.stderr


def test_production_requires_explicit_cookie_security_settings():
    secure = _import("session_config", SESSION_COOKIE_SECURE=None)
    cookie_name = _import("session_config", SESSION_COOKIE_NAME=None)
    assert secure.returncode != 0
    assert "SESSION_COOKIE_SECURE" in secure.stderr
    assert cookie_name.returncode != 0
    assert "SESSION_COOKIE_NAME" in cookie_name.stderr


def test_production_requires_secure_host_cookie():
    result = _import("session_config", SESSION_COOKIE_SECURE="false")
    assert result.returncode != 0
    assert "SESSION_COOKIE_SECURE" in result.stderr


def test_production_requires_configured_trusted_proxy_cidrs():
    result = _import("rate_limit", TRUSTED_PROXY_CIDRS="")
    assert result.returncode != 0
    assert "TRUSTED_PROXY_CIDRS" in result.stderr


def test_production_rejects_trusting_every_proxy_address():
    result = _import("rate_limit", TRUSTED_PROXY_CIDRS="0.0.0.0/0")
    assert result.returncode != 0
    assert "cannot trust all IP addresses" in result.stderr


def test_production_rejects_short_secret_even_with_separate_hmac_key():
    result = _import(
        "rate_limit",
        SECRET_KEY="short",
        AUTH_RATE_LIMIT_HMAC_KEY="separate-test-key-with-over-thirty-two-bytes",
    )
    assert result.returncode != 0
    assert "SECRET_KEY" in result.stderr


def test_production_rejects_short_dedicated_rate_limit_key():
    result = _import("rate_limit", AUTH_RATE_LIMIT_HMAC_KEY="short")
    assert result.returncode != 0
    assert "rate-limit HMAC key" in result.stderr


def test_production_requires_dedicated_rate_limit_key():
    result = _import("rate_limit", AUTH_RATE_LIMIT_HMAC_KEY=None)
    assert result.returncode != 0
    assert "AUTH_RATE_LIMIT_HMAC_KEY" in result.stderr


def test_production_requires_secret_key():
    result = _import("rate_limit", SECRET_KEY=None)
    assert result.returncode != 0
    assert "SECRET_KEY" in result.stderr


def test_production_rejects_identical_secret_and_hmac_keys_without_echoing_them():
    secret = "same-test-secret-value-with-more-than-thirty-two-bytes"
    result = _import(
        "rate_limit", SECRET_KEY=secret, AUTH_RATE_LIMIT_HMAC_KEY=secret
    )
    assert result.returncode != 0
    assert "must be different values" in result.stderr
    assert secret not in result.stderr


def test_production_accepts_independent_keys():
    result = _import("rate_limit")
    assert result.returncode == 0, result.stderr


def test_development_can_continue_to_use_secret_key_as_hmac_fallback():
    result = _import(
        "rate_limit",
        APP_ENV="development",
        AUTH_RATE_LIMIT_HMAC_KEY=None,
        TRUSTED_PROXY_CIDRS="",
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "origin",
    [
        "https://",
        "https:///missing-host",
        "https://bad host.example",
        "https://bad_host.example",
        "https://[2001:db8::1]stray",
        "https://2001:db8::1",
        "https://example.invalid:443:80",
        "https://example.invalid:99999",
        "https://example.invalid:",
        "https://user@example.invalid",
        "https://example.invalid/path",
        "https://example.invalid?query=1",
        "https://example.invalid#fragment",
        "*",
        "http://example.invalid",
        "https://999.1.1.1",
    ],
)
def test_production_rejects_malformed_or_non_https_origins(origin):
    result = _import("session_config", SESSION_ALLOWED_ORIGINS=origin)
    assert result.returncode != 0
    assert "SESSION_ALLOWED_ORIGINS" in result.stderr


@pytest.mark.parametrize(
    ("origin", "expected"),
    [
        ("https://Example.Invalid/", "https://example.invalid"),
        ("https://192.0.2.10", "https://192.0.2.10"),
        ("https://[2001:0db8::1]:443", "https://[2001:db8::1]"),
        ("https://example.invalid:8443", "https://example.invalid:8443"),
    ],
)
def test_production_accepts_and_normalizes_exact_https_origins(origin, expected):
    result = _import("session_config", SESSION_ALLOWED_ORIGINS=origin)
    assert result.returncode == 0, result.stderr
    assert expected in result.stdout


def test_production_runtime_database_url_requires_runtime_role():
    result = _import(
        "database",
        DATABASE_URL="postgresql+psycopg://quotivus_migrator@127.0.0.1/test",
    )
    assert result.returncode != 0
    assert "quotivus_runtime" in result.stderr
