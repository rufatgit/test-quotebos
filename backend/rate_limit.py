"""Shared PostgreSQL-backed authentication throttling."""

import hashlib
import hmac
import ipaddress
import math
import os
import random
import time

from fastapi import HTTPException, Request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session


def _positive_int(name: str, default: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a positive integer") from exc
    if value < 1:
        raise RuntimeError(f"{name} must be a positive integer")
    return value


LOGIN_IP_LIMIT = _positive_int("AUTH_LOGIN_IP_LIMIT", 30)
LOGIN_ACCOUNT_LIMIT = _positive_int("AUTH_LOGIN_ACCOUNT_LIMIT", 10)
SIGNUP_IP_LIMIT = _positive_int("AUTH_SIGNUP_IP_LIMIT", 5)
LOGIN_WINDOW_SECONDS = _positive_int("AUTH_LOGIN_WINDOW_SECONDS", 900)
SIGNUP_WINDOW_SECONDS = _positive_int("AUTH_SIGNUP_WINDOW_SECONDS", 3600)
BASE_DELAY_SECONDS = _positive_int("AUTH_RATE_LIMIT_BASE_DELAY_SECONDS", 1)
MAX_DELAY_SECONDS = _positive_int("AUTH_RATE_LIMIT_MAX_DELAY_SECONDS", 300)
CLEANUP_PROBABILITY = float(os.getenv("AUTH_RATE_LIMIT_CLEANUP_PROBABILITY", "0.01"))
if not 0 <= CLEANUP_PROBABILITY <= 1:
    raise RuntimeError("AUTH_RATE_LIMIT_CLEANUP_PROBABILITY must be between 0 and 1")

_production = os.getenv("APP_ENV", "production").strip().lower() == "production"
_secret_key = os.getenv("SECRET_KEY", "").strip()
if _production and len(_secret_key.encode("utf-8")) < 32:
    raise RuntimeError("Production SECRET_KEY must contain at least 32 bytes")
_configured_hash_key = (os.getenv("AUTH_RATE_LIMIT_HMAC_KEY") or "").strip()
if _production and not _configured_hash_key:
    raise RuntimeError("AUTH_RATE_LIMIT_HMAC_KEY must be configured in production")
_hash_key = _configured_hash_key or _secret_key
if not _hash_key:
    raise RuntimeError("SECRET_KEY or AUTH_RATE_LIMIT_HMAC_KEY must be configured")
_HASH_KEY = _hash_key.encode("utf-8")
if _production and len(_HASH_KEY) < 32:
    raise RuntimeError("Production rate-limit HMAC key must contain at least 32 bytes")
if _production and hmac.compare_digest(_secret_key, _configured_hash_key):
    raise RuntimeError("Production SECRET_KEY and AUTH_RATE_LIMIT_HMAC_KEY must be different values")
try:
    _TRUSTED_PROXIES = tuple(
        ipaddress.ip_network(value.strip(), strict=False)
        for value in os.getenv("TRUSTED_PROXY_CIDRS", "").split(",")
        if value.strip()
    )
except ValueError as exc:
    raise RuntimeError("TRUSTED_PROXY_CIDRS contains an invalid IP or CIDR") from exc
if _production and not _TRUSTED_PROXIES:
    raise RuntimeError("TRUSTED_PROXY_CIDRS must contain at least one trusted proxy CIDR in production")
if _production and any(network.prefixlen == 0 for network in _TRUSTED_PROXIES):
    raise RuntimeError("TRUSTED_PROXY_CIDRS cannot trust all IP addresses in production")


def normalize_account_identifier(identifier: str) -> str:
    return identifier.strip().casefold()


def _is_trusted_proxy(address: ipaddress._BaseAddress) -> bool:
    return any(address.version == network.version and address in network for network in _TRUSTED_PROXIES)


def client_ip(request: Request) -> str:
    """Use the socket peer unless it is an explicitly configured proxy."""
    peer_text = request.client.host if request.client else "unknown"
    try:
        peer = ipaddress.ip_address(peer_text)
    except ValueError:
        return peer_text
    if not _is_trusted_proxy(peer):
        return str(peer)

    forwarded = request.headers.get("x-forwarded-for", "")
    try:
        chain = [ipaddress.ip_address(item.strip()) for item in forwarded.split(",")]
    except ValueError:
        return str(peer)
    if not chain:
        return str(peer)

    # Walk from the trusted socket peer toward the original client. Ignore
    # trusted proxy hops, then use the first untrusted address.
    for candidate in reversed(chain):
        if _is_trusted_proxy(candidate):
            continue
        return str(candidate)
    return str(chain[0])


def _digest(scope: str, identifier: str) -> str:
    message = f"quotivus-auth-rate-limit\0{scope}\0{identifier}".encode("utf-8")
    return hmac.new(_HASH_KEY, message, hashlib.sha256).hexdigest()


_PG_UPSERT = text(
    "WITH tick AS (SELECT floor(extract(epoch FROM clock_timestamp()))::bigint AS now), "
    "upsert AS ("
    " INSERT INTO auth_rate_limits "
    " (scope,key_hash,window_started_at,attempts,blocked_until,expires_at) "
    " SELECT :scope,:key_hash,tick.now,1,NULL,tick.now+:window_seconds+:max_delay "
    " FROM tick "
    " ON CONFLICT (scope,key_hash) DO UPDATE SET "
    " window_started_at=CASE WHEN auth_rate_limits.window_started_at "
    " <= EXCLUDED.window_started_at-:window_seconds "
    " THEN EXCLUDED.window_started_at ELSE auth_rate_limits.window_started_at END, "
    " attempts=CASE WHEN auth_rate_limits.window_started_at "
    " <= EXCLUDED.window_started_at-:window_seconds THEN 1 "
    " WHEN auth_rate_limits.blocked_until > EXCLUDED.window_started_at "
    " THEN auth_rate_limits.attempts ELSE auth_rate_limits.attempts+1 END, "
    " blocked_until=CASE WHEN auth_rate_limits.window_started_at "
    " <= EXCLUDED.window_started_at-:window_seconds THEN NULL "
    " WHEN auth_rate_limits.blocked_until > EXCLUDED.window_started_at "
    " THEN auth_rate_limits.blocked_until "
    " WHEN (auth_rate_limits.attempts+1) > :attempt_limit THEN "
    " EXCLUDED.window_started_at + LEAST(:max_delay, "
    " :base_delay * power(2, LEAST(30,GREATEST(0,auth_rate_limits.attempts-:attempt_limit)))::bigint) "
    " ELSE NULL END, "
    " expires_at=EXCLUDED.expires_at "
    " RETURNING attempts,blocked_until"
    ") SELECT attempts,blocked_until FROM upsert"
)

_SQLITE_UPSERT = text(
    "INSERT INTO auth_rate_limits "
    " (scope,key_hash,window_started_at,attempts,blocked_until,expires_at) "
    " VALUES (:scope,:key_hash,CAST(strftime('%s','now') AS INTEGER),1,NULL,"
    " CAST(strftime('%s','now') AS INTEGER)+:window_seconds+:max_delay) "
    " ON CONFLICT(scope,key_hash) DO UPDATE SET "
    " window_started_at=CASE WHEN auth_rate_limits.window_started_at "
    " <= excluded.window_started_at-:window_seconds THEN excluded.window_started_at "
    " ELSE auth_rate_limits.window_started_at END, "
    " attempts=CASE WHEN auth_rate_limits.window_started_at "
    " <= excluded.window_started_at-:window_seconds THEN 1 "
    " WHEN auth_rate_limits.blocked_until > excluded.window_started_at "
    " THEN auth_rate_limits.attempts ELSE auth_rate_limits.attempts+1 END, "
    " blocked_until=CASE WHEN auth_rate_limits.window_started_at "
    " <= excluded.window_started_at-:window_seconds THEN NULL "
    " WHEN auth_rate_limits.blocked_until > excluded.window_started_at "
    " THEN auth_rate_limits.blocked_until "
    " WHEN auth_rate_limits.attempts+1 > :attempt_limit THEN "
    " excluded.window_started_at+min(:max_delay, :base_delay * "
    " (1 << min(30,max(0,auth_rate_limits.attempts-:attempt_limit)))) "
    " ELSE NULL END, expires_at=excluded.expires_at "
    " RETURNING attempts,blocked_until"
)


def cleanup_expired_records(db: Session, now: int | None = None) -> int:
    now = int(time.time()) if now is None else now
    if db.bind.dialect.name == "postgresql":
        result = db.execute(
            text(
                "WITH stale AS (SELECT scope,key_hash FROM auth_rate_limits "
                "WHERE expires_at < :now ORDER BY expires_at LIMIT 500) "
                "DELETE FROM auth_rate_limits AS limits USING stale "
                "WHERE limits.scope=stale.scope AND limits.key_hash=stale.key_hash"
            ),
            {"now": now},
        )
    else:
        result = db.execute(
            text(
                "DELETE FROM auth_rate_limits WHERE (scope,key_hash) IN "
                "(SELECT scope,key_hash FROM auth_rate_limits WHERE expires_at < :now "
                "ORDER BY expires_at LIMIT 500)"
            ),
            {"now": now},
        )
    return result.rowcount or 0


def _consume(db: Session, scope: str, identifier: str, limit: int, window: int) -> int:
    params = {
        "scope": scope,
        "key_hash": _digest(scope, identifier),
        "attempt_limit": limit,
        "window_seconds": window,
        "base_delay": BASE_DELAY_SECONDS,
        "max_delay": MAX_DELAY_SECONDS,
    }
    statement = _PG_UPSERT if db.bind.dialect.name == "postgresql" else _SQLITE_UPSERT
    row = db.execute(statement, params).mappings().one()
    blocked_until = row["blocked_until"]
    if blocked_until is None:
        return 0
    return max(0, math.ceil(int(blocked_until) - time.time()))


def _unavailable(db: Session) -> HTTPException:
    db.rollback()
    return HTTPException(
        status_code=503,
        detail="Authentication is temporarily unavailable. Please try again.",
        headers={"Retry-After": "5"},
    )


def enforce_login_limit(db: Session, request: Request, identifier: str) -> None:
    ip = client_ip(request)
    normalized = normalize_account_identifier(identifier)
    try:
        if random.random() < CLEANUP_PROBABILITY:
            cleanup_expired_records(db)
        ip_delay = _consume(db, "login_ip", ip, LOGIN_IP_LIMIT, LOGIN_WINDOW_SECONDS)
        if ip_delay:
            db.commit()
            raise HTTPException(
                status_code=429,
                detail="Too many authentication attempts. Please try again later.",
                headers={"Retry-After": str(max(1, ip_delay))},
            )
        account_delay = _consume(
            db,
            "login_account",
            normalized,
            LOGIN_ACCOUNT_LIMIT,
            LOGIN_WINDOW_SECONDS,
        )
        db.commit()
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise _unavailable(db) from exc
    delay = max(ip_delay, account_delay)
    if delay:
        raise HTTPException(
            status_code=429,
            detail="Too many authentication attempts. Please try again later.",
            headers={"Retry-After": str(max(1, delay))},
        )


def enforce_signup_limit(db: Session, request: Request) -> None:
    try:
        if random.random() < CLEANUP_PROBABILITY:
            cleanup_expired_records(db)
        delay = _consume(db, "signup_ip", client_ip(request), SIGNUP_IP_LIMIT, SIGNUP_WINDOW_SECONDS)
        db.commit()
    except SQLAlchemyError as exc:
        raise _unavailable(db) from exc
    if delay:
        raise HTTPException(
            status_code=429,
            detail="Too many signup attempts. Please try again later.",
            headers={"Retry-After": str(max(1, delay))},
        )
