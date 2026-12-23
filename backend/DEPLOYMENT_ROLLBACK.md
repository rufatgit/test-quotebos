# Authentication recovery artifact and rollback procedure

## Recovery artifact

The bcrypt-only JWT application at Git revision `e0f45dd` is not a safe
application rollback after the authentication release. It cannot verify
Argon2id hashes, accept server-side session cookies, or preserve the current
session revocation model. Do not deploy that image against the post-release
database as an authentication recovery action.

The recovery artifact is the current session-based API, exposed through the
stable `recovery:app` entrypoint and built with
[`Dockerfile.recovery`](Dockerfile.recovery). Its code is shared with the
normal API; authentication and session code is not forked. The image has the
OCI title `Quotivus Authentication Recovery API`, artifact label
`io.quotivus.artifact=authentication-recovery`, and a required source-revision
label. Build it from a reviewed, clean source revision and retain it in the
approved image registry under a revision-specific tag and immutable digest.

The recovery build requires a reviewed Python base image reference pinned to
an image digest. Its runtime dependency closure is pinned in
[`requirements-recovery.lock`](requirements-recovery.lock), and the build runs
`pip check`. `Dockerfile.recovery.dockerignore` limits the build context to
application source and that lock file; local environments and credentials are
excluded. A rebuild from the same source revision, base digest, lock file, and
target platform reproduces the declared build inputs. Record the resulting
image digest and platform manifest with the release; do not treat a tag alone
as immutable.

Example build from a clean reviewed checkout (replace angle-bracketed values
with operator-verified inputs; do not use a mutable base tag):

```sh
RECOVERY_SOURCE_REVISION="$(git rev-parse HEAD)"
PYTHON_BASE_IMAGE='python:3.14.4-slim@sha256:<reviewed-base-image-digest>'
RECOVERY_TAG="quotivus-backend-auth-recovery:${RECOVERY_SOURCE_REVISION}"

docker build \
  --file backend/Dockerfile.recovery \
  --build-arg "PYTHON_BASE_IMAGE=${PYTHON_BASE_IMAGE}" \
  --build-arg "RECOVERY_SOURCE_REVISION=${RECOVERY_SOURCE_REVISION}" \
  --tag "${RECOVERY_TAG}" \
  backend

docker run --rm --entrypoint python "${RECOVERY_TAG}" -m pip check
docker image inspect "${RECOVERY_TAG}" \
  --format '{{ index .Config.Labels "org.opencontainers.image.title" }} {{ index .Config.Labels "org.opencontainers.image.revision" }} {{ index .Config.Labels "io.quotivus.artifact" }}'
```

Before production use, publish the reviewed image to the approved registry,
record its immutable digest and supported platform(s), and run the
PostgreSQL-backed recovery integration test from `backend/` against disposable
PostgreSQL 18:

```sh
python -m pytest tests/test_postgres_acl.py -q -k recovery_entrypoint
```

`QUOTIVUS_TEST_ADMIN_URL` must point only to the disposable local PostgreSQL
18 test cluster. The test creates and removes temporary roles and databases;
never point it at DEV's persistent database or production.

### Local DEV archive import

The December 18, 2026 23:44 OCI archives were imported and exercised locally
for deployment-readiness checks. These hashes identify those exact files; they
do not make the self-asserted local build trusted or approved for production.
The captured source tree was dirty and included untracked recovery inputs, so
these particular archives must not be treated as a reviewed release.

Run the following from the repository root in Windows PowerShell. It verifies
the archive bytes before importing each matching platform and prints the
imported image ID and architecture. OCI archive import creates no repository
tag.

```powershell
$archives = @(
  @{
    File = 'backend/recovery-provenance/artifacts/quotivus-recovery-amd64-202612182344.tar'
    Platform = 'linux/amd64'
    Sha256 = 'fcd038f86bb46bb0af7e27aa7524dd17b6acfbb662d949ddc3782f32dc366c49'
  },
  @{
    File = 'backend/recovery-provenance/artifacts/quotivus-recovery-arm64-202612182344.tar'
    Platform = 'linux/arm64'
    Sha256 = 'bc01632b5fba7eb0e01f473bd67093bbcc357b3df11dd91ca4a0661618209ccf'
  }
)

foreach ($artifact in $archives) {
  $actual = (Get-FileHash -Algorithm SHA256 $artifact.File).Hash.ToLowerInvariant()
  if ($actual -ne $artifact.Sha256) { throw "Archive hash mismatch: $($artifact.File)" }

  $loadOutput = docker image load --input $artifact.File --platform $artifact.Platform
  if ($LASTEXITCODE -ne 0) { throw "Docker import failed: $($artifact.Platform)" }
  $loadedLine = $loadOutput | Where-Object { $_ -match '^Loaded image ID: sha256:[0-9a-f]{64}$' } | Select-Object -First 1
  if (-not $loadedLine) { throw "Docker did not report an image ID for $($artifact.Platform)" }
  $imageId = ($loadedLine -replace '^Loaded image ID: ', '')
  docker image inspect $imageId --format '{{.Id}} {{.Os}}/{{.Architecture}}'
  if ($LASTEXITCODE -ne 0) { throw "Cannot inspect imported image: $imageId" }
}
```

The imported IDs for these files were `sha256:356922e7f6d14c43dd6ac314f994cc21f020de5ce494871782f86298ad95db84`
(`linux/amd64`) and `sha256:97a49deb89dff367c185d70ad2a90028be02550b6cc55437c3174ed948e211f3`
(`linux/arm64`). Local checks used disposable PostgreSQL 18 and synthetic
credentials. Do not point a local recovery Compose invocation at a persistent
DEV database; use a throwaway database and isolated Docker network.

## Compatibility behavior

| State | Previous bcrypt/JWT app | Recovery artifact |
| --- | --- | --- |
| Existing bcrypt hash | Verifies bcrypt | Verifies bcrypt; upgrades eligible passwords to Argon2id after login |
| Argon2id hash | Cannot authenticate | Verifies Argon2id |
| Account created by the authentication release | Cannot authenticate if hash is Argon2id | Authenticates with Argon2id |
| Server-side session in `auth_sessions` | Does not recognize it | Validates it if the row is active and the existing cookie/configuration is retained |
| New recovery login session | JWT-only; incompatible | Creates the same opaque, hashed server-side session with CSRF protection |
| Pre-release stateless JWT | May accept it until expiry | Does not accept it; require a fresh login |
| Post-release schema at `b7f92de0a1c4` | Not compatible | Supported; no downgrade is needed |

The recovery image preserves current server-side sessions created before the
image switch because it uses the same session lookup, cookie name, database,
CSRF validation, and revocation behavior. Keep the existing session settings,
`SECRET_KEY`, and `AUTH_RATE_LIMIT_HMAC_KEY` unchanged during recovery. The
HMAC key preserves rate-limit identifier continuity; session cookies are
opaque database-backed tokens and are not JWTs. Do not clear `auth_sessions`.

JWTs issued by the pre-release application are not migrated into
`auth_sessions`; the recovery image cannot preserve those stateless tokens
without reintroducing a second authentication mechanism. Communicate that
pre-release JWT users must sign in again. New passwords and eligible bcrypt
rehashes continue to use Argon2id and the current password policy. Legacy
bcrypt credentials outside that policy remain verifiable but are not silently
rehashable; require a voluntary compliant password change when a supported
password-change flow is available.

## Recovery sequence

The recovery Compose overlay replaces only the backend image/build setting.
It inherits the production backend's database URL, session cookie settings,
allowed origins, trusted proxy configuration, and health check. It does not
run migrations. The separate `migrate` service must be run with the migration
role when a reviewed deployment requires a schema upgrade. The recovery API
expects the database at `b7f92de0a1c4`; it must not be used to guess, repair, or
silently advance an unknown schema. The migration environment validates the
runtime/migrator roles and ACL allowlist. Targeting the intermediate
`d41a90e72c10` revision currently fails closed because the allowlist requires
`auth_sessions`; an existing database at `d41a90e72c10` can be upgraded to
`head` successfully. Apply the full migration chain to `head` when a migration
is approved, and test that exact upgrade path first.

Use the same Compose project and protected production environment file used by
the normal production deployment. Never print that file or resolved Compose
configuration.

1. Stop rollout automation and record the currently running API image/source
   revision and database Alembic revision. Take and verify the approved
   database backup. Confirm the recovery image digest, OCI labels, target
   platform, and that it was built from the reviewed recovery source revision.
2. Confirm the schema is exactly at `b7f92de0a1c4`, or at a later revision
   explicitly tested as compatible with that recovery source. If the revision
   is missing, older, or unknown, stop. Do not use the recovery image to guess
   or repair schema state.
   If a separately reviewed release requires a migration before recovery,
   apply it with the migration service before switching the API image; never
   run Alembic inside the API container. The current production Compose
   migration service builds from source and does not pin an approved image
   digest. Do not run its `--build` command in production until a reviewed
   migration image is available from the approved registry, its immutable
   digest and platform have been recorded, and the production migration
   service is configured to use that digest. The locally verified image
   (`sha256:ac6dce120cb223bdbe503cc7036cf38be379754f25686efed9b0afb7b6776110`,
   linux/arm64; local tag `quotivus-migrator:local-20261220T1457Z`, record
   `recovery-provenance/artifacts/migration-build-record-20261220T1457Z.json`)
   is self-asserted local evidence and is not a production image reference.
   This gate was not executed in production.

   For an approved release, run the digest-pinned migration service first,
   verify `alembic current` is `b7f92de0a1c4` and confirm runtime ACLs, then
   start the recovery API. If any of those checks fail, stop the rollout; do
   not start the API against an uncertain schema. Do not use a Compose command
   with `--build` as a substitute for the approved immutable image.
3. If the approved recovery artifact is supplied as an OCI archive, first
   stage it on the VPS through the approved artifact-transfer process. Select
   the archive for the VPS architecture; never load the ARM64 archive on an
   AMD64 host or vice versa. Verify its SHA-256 against the reviewed release
   record, then load it. The example below is a Bash command template for a
   future VPS operator; set the archive path, expected digest, platform, and
   unique local tag from the approved release record. Do not use the unreviewed
   December 23:44 build above as that release:

   ```sh
   set -eu
   ARCHIVE='/srv/quotivus/recovery/<approved-architecture-specific-archive>.tar'
   EXPECTED_SHA256='<approved-archive-sha256>'
   PLATFORM='<linux/amd64-or-linux/arm64>'
   RECOVERY_TAG='quotivus-backend-auth-recovery:<approved-unique-release-tag>'

   printf '%s  %s\n' "$EXPECTED_SHA256" "$ARCHIVE" | sha256sum --check --status
   LOAD_OUTPUT="$(docker image load --input "$ARCHIVE" --platform "$PLATFORM")"
   IMAGE_ID="$(printf '%s\n' "$LOAD_OUTPUT" | sed -n 's/^Loaded image ID: //p')"
   test -n "$IMAGE_ID"
   docker image inspect "$IMAGE_ID" --format '{{.Id}} {{.Os}}/{{.Architecture}}'
   docker image tag "$IMAGE_ID" "$RECOVERY_TAG"
   export AUTH_RECOVERY_IMAGE="$RECOVERY_TAG"
   ```

   Compare the inspected architecture with the VPS architecture and the
   release record. If the approved image is already in the registry instead,
   set `AUTH_RECOVERY_IMAGE` to its immutable `@sha256:` digest and pull that
   digest. Keep the same protected environment file and Compose project name.
   Validate the merged overlay without printing its resolved secrets:

   ```sh
   docker compose --env-file .env \
     -f docker-compose.prod.yml -f docker-compose.recovery.yml config --quiet
   ```

   For a locally loaded OCI archive, do not run `docker compose pull`; Compose
   must use the verified local tag. For a registry artifact, pulling the
   immutable digest is appropriate.

4. Recreate only the API with the recovery image. Do not run Alembic downgrade
   and do not clear PostgreSQL data or session records:

   ```sh
   docker compose --env-file .env \
     -f docker-compose.prod.yml -f docker-compose.recovery.yml \
     up -d --no-build --force-recreate backend
   docker compose --env-file .env \
     -f docker-compose.prod.yml -f docker-compose.recovery.yml ps
   ```

5. Wait for the backend health check, then verify an existing server-side
   session, a bcrypt account, an Argon2id account, a newly created account,
   CSRF-protected logout, and role-protected behavior using the approved
   operational procedure. Never put passwords, cookies, CSRF values, database
   URLs, or secret values in shell history or reports.
6. Keep the database at the verified revision and preserve all author
   metadata, user roles, rate-limit rows, and session rows. Record the recovery
   image digest and outcome with the incident record.

### Stop conditions

Stop and do not switch images if the recovery artifact cannot be verified,
there is no usable backup, the schema revision is unknown or unsupported, the
runtime role/ACL check fails, the existing production settings cannot be kept
consistent, or the recovery API fails its health/authentication checks. Do not
fall back to the bcrypt-only JWT image against the post-release schema. Escalate
for a forward fix or a separately reviewed database restore; a restore may
discard writes made after its backup.

## Forward recovery

Once service is stable on the recovery artifact, fix the application forward.
Build and test a new image that retains bcrypt/Argon2id verification and the
server-side session model. If it needs a schema change, make it an additive,
reviewed Alembic migration and test it on a restored copy before production.
Back up first, run the migration service with the migration role, verify the
Alembic revision and ACLs, then deploy the reviewed forward image using the
normal `docker-compose.prod.yml` configuration (without the recovery overlay).
Keep the recovery image and database backup until forward recovery is verified.

Never downgrade automatically. Downgrading `b7f92de0a1c4` or
`d41a90e72c10` deletes session or rate-limit data; downgrading
`a6c4e91f2b73` deletes author metadata and user roles. Any restore or downgrade
is a separate data-recovery decision with explicit backup and data-loss review.
