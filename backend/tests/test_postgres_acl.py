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
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import DBAPIError

import models


RUNTIME_ROLE = "quotivus_runtime"
MIGRATION_ROLE = "quotivus_migrator"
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
            connection.exec_driver_sql(f"DROP ROLE IF EXISTS {RUNTIME_ROLE}")
            connection.exec_driver_sql(f"DROP ROLE IF EXISTS {MIGRATION_ROLE}")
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
    monkeypatch.setattr(rate_limit, "BASE_DELAY_SECONDS", 1)
    monkeypatch.setattr(rate_limit, "MAX_DELAY_SECONDS", 16)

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


def test_postgres_runtime_signup_login_and_protected_access(
    postgres_admin_url, pg_database, monkeypatch
):
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker

    import database
    from main import app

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
            with RuntimeSession() as db:
                db.add(
                    models.User(
                        email="legacy-session@example.com",
                        hashed_password=legacy_hash,
                    )
                )
                db.commit()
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

            signup = client.post(
                "/users/signup",
                json={
                    "email": "isolated-auth@example.com",
                    "password": "isolated-test-password-2026",
                },
            )
            assert signup.status_code == 202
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
