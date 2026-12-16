from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from pydantic import BaseModel
from typing import List
from urllib.parse import urlsplit
import uvicorn
from routers import quote, author, collection, user
import session_config
from database import engine

app = FastAPI()
app.include_router(quote.router)
app.include_router(author.router)
app.include_router(collection.router)
app.include_router(user.router)


@app.exception_handler(RequestValidationError)
async def sanitized_validation_error(_request, exc: RequestValidationError):
    # Pydantic v2 error objects include submitted input values by default. Keep
    # useful validation locations/messages while never echoing passwords or
    # other credential-bearing request fields in API responses.
    safe_errors = [
        {key: error[key] for key in ("loc", "msg", "type") if key in error}
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": safe_errors})

origins = list(session_config.SESSION_ALLOWED_ORIGINS)

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-CSRF-Token"],
)


@app.get("/healthz", include_in_schema=False)
def healthz():
    """Unauthenticated readiness probe; do not disclose dependency details."""
    try:
        with engine.connect() as connection:
            connection.execute(
                text(
                    'SELECT 1 FROM "User" CROSS JOIN auth_sessions '
                    "CROSS JOIN auth_rate_limits LIMIT 0"
                )
            )
    except SQLAlchemyError:
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return {"status": "ok"}


@app.middleware("http")
async def enforce_browser_origin(request, call_next):
    if request.method.upper() not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        valid = origin in session_config.SESSION_ALLOWED_ORIGINS
        if origin and not valid and origin != "null":
            try:
                parsed = urlsplit(origin)
                expected_scheme = "https" if session_config.SESSION_COOKIE_SECURE else "http"
                host = request.headers.get("host", "").lower()
                valid = (
                    parsed.scheme == expected_scheme
                    and parsed.netloc.lower() == host
                    and not parsed.username
                    and not parsed.password
                    and parsed.path in {"", "/"}
                    and not parsed.query
                    and not parsed.fragment
                )
            except ValueError:
                valid = False
        if not valid:
            return JSONResponse(status_code=403, content={"detail": "Invalid request origin"})
    return await call_next(request)


# homepage
@app.get("/", tags=["Default"])
def home():
    return {"message": "Home page works"}


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
