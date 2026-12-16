# Authentication security

## Passwords and account creation

New passwords use Argon2id (19 MiB memory, 2 iterations, one lane). They must
contain 15–128 Unicode characters and no more than 512 UTF-8 bytes. Existing
bcrypt hashes remain verifiable and are transparently replaced after successful
login when the new password policy permits it. Historical bcrypt inputs longer
than 72 UTF-8 bytes retain their prior verification behavior. Legacy passwords
outside the new creation policy remain usable without forced resets.

Login and signup limits use atomic PostgreSQL counters shared across backend
instances. Account identifiers and IPs are stored only as keyed HMAC digests.
Unknown-account login performs Argon2id dummy verification. Signup returns the
same generic 202 response for new and existing accounts, then requires a
separate login. Limiter database failures fail closed with 503. See
`rate_limit.py` for thresholds and trusted proxy handling.

## Server-side sessions

Authentication uses PostgreSQL-backed opaque sessions. A session cookie has
256 bits of CSPRNG entropy; only its SHA-256 digest is stored in
`auth_sessions`. The cookie contains no user or role data. Every request loads
the user and current role from PostgreSQL. Login revokes the browser's prior
session, creates a new session, and commits any legacy password rehash and
session creation together. Signup does not create a session. Logout revokes one
session; `/users/logout-all` revokes all sessions for the current account.

Session timestamps are UTC-aware. Defaults are 30 minutes idle and 12 hours
absolute. Activity is written at most once per 60 seconds, so idle expiry may
be enforced up to one activity interval early. Activity updates never extend
the absolute expiry. A bounded opportunistic cleanup runs on login with a 1%
chance and deletes at most 500 expired, idle-expired, or sufficiently old
revoked rows. Revoked rows are retained for 24 hours unless their absolute
expiry is sooner.

The authenticated `GET /users/csrf` endpoint returns the synchronizer token to
the frontend and sends `Cache-Control: no-store`. The token is derived using
HMAC-SHA256 from the independent random session token, and only its SHA-256
digest is stored. The frontend keeps the value in memory and sends it as
`X-CSRF-Token` on unsafe requests. This derivation allows page reloads and
multiple tabs to retrieve the same token without persisting the CSRF token in
plaintext. All unsafe requests require an exact configured browser origin or
a same-host origin using the configured cookie scheme. Missing and `null`
Origin values are rejected. GET, HEAD and OPTIONS do not require Origin or
CSRF tokens.

The default production cookie is named `__Host-quotivus_session`, and requires
`Secure`, `HttpOnly`, `SameSite=Lax`, `Path=/`, and no Domain attribute.
Development Compose explicitly uses the host-only `quotivus_session` cookie
without `Secure` for HTTP localhost. Production configuration fails at startup
if Secure or the `__Host-` prefix is disabled.

| Environment setting | Default | Meaning |
| --- | --- | --- |
| `APP_ENV` | `production` | `production` enforces HTTPS cookie defaults; local Compose sets `development` |
| `SESSION_COOKIE_SECURE` | true in production, false in development | Require HTTPS cookie transport; production cannot disable it |
| `SESSION_COOKIE_NAME` | `__Host-quotivus_session` in production; `quotivus_session` in local HTTP dev | Host-only session cookie name |
| `SESSION_ALLOWED_ORIGINS` | empty | Comma-separated exact browser origins; same-origin requests are accepted based on Host and cookie scheme |
| `SESSION_IDLE_TIMEOUT_SECONDS` | 1800 | Maximum idle duration |
| `SESSION_ABSOLUTE_TIMEOUT_SECONDS` | 43200 | Fixed maximum session lifetime |
| `SESSION_ACTIVITY_UPDATE_INTERVAL_SECONDS` | 60 | Minimum interval between activity writes |
| `SESSION_CLEANUP_PROBABILITY` | 0.01 | Per-login chance to run bounded cleanup |
| `SESSION_CLEANUP_BATCH_SIZE` | 500 | Maximum session rows deleted per cleanup |
| `SESSION_REVOKED_RETENTION_SECONDS` | 86400 | Retention for revoked sessions before cleanup |

`SESSION_ALLOWED_ORIGINS` must contain exact origins without paths or
wildcards. The local Compose origin is `http://localhost:5173`. Production is
currently same-origin through Caddy, so an explicit cross-origin entry is not
needed. If that deployment topology changes, configure and review the exact
frontend origin before enabling it. Credentialed CORS uses only this exact
list and a narrow method/header set.

There is no refresh token, JWT, server-side browser session ID, MFA, password
reset flow, or session/device management UI. Existing JWTs are intentionally no
longer accepted; users need to sign in again after this version is deployed.

## Frontend handling

The browser stores no authentication credential in localStorage,
sessionStorage, or a readable cookie. Axios sends cookies with requests, loads
the CSRF token into module memory after reload, attaches the CSRF header to
unsafe requests, and clears authenticated UI state on 401. Logout calls the
server before clearing UI state. Error handlers use status codes and do not log
Axios request configurations or full error objects.

## Rate-limit configuration

| Environment setting | Default | Meaning |
| --- | ---: | --- |
| `AUTH_LOGIN_IP_LIMIT` | 30 | Login attempts per client IP window |
| `AUTH_LOGIN_ACCOUNT_LIMIT` | 10 | Login attempts per normalized account identifier |
| `AUTH_SIGNUP_IP_LIMIT` | 5 | Signup attempts per client IP window |
| `AUTH_LOGIN_WINDOW_SECONDS` | 900 | Login counter window |
| `AUTH_SIGNUP_WINDOW_SECONDS` | 3600 | Signup counter window |
| `AUTH_RATE_LIMIT_BASE_DELAY_SECONDS` | 1 | Initial progressive cooldown |
| `AUTH_RATE_LIMIT_MAX_DELAY_SECONDS` | 300 | Maximum cooldown; no permanent lockout is stored |
| `AUTH_RATE_LIMIT_CLEANUP_PROBABILITY` | 0.01 | Per-request chance to remove up to 500 expired counters |
| `AUTH_RATE_LIMIT_HMAC_KEY` | required in production | Dedicated stable HMAC key for rate-limit identifiers; development may fall back to `SECRET_KEY` |
| `TRUSTED_PROXY_CIDRS` | empty | Socket-peer CIDRs authorized to supply `X-Forwarded-For` |

Do not log passwords, hashes, session cookies, CSRF tokens, or credential-bearing
request data. Keep signing and HMAC secrets in the environment or secret
provider; never commit their values. This implementation is local development
work and requires separate deployment review before production use.

Production requires both `SECRET_KEY` and `AUTH_RATE_LIMIT_HMAC_KEY`. Generate
each independently with a cryptographically secure random generator (for
example, run `python -c "import secrets; print(secrets.token_urlsafe(48))"`
twice) and store them directly in the deployment secret provider. They must be
different values so compromise or rotation of one purpose does not also expose
the other. Startup enforces a minimum of 32 bytes and rejects identical values;
it cannot determine whether arbitrary strings have sufficient entropy. Do not
reuse one generated value for both settings or place either value in source
control, command logs, or deployment reports.
