from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
import time
import bcrypt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import and_, or_, select, update, delete
from sqlalchemy.orm import Session
from database import get_db
import models
import session_config

# Password hashing and opaque server-side session authentication.

ARGON2_TIME_COST = 2
ARGON2_MEMORY_COST_KIB = 19 * 1024
ARGON2_PARALLELISM = 1
PASSWORD_MIN_CHARS = 15
PASSWORD_MAX_CHARS = 128
PASSWORD_MAX_UTF8_BYTES = 512

_argon2 = PasswordHasher(
    time_cost=ARGON2_TIME_COST,
    memory_cost=ARGON2_MEMORY_COST_KIB,
    parallelism=ARGON2_PARALLELISM,
)


def hash_password(password: str) -> str:
    validate_new_password(password)
    return _argon2.hash(password)


def validate_new_password(password: str) -> None:
    if not isinstance(password, str):
        raise ValueError("Password must be text")
    if len(password) < PASSWORD_MIN_CHARS:
        raise ValueError(f"Password must contain at least {PASSWORD_MIN_CHARS} characters")
    if len(password) > PASSWORD_MAX_CHARS:
        raise ValueError(f"Password must contain at most {PASSWORD_MAX_CHARS} characters")
    if len(password.encode("utf-8")) > PASSWORD_MAX_UTF8_BYTES:
        raise ValueError("Password is too long when encoded as UTF-8")


def _verify_bcrypt_legacy(password: str, hashed_password: str) -> bool:
    try:
        # Older bcrypt/passlib combinations accepted inputs beyond 72 bytes by
        # truncating at the bcrypt boundary. Preserve that only for legacy
        # verification; newly created passwords are never truncated.
        return bcrypt.checkpw(
            password.encode("utf-8")[:72], hashed_password.encode("ascii")
        )
    except (ValueError, TypeError):
        return False


def verify_password(plain_password: str, hashed_password: str) -> bool:
    if hashed_password.startswith(("$2a$", "$2b$", "$2y$")):
        return _verify_bcrypt_legacy(plain_password, hashed_password)
    try:
        return _argon2.verify(hashed_password, plain_password)
    except (VerifyMismatchError, InvalidHashError, VerificationError, TypeError):
        return False


def verify_password_and_update(
    plain_password: str, hashed_password: str
) -> tuple[bool, str | None]:
    if not verify_password(plain_password, hashed_password):
        return False, None
    if hashed_password.startswith(("$2a$", "$2b$", "$2y$")):
        try:
            return True, hash_password(plain_password)
        except ValueError:
            # A legacy password outside the new-password policy remains valid;
            # require a voluntary password change before it can be rehashed.
            return True, None
    try:
        needs_update = _argon2.check_needs_rehash(hashed_password)
    except (InvalidHashError, VerificationError, TypeError):
        return False, None
    return True, hash_password(plain_password) if needs_update else None


# Valid Argon2id dummy used for unknown accounts to avoid a fast lookup-only
# failure path. The value is generated at process startup and is never exposed.
_DUMMY_PASSWORD_HASH = _argon2.hash("quotivus-dummy-authentication-password")


def verify_dummy_password(password: str) -> None:
    try:
        _argon2.verify(_DUMMY_PASSWORD_HASH, password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_session_tokens() -> tuple[str, str]:
    """Return an opaque 256-bit token and a pseudorandom derived CSRF token."""
    raw_token = secrets.token_urlsafe(32)
    return raw_token, csrf_for_session(raw_token)


def csrf_for_session(raw_token: str) -> str:
    # Derivation lets authenticated page reloads retrieve the same token while
    # PostgreSQL stores only its hash. The input is an independent 256-bit CSPRNG token.
    import base64

    digest = hmac.new(raw_token.encode("ascii"), b"quotivus-csrf-v1", hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def create_session(db: Session, user: models.User, old_token: str | None = None):
    now = utc_now()
    if old_token:
        db.execute(
            update(models.AuthSession)
            .where(
                models.AuthSession.token_hash == token_hash(old_token),
                models.AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
    raw_token, csrf_token = new_session_tokens()
    record = models.AuthSession(
        token_hash=token_hash(raw_token),
        user_id=user.id,
        created_at=now,
        last_activity_at=now,
        expires_at=now + timedelta(seconds=session_config.SESSION_ABSOLUTE_TIMEOUT_SECONDS),
        csrf_token_hash=token_hash(csrf_token),
    )
    db.add(record)
    # Opportunistic cleanup is bounded and deletes only expired, idle-expired,
    # or sufficiently old revoked rows. It cannot touch active sessions.
    if secrets.randbelow(1_000_000) < int(session_config.SESSION_CLEANUP_PROBABILITY * 1_000_000):
        cleanup_sessions(db, now=now)
    return raw_token, csrf_token, record


def cleanup_sessions(db: Session, now: datetime | None = None) -> int:
    now = now or utc_now()
    idle_cutoff = now - timedelta(seconds=session_config.SESSION_IDLE_TIMEOUT_SECONDS)
    revoked_cutoff = now - timedelta(seconds=session_config.SESSION_REVOKED_RETENTION_SECONDS)
    stale_hashes = select(models.AuthSession.token_hash).where(
        or_(
            models.AuthSession.expires_at <= now,
            models.AuthSession.last_activity_at <= idle_cutoff,
            and_(models.AuthSession.revoked_at.is_not(None), models.AuthSession.revoked_at <= revoked_cutoff),
        )
    ).order_by(models.AuthSession.expires_at).limit(session_config.SESSION_CLEANUP_BATCH_SIZE)
    result = db.execute(delete(models.AuthSession).where(models.AuthSession.token_hash.in_(stale_hashes)))
    return result.rowcount or 0


_AUTH_FAILURE = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Authentication required",
)


def get_current_user(request: Request, db: Session = Depends(get_db)):
    raw_token = request.cookies.get(session_config.SESSION_COOKIE_NAME)
    if not raw_token:
        raise _AUTH_FAILURE
    now = utc_now()
    record, user = db.execute(
        select(models.AuthSession, models.User)
        .join(models.User, models.User.id == models.AuthSession.user_id)
        .where(models.AuthSession.token_hash == token_hash(raw_token))
        .with_for_update()
    ).one_or_none() or (None, None)
    if record is None or user is None or record.revoked_at is not None:
        raise _AUTH_FAILURE
    # SQLite drops tzinfo on round-trip; interpret its stored UTC timestamps as UTC.
    expires_at = _as_utc(record.expires_at)
    last_activity = _as_utc(record.last_activity_at)
    if expires_at <= now or last_activity <= now - timedelta(seconds=session_config.SESSION_IDLE_TIMEOUT_SECONDS):
        raise _AUTH_FAILURE

    if last_activity <= now - timedelta(seconds=session_config.SESSION_ACTIVITY_UPDATE_INTERVAL_SECONDS):
        result = db.execute(
            update(models.AuthSession)
            .where(
                models.AuthSession.token_hash == record.token_hash,
                models.AuthSession.revoked_at.is_(None),
                models.AuthSession.expires_at > now,
                models.AuthSession.last_activity_at > now - timedelta(seconds=session_config.SESSION_IDLE_TIMEOUT_SECONDS),
            )
            .values(last_activity_at=now)
        )
        if result.rowcount != 1:
            db.rollback()
            raise _AUTH_FAILURE
        db.commit()
    request.state.auth_session = record
    return user


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def require_csrf(request: Request, _user=Depends(get_current_user)) -> None:
    record = getattr(request.state, "auth_session", None)
    supplied = request.headers.get("X-CSRF-Token", "")
    if record is None or not supplied:
        raise HTTPException(status_code=403, detail="CSRF validation failed")
    if not hmac.compare_digest(token_hash(supplied), record.csrf_token_hash):
        raise HTTPException(status_code=403, detail="CSRF validation failed")


def get_current_admin(
    current_user: models.User = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
):
    if current_user.role != "admin":
        raise HTTPException(
            status_code=403,
            detail="Admin privileges required",
        )

    return current_user
