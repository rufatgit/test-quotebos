"""Migration-path tests isolated to temporary SQLite databases."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL


BASELINE = "817b22eb2329"
HEAD = "head"
EXPECTED_BASE_TABLES = {"Author", "Collection", "Quote", "User", "quote_collection"}
EXPECTED_TABLES = EXPECTED_BASE_TABLES | {"auth_rate_limits", "auth_sessions"}
EXPECTED_COLUMNS = {
    "Author": {
        "id",
        "name",
        "image_url",
        "bio",
        "born",
        "died",
        "profession",
        "image_credit",
        "image_license",
        "image_source_url",
    },
    "Collection": {"id", "title", "description"},
    "Quote": {"id", "quote", "author_id"},
    "User": {"id", "email", "hashed_password", "role"},
    "quote_collection": {"quote_id", "collection_id"},
    "auth_rate_limits": {
        "scope",
        "key_hash",
        "window_started_at",
        "attempts",
        "blocked_until",
        "expires_at",
    },
    "auth_sessions": {
        "token_hash", "user_id", "created_at", "last_activity_at",
        "expires_at", "revoked_at", "csrf_token_hash",
    },
}
AUTHOR_COLUMNS = {
    "id",
    "name",
    "image_url",
    "bio",
    "born",
    "died",
    "profession",
    "image_credit",
    "image_license",
    "image_source_url",
}
USER_COLUMNS = {"id", "email", "hashed_password", "role"}


def _migration_config(monkeypatch, database_path: Path) -> Config:
    backend_dir = Path(__file__).resolve().parents[1]
    database_url = URL.create("sqlite", database=str(database_path)).render_as_string(
        hide_password=False
    )
    monkeypatch.setenv("DATABASE_URL", database_url)
    config = Config(str(backend_dir / "alembic.ini"))
    config.set_main_option("script_location", str(backend_dir / "alembic"))
    # ConfigParser treats percent escapes in Windows SQLite paths as
    # interpolation. Alembic resolves the doubled percent when reading it.
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


def _columns(engine, table_name):
    return {column["name"] for column in inspect(engine).get_columns(table_name)}


def _assert_current_schema(engine):
    inspector = inspect(engine)
    assert set(inspector.get_table_names()) == EXPECTED_TABLES | {"alembic_version"}
    for table_name, expected_columns in EXPECTED_COLUMNS.items():
        assert _columns(engine, table_name) == expected_columns

    author_columns = {
        column["name"]: column for column in inspector.get_columns("Author")
    }
    for name in ("image_credit", "image_license", "image_source_url"):
        assert author_columns[name]["nullable"] is True
        assert author_columns[name]["default"] is None

    role = next(
        column for column in inspector.get_columns("User") if column["name"] == "role"
    )
    assert role["nullable"] is False
    assert role["default"] == "'user'"


def test_fresh_database_upgrades_to_current_schema(tmp_path, monkeypatch):
    config = _migration_config(monkeypatch, tmp_path / "fresh.sqlite")

    command.upgrade(config, HEAD)

    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    try:
        _assert_current_schema(engine)
        with engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
        assert revision != BASELINE
    finally:
        engine.dispose()


def test_existing_baseline_database_stamps_and_upgrades_preserving_rows(
    tmp_path, monkeypatch
):
    config = _migration_config(monkeypatch, tmp_path / "existing.sqlite")
    command.upgrade(config, BASELINE)

    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    'INSERT INTO "Author" '
                    '(id, name, image_url, bio, born, died, profession) '
                    "VALUES (41, 'Ada Example', 'portrait.png', 'bio kept', "
                    "'1815', '1852', 'mathematician')"
                )
            )
            connection.execute(
                text('INSERT INTO "Quote" (id, quote, author_id) VALUES (51, :quote, 41)'),
                {"quote": "A representative quote"},
            )
            connection.execute(
                text(
                    'INSERT INTO "User" (id, email, hashed_password) '
                    "VALUES (61, 'user@example.invalid', 'test-hash')"
                )
            )
            # Remove only the temporary migration marker to simulate an existing
            # database whose schema predates Alembic history.
            connection.execute(text("DROP TABLE alembic_version"))
    finally:
        engine.dispose()

    command.stamp(config, BASELINE)
    command.upgrade(config, HEAD)

    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    try:
        _assert_current_schema(engine)
        with engine.connect() as connection:
            author = connection.execute(
                text(
                    'SELECT id, name, image_url, bio, born, died, profession, '
                    'image_credit, image_license, image_source_url '
                    'FROM "Author" WHERE id = 41'
                )
            ).one()
            quote = connection.execute(
                text('SELECT id, quote, author_id FROM "Quote" WHERE id = 51')
            ).one()
            user = connection.execute(
                text(
                    'SELECT id, email, hashed_password, role '
                    'FROM "User" WHERE id = 61'
                )
            ).one()

        assert author[:7] == (
            41,
            "Ada Example",
            "portrait.png",
            "bio kept",
            "1815",
            "1852",
            "mathematician",
        )
        assert author[7:] == (None, None, None)
        assert quote == (51, "A representative quote", 41)
        assert user == (61, "user@example.invalid", "test-hash", "user")
    finally:
        engine.dispose()


def test_child_downgrade_drops_only_added_columns_and_reupgrade_succeeds(
    tmp_path, monkeypatch
):
    config = _migration_config(monkeypatch, tmp_path / "downgrade.sqlite")
    command.upgrade(config, HEAD)
    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    'INSERT INTO "Author" '
                    '(id, name, image_credit, image_license, image_source_url) '
                    "VALUES (71, 'Grace Example', 'credit', 'license', 'source')"
                )
            )
            connection.execute(
                text(
                    'INSERT INTO "User" (id, email, hashed_password, role) '
                    "VALUES (81, 'admin@example.invalid', 'test-hash', 'admin')"
                )
            )
    finally:
        engine.dispose()

    command.downgrade(config, BASELINE)
    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    try:
        assert set(inspect(engine).get_table_names()) == EXPECTED_BASE_TABLES | {
            "alembic_version"
        }
        assert _columns(engine, "Author") == AUTHOR_COLUMNS - {
            "image_credit",
            "image_license",
            "image_source_url",
        }
        assert _columns(engine, "User") == USER_COLUMNS - {"role"}
        with engine.connect() as connection:
            assert connection.execute(
                text('SELECT name, profession FROM "Author" WHERE id = 71')
            ).one() == ("Grace Example", None)
            assert connection.execute(
                text('SELECT email, hashed_password FROM "User" WHERE id = 81')
            ).one() == ("admin@example.invalid", "test-hash")
    finally:
        engine.dispose()

    command.upgrade(config, HEAD)
    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    try:
        _assert_current_schema(engine)
        with engine.connect() as connection:
            assert connection.execute(
                text('SELECT role FROM "User" WHERE id = 81')
            ).scalar_one() == "user"
    finally:
        engine.dispose()
