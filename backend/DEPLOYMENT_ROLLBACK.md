# Authentication release rollback guidance

Treat an authentication release rollback as an application compatibility
decision, not as an automatic database downgrade.

## Application rollback

The previous application release accepts bcrypt password hashes only. The new
release verifies existing bcrypt hashes and may replace eligible hashes with
Argon2id after a successful login. It also creates new accounts with Argon2id.
Consequently, restoring the old backend after deployment can prevent users
whose hash is now Argon2id from signing in. Accounts created after deployment
have the same compatibility issue. Do not add a weak hash fallback to the old
release or weaken the new password verifier.

Before release, retain the previous image and prepare a reviewed compatibility
release that can verify both bcrypt and Argon2id while preserving the approved
password policy. If a rollback is needed, prefer a forward fix or deploy that
reviewed compatibility release. A database restore is a separate recovery
choice and loses writes made after its backup.

## Sessions and schema

Sessions are stored in `auth_sessions`. Restoring an older backend that uses
JWTs stops using those sessions; existing opaque session cookies will no longer
authenticate there, and users will need to authenticate using the old release's
supported flow. Active and revoked session records remain in the database if
the schema is left at the new Alembic head. Keeping the additive session and
rate-limit tables is preferred during an application rollback.

Do not run `alembic downgrade` automatically. Downgrading the session and
rate-limit revisions removes their rows and ends active sessions. Downgrading
`a6c4e91f2b73` also drops author metadata and the `User.role` column, including
admin assignments. Any downgrade requires a reviewed backup and explicit data
impact approval. Prefer forward migrations; never downgrade merely to restore
an older application image.

## Release controls

Record the application image/source revision and database revision together.
Before changing images, verify the migration completed and take the approved
database backup. After recovery, verify login with a legacy bcrypt account, an
account whose hash was upgraded to Argon2id, and an account created after the
release, as applicable to the selected recovery path. Verify that session
revocation behavior matches the active application version.

## Reproducible images

The production frontend currently uses floating `node:26-slim` and
`caddy:2-alpine` tags. Resolve and review platform-appropriate immutable image
digests in the release pipeline, then build and record those exact inputs with
the release. Do not guess or copy a digest from another architecture or an
unverified registry response.
