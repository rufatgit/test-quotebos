from datetime import timedelta
import hmac
from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlalchemy import func, or_, update, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from fastapi.params import Depends
from database import get_db
import models, auth, schemas
import session_config
from fastapi.security import OAuth2PasswordRequestForm
from rate_limit import enforce_login_limit, enforce_signup_limit, normalize_account_identifier

router = APIRouter(tags=["Users"], prefix="/users")


@router.post(
    "/signup", status_code=status.HTTP_202_ACCEPTED, response_model=schemas.SignupResult
)
def signup(
    payload: schemas.UserCreate,
    request: Request,
    db: Session = Depends(get_db),
):
    enforce_signup_limit(db, request)
    email = normalize_account_identifier(str(payload.email))
    # Hash on both new and duplicate submissions to reduce timing differences.
    hashed_pw = auth.hash_password(payload.password)
    existing_user = db.query(models.User.id).filter(
        func.lower(models.User.email) == email
    ).first()
    if not existing_user:
        # Rely on the database default so the runtime role can insert only the
        # email and password hash, never choose an account role.
        new_user = models.User(email=email, hashed_password=hashed_pw)
        db.add(new_user)
        try:
            db.commit()
        except IntegrityError:
            # A concurrent signup may win the unique constraint. Keep the
            # response indistinguishable from both successful and duplicate cases.
            db.rollback()
    return {"message": "If the address can be registered, account setup can continue."}


@router.post("/login", response_model=schemas.DisplayUser)
def login(
    request: Request,
    response: Response,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    raw_email = form_data.username.strip()
    normalized_email = normalize_account_identifier(raw_email)
    enforce_login_limit(db, request, normalized_email)
    matching_users = (
        db.query(models.User)
        .filter(
            or_(
                models.User.email == raw_email,
                func.lower(models.User.email) == normalized_email,
            )
        )
        .limit(2)
        .all()
    )
    # Ambiguous legacy case variants are never merged or selected arbitrarily.
    user = matching_users[0] if len(matching_users) == 1 else None

    if user is None:
        auth.verify_dummy_password(form_data.password)
        raise HTTPException(status_code=401, detail="Invalid email or password")

    valid, upgraded_hash = auth.verify_password_and_update(
        form_data.password, user.hashed_password
    )
    if not valid:
        raise HTTPException(status_code=401, detail="Invalid email or password")

    if upgraded_hash:
        user.hashed_password = upgraded_hash
    old_token = request.cookies.get(session_config.SESSION_COOKIE_NAME)
    raw_token, csrf_token, record = auth.create_session(db, user, old_token)
    db.commit()
    expires_at = auth._as_utc(record.expires_at)
    response.set_cookie(
        key=session_config.SESSION_COOKIE_NAME,
        value=raw_token,
        max_age=max(0, int((expires_at - auth.utc_now()).total_seconds())),
        expires=expires_at,
        httponly=True,
        secure=session_config.SESSION_COOKIE_SECURE,
        samesite="lax",
        path="/",
    )
    # CSRF token is intentionally delivered only by its authenticated endpoint.
    del csrf_token
    return user


@router.get("/me", response_model=schemas.DisplayUser)
def get_me(
    current_user: models.User = Depends(auth.get_current_user),
):
    return current_user


@router.get("/csrf", response_model=schemas.CsrfToken)
def get_csrf_token(
    request: Request,
    response: Response,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    record = request.state.auth_session
    csrf_token = auth.csrf_for_session(
        request.cookies[session_config.SESSION_COOKIE_NAME]
    )
    if not hmac.compare_digest(auth.token_hash(csrf_token), record.csrf_token_hash):
        raise HTTPException(status_code=401, detail="Authentication required")
    response.headers["Cache-Control"] = "no-store"
    return {"csrf_token": csrf_token}


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    raw_token = request.cookies.get(session_config.SESSION_COOKIE_NAME)
    if raw_token:
        record = db.execute(
            select(models.AuthSession).where(
                models.AuthSession.token_hash == auth.token_hash(raw_token)
            )
        ).scalar_one_or_none()
        if record is not None and record.revoked_at is None:
            now = auth.utc_now()
            is_live = (
                auth._as_utc(record.expires_at) > now
                and auth._as_utc(record.last_activity_at)
                > now - timedelta(seconds=session_config.SESSION_IDLE_TIMEOUT_SECONDS)
            )
            if is_live:
                supplied = request.headers.get("X-CSRF-Token", "")
                if not supplied or not hmac.compare_digest(
                    auth.token_hash(supplied), record.csrf_token_hash
                ):
                    raise HTTPException(status_code=403, detail="CSRF validation failed")
                record.revoked_at = now
                db.commit()
    _clear_session_cookie(response)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
def logout_all(
    response: Response,
    current_user: models.User = Depends(auth.get_current_user),
    _csrf: None = Depends(auth.require_csrf),
    db: Session = Depends(get_db),
):
    db.execute(
        update(models.AuthSession)
        .where(
            models.AuthSession.user_id == current_user.id,
            models.AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=auth.utc_now())
    )
    db.commit()
    _clear_session_cookie(response)


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=session_config.SESSION_COOKIE_NAME,
        path="/",
        secure=session_config.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="lax",
    )
