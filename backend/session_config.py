"""Validated server-side session and browser-origin configuration."""

import os
import ipaddress
import re
from urllib.parse import urlsplit


def _positive_int(name: str, default: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a positive integer") from exc
    if value <= 0:
        raise RuntimeError(f"{name} must be a positive integer")
    return value


APP_ENV = os.getenv("APP_ENV", "production").strip().lower()
if APP_ENV not in {"development", "production"}:
    raise RuntimeError("APP_ENV must be development or production")

_secure_raw = os.getenv("SESSION_COOKIE_SECURE")
if APP_ENV == "production" and _secure_raw is None:
    raise RuntimeError("SESSION_COOKIE_SECURE must be explicitly set to true in production")
_secure_value = (_secure_raw or "false").strip().lower()
if _secure_value not in {"1", "true", "yes", "0", "false", "no"}:
    raise RuntimeError("SESSION_COOKIE_SECURE must be a boolean")
SESSION_COOKIE_SECURE = _secure_value in {"1", "true", "yes"}
if APP_ENV == "production" and not SESSION_COOKIE_SECURE:
    raise RuntimeError("SESSION_COOKIE_SECURE must be true in production")

_default_cookie_name = (
    "quotivus_session"
    if APP_ENV == "development" and not SESSION_COOKIE_SECURE
    else "__Host-quotivus_session"
)
_cookie_name_raw = os.getenv("SESSION_COOKIE_NAME")
if APP_ENV == "production" and _cookie_name_raw is None:
    raise RuntimeError("SESSION_COOKIE_NAME must be explicitly set in production")
SESSION_COOKIE_NAME = (_cookie_name_raw or _default_cookie_name).strip()
if not SESSION_COOKIE_NAME or ";" in SESSION_COOKIE_NAME or " " in SESSION_COOKIE_NAME:
    raise RuntimeError("SESSION_COOKIE_NAME is invalid")
if SESSION_COOKIE_SECURE and not SESSION_COOKIE_NAME.startswith("__Host-"):
    raise RuntimeError("Secure session cookies must use the __Host- prefix")
if APP_ENV == "production" and not SESSION_COOKIE_NAME.startswith("__Host-"):
    raise RuntimeError("Production session cookies must use the __Host- prefix")
if APP_ENV == "production" and SESSION_COOKIE_NAME != "__Host-quotivus_session":
    raise RuntimeError("Production SESSION_COOKIE_NAME must be __Host-quotivus_session")

SESSION_IDLE_TIMEOUT_SECONDS = _positive_int("SESSION_IDLE_TIMEOUT_SECONDS", 1800)
SESSION_ABSOLUTE_TIMEOUT_SECONDS = _positive_int("SESSION_ABSOLUTE_TIMEOUT_SECONDS", 43200)
if SESSION_IDLE_TIMEOUT_SECONDS > SESSION_ABSOLUTE_TIMEOUT_SECONDS:
    raise RuntimeError("Idle session timeout cannot exceed absolute session timeout")
SESSION_ACTIVITY_UPDATE_INTERVAL_SECONDS = _positive_int(
    "SESSION_ACTIVITY_UPDATE_INTERVAL_SECONDS", 60
)
SESSION_CLEANUP_PROBABILITY = float(os.getenv("SESSION_CLEANUP_PROBABILITY", "0.01"))
if not 0 <= SESSION_CLEANUP_PROBABILITY <= 1:
    raise RuntimeError("SESSION_CLEANUP_PROBABILITY must be between 0 and 1")
SESSION_CLEANUP_BATCH_SIZE = _positive_int("SESSION_CLEANUP_BATCH_SIZE", 500)
SESSION_REVOKED_RETENTION_SECONDS = _positive_int(
    "SESSION_REVOKED_RETENTION_SECONDS", 86400
)

def _normalize_origin(origin: str) -> str:
    """Validate one serialized origin and return its canonical origin form."""
    if not origin or any(ord(char) <= 32 or ord(char) == 127 for char in origin):
        raise RuntimeError("SESSION_ALLOWED_ORIGINS must contain only exact origins")
    if "\\" in origin or "?" in origin or "#" in origin:
        raise RuntimeError("SESSION_ALLOWED_ORIGINS must contain only exact origins")
    try:
        parsed = urlsplit(origin)
        hostname = parsed.hostname
        port = parsed.port
        valid_path = parsed.path in {"", "/"}
    except ValueError as exc:
        raise RuntimeError("SESSION_ALLOWED_ORIGINS must contain only exact origins") from exc

    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.netloc
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or not valid_path
        or parsed.query
        or parsed.fragment
        or "%" in parsed.netloc
    ):
        raise RuntimeError("SESSION_ALLOWED_ORIGINS must contain only exact origins")

    if ":" in hostname:
        try:
            normalized_host = f"[{ipaddress.IPv6Address(hostname).compressed}]"
        except ValueError as exc:
            raise RuntimeError("SESSION_ALLOWED_ORIGINS must contain only exact origins") from exc
    else:
        try:
            normalized_host = hostname.encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise RuntimeError("SESSION_ALLOWED_ORIGINS must contain only exact origins") from exc
        if normalized_host.endswith("."):
            normalized_host = normalized_host[:-1]
        if len(normalized_host) > 253 or any(
            not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in normalized_host.split(".")
        ):
            raise RuntimeError("SESSION_ALLOWED_ORIGINS must contain only exact origins")
        if re.fullmatch(r"[0-9.]+", normalized_host):
            try:
                normalized_host = str(ipaddress.IPv4Address(normalized_host))
            except ValueError as exc:
                raise RuntimeError("SESSION_ALLOWED_ORIGINS must contain only exact origins") from exc

    # Validate authority delimiters explicitly; urlsplit can expose a hostname
    # for malformed forms such as an IPv6 literal followed by stray text.
    authority = parsed.netloc
    if authority.startswith("["):
        closing_bracket = authority.find("]")
        if closing_bracket < 0:
            raise RuntimeError("SESSION_ALLOWED_ORIGINS must contain only exact origins")
        authority_suffix = authority[closing_bracket + 1 :]
        if authority_suffix and (
            not authority_suffix.startswith(":")
            or not authority_suffix[1:].isdigit()
            or port is None
        ):
            raise RuntimeError("SESSION_ALLOWED_ORIGINS must contain only exact origins")
    else:
        if authority.count(":") > 1:
            raise RuntimeError("SESSION_ALLOWED_ORIGINS must contain only exact origins")
        if ":" in authority:
            authority_port = authority.rsplit(":", 1)[1]
            if not authority_port.isdigit() or port is None:
                raise RuntimeError("SESSION_ALLOWED_ORIGINS must contain only exact origins")
    if port is not None and not authority.endswith(str(port)):
        raise RuntimeError("SESSION_ALLOWED_ORIGINS must contain only exact origins")

    scheme = parsed.scheme.lower()
    normalized = f"{scheme}://{normalized_host}"
    if port is not None and port != (443 if scheme == "https" else 80):
        normalized += f":{port}"
    return normalized


_raw_allowed_origins = tuple(
    origin.strip()
    for origin in os.getenv("SESSION_ALLOWED_ORIGINS", "").split(",")
    if origin.strip()
)
if any(origin == "*" for origin in _raw_allowed_origins):
    raise RuntimeError("SESSION_ALLOWED_ORIGINS cannot contain a wildcard")

SESSION_ALLOWED_ORIGINS = tuple(
    dict.fromkeys(
        _normalize_origin(origin) for origin in _raw_allowed_origins
    )
)
if APP_ENV == "production" and not SESSION_ALLOWED_ORIGINS:
    raise RuntimeError("SESSION_ALLOWED_ORIGINS must contain at least one exact origin in production")
for origin in SESSION_ALLOWED_ORIGINS:
    if APP_ENV == "production" and not origin.startswith("https://"):
        raise RuntimeError("Production SESSION_ALLOWED_ORIGINS must use HTTPS")
