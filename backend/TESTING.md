# Backend tests

Run the unit and SQLite migration suite from `backend`:

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest
```

Each API test uses a newly created in-memory SQLite database. Test settings are
set before application imports, with development-only cookie behavior and an
explicit localhost origin. Tests never read the developer's database URL or
touch a persistent account database.

PostgreSQL ACL and multi-instance tests require a disposable PostgreSQL 18
cluster and `QUOTIVUS_TEST_ADMIN_URL`. The integration harness refuses a
non-local host, a PostgreSQL version other than 18, the `dbname` database, and
the existing `user` administrator identity. It creates uniquely named
disposable databases and test roles and drops only those fixtures. Never point
this setting at a persistent development or production database.

```powershell
$env:QUOTIVUS_TEST_ADMIN_URL = 'postgresql+psycopg://postgres@127.0.0.1:55432/postgres'
python -m pytest tests/test_postgres_acl.py
```

The frontend currently has Vite build and ESLint checks. Authentication
behavioral tests should run in the same CI job as the backend tests before any
deployment. Production sessions require HTTPS and the host-only
`__Host-quotivus_session` cookie; local HTTP tests use the explicitly configured
development cookie name.
