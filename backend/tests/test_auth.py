import bcrypt
import pytest
from argon2 import extract_parameters
from fastapi import HTTPException

import auth
import models
import rate_limit


def _signup(client, email="person@example.com", password="correct-horse-battery"):
    return client.post("/users/signup", json={"email": email, "password": password})


def _login(client, email="person@example.com", password="correct-horse-battery"):
    return client.post("/users/login", data={"username": email, "password": password})


def test_healthz_is_unauthenticated_and_returns_only_readiness(
    client, db_session, monkeypatch
):
    import main

    monkeypatch.setattr(main, "engine", db_session.bind)
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_healthz_hides_database_failure_details(client, monkeypatch):
    from sqlalchemy.exc import OperationalError
    import main

    class BrokenEngine:
        def connect(self):
            raise OperationalError("connection", {}, Exception("private detail"))

    monkeypatch.setattr(main, "engine", BrokenEngine())
    response = client.get("/healthz")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert "private detail" not in response.text


def test_new_passwords_use_argon2id_and_verify():
    encoded = auth.hash_password("correct-horse-battery")
    parameters = extract_parameters(encoded)
    assert encoded.startswith("$argon2id$")
    assert parameters.time_cost == 2
    assert parameters.memory_cost == 19 * 1024
    assert parameters.parallelism == 1
    assert auth.verify_password("correct-horse-battery", encoded)
    assert not auth.verify_password("wrong-password", encoded)


def test_legacy_bcrypt_verifies_and_is_rehashed_after_successful_login(client, db_session):
    password = "legacy-password-that-is-long-enough"
    legacy_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=4)).decode()
    db_session.add(
        models.User(
            email="legacy@example.com", hashed_password=legacy_hash, role="user"
        )
    )
    db_session.commit()

    assert auth.verify_password(password, legacy_hash)
    assert not auth.verify_password("incorrect-password-value", legacy_hash)

    response = client.post(
        "/users/login",
        data={"username": "legacy@example.com", "password": password},
    )
    assert response.status_code == 200
    assert "access_token" not in response.json()
    assert response.cookies.get("quotivus_session")
    upgraded = db_session.query(models.User).filter_by(
        email="legacy@example.com"
    ).one()
    assert upgraded.hashed_password.startswith("$argon2id$")
    assert auth.verify_password(password, upgraded.hashed_password)


def test_legacy_bcrypt_longer_than_72_bytes_preserves_truncation_compatibility():
    historical = ("a" * 72) + "first historical suffix"
    legacy_hash = bcrypt.hashpw(historical.encode()[:72], bcrypt.gensalt(rounds=4)).decode()
    assert auth.verify_password(historical, legacy_hash)
    # This compatibility is limited to already stored bcrypt hashes.
    assert auth.verify_password(("a" * 72) + "different suffix", legacy_hash)
    new_password = "a" * 72 + "new suffix"
    new_hash = auth.hash_password(new_password)
    assert new_hash.startswith("$argon2id$")
    assert auth.verify_password(new_password, new_hash)
    assert not auth.verify_password("a" * 72 + "different suffix", new_hash)


def test_legacy_password_outside_new_policy_remains_login_compatible(client, db_session):
    password = "legacy-short"
    legacy_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=4)).decode()
    db_session.add(
        models.User(
            email="short-legacy@example.com",
            hashed_password=legacy_hash,
            role="user",
        )
    )
    db_session.commit()

    response = client.post(
        "/users/login",
        data={"username": "short-legacy@example.com", "password": password},
    )
    assert response.status_code == 200
    assert (
        db_session.query(models.User)
        .filter_by(email="short-legacy@example.com")
        .one()
        .hashed_password
        == legacy_hash
    )


@pytest.mark.parametrize(
    "password",
    ["short", "x" * (auth.PASSWORD_MAX_CHARS + 1), "水" * (auth.PASSWORD_MAX_CHARS + 1)],
)
def test_new_password_limits_count_characters(password):
    with pytest.raises(ValueError):
        auth.validate_new_password(password)


def test_new_password_limits_accept_unicode_and_utf8_maximum():
    password = "水" * auth.PASSWORD_MAX_CHARS
    assert len(password) == auth.PASSWORD_MAX_CHARS
    assert len(password.encode("utf-8")) <= auth.PASSWORD_MAX_UTF8_BYTES
    assert auth.verify_password(password, auth.hash_password(password))


def test_invalid_login_is_generic_for_unknown_and_incorrect_password(client):
    _signup(client)
    missing = client.post(
        "/users/login",
        data={"username": "missing@example.com", "password": "wrong-password"},
    )
    incorrect = client.post(
        "/users/login",
        data={"username": "person@example.com", "password": "wrong-password"},
    )
    assert missing.status_code == incorrect.status_code == 401
    assert missing.json() == incorrect.json() == {"detail": "Invalid email or password"}


def test_unknown_login_uses_dummy_hash_verification(client, monkeypatch):
    calls = []
    original = auth.verify_dummy_password
    monkeypatch.setattr(auth, "verify_dummy_password", lambda value: calls.append(value))
    response = client.post(
        "/users/login",
        data={"username": "missing@example.com", "password": "wrong-password"},
    )
    assert response.status_code == 401
    assert calls == ["wrong-password"]
    monkeypatch.setattr(auth, "verify_dummy_password", original)


def test_signup_duplicate_and_new_account_share_response(client):
    first = _signup(client)
    duplicate = _signup(client)
    assert first.status_code == duplicate.status_code == 202
    assert first.json() == duplicate.json()
    assert first.json() == {
        "message": "If the address can be registered, account setup can continue."
    }


def test_invalid_signup_password_is_not_echoed_in_validation_response(client):
    secret_input = "SENSITIVE"
    response = client.post(
        "/users/signup",
        json={"email": "validation@example.com", "password": secret_input},
    )
    assert response.status_code == 422
    assert secret_input not in response.text
    assert '"input"' not in response.text


def test_duplicate_signup_still_performs_password_hash_work(client, monkeypatch):
    _signup(client)
    calls = []
    original = auth.hash_password

    def record_hash(password):
        calls.append(password)
        return original(password)

    monkeypatch.setattr(auth, "hash_password", record_hash)
    _signup(client)
    assert calls == ["correct-horse-battery"]


def test_signup_normalizes_email_and_preserves_user_schema(client, db_session):
    response = _signup(client, "  Person@example.com  ")
    assert response.status_code == 202
    user = db_session.query(models.User).one()
    assert user.email == "person@example.com"
    assert user.role == "user"
    assert user.hashed_password.startswith("$argon2id$")
    assert "hashed_password" not in response.json()


def test_login_is_case_insensitive_for_legacy_email_storage(client, db_session):
    password = "legacy-password-long-enough"
    db_session.add(
        models.User(
            email="Mixed.Case@example.com",
            hashed_password=auth.hash_password(password),
            role="user",
        )
    )
    db_session.commit()
    response = client.post(
        "/users/login",
        data={"username": "mixed.case@example.com", "password": password},
    )
    assert response.status_code == 200


def test_login_and_signup_rate_limits_and_retry_after(client, monkeypatch):
    monkeypatch.setattr(rate_limit, "LOGIN_IP_LIMIT", 1)
    monkeypatch.setattr(rate_limit, "SIGNUP_IP_LIMIT", 1)
    monkeypatch.setattr(rate_limit, "BASE_DELAY_SECONDS", 1)
    monkeypatch.setattr(rate_limit, "MAX_DELAY_SECONDS", 8)
    monkeypatch.setattr(rate_limit, "CLEANUP_PROBABILITY", 0)

    first_login = client.post(
        "/users/login", data={"username": "unknown@example.com", "password": "x"}
    )
    second_login = client.post(
        "/users/login", data={"username": "another@example.com", "password": "x"}
    )
    assert first_login.status_code == 401
    assert second_login.status_code == 429
    assert int(second_login.headers["retry-after"]) >= 1

    first_signup = _signup(client, "first@example.com")
    second_signup = _signup(client, "second@example.com")
    assert first_signup.status_code == 202
    assert second_signup.status_code == 429
    assert int(second_signup.headers["retry-after"]) >= 1


def test_login_rate_limit_is_also_keyed_by_normalized_account(client, monkeypatch):
    monkeypatch.setattr(rate_limit, "LOGIN_IP_LIMIT", 100)
    monkeypatch.setattr(rate_limit, "LOGIN_ACCOUNT_LIMIT", 1)
    monkeypatch.setattr(rate_limit, "CLEANUP_PROBABILITY", 0)
    first = client.post(
        "/users/login",
        data={"username": "Target@example.com", "password": "wrong-password"},
    )
    second = client.post(
        "/users/login",
        data={"username": "target@example.com", "password": "wrong-password"},
    )
    assert first.status_code == 401
    assert second.status_code == 429


def test_rate_limit_database_failure_fails_closed(client, db_session):
    db_session.execute(__import__("sqlalchemy").text("DROP TABLE auth_rate_limits"))
    db_session.commit()
    response = client.post(
        "/users/login", data={"username": "unknown@example.com", "password": "x"}
    )
    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"


def test_forwarded_header_is_ignored_from_untrusted_peer(monkeypatch):
    from starlette.requests import Request

    monkeypatch.setattr(rate_limit, "_TRUSTED_PROXIES", ())
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/users/login",
            "headers": [(b"x-forwarded-for", b"203.0.113.44")],
            "client": ("198.51.100.27", 12345),
            "server": ("testserver", 80),
            "scheme": "http",
            "query_string": b"",
        }
    )
    assert rate_limit.client_ip(request) == "198.51.100.27"


def test_forwarded_header_used_only_for_explicitly_trusted_proxy(monkeypatch):
    import ipaddress
    from starlette.requests import Request

    monkeypatch.setattr(
        rate_limit,
        "_TRUSTED_PROXIES",
        (ipaddress.ip_network("10.0.0.0/8"),),
    )
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/users/login",
            "headers": [(b"x-forwarded-for", b"203.0.113.44, 10.1.2.3")],
            "client": ("10.1.2.4", 12345),
            "server": ("testserver", 80),
            "scheme": "http",
            "query_string": b"",
        }
    )
    assert rate_limit.client_ip(request) == "203.0.113.44"


def test_protected_endpoints_and_admin_authorization(client, admin_user):
    csrf = client.get("/users/csrf").json()["csrf_token"]
    response = client.post(
        "/authors/",
        json={"name": "Test Author"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 201


def test_authentication_errors_do_not_log_credentials(client, caplog):
    password = "sensitive-login-password"
    client.post(
        "/users/login",
        data={"username": "private@example.com", "password": password},
    )
    assert password not in caplog.text


def test_unauthenticated_access_is_rejected(client):
    response = client.post("/authors/", json={"name": "Test Author"})
    assert response.status_code == 401


def test_login_issues_only_hashed_opaque_session_and_cookie_attributes(client, db_session):
    _signup(client)
    response = _login(client)
    assert response.status_code == 200
    assert response.json()["email"] == "person@example.com"
    assert "access_token" not in response.json()
    raw = response.cookies["quotivus_session"]
    assert len(raw) >= 43
    row = db_session.query(models.AuthSession).one()
    assert row.token_hash == auth.token_hash(raw)
    assert raw not in row.token_hash
    cookie = response.headers["set-cookie"]
    assert "httponly" in cookie.lower() and "path=/" in cookie.lower()
    assert "samesite=lax" in cookie.lower() and "domain=" not in cookie.lower()
    assert "secure" not in cookie.lower()  # explicit local HTTP development mode
    assert client.get("/users/me").json()["email"] == "person@example.com"
    csrf = client.get("/users/csrf")
    assert csrf.status_code == 200
    assert csrf.headers["cache-control"] == "no-store"
    assert csrf.json()["csrf_token"]


def test_invalid_and_expired_sessions_are_rejected(client, db_session):
    from datetime import timedelta

    assert client.get("/users/me").status_code == 401
    client.cookies.set("quotivus_session", "unknown-session-token")
    assert client.get("/users/me").status_code == 401
    client.cookies.clear()
    _signup(client)
    _login(client)
    row = db_session.query(models.AuthSession).one()
    row.expires_at = auth.utc_now() - timedelta(seconds=1)
    db_session.commit()
    assert client.get("/users/me").status_code == 401


def test_idle_expiry_logout_revocation_and_cookie_clearing(client, db_session):
    from datetime import timedelta
    import session_config

    _signup(client)
    login = _login(client)
    raw = login.cookies["quotivus_session"]
    csrf = client.get("/users/csrf").json()["csrf_token"]
    row = db_session.query(models.AuthSession).one()
    row.last_activity_at = auth.utc_now() - timedelta(
        seconds=session_config.SESSION_IDLE_TIMEOUT_SECONDS + 1
    )
    db_session.commit()
    assert client.get("/users/me").status_code == 401
    logout = client.post("/users/logout", headers={"X-CSRF-Token": csrf})
    assert logout.status_code == 204
    assert "max-age=0" in logout.headers["set-cookie"].lower()
    client.cookies.set("quotivus_session", raw)
    assert client.get("/users/me").status_code == 401


def test_login_rotation_logout_and_logout_all_revoke_copied_cookies(client, db_session):
    from fastapi.testclient import TestClient
    from main import app

    _signup(client)
    first = _login(client)
    old_token = first.cookies["quotivus_session"]
    second = _login(client)
    new_token = second.cookies["quotivus_session"]
    assert old_token != new_token
    other = TestClient(app, headers={"Origin": "http://localhost:5173"})
    other.cookies.set("quotivus_session", old_token)
    assert other.get("/users/me").status_code == 401
    csrf = client.get("/users/csrf").json()["csrf_token"]
    assert client.post("/users/logout", headers={"X-CSRF-Token": csrf}).status_code == 204
    other.cookies.set("quotivus_session", new_token)
    assert other.get("/users/me").status_code == 401

    third = _login(client)
    current_token = third.cookies["quotivus_session"]
    other.cookies.set("quotivus_session", current_token)
    csrf = client.get("/users/csrf").json()["csrf_token"]
    assert client.post("/users/logout-all").status_code == 403
    assert client.post("/users/logout-all", headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert client.post("/users/logout-all", headers={"X-CSRF-Token": csrf}).status_code == 204
    assert other.get("/users/me").status_code == 401
    other.close()


def test_login_replaces_untrusted_pre_authentication_cookie(client, db_session):
    _signup(client)
    attacker_chosen_cookie = "attacker-controlled-session-id"
    client.cookies.set("quotivus_session", attacker_chosen_cookie)

    response = _login(client)
    assert response.status_code == 200
    new_cookie = response.cookies["quotivus_session"]
    assert new_cookie != attacker_chosen_cookie
    assert db_session.query(models.AuthSession).count() == 1
    assert db_session.query(models.AuthSession).one().token_hash == auth.token_hash(new_cookie)

    from fastapi.testclient import TestClient
    from main import app

    other = TestClient(app, headers={"Origin": "http://localhost:5173"})
    other.cookies.set("quotivus_session", attacker_chosen_cookie)
    assert other.get("/users/me").status_code == 401
    other.close()


def test_csrf_and_origin_are_required_for_cookie_authenticated_mutations(client, db_session):
    _signup(client)
    user = db_session.query(models.User).one()
    user.role = "admin"
    db_session.commit()
    _login(client)
    assert client.post("/authors/", json={"name": "Missing CSRF"}).status_code == 403
    csrf = client.get("/users/csrf").json()["csrf_token"]
    assert client.post("/authors/", json={"name": "Wrong CSRF"}, headers={"X-CSRF-Token": "invalid"}).status_code == 403
    assert client.post("/authors/", json={"name": "Bad Origin"}, headers={"X-CSRF-Token": csrf, "Origin": "https://attacker.example"}).status_code == 403
    assert client.get("/").status_code == 200
    assert client.post("/authors/", json={"name": "Valid CSRF"}, headers={"X-CSRF-Token": csrf}).status_code == 201


def test_role_downgrade_applies_immediately(client, db_session):
    _signup(client)
    user = db_session.query(models.User).one()
    user.role = "admin"
    db_session.commit()
    _login(client)
    csrf = client.get("/users/csrf").json()["csrf_token"]
    assert client.post("/authors/", json={"name": "Before downgrade"}, headers={"X-CSRF-Token": csrf}).status_code == 201
    user.role = "user"
    db_session.commit()
    assert client.post("/authors/", json={"name": "After downgrade"}, headers={"X-CSRF-Token": csrf}).status_code == 403
