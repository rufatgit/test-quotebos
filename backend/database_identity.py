"""Validate that API and Alembic URLs identify the same PostgreSQL database."""

import ipaddress
import re
from urllib.parse import unquote

from sqlalchemy.engine import URL, make_url


def _identity(value: str, setting_name: str) -> tuple[str, str, int, str, str | None]:
    if not value:
        raise RuntimeError(f"{setting_name} must be configured")
    try:
        url: URL = make_url(value)
        backend = url.get_backend_name()
        host = url.host
        port = url.port
        database = unquote(url.database or "", errors="strict")
        username = url.username
        if (
            backend != "postgresql"
            or not host
            or not database
            or re.search(r"%(?![0-9a-fA-F]{2})", url.database or "")
        ):
            raise ValueError
    except Exception as exc:
        # Never include the input URL: it may contain a password.
        raise RuntimeError(f"{setting_name} must be a valid PostgreSQL URL with host and database") from None

    try:
        try:
            normalized_host = ipaddress.ip_address(host).compressed
        except ValueError:
            normalized_host = host.encode("idna").decode("ascii").lower().rstrip(".")
            labels = normalized_host.split(".")
            if not normalized_host or len(normalized_host) > 253 or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in labels
            ):
                raise ValueError
        effective_port = 5432 if port is None else port
        if not 1 <= effective_port <= 65535:
            raise ValueError
    except (UnicodeError, ValueError):
        raise RuntimeError(f"{setting_name} contains an invalid PostgreSQL host or port") from None

    return backend, normalized_host, effective_port, database, username


def validate_runtime_migration_urls(runtime_value: str | None, migration_value: str | None) -> None:
    """Require separate expected roles and matching normalized database identity."""
    runtime = _identity(runtime_value or "", "API_DATABASE_URL")
    migration = _identity(migration_value or "", "MIGRATION_DATABASE_URL")
    if runtime[4] != "quotivus_runtime":
        raise RuntimeError("API_DATABASE_URL must connect as quotivus_runtime")
    if migration[4] != "quotivus_migrator":
        raise RuntimeError("MIGRATION_DATABASE_URL must connect as quotivus_migrator")
    if runtime[:4] != migration[:4]:
        raise RuntimeError("API_DATABASE_URL and MIGRATION_DATABASE_URL must identify the same PostgreSQL database")
