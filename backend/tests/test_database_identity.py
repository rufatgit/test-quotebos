import pytest

from database_identity import validate_runtime_migration_urls


def _url(username, password, host="db.example", port="", database="quotivus"):
    port_part = f":{port}" if port else ""
    return (
        f"postgresql+psycopg://{username}:{password}@{host}{port_part}/"
        f"{database}"
    )


def test_matching_normalized_identity_allows_distinct_roles_and_credentials():
    validate_runtime_migration_urls(
        _url("quotivus_runtime", "runtime-secret", host="DB.EXAMPLE."),
        _url("quotivus_migrator", "migration-secret", port="5432"),
    )


def test_matching_identity_decodes_database_name():
    validate_runtime_migration_urls(
        _url("quotivus_runtime", "runtime-secret", database="quote%2Fprod"),
        _url("quotivus_migrator", "migration-secret", database="quote%2fprod"),
    )


def test_normalizes_postgresql_driver_and_default_port():
    validate_runtime_migration_urls(
        "postgresql://quotivus_runtime:runtime-secret@db.example/quotivus",
        "postgresql+psycopg://quotivus_migrator:migration-secret@DB.EXAMPLE:5432/quotivus",
    )


@pytest.mark.parametrize(
    ("runtime", "migration"),
    [
        (_url("quotivus_runtime", "r", host="runtime.example"), _url("quotivus_migrator", "m", host="migrate.example")),
        (_url("quotivus_runtime", "r", port="5433"), _url("quotivus_migrator", "m", port="5434")),
        (_url("quotivus_runtime", "r", database="runtime_db"), _url("quotivus_migrator", "m", database="migration_db")),
    ],
)
def test_mismatched_database_identity_is_rejected(runtime, migration):
    with pytest.raises(RuntimeError, match="same PostgreSQL database"):
        validate_runtime_migration_urls(runtime, migration)


@pytest.mark.parametrize(
    ("runtime", "migration", "message"),
    [
        (None, _url("quotivus_migrator", "m"), "API_DATABASE_URL"),
        (_url("quotivus_runtime", "r"), None, "MIGRATION_DATABASE_URL"),
        ("not-a-url-with-secret", _url("quotivus_migrator", "m"), "API_DATABASE_URL"),
        ("postgresql+psycopg:///missing-host", _url("quotivus_migrator", "m"), "API_DATABASE_URL"),
        ("postgresql+psycopg://db.example/", _url("quotivus_migrator", "m"), "API_DATABASE_URL"),
        (_url("quotivus_runtime", "r", port="70000"), _url("quotivus_migrator", "m"), "API_DATABASE_URL"),
    ],
)
def test_missing_or_malformed_urls_fail_without_echoing_credentials(
    runtime, migration, message
):
    with pytest.raises(RuntimeError, match=message) as error:
        validate_runtime_migration_urls(runtime, migration)
    assert "runtime-secret" not in str(error.value)
    assert "migration-secret" not in str(error.value)


def test_url_with_malformed_percent_escape_is_rejected():
    with pytest.raises(RuntimeError, match="API_DATABASE_URL"):
        validate_runtime_migration_urls(
            _url("quotivus_runtime", "r", database="bad%2"),
            _url("quotivus_migrator", "m", database="bad%2"),
        )
