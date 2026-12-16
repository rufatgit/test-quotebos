"""Test configuration that makes database access local and disposable."""

import os

# Set these before importing application modules so tests never use the
# developer's database configuration. The client fixture below creates schema
# only on its isolated in-memory SQLite engine.
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["SECRET_KEY"] = "quotivus-test-only-secret-key-not-for-use"
os.environ["APP_ENV"] = "development"
os.environ["SESSION_COOKIE_SECURE"] = "false"
os.environ["SESSION_COOKIE_NAME"] = "quotivus_session"
os.environ["SESSION_ALLOWED_ORIGINS"] = "http://localhost:5173"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

import database
import models
from main import app


@pytest.fixture
def client():
    # One in-memory SQLite connection per test; no files, network services, or
    # existing development database are used.
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    models.Base.metadata.create_all(bind=test_engine)
    TestingSessionLocal = database.sessionmaker(
        autocommit=False, autoflush=False, bind=test_engine
    )

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    original_overrides = app.dependency_overrides.copy()
    app.dependency_overrides[database.get_db] = override_get_db
    try:
        with TestClient(app, headers={"Origin": "http://localhost:5173"}) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        test_engine.dispose()


@pytest.fixture
def db_session(client):
    """Expose the same isolated database session used by request overrides."""
    session_generator = app.dependency_overrides[database.get_db]()
    db = next(session_generator)
    try:
        yield db
    finally:
        session_generator.close()


@pytest.fixture
def admin_user(client, db_session):
    """Create an administrator only inside this test's in-memory database."""
    response = client.post(
        "/users/signup",
        json={
            "email": "admin-test@example.com",
            "password": "test-password-123",
        },
    )
    assert response.status_code == 202
    # Promote the test fixture using the isolated DB dependency; no real
    # administrator account is created or persisted.
    user = db_session.query(models.User).filter_by(
        email="admin-test@example.com"
    ).one()
    user.role = "admin"
    db_session.commit()
    response = client.post(
        "/users/login",
        data={
            "username": "admin-test@example.com",
            "password": "test-password-123",
        },
    )
    assert response.status_code == 200
    return client
