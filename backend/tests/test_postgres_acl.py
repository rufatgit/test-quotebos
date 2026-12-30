"""PostgreSQL 18 ACL integration tests.

Run only against a disposable PostgreSQL cluster by setting
QUOTIVUS_TEST_ADMIN_URL. The fixture creates and drops isolated test databases
and cluster roles; it refuses the local development database name.
"""

import os
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import DBAPIError

import models


RUNTIME_ROLE = "quotivus_runtime"
MIGRATION_ROLE = "quotivus_migrator"
MEMBERSHIP_ROLE = "quotivus_acl_test_membership_parent"
REVISION_A6 = "a6c4e91f2b73"
REVISION_HEAD = "b7f92de0a1c4"
# Credentials used only by the disposable PostgreSQL integration-test cluster.
TEST_ROLE_PASSWORD = "quotivus-test-role-password"
EXPECTED_TABLES = {
    "Author": {"SELECT", "INSERT", "UPDATE", "DELETE"},
    "Quote": {"SELECT", "INSERT", "UPDATE", "DELETE"},
    "Collection": {"SELECT", "INSERT", "DELETE"},
    "User": {"SELECT"},
    "quote_collection": {"SELECT", "INSERT", "DELETE"},
    "auth_rate_limits": {"SELECT", "INSERT", "UPDATE", "DELETE"},
    "auth_sessions": {"SELECT", "INSERT", "UPDATE", "DELETE"},
}
SEQUENCES = (
    "Author_id_seq",
    "Collection_id_seq",
    "Quote_id_seq",
    "User_id_seq",
)
EXTRA_TABLE_PRIVILEGES = {"TRUNCATE", "REFERENCES", "TRIGGER", "MAINTAIN"}


@pytest.fixture(scope="session")
def postgres_admin_url():
    value = os.environ.get("QUOTIVUS_TEST_ADMIN_URL")
    if not value:
        pytest.skip("set QUOTIVUS_TEST_ADMIN_URL to a disposable PostgreSQL 18 cluster")

    url = make_url(value)
    if url.host not in {"localhost", "127.0.0.1", "::1", "host.docker.internal"}:
        pytest.fail("integration tests may connect only to a local disposable PostgreSQL cluster")
    if url.database == "dbname" or url.username == "user":
        pytest.fail("integration tests require a dedicated disposable cluster/database")
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            version = connection.execute(
                text("SELECT current_setting('server_version_num')::integer")
            ).scalar_one()
            if version // 10000 != 18:
                pytest.fail("PostgreSQL ACL integration tests require PostgreSQL 18")
            if connection.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname=current_user")).scalar_one() is not True:
                pytest.fail("test administrator must be a superuser in the disposable cluster")
    finally:
        engine.dispose()
    return url


def _admin_engine(url):
    return create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")


def _drop_test_roles(admin_url):
    engine = _admin_engine(admin_url)
    try:
        with engine.connect() as connection:
            existing_roles = set(
                connection.execute(
                    text(
                        "SELECT rolname FROM pg_roles WHERE rolname IN "
                        "(:runtime_role, :migration_role, :membership_role)"
                    ),
                    {
                        "runtime_role": RUNTIME_ROLE,
                        "migration_role": MIGRATION_ROLE,
                        "membership_role": MEMBERSHIP_ROLE,
                    },
                ).scalars()
            )
            member_roles = sorted(existing_roles & {RUNTIME_ROLE, MIGRATION_ROLE})
            if MEMBERSHIP_ROLE in existing_roles and member_roles:
                connection.exec_driver_sql(
                    f"REVOKE {MEMBERSHIP_ROLE} FROM {', '.join(member_roles)}"
                )
            connection.exec_driver_sql(f"DROP ROLE IF EXISTS {RUNTIME_ROLE}")
            connection.exec_driver_sql(f"DROP ROLE IF EXISTS {MIGRATION_ROLE}")
            connection.exec_driver_sql(f"DROP ROLE IF EXISTS {MEMBERSHIP_ROLE}")
    finally:
        engine.dispose()


def _create_database(admin_url, *, with_runtime=True):
    _drop_test_roles(admin_url)
    name = "quotivus_acl_test_" + uuid.uuid4().hex[:16]
    engine = _admin_engine(admin_url)
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql(
                f"CREATE ROLE {MIGRATION_ROLE} LOGIN INHERIT NOSUPERUSER "
                f"NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS "
                f"PASSWORD '{TEST_ROLE_PASSWORD}'"
            )
            if with_runtime:
                connection.exec_driver_sql(
                    f"CREATE ROLE {RUNTIME_ROLE} LOGIN INHERIT NOSUPERUSER "
                    f"NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS "
                    f"PASSWORD '{TEST_ROLE_PASSWORD}'"
                )
            connection.exec_driver_sql(
                f'CREATE DATABASE "{name}" OWNER {MIGRATION_ROLE}'
            )
            connection.exec_driver_sql(
                f'REVOKE TEMPORARY ON DATABASE "{name}" FROM PUBLIC'
            )
            if with_runtime:
                connection.exec_driver_sql(
                    f'GRANT CONNECT ON DATABASE "{name}" TO {RUNTIME_ROLE}'
                )
    except Exception:
        _drop_test_roles(admin_url)
        raise
    finally:
        engine.dispose()
    return name


def _dispose_database(admin_url, name):
    engine = _admin_engine(admin_url)
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            connection.exec_driver_sql(f"DROP ROLE IF EXISTS {RUNTIME_ROLE}")
            connection.exec_driver_sql(f"DROP ROLE IF EXISTS {MIGRATION_ROLE}")
    finally:
        engine.dispose()


@pytest.fixture
def pg_database(postgres_admin_url):
    name = _create_database(postgres_admin_url)
    try:
        yield name
    finally:
        _dispose_database(postgres_admin_url, name)


@pytest.fixture
def pg_database_without_runtime(postgres_admin_url):
    name = _create_database(postgres_admin_url, with_runtime=False)
    try:
        yield name
    finally:
        _dispose_database(postgres_admin_url, name)


def _database_url(admin_url: URL, name: str, role: str) -> URL:
    return admin_url.set(
        database=name, username=role, password=TEST_ROLE_PASSWORD
    )


def _migration_config(monkeypatch, backend_dir: Path, database_url: URL) -> Config:
    rendered = database_url.render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", rendered)
    runtime_url = database_url.set(
        username=RUNTIME_ROLE, password=TEST_ROLE_PASSWORD
    )
    monkeypatch.setenv(
        "API_DATABASE_URL", runtime_url.render_as_string(hide_password=False)
    )
    config = Config(str(backend_dir / "alembic.ini"))
    config.set_main_option("script_location", str(backend_dir / "alembic"))
    config.set_main_option("prepend_sys_path", str(backend_dir))
    config.set_main_option("sqlalchemy.url", rendered)
    return config


def _admin_connection(postgres_admin_url, database):
    return create_engine(postgres_admin_url.set(database=database))


def _grant_membership(postgres_admin_url, database, member_role, *, inherit, set_role):
    engine = _admin_connection(postgres_admin_url, database)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                f"CREATE ROLE {MEMBERSHIP_ROLE} NOLOGIN INHERIT "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
            )
            connection.exec_driver_sql(
                f"GRANT {MEMBERSHIP_ROLE} TO {member_role} "
                f"WITH INHERIT {'TRUE' if inherit else 'FALSE'}, "
                f"SET {'TRUE' if set_role else 'FALSE'}"
            )
    finally:
        engine.dispose()


def _assert_no_migration_objects(postgres_admin_url, database):
    engine = _admin_connection(postgres_admin_url, database)
    try:
        with engine.connect() as connection:
            relations = connection.execute(
                text(
                    "SELECT relname FROM pg_class c JOIN pg_namespace n "
                    "ON n.oid=c.relnamespace WHERE n.nspname='public' "
                    "AND c.relkind IN ('r','p','S')"
                )
            ).scalars().all()
            assert relations == []
            assert connection.execute(
                text(
                    "SELECT to_regclass('public.alembic_version') IS NOT NULL"
                )
            ).scalar_one() is False
    finally:
        engine.dispose()


def _has_table_privilege(connection, table, privilege):
    qualified_name = f'public."{table}"'
    return connection.execute(
        text("SELECT has_table_privilege(:role,:relation,:privilege)"),
        {"role": RUNTIME_ROLE, "relation": qualified_name, "privilege": privilege},
    ).scalar_one()


def _assert_runtime_table_policy(connection):
    all_checked = {"SELECT", "INSERT", "UPDATE", "DELETE"} | EXTRA_TABLE_PRIVILEGES
    for table, expected in EXPECTED_TABLES.items():
        actual = {
            privilege
            for privilege in all_checked
            if _has_table_privilege(connection, table, privilege)
        }
        assert actual == expected, (table, actual, expected)

    for privilege in all_checked:
        assert not _has_table_privilege(connection, "alembic_version", privilege)
    assert connection.execute(
        text(
            "SELECT has_column_privilege(:role,'public.\"User\"',"
            "'hashed_password','UPDATE')"
        ),
        {"role": RUNTIME_ROLE},
    ).scalar_one()
    assert connection.execute(
        text(
            "SELECT has_column_privilege(:role,'public.\"User\"',"
            "'email','INSERT')"
        ),
        {"role": RUNTIME_ROLE},
    ).scalar_one()
    assert connection.execute(
        text(
            "SELECT has_column_privilege(:role,'public.\"User\"',"
            "'hashed_password','INSERT')"
        ),
        {"role": RUNTIME_ROLE},
    ).scalar_one()
    assert not connection.execute(
        text(
            "SELECT has_column_privilege(:role,'public.\"User\"','role','UPDATE')"
        ),
        {"role": RUNTIME_ROLE},
    ).scalar_one()
    assert not connection.execute(
        text(
            "SELECT has_column_privilege(:role,'public.\"User\"','role','INSERT')"
        ),
        {"role": RUNTIME_ROLE},
    ).scalar_one()


def test_missing_runtime_role_fails_before_migrations_and_leaves_no_schema(
    postgres_admin_url, pg_database_without_runtime, monkeypatch
):
    backend_dir = Path(__file__).resolve().parents[1]
    config = _migration_config(
        monkeypatch,
        backend_dir,
        _database_url(postgres_admin_url, pg_database_without_runtime, MIGRATION_ROLE),
    )

    with pytest.raises(RuntimeError, match="requires roles: quotivus_runtime"):
        command.upgrade(config, "head")

    engine = _admin_connection(postgres_admin_url, pg_database_without_runtime)
    try:
        with engine.connect() as connection:
            names = set(
                connection.execute(
                    text(
                        "SELECT relname FROM pg_class c JOIN pg_namespace n "
                        "ON n.oid=c.relnamespace WHERE n.nspname='public' "
                        "AND c.relkind IN ('r','p')"
                    )
                ).scalars()
            )
        assert names == set()
    finally:
        engine.dispose()


def test_migration_role_without_memberships_can_upgrade(
    postgres_admin_url, pg_database, monkeypatch
):
    backend_dir = Path(__file__).resolve().parents[1]
    config = _migration_config(
        monkeypatch,
        backend_dir,
        _database_url(postgres_admin_url, pg_database, MIGRATION_ROLE),
    )

    command.upgrade(config, "head")

    engine = _admin_connection(postgres_admin_url, pg_database)
    try:
        with engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
        assert revision == "b7f92de0a1c4"
    finally:
        engine.dispose()


def _create_a6_schema_with_rows(config, migrator_url):
    command.upgrade(config, REVISION_A6)
    engine = create_engine(migrator_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    'INSERT INTO "Author" (id, name, image_credit) '
                    "VALUES (101, 'Adoption Author', 'kept')"
                )
            )
            connection.execute(
                text(
                    'INSERT INTO "Quote" (id, quote, author_id) '
                    "VALUES (201, 'kept quote', 101)"
                )
            )
            connection.execute(
                text(
                    'INSERT INTO "Collection" (id, title) '
                    "VALUES (301, 'Adoption Collection')"
                )
            )
            connection.execute(
                text(
                    'INSERT INTO "User" (id, email, hashed_password, role) '
                    "VALUES (401, 'adoption@example.invalid', 'kept-hash', 'admin')"
                )
            )
            connection.execute(
                text(
                    'INSERT INTO quote_collection (quote_id, collection_id) '
                    "VALUES (201, 301)"
                )
            )
    finally:
        engine.dispose()


def _existing_table_counts(connection):
    return {
        table: connection.execute(text(f'SELECT count(*) FROM "{table}"')).scalar_one()
        for table in ("Author", "Quote", "User", "Collection", "quote_collection")
    }


def test_existing_a6_schema_can_be_stamped_before_auth_tables_exist(
    postgres_admin_url, pg_database, monkeypatch
):
    backend_dir = Path(__file__).resolve().parents[1]
    migrator_url = _database_url(postgres_admin_url, pg_database, MIGRATION_ROLE)
    config = _migration_config(monkeypatch, backend_dir, migrator_url)
    _create_a6_schema_with_rows(config, migrator_url)

    engine = _admin_connection(postgres_admin_url, pg_database)
    try:
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT to_regclass('public.auth_rate_limits') IS NULL")
            ).scalar_one()
            assert connection.execute(
                text("SELECT to_regclass('public.auth_sessions') IS NULL")
            ).scalar_one()
            assert all(
                not _has_table_privilege(connection, table, privilege)
                for table in ("Author", "Quote", "User", "Collection", "quote_collection")
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE")
            )
            expected_counts = _existing_table_counts(connection)
        assert expected_counts == {
            "Author": 1,
            "Quote": 1,
            "User": 1,
            "Collection": 1,
            "quote_collection": 1,
        }
    finally:
        engine.dispose()

    # Simulate the inspected production schema: application objects are at a6,
    # but the Alembic bookkeeping table has not been created yet.
    migration_engine = create_engine(migrator_url)
    try:
        with migration_engine.begin() as connection:
            connection.execute(text("DROP TABLE alembic_version"))
    finally:
        migration_engine.dispose()

    command.stamp(config, REVISION_A6)

    engine = _admin_connection(postgres_admin_url, pg_database)
    try:
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one() == REVISION_A6
            assert connection.execute(
                text("SELECT to_regclass('public.auth_rate_limits') IS NULL")
            ).scalar_one()
            assert connection.execute(
                text("SELECT to_regclass('public.auth_sessions') IS NULL")
            ).scalar_one()
            assert _existing_table_counts(connection) == expected_counts
            assert all(
                not _has_table_privilege(connection, table, privilege)
                for table in ("Author", "Quote", "User", "Collection", "quote_collection")
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE")
            )
    finally:
        engine.dispose()


def test_a6_adoption_rejects_existing_relations_not_owned_by_migrator(
    postgres_admin_url, pg_database, monkeypatch
):
    backend_dir = Path(__file__).resolve().parents[1]
    migrator_url = _database_url(postgres_admin_url, pg_database, MIGRATION_ROLE)
    config = _migration_config(monkeypatch, backend_dir, migrator_url)
    command.upgrade(config, REVISION_A6)

    migration_engine = create_engine(migrator_url)
    try:
        with migration_engine.begin() as connection:
            connection.execute(text("DROP TABLE alembic_version"))
    finally:
        migration_engine.dispose()

    admin_engine = _admin_connection(postgres_admin_url, pg_database)
    try:
        with admin_engine.begin() as connection:
            admin_role = connection.execute(
                text("SELECT quote_ident(current_user)")
            ).scalar_one()
            connection.exec_driver_sql(
                f'ALTER TABLE public."Author" OWNER TO {admin_role}'
            )
    finally:
        admin_engine.dispose()

    with pytest.raises(RuntimeError, match="Migration role must own ACL-managed relations"):
        command.stamp(config, REVISION_A6)

    admin_engine = _admin_connection(postgres_admin_url, pg_database)
    try:
        with admin_engine.connect() as connection:
            assert connection.execute(
                text("SELECT to_regclass('public.alembic_version') IS NULL")
            ).scalar_one()
    finally:
        admin_engine.dispose()


def test_upgrade_from_a6_creates_auth_tables_then_syncs_complete_acl(
    postgres_admin_url, pg_database, monkeypatch
):
    backend_dir = Path(__file__).resolve().parents[1]
    migrator_url = _database_url(postgres_admin_url, pg_database, MIGRATION_ROLE)
    config = _migration_config(monkeypatch, backend_dir, migrator_url)
    _create_a6_schema_with_rows(config, migrator_url)

    engine = _admin_connection(postgres_admin_url, pg_database)
    try:
        with engine.connect() as connection:
            before_counts = _existing_table_counts(connection)
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one() == REVISION_A6
    finally:
        engine.dispose()

    command.upgrade(config, "head")

    engine = _admin_connection(postgres_admin_url, pg_database)
    try:
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one() == REVISION_HEAD
            assert _existing_table_counts(connection) == before_counts
            _assert_runtime_table_policy(connection)

            tables = set(
                inspect(connection).get_table_names(schema="public")
            )
            assert {"auth_rate_limits", "auth_sessions"} <= tables
            indexes = {
                row["name"] for row in inspect(connection).get_indexes("auth_rate_limits")
            }
            assert indexes == {"ix_auth_rate_limits_expires_at"}
            indexes = {
                row["name"] for row in inspect(connection).get_indexes("auth_sessions")
            }
            assert indexes == {
                "ix_auth_sessions_user_id",
                "ix_auth_sessions_expires_at",
                "ix_auth_sessions_activity",
                "ix_auth_sessions_active_user",
            }
            foreign_keys = inspect(connection).get_foreign_keys("auth_sessions")
            assert len(foreign_keys) == 1
            assert foreign_keys[0]["referred_table"] == "User"
            assert foreign_keys[0]["options"]["ondelete"] == "CASCADE"
            owners = connection.execute(
                text(
                    "SELECT c.relname, pg_get_userbyid(c.relowner) "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                    "WHERE n.nspname='public' AND c.relkind IN ('r','S')"
                )
            ).all()
            assert owners
            assert all(owner == MIGRATION_ROLE for _, owner in owners)
    finally:
        engine.dispose()


def test_final_acl_sync_fails_if_required_tables_are_missing(
    postgres_admin_url, pg_database, monkeypatch
):
    backend_dir = Path(__file__).resolve().parents[1]
    migrator_url = _database_url(postgres_admin_url, pg_database, MIGRATION_ROLE)
    config = _migration_config(monkeypatch, backend_dir, migrator_url)

    with pytest.raises(RuntimeError, match="missing tables:.*auth_rate_limits.*auth_sessions"):
        command.stamp(config, "head")

    _assert_no_migration_objects(postgres_admin_url, pg_database)


@pytest.mark.parametrize(
    ("member_role", "inherit", "set_role"),
    [
        pytest.param(MIGRATION_ROLE, True, False, id="migration-inherits"),
        pytest.param(MIGRATION_ROLE, False, True, id="migration-can-set-role"),
        pytest.param(RUNTIME_ROLE, True, False, id="runtime-inherits"),
    ],
)
def test_role_membership_fails_before_migrations_and_leaves_no_objects(
    postgres_admin_url,
    pg_database,
    monkeypatch,
    member_role,
    inherit,
    set_role,
):
    _grant_membership(
        postgres_admin_url,
        pg_database,
        member_role,
        inherit=inherit,
        set_role=set_role,
    )
    backend_dir = Path(__file__).resolve().parents[1]
    config = _migration_config(
        monkeypatch,
        backend_dir,
        _database_url(postgres_admin_url, pg_database, MIGRATION_ROLE),
    )

    with pytest.raises(
        RuntimeError,
        match=f"{member_role}.*must not inherit or assume other roles",
    ):
        command.upgrade(config, "head")

    _assert_no_migration_objects(postgres_admin_url, pg_database)


@pytest.mark.parametrize("unknown_kind", ["table", "sequence"])
def test_unlisted_relation_fails_acl_sync_and_rolls_back_migration(
    postgres_admin_url, pg_database, monkeypatch, unknown_kind
):
    backend_dir = Path(__file__).resolve().parents[1]
    migrator_url = _database_url(postgres_admin_url, pg_database, MIGRATION_ROLE)
    engine = create_engine(migrator_url)
    try:
        with engine.begin() as connection:
            if unknown_kind == "table":
                connection.exec_driver_sql(
                    'CREATE TABLE public."unlisted_acl_probe" (id integer)'
                )
            else:
                connection.exec_driver_sql(
                    'CREATE SEQUENCE public."unlisted_acl_probe_seq"'
                )
    finally:
        engine.dispose()

    config = _migration_config(monkeypatch, backend_dir, migrator_url)
    with pytest.raises(RuntimeError, match="unlisted"):
        command.upgrade(config, "head")

    admin_engine = _admin_connection(postgres_admin_url, pg_database)
    try:
        with admin_engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT relname FROM pg_class c JOIN pg_namespace n "
                    "ON n.oid=c.relnamespace WHERE n.nspname='public' "
                    "AND c.relkind IN ('r','p') ORDER BY relname"
                )
            ).scalars().all()
            sequences = connection.execute(
                text(
                    "SELECT relname FROM pg_class c JOIN pg_namespace n "
                    "ON n.oid=c.relnamespace WHERE n.nspname='public' "
                    "AND c.relkind='S' ORDER BY relname"
                )
            ).scalars().all()
        assert "Author" not in rows
        assert "alembic_version" not in rows
        if unknown_kind == "table":
            assert rows == ["unlisted_acl_probe"]
        else:
            assert "unlisted_acl_probe_seq" in sequences
    finally:
        admin_engine.dispose()


def test_acl_allowlist_defaults_and_existing_rows_survive_rerun(
    postgres_admin_url, pg_database, monkeypatch
):
    backend_dir = Path(__file__).resolve().parents[1]
    migrator_url = _database_url(postgres_admin_url, pg_database, MIGRATION_ROLE)
    runtime_url = _database_url(postgres_admin_url, pg_database, RUNTIME_ROLE)
    config = _migration_config(monkeypatch, backend_dir, migrator_url)
    command.upgrade(config, "head")

    engine = _admin_connection(postgres_admin_url, pg_database)
    try:
        with engine.begin() as connection:
            _assert_runtime_table_policy(connection)
            for sequence in SEQUENCES:
                qualified = f'public."{sequence}"'
                assert connection.execute(
                    text("SELECT has_sequence_privilege(:role,:seq,'USAGE')"),
                    {"role": RUNTIME_ROLE, "seq": qualified},
                ).scalar_one()
                assert connection.execute(
                    text("SELECT has_sequence_privilege(:role,:seq,'SELECT')"),
                    {"role": RUNTIME_ROLE, "seq": qualified},
                ).scalar_one()
                assert not connection.execute(
                    text("SELECT has_sequence_privilege(:role,:seq,'UPDATE')"),
                    {"role": RUNTIME_ROLE, "seq": qualified},
                ).scalar_one()

            assert not connection.execute(
                text("SELECT has_schema_privilege(:role,'public','CREATE')"),
                {"role": RUNTIME_ROLE},
            ).scalar_one()
            assert not connection.execute(
                text("SELECT has_database_privilege(:role,current_database(),'TEMP')"),
                {"role": RUNTIME_ROLE},
            ).scalar_one()

            default_grants = connection.execute(
                text(
                    "SELECT count(*) FROM pg_default_acl d "
                    "JOIN pg_roles creator ON creator.oid=d.defaclrole "
                    "CROSS JOIN LATERAL aclexplode(d.defaclacl) x "
                    "WHERE creator.rolname=:creator AND x.grantee="
                    "(SELECT oid FROM pg_roles WHERE rolname=:runtime)"
                ),
                {"creator": MIGRATION_ROLE, "runtime": RUNTIME_ROLE},
            ).scalar_one()
            assert default_grants == 0
            assert connection.execute(
                text(
                    "SELECT count(*) FROM pg_default_acl d "
                    "JOIN pg_roles creator ON creator.oid=d.defaclrole "
                    "CROSS JOIN LATERAL aclexplode(d.defaclacl) x "
                    "WHERE creator.rolname=:creator AND x.grantee=0 "
                    "AND x.privilege_type IN ('SELECT','INSERT','UPDATE','DELETE','USAGE')"
                ),
                {"creator": MIGRATION_ROLE},
            ).scalar_one() == 0

            connection.exec_driver_sql(
                'CREATE TABLE public."future_acl_probe" (id integer)'
            )
            connection.exec_driver_sql(
                'CREATE SEQUENCE public."future_acl_probe_seq"'
            )
            assert not _has_table_privilege(connection, "future_acl_probe", "SELECT")
            assert not connection.execute(
                text(
                    "SELECT has_sequence_privilege(:role,:seq,'USAGE')"
                ),
                {"role": RUNTIME_ROLE, "seq": 'public."future_acl_probe_seq"'},
            ).scalar_one()
            connection.exec_driver_sql('DROP TABLE public."future_acl_probe"')
            connection.exec_driver_sql('DROP SEQUENCE public."future_acl_probe_seq"')

            connection.execute(
                text('INSERT INTO public."Author" (id,name) VALUES (:id,:name)'),
                {"id": 941037, "name": "ACL preservation probe"},
            )
    finally:
        engine.dispose()

    # A no-op migration run must reapply the exact allowlist without losing rows.
    command.upgrade(config, "head")
    command.check(config)

    runtime_engine = create_engine(runtime_url)
    try:
        with runtime_engine.connect() as connection:
            assert connection.execute(
                text('SELECT name FROM public."Author" WHERE id=941037')
            ).scalar_one() == "ACL preservation probe"
            _assert_runtime_table_policy(connection)
    finally:
        runtime_engine.dispose()


def test_runtime_cannot_create_schema_or_temporary_objects(
    postgres_admin_url, pg_database, monkeypatch
):
    backend_dir = Path(__file__).resolve().parents[1]
    config = _migration_config(
        monkeypatch,
        backend_dir,
        _database_url(postgres_admin_url, pg_database, MIGRATION_ROLE),
    )
    command.upgrade(config, "head")
    runtime_engine = create_engine(
        _database_url(postgres_admin_url, pg_database, RUNTIME_ROLE)
    )
    try:
        with runtime_engine.connect() as connection:
            assert not connection.execute(
                text("SELECT has_schema_privilege(current_user,'public','CREATE')")
            ).scalar_one()
            assert not connection.execute(
                text("SELECT has_database_privilege(current_user,current_database(),'TEMP')")
            ).scalar_one()
            with pytest.raises(DBAPIError, match="permission denied"):
                connection.exec_driver_sql("CREATE TEMP TABLE runtime_temp_probe(id integer)")
    finally:
        runtime_engine.dispose()


def test_postgres_rate_limits_are_atomic_shared_and_cleanable(
    postgres_admin_url, pg_database, monkeypatch
):
    """Use two independent API-like pools against the disposable PG 18 DB."""
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy.orm import sessionmaker

    import rate_limit

    backend_dir = Path(__file__).resolve().parents[1]
    runtime_url = _database_url(postgres_admin_url, pg_database, RUNTIME_ROLE)
    config = _migration_config(
        monkeypatch,
        backend_dir,
        _database_url(postgres_admin_url, pg_database, MIGRATION_ROLE),
    )
    command.upgrade(config, "head")

    first_engine = create_engine(runtime_url, pool_size=10, max_overflow=10)
    second_engine = create_engine(runtime_url, pool_size=10, max_overflow=10)
    first_sessions = sessionmaker(bind=first_engine)
    second_sessions = sessionmaker(bind=second_engine)
    # Keep the cooldown live for the duration of a contended test run. The
    # production behavior correctly returns zero once blocked_until has passed;
    # a one-second test cooldown made the exact blocked-count assertion depend
    # on database and scheduler load.
    monkeypatch.setattr(rate_limit, "BASE_DELAY_SECONDS", 60)
    monkeypatch.setattr(rate_limit, "MAX_DELAY_SECONDS", 60)

    def consume(index):
        factory = first_sessions if index % 2 == 0 else second_sessions
        with factory() as db:
            delay = rate_limit._consume(
                db,
                "login_ip",
                "concurrent-shared-ip",
                limit=8,
                window=900,
            )
            db.commit()
            return delay

    try:
        with ThreadPoolExecutor(max_workers=16) as pool:
            delays = list(pool.map(consume, range(32)))
        assert sum(delay == 0 for delay in delays) == 8
        assert sum(delay > 0 for delay in delays) == 24

        with first_sessions() as db:
            row = db.execute(
                text(
                    "SELECT attempts,blocked_until FROM auth_rate_limits "
                    "WHERE scope='login_ip' AND key_hash=:key_hash"
                ),
                {"key_hash": rate_limit._digest("login_ip", "concurrent-shared-ip")},
            ).one()
            assert row.attempts == 9
            assert row.blocked_until is not None

            # Progressive cooldown advances after the first cooldown expires.
            monkeypatch.setattr(rate_limit, "BASE_DELAY_SECONDS", 1)
            monkeypatch.setattr(rate_limit, "MAX_DELAY_SECONDS", 16)
            assert rate_limit._consume(
                db, "login_account", "progressive-account", limit=1, window=900
            ) == 0
            assert rate_limit._consume(
                db, "login_account", "progressive-account", limit=1, window=900
            ) == 1
            db.execute(
                text(
                    "UPDATE auth_rate_limits SET blocked_until=:past "
                    "WHERE scope='login_account' AND key_hash=:key_hash"
                ),
                {
                    "past": int(__import__("time").time()) - 1,
                    "key_hash": rate_limit._digest(
                        "login_account", "progressive-account"
                    ),
                },
            )
            assert rate_limit._consume(
                db, "login_account", "progressive-account", limit=1, window=900
            ) == 2

            expired = models.AuthRateLimit(
                scope="signup_ip",
                key_hash=rate_limit._digest("signup_ip", "expired-record"),
                window_started_at=1,
                attempts=1,
                blocked_until=None,
                expires_at=1,
            )
            db.add(expired)
            db.commit()
            assert rate_limit.cleanup_expired_records(db, now=2) == 1
            db.commit()
    finally:
        first_engine.dispose()
        second_engine.dispose()


def test_postgres_recovery_entrypoint_preserves_auth_and_post_release_schema(
    postgres_admin_url, pg_database, monkeypatch
):
    from datetime import timedelta

    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker

    import auth
    import database
    import rate_limit
    import session_config
    from recovery import app

    backend_dir = Path(__file__).resolve().parents[1]
    runtime_url = _database_url(postgres_admin_url, pg_database, RUNTIME_ROLE)
    config = _migration_config(
        monkeypatch,
        backend_dir,
        _database_url(postgres_admin_url, pg_database, MIGRATION_ROLE),
    )
    command.upgrade(config, "head")
    runtime_engine = create_engine(runtime_url)
    RuntimeSession = sessionmaker(bind=runtime_engine, autoflush=False, autocommit=False)

    def override_get_db():
        db = RuntimeSession()
        try:
            yield db
        finally:
            db.close()

    original_overrides = app.dependency_overrides.copy()
    app.dependency_overrides[database.get_db] = override_get_db
    try:
        with TestClient(app, headers={"Origin": "http://localhost:5173"}) as client:
            with RuntimeSession() as db:
                assert db.execute(text("SELECT current_user")).scalar_one() == RUNTIME_ROLE
                with pytest.raises(DBAPIError, match="permission denied"):
                    db.execute(
                        text(
                            'INSERT INTO "User" (email,hashed_password,role) '
                            "VALUES ('forbidden-admin@example.com','test-hash','admin')"
                        )
                    )
                    db.commit()
                db.rollback()

            import bcrypt

            legacy_password = "legacy-session-password"
            legacy_hash = bcrypt.hashpw(
                legacy_password.encode(), bcrypt.gensalt(rounds=4)
            ).decode()
            argon_password = "existing-argon-account-password"
            preexisting_session_token, preexisting_csrf = auth.new_session_tokens()
            with RuntimeSession() as db:
                legacy_user = models.User(
                    email="legacy-session@example.com",
                    hashed_password=legacy_hash,
                )
                # The runtime role cannot INSERT the role column directly (column
                # ACL restricts it to email and hashed_password). Insert the argon
                # user without a role here, then set it to admin via the admin
                # engine below, which mirrors the pattern used later in this test.
                argon_user = models.User(
                    email="argon-session@example.com",
                    hashed_password=auth.hash_password(argon_password),
                )
                author = models.Author(
                    name="Recovery metadata probe",
                    image_credit="Existing credit",
                    image_license="Existing license",
                    image_source_url="https://example.invalid/recovery-image",
                )
                epoch_now = int(__import__("time").time())
                limit_hash = rate_limit._digest(
                    "login_account", "preserved-recovery-probe"
                )
                db.add_all(
                    [
                        legacy_user,
                        argon_user,
                        author,
                        models.AuthRateLimit(
                            scope="login_account",
                            key_hash=limit_hash,
                            window_started_at=epoch_now,
                            attempts=7,
                            blocked_until=None,
                            expires_at=epoch_now + 3600,
                        ),
                    ]
                )
                db.flush()
                argon_user_id = argon_user.id
                session_now = auth.utc_now()
                db.add(
                    models.AuthSession(
                        token_hash=auth.token_hash(preexisting_session_token),
                        user_id=argon_user_id,
                        created_at=session_now,
                        last_activity_at=session_now,
                        expires_at=session_now
                        + timedelta(
                            seconds=session_config.SESSION_ABSOLUTE_TIMEOUT_SECONDS
                        ),
                        revoked_at=None,
                        csrf_token_hash=auth.token_hash(preexisting_csrf),
                    )
                )
                db.commit()

            # Promote argon user to admin via the admin engine; the runtime role
            # has no UPDATE permission on the role column.
            setup_admin_engine = _admin_connection(postgres_admin_url, pg_database)
            try:
                with setup_admin_engine.begin() as connection:
                    connection.execute(
                        text('UPDATE "User" SET role=:role WHERE id=:uid'),
                        {"role": "admin", "uid": argon_user_id},
                    )
            finally:
                setup_admin_engine.dispose()

            # This opaque session predates the simulated switch to the recovery
            # application entrypoint and must remain valid in the same schema.
            with TestClient(
                app, headers={"Origin": "http://localhost:5173"}
            ) as prior_session_client:
                prior_session_client.cookies.set(
                    session_config.SESSION_COOKIE_NAME, preexisting_session_token
                )
                prior_me = prior_session_client.get("/users/me")
                assert prior_me.status_code == 200
                assert prior_me.json()["email"] == "argon-session@example.com"
                prior_csrf = prior_session_client.get("/users/csrf").json()[
                    "csrf_token"
                ]
                assert prior_session_client.post("/users/logout").status_code == 403
                assert prior_session_client.post(
                    "/users/logout", headers={"X-CSRF-Token": prior_csrf}
                ).status_code == 204

            legacy_login = client.post(
                "/users/login",
                data={
                    "username": "legacy-session@example.com",
                    "password": legacy_password,
                },
            )
            assert legacy_login.status_code == 200
            with RuntimeSession() as db:
                upgraded_hash = db.query(models.User).filter_by(
                    email="legacy-session@example.com"
                ).one().hashed_password
                assert upgraded_hash.startswith("$argon2id$")

            with TestClient(
                app, headers={"Origin": "http://localhost:5173"}
            ) as argon_client:
                argon_login = argon_client.post(
                    "/users/login",
                    data={
                        "username": "argon-session@example.com",
                        "password": argon_password,
                    },
                )
                assert argon_login.status_code == 200
                assert argon_login.json()["role"] == "admin"
                assert "access_token" not in argon_login.json()
                assert argon_client.get("/users/me").status_code == 200

            signup = client.post(
                "/users/signup",
                json={
                    "email": "isolated-auth@example.com",
                    "password": "isolated-test-password-2026",
                },
            )
            assert signup.status_code == 202
            with RuntimeSession() as db:
                assert db.query(models.User).filter_by(
                    email="isolated-auth@example.com"
                ).one().hashed_password.startswith("$argon2id$")
            login = client.post(
                "/users/login",
                data={
                    "username": "isolated-auth@example.com",
                    "password": "isolated-test-password-2026",
                },
            )
            assert login.status_code == 200
            assert "access_token" not in login.json()
            assert client.cookies.get("quotivus_session")
            me = client.get("/users/me")
            assert me.status_code == 200
            assert me.json()["email"] == "isolated-auth@example.com"
            csrf = client.get("/users/csrf").json()["csrf_token"]
            denied = client.post(
                "/authors/",
                json={"name": "Isolated Auth Test"},
                headers={"X-CSRF-Token": csrf},
            )
            assert denied.status_code == 403

            admin_engine = _admin_connection(postgres_admin_url, pg_database)
            try:
                with admin_engine.begin() as connection:
                    connection.execute(
                        text('UPDATE "User" SET role=:role WHERE email=:email'),
                        {"role": "admin", "email": "isolated-auth@example.com"},
                    )
                allowed = client.post(
                    "/authors/",
                    json={"name": "Role Change Before Downgrade"},
                    headers={"X-CSRF-Token": csrf},
                )
                assert allowed.status_code == 201
                with admin_engine.begin() as connection:
                    connection.execute(
                        text('UPDATE "User" SET role=:role WHERE email=:email'),
                        {"role": "user", "email": "isolated-auth@example.com"},
                    )
                denied_after_downgrade = client.post(
                    "/authors/",
                    json={"name": "Role Change After Downgrade"},
                    headers={"X-CSRF-Token": csrf},
                )
                assert denied_after_downgrade.status_code == 403
            finally:
                admin_engine.dispose()

            with RuntimeSession() as db:
                assert db.query(models.Author).filter_by(
                    name="Recovery metadata probe"
                ).one().image_credit == "Existing credit"
                assert db.query(models.Author).filter_by(
                    name="Recovery metadata probe"
                ).one().image_license == "Existing license"
                assert db.query(models.Author).filter_by(
                    name="Recovery metadata probe"
                ).one().image_source_url == "https://example.invalid/recovery-image"
                assert db.query(models.User).filter_by(
                    email="argon-session@example.com"
                ).one().role == "admin"
                assert db.query(models.AuthRateLimit).filter_by(
                    scope="login_account", key_hash=limit_hash
                ).one().attempts == 7
            admin_engine = _admin_connection(postgres_admin_url, pg_database)
            try:
                with admin_engine.connect() as connection:
                    assert connection.execute(
                        text("SELECT version_num FROM alembic_version")
                    ).scalar_one() == "b7f92de0a1c4"
            finally:
                admin_engine.dispose()
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        runtime_engine.dispose()


def test_postgres_concurrent_session_activity_and_logout(
    postgres_admin_url, pg_database, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta

    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker

    import auth
    import database
    import session_config
    from main import app

    backend_dir = Path(__file__).resolve().parents[1]
    runtime_url = _database_url(postgres_admin_url, pg_database, RUNTIME_ROLE)
    migration_config = _migration_config(
        monkeypatch,
        backend_dir,
        _database_url(postgres_admin_url, pg_database, MIGRATION_ROLE),
    )
    command.upgrade(migration_config, "head")
    runtime_engine = create_engine(runtime_url, pool_size=12, max_overflow=12)
    RuntimeSession = sessionmaker(bind=runtime_engine, autoflush=False, autocommit=False)

    def override_get_db():
        db = RuntimeSession()
        try:
            yield db
        finally:
            db.close()

    original_overrides = app.dependency_overrides.copy()
    app.dependency_overrides[database.get_db] = override_get_db
    try:
        with TestClient(app, headers={"Origin": "http://localhost:5173"}) as setup_client:
            signup = setup_client.post(
                "/users/signup",
                json={
                    "email": "parallel-session@example.com",
                    "password": "parallel-session-test-password",
                },
            )
            assert signup.status_code == 202
            login = setup_client.post(
                "/users/login",
                data={
                    "username": "parallel-session@example.com",
                    "password": "parallel-session-test-password",
                },
            )
            assert login.status_code == 200
            token = login.cookies["quotivus_session"]
            csrf = setup_client.get("/users/csrf").json()["csrf_token"]

        with RuntimeSession() as db:
            db.execute(
                text(
                    "UPDATE auth_sessions SET last_activity_at=:last_activity "
                    "WHERE token_hash=:token_hash"
                ),
                {
                    "last_activity": auth.utc_now()
                    - timedelta(
                        seconds=session_config.SESSION_ACTIVITY_UPDATE_INTERVAL_SECONDS
                        + 5
                    ),
                    "token_hash": auth.token_hash(token),
                },
            )
            db.commit()

        def authenticated_request(_index):
            with TestClient(app, headers={"Origin": "http://localhost:5173"}) as client:
                client.cookies.set("quotivus_session", token)
                return client.get("/users/me").status_code

        with ThreadPoolExecutor(max_workers=12) as pool:
            statuses = list(pool.map(authenticated_request, range(24)))
        assert statuses == [200] * 24

        def concurrent_logout(_index):
            with TestClient(app, headers={"Origin": "http://localhost:5173"}) as client:
                client.cookies.set("quotivus_session", token)
                return client.post(
                    "/users/logout", headers={"X-CSRF-Token": csrf}
                ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            logout_statuses = list(pool.map(concurrent_logout, range(2)))
        assert logout_statuses == [204, 204]

        with TestClient(app, headers={"Origin": "http://localhost:5173"}) as client:
            client.cookies.set("quotivus_session", token)
            assert client.get("/users/me").status_code == 401
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        runtime_engine.dispose()
