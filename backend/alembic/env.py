import os
from logging.config import fileConfig

from alembic import context
from alembic.script import ScriptDirectory
from sqlalchemy import engine_from_config, pool, text

from base import Base
from database_identity import validate_runtime_migration_urls
from migration_state import REVISION_TABLES
import models  # noqa: F401 ensures all mapped tables are registered

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

_RUNTIME_ROLE = "quotivus_runtime"
_MIGRATION_ROLE = "quotivus_migrator"
_MIGRATION_SCHEMA = "public"
_ALEMBIC_VERSION_TABLE = "alembic_version"

# This is the complete runtime ACL allowlist. Add each new application table
# and sequence here with its reviewed privileges in the same migration change.
_RUNTIME_ACL_POLICY = {
    "tables": {
        "Author": "SELECT, INSERT, UPDATE, DELETE",
        "Quote": "SELECT, INSERT, UPDATE, DELETE",
        "Collection": "SELECT, INSERT, DELETE",
        "User": "SELECT",
        "quote_collection": "SELECT, INSERT, DELETE",
        # Atomic counters plus opportunistic expiry cleanup require this exact
        # CRUD set; the limiter never stores raw account or IP identifiers.
        "auth_rate_limits": "SELECT, INSERT, UPDATE, DELETE",
        # Session creation, validation/activity, revocation, and bounded cleanup.
        "auth_sessions": "SELECT, INSERT, UPDATE, DELETE",
    },
    # PostgreSQL column ACLs permit legacy bcrypt rehash without allowing the
    # runtime role to alter the account role or email address.
    "columns": {
        "User": {
            "email": "INSERT",
            "hashed_password": "INSERT, UPDATE",
        }
    },
    "sequences": {
        "Author_id_seq": "USAGE, SELECT",
        "Collection_id_seq": "USAGE, SELECT",
        "Quote_id_seq": "USAGE, SELECT",
        "User_id_seq": "USAGE, SELECT",
    },
}


def _include_name(name, type_, parent_names):
    """Keep Alembic's bookkeeping table out of application autogeneration."""
    return not (type_ == "table" and name == _ALEMBIC_VERSION_TABLE)


def _validate_relation_state(connection, revision=None, *, require_complete=False):
    """Validate migration-role ownership for the schema at ``revision``.

    An unversioned adoption candidate may contain any subset of the known
    migration-managed relations, so only allowlisted names and ownership are
    checked before stamping. Once a revision is recorded, require the exact
    relation set for that revision. This prevents a stamp from claiming a
    schema that is missing earlier migration objects.
    """
    all_tables = set(_RUNTIME_ACL_POLICY["tables"]) | {_ALEMBIC_VERSION_TABLE}
    all_sequences = set(_RUNTIME_ACL_POLICY["sequences"])
    relations = connection.execute(
        text(
            "SELECT c.relname, c.relkind, pg_get_userbyid(c.relowner) AS owner "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relkind IN ('r','p','v','m','f','S')"
        ),
        {"schema": _MIGRATION_SCHEMA},
    ).mappings().all()
    table_names = {
        row["relname"]
        for row in relations
        if row["relkind"] in ("r", "p", "v", "m", "f")
    }
    sequence_names = {row["relname"] for row in relations if row["relkind"] == "S"}

    unknown_tables = table_names - all_tables
    unknown_sequences = sequence_names - all_sequences
    if unknown_tables or unknown_sequences:
        details = []
        if unknown_tables:
            details.append("unlisted tables: " + ", ".join(sorted(unknown_tables)))
        if unknown_sequences:
            details.append(
                "unlisted sequences: " + ", ".join(sorted(unknown_sequences))
            )
        raise RuntimeError("PostgreSQL migration relation mismatch: " + "; ".join(details))

    expected_tables = None
    if require_complete:
        expected_tables = all_tables
    elif revision is not None:
        if revision not in REVISION_TABLES:
            raise RuntimeError(
                f"PostgreSQL migration state has unsupported revision {revision!r}"
            )
        expected_tables = set(REVISION_TABLES[revision]) | {_ALEMBIC_VERSION_TABLE}

    if expected_tables is not None:
        missing_tables = expected_tables - table_names
        unexpected_tables = table_names - expected_tables
        missing_sequences = all_sequences - sequence_names
        if missing_tables or unexpected_tables or missing_sequences:
            details = []
            if missing_tables:
                details.append("missing tables: " + ", ".join(sorted(missing_tables)))
            if unexpected_tables:
                details.append(
                    "tables inconsistent with revision: "
                    + ", ".join(sorted(unexpected_tables))
                )
            if missing_sequences:
                details.append(
                    "missing sequences: " + ", ".join(sorted(missing_sequences))
                )
            raise RuntimeError(
                "PostgreSQL migration relation mismatch: " + "; ".join(details)
            )

    wrong_owners = sorted(
        f"{row['relname']} (owner {row['owner']})"
        for row in relations
        if row["owner"] != _MIGRATION_ROLE
    )
    if wrong_owners:
        raise RuntimeError(
            "Migration role must own ACL-managed relations: "
            + ", ".join(wrong_owners)
        )


def _role_has_memberships(connection, role_name):
    """Return whether a role can reach any other role through membership grants.

    The policy rejects every membership, including PostgreSQL 16+ grants whose
    INHERIT and SET options are both false. This is intentionally stricter than
    checking only currently effective inherited privileges: it prevents later
    option changes from silently expanding either role's authority.
    """
    return connection.execute(
        text(
            "WITH RECURSIVE memberships(role_oid, path) AS ("
            " SELECT oid, ARRAY[oid] FROM pg_roles WHERE rolname = :role_name"
            " UNION ALL"
            " SELECT am.roleid, memberships.path || am.roleid"
            " FROM memberships JOIN pg_auth_members am"
            " ON am.member = memberships.role_oid"
            " WHERE NOT am.roleid = ANY(memberships.path)"
            ") SELECT EXISTS (SELECT 1 FROM memberships WHERE cardinality(path) > 1)"
        ),
        {"role_name": role_name},
    ).scalar_one()


def _validate_migration_context(connection):
    """Fail before DDL unless the expected least-privilege roles are present."""
    roles = connection.execute(
        text(
            "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, "
            "rolreplication, rolbypassrls FROM pg_roles "
            "WHERE rolname IN (:runtime_role, :migration_role)"
        ),
        {"runtime_role": _RUNTIME_ROLE, "migration_role": _MIGRATION_ROLE},
    ).mappings().all()
    by_name = {row["rolname"]: row for row in roles}
    missing = {_RUNTIME_ROLE, _MIGRATION_ROLE} - set(by_name)
    if missing:
        raise RuntimeError(
            "PostgreSQL ACL enforcement requires roles: "
            + ", ".join(sorted(missing))
        )

    for role_name, row in by_name.items():
        elevated = [
            attr
            for attr in (
                "rolsuper",
                "rolcreatedb",
                "rolcreaterole",
                "rolreplication",
                "rolbypassrls",
            )
            if row[attr]
        ]
        if elevated:
            raise RuntimeError(
                f"PostgreSQL role {role_name!r} has unexpected elevated "
                f"attributes: {', '.join(elevated)}"
            )

    current_user = connection.execute(text("SELECT current_user")).scalar_one()
    if current_user != _MIGRATION_ROLE:
        raise RuntimeError(
            f"Alembic must connect as {_MIGRATION_ROLE!r}; "
            f"current_user is {current_user!r}"
        )

    schema = connection.execute(
        text(
            "SELECT nspname, has_schema_privilege(:migration_role, oid, 'USAGE') "
            "AS can_use, has_schema_privilege(:migration_role, oid, 'CREATE') "
            "AS can_create FROM pg_namespace WHERE nspname = :schema"
        ),
        {"migration_role": _MIGRATION_ROLE, "schema": _MIGRATION_SCHEMA},
    ).mappings().one_or_none()
    if schema is None or not schema["can_use"] or not schema["can_create"]:
        raise RuntimeError(
            f"Migration role {_MIGRATION_ROLE!r} requires USAGE and CREATE "
            f"on schema {_MIGRATION_SCHEMA!r}"
        )

    runtime_database_privileges = connection.execute(
        text(
            "SELECT has_database_privilege(:runtime_role,current_database(),'CONNECT') "
            "AS can_connect, "
            "has_database_privilege(:runtime_role,current_database(),'CREATE') "
            "AS can_create, "
            "has_database_privilege(:runtime_role,current_database(),'TEMPORARY') "
            "AS can_temporary"
        ),
        {"runtime_role": _RUNTIME_ROLE},
    ).mappings().one()
    if not runtime_database_privileges["can_connect"]:
        raise RuntimeError(f"Runtime role {_RUNTIME_ROLE!r} requires database CONNECT")
    if runtime_database_privileges["can_create"] or runtime_database_privileges[
        "can_temporary"
    ]:
        raise RuntimeError(
            f"Runtime role {_RUNTIME_ROLE!r} must not have database CREATE or TEMPORARY"
        )

    if _role_has_memberships(connection, _RUNTIME_ROLE):
        raise RuntimeError(
            f"Runtime role {_RUNTIME_ROLE!r} must not inherit or assume other roles"
        )
    if _role_has_memberships(connection, _MIGRATION_ROLE):
        raise RuntimeError(
            f"Migration role {_MIGRATION_ROLE!r} must not inherit or assume other roles"
        )


def _sync_runtime_privileges(connection):
    """Apply exactly the runtime allowlist; fail on unknown public relations."""
    if connection.dialect.name != "postgresql":
        return

    _validate_migration_context(connection)
    _validate_relation_state(connection, require_complete=True)
    preparer = connection.dialect.identifier_preparer
    quoted_schema = preparer.quote(_MIGRATION_SCHEMA)

    for table, columns in _RUNTIME_ACL_POLICY["columns"].items():
        actual_columns = set(
            connection.execute(
                text(
                    "SELECT a.attname FROM pg_attribute a "
                    "JOIN pg_class c ON c.oid=a.attrelid "
                    "JOIN pg_namespace n ON n.oid=c.relnamespace "
                    "WHERE n.nspname=:schema AND c.relname=:table "
                    "AND a.attnum>0 AND NOT a.attisdropped"
                ),
                {"schema": _MIGRATION_SCHEMA, "table": table},
            ).scalars()
        )
        missing_columns = set(columns) - actual_columns
        if missing_columns:
            raise RuntimeError(
                f"Runtime ACL allowlist columns missing from {table}: "
                + ", ".join(sorted(missing_columns))
            )

    for table, privileges in _RUNTIME_ACL_POLICY["tables"].items():
        quoted_table = preparer.quote(table)
        connection.exec_driver_sql(
            f"REVOKE ALL PRIVILEGES ON TABLE {quoted_schema}.{quoted_table} "
            f"FROM PUBLIC, {_RUNTIME_ROLE}"
        )

    # Clear all per-column grants as well as table grants, including any
    # permissions removed from the allowlist by a later review.
    for table in _RUNTIME_ACL_POLICY["tables"]:
        quoted_table = preparer.quote(table)
        column_names = connection.execute(
            text(
                "SELECT a.attname FROM pg_attribute a "
                "JOIN pg_class c ON c.oid=a.attrelid "
                "JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE n.nspname=:schema AND c.relname=:table "
                "AND a.attnum>0 AND NOT a.attisdropped"
            ),
            {"schema": _MIGRATION_SCHEMA, "table": table},
        ).scalars()
        for column in column_names:
            quoted_column = preparer.quote(column)
            for privilege in ("SELECT", "INSERT", "UPDATE", "REFERENCES"):
                connection.exec_driver_sql(
                    f"REVOKE {privilege} ({quoted_column}) ON TABLE "
                    f"{quoted_schema}.{quoted_table} FROM PUBLIC, {_RUNTIME_ROLE}"
                )
    for table, privileges in _RUNTIME_ACL_POLICY["tables"].items():
        quoted_table = preparer.quote(table)
        connection.exec_driver_sql(
            f"GRANT {privileges} ON TABLE {quoted_schema}.{quoted_table} "
            f"TO {_RUNTIME_ROLE}"
        )

    for table, columns in _RUNTIME_ACL_POLICY["columns"].items():
        quoted_table = preparer.quote(table)
        for column, privileges in columns.items():
            quoted_column = preparer.quote(column)
            for privilege in (item.strip() for item in privileges.split(",")):
                connection.exec_driver_sql(
                    f"GRANT {privilege} ({quoted_column}) ON TABLE "
                    f"{quoted_schema}.{quoted_table} TO {_RUNTIME_ROLE}"
                )

    for sequence, privileges in _RUNTIME_ACL_POLICY["sequences"].items():
        quoted_sequence = preparer.quote(sequence)
        connection.exec_driver_sql(
            f"REVOKE ALL PRIVILEGES ON SEQUENCE {quoted_schema}.{quoted_sequence} "
            f"FROM PUBLIC, {_RUNTIME_ROLE}"
        )
        connection.exec_driver_sql(
            f"GRANT {privileges} ON SEQUENCE {quoted_schema}.{quoted_sequence} "
            f"TO {_RUNTIME_ROLE}"
        )

    quoted_version_table = preparer.quote(_ALEMBIC_VERSION_TABLE)
    connection.exec_driver_sql(
        f"REVOKE ALL PRIVILEGES ON TABLE {quoted_schema}.{quoted_version_table} "
        f"FROM PUBLIC, {_RUNTIME_ROLE}"
    )


def _database_url():
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL must be set to use Alembic.")
    return url


def run_migrations_offline():
    if _database_url().split(":", 1)[0].split("+", 1)[0] == "postgresql":
        raise RuntimeError(
            "Offline PostgreSQL migrations are disabled because runtime ACL "
            "enforcement requires live role and relation validation."
        )
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    migration_url = _database_url()
    if migration_url.split(":", 1)[0].split("+", 1)[0] == "postgresql":
        validate_runtime_migration_urls(
            os.environ.get("API_DATABASE_URL"), migration_url
        )
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = migration_url
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context_options = {
            "connection": connection,
            "target_metadata": target_metadata,
            "transactional_ddl": connection.dialect.name == "postgresql",
            "include_name": _include_name,
        }
        if connection.dialect.name == "postgresql":
            context_options.update(
                version_table=_ALEMBIC_VERSION_TABLE,
                version_table_schema=_MIGRATION_SCHEMA,
            )
        context.configure(**context_options)
        with context.begin_transaction():
            if connection.dialect.name == "postgresql":
                _validate_migration_context(connection)
                _validate_relation_state(
                    connection, context.get_context().get_current_revision()
                )
            context.run_migrations()
            if connection.dialect.name == "postgresql":
                migration_context = context.get_context()
                current_heads = set(migration_context.get_current_heads())
                script_heads = set(ScriptDirectory.from_config(config).get_heads())
                if current_heads == script_heads:
                    _sync_runtime_privileges(connection)
                else:
                    if len(current_heads) > 1:
                        raise RuntimeError(
                            "PostgreSQL ACL synchronization requires a single "
                            "current migration revision before the script head"
                        )
                    current_revision = (
                        next(iter(current_heads)) if current_heads else None
                    )
                    _validate_relation_state(connection, current_revision)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
