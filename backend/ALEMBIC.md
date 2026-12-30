# Schema migrations

Alembic is the sole supported mechanism for creating or changing application
database schemas. Normal FastAPI startup neither runs migrations nor creates or
alters tables. Run migrations as a separate deployment operation and complete
them before starting the API.

Revision `817b22eb2329` is the baseline for the inspected pre-drift schema. Its
child revision `a6c4e91f2b73` adds `Author.image_credit`,
`Author.image_license`, `Author.image_source_url`, and the non-null `User.role`
column with server default `'user'`. Revision `d41a90e72c10` adds the shared
`auth_rate_limits` table used by authentication throttling.
Revision `b7f92de0a1c4` adds the revocable `auth_sessions` table. It stores only
session-token and CSRF-token hashes, plus UTC-aware lifecycle timestamps and a
user foreign key that cascades when an account is deleted.

## Migration runner

`backend/Dockerfile.migrations` builds a separate, one-shot image from the same
backend source and Alembic files as the API. It installs
`requirements-migrations.txt`; the API image continues to install only
`requirements.txt` and does not include Alembic. The migration service is
available only through the Compose `migrations` profile, has no restart policy,
and is not a dependency of the API.

Configure these connection variables in the ignored root `.env` for local
Compose, or in the deployment secret provider; do not commit their values:

- `API_DATABASE_URL`: connection for the API runtime role.
- `MIGRATION_DATABASE_URL`: connection for the migration role.

For PostgreSQL, the migration runner requires both URLs and checks them before
opening the migration connection or applying DDL. It compares normalized
PostgreSQL scheme, hostname, effective port (default `5432`), and decoded
database name. Driver suffixes, hostname case/trailing dot, and an omitted
versus explicit default port do not change identity. Credentials and usernames
are excluded from the identity comparison: the API URL must use
`quotivus_runtime`, and Alembic still validates the connected session is
`quotivus_migrator` and enforces the existing ACL policy. The runner reports
only setting names and validation reasons, never URL values. Compose passes
the runtime URL to the one-shot migration service for this comparison; the API
container receives only `API_DATABASE_URL` and never receives migration
credentials. This comparison runs on every PostgreSQL migration invocation,
including a no-op `upgrade head`; operators must still verify that both URLs
refer to the intended service/database and that its roles and ACLs are correct.

Production `SESSION_ALLOWED_ORIGINS` entries must be exact HTTPS origins using
`https://hostname[:port]`, an IPv4 address, or a bracketed IPv6 address. A
single root slash is accepted and normalized away. Credentials, malformed
authorities/ports, other paths, query strings, fragments, and wildcards are
rejected. No wildcard CORS behavior is supported.

The local development Compose file binds PostgreSQL, API, and frontend host
ports to `127.0.0.1`. Access the development frontend from the same machine;
the published ports are not intended for LAN access.

For local Compose connections, use the PostgreSQL service hostname `postgres-db`
and the intended development database; `localhost` refers to the container
itself, not the PostgreSQL service. The local Compose API now requires
`API_DATABASE_URL`, which replaces its former inline connection setting.

Compose maps the selected value to `DATABASE_URL` inside each container because
`alembic/env.py` reads that variable. `MIGRATION_DATABASE_URL` is required when
the runner is invoked; it is left empty when unset so its inactive profile does
not prevent ordinary API Compose commands from being parsed.

For local development, start PostgreSQL and wait for its health check, then run
the migration explicitly:

```powershell
docker compose up -d postgres-db
docker compose --profile migrations run --build --rm migrate upgrade head
```

Only after that command exits successfully, start the API:

```powershell
docker compose up -d --no-deps backend
```

The runner exits with Alembic's success or failure status and is removed after
the command. Ordinary `docker compose up` and API restarts do not include or
invoke it. The deployment workflow must gate its API update on a successful
explicit migration command.

Production migration execution requires a separately authorized deployment.
Build and publish the migration image from the same reviewed source revision as
the API image in the release pipeline. After the production database is healthy
and deployment credentials are provided through the production secret provider,
the migration command is:

```powershell
docker compose -f docker-compose.prod.yml --profile migrations run --rm migrate upgrade head
```

Proceed with the production API update only after a zero exit status:

```powershell
docker compose -f docker-compose.prod.yml up -d --no-deps backend
```

These commands are documentation only; production migrations must be reviewed
and explicitly authorized for each deployment.

## Fresh databases and existing databases

For a completely empty database, create the database and roles, verify
PostgreSQL health, set both connection variables, run the migration command
above, and start the API only after the migration succeeds. `upgrade head`
creates the baseline schema and applies all child revisions.

For an existing database already recorded at the current Alembic head,
`upgrade head` is a no-op. Before adopting a database without an Alembic version
record, inspect its complete schema and verify it exactly matches a known
revision. Do not infer the revision from the application version or from a
different environment. If the schema matches the pre-drift baseline, stamp
`817b22eb2329`. If it already includes the author metadata and `User.role`
changes, and matches that revision in full, stamp `a6c4e91f2b73` instead. For
example, from the production Compose project:

```powershell
docker compose -f docker-compose.prod.yml --profile migrations run --rm migrate stamp a6c4e91f2b73
```

Before stamping, both required roles must exist, the command must connect as
`quotivus_migrator`, and every existing migration-managed table and sequence
must be owned by `quotivus_migrator`. An operator must compare the complete
schema—columns, types, defaults, constraints, indexes, sequences, and ownership—
with the selected revision before stamping. The runner independently validates
the exact relation set and ownership for the selected revision; it does not
replace that full schema comparison. A stamp records migration history only; it
does not create or alter application tables.

Intermediate revisions intentionally do not run the complete runtime ACL
synchronization. The runner validates migration-role requirements and the
relation set and ownership for the recorded revision, then defers the complete
ACL policy until the database reaches the current script head. This permits a
verified `a6c4e91f2b73` schema to be adopted before `auth_rate_limits` and
`auth_sessions` exist. After a successful stamp, verify that
`public.alembic_version` contains exactly `a6c4e91f2b73`, then run the normal
documented `upgrade head` command. That upgrade creates the pending auth tables
and applies the full runtime ACL policy in the same PostgreSQL transaction. If
the final relation or ownership checks fail, the upgrade transaction rolls
back; stop and reconcile the reported condition before retrying.

If the schema does not exactly match a known revision, stop and reconcile it
before adoption. This local development database was previously adopted and is
at `a6c4e91f2b73`; production must be inspected independently and must never be
inferred from development.

If the migration runner fails, its non-zero exit status must stop the deployment
before the API is updated. Review the error, current revision, and database
schema before deciding on recovery. Do not automatically retry with destructive
operations or downgrade.

## Database permissions and recovery

Use separate database roles for the API and migrations. The runtime application
role needs only `CONNECT`, schema `USAGE`, the table DML permissions required by
the API, and sequence privileges needed for inserts. It must not have DDL
privileges or own migration-managed objects. The migration role needs the
permissions to create objects in the target schema and ownership (or the ability
to `SET ROLE` to the owner) for existing migration-managed tables and sequences;
`CREATE` on a schema alone does not permit altering objects owned by another
role. Existing ownership must be reviewed and reconciled by an authorized
database administrator before separating these roles. Never give the API
runtime role migration credentials.

PostgreSQL default privileges for `quotivus_migrator` must not grant privileges
to `quotivus_runtime`. This applies to global and schema-specific defaults.
Runtime access is granted only by the explicit allowlist in
`backend/alembic/env.py`. The online runner validates that both roles exist,
that it is connected as `quotivus_migrator`, that the migration role can create
objects in `public`, and that runtime has no role memberships. It fails if any
unlisted relation or missing allowlisted relation is found. ACL synchronization
and schema migrations run in the same PostgreSQL transaction; a failure rolls
back both. Offline PostgreSQL migrations are disabled because they cannot
validate roles or relation ownership.

`alembic_version` is deliberately excluded from the runtime table allowlist.
The runner revokes runtime and PUBLIC access from it on every online run, before
the transaction commits. Keep its creation and recreation inside the Alembic
runner; do not create it manually.

When a migration adds an application table or sequence, update the single
`_RUNTIME_ACL_POLICY` allowlist in `alembic/env.py` in the same reviewed change.
Specify only the operations the API needs, add or remove any associated ID
sequence, and include the new objects in the PostgreSQL ACL integration tests.
The authentication limiter table needs SELECT, INSERT, UPDATE, and DELETE for
atomic counters and bounded expired-row cleanup; it has no sequence. The
`auth_sessions` table needs SELECT, INSERT, UPDATE, and DELETE for session
creation, validation/activity, revocation, and bounded cleanup; it has no
sequence. Keep both tables in the explicit allowlist and grant no blanket
privileges to runtime.
The migration runner role must own the version table, application tables, and
ID sequences. The database owner and `public` schema owner remain
administrative owners. The API role owns no database objects and must not have
schema CREATE, database CREATE, TEMPORARY, role-management, or version-table
access.

Downgrading `a6c4e91f2b73` drops the four added columns. This loses values stored
in them, including assigned user roles. Downgrades are explicit recovery
operations only: back up and review the data first. Prefer a reviewed forward
migration or a restore plan; never downgrade automatically.
