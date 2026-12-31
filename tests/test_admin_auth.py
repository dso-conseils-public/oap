"""Authentification admin unique depuis la config (étape 5 du plan, reprise d'oap-mandate)."""

from datetime import datetime, timedelta, timezone

import bcrypt
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from instance.src.routers import security
from instance.src.security import auth
from instance.src.security.auth import require_admin
from instance.src.tools.middleware import CustomSessionMiddleware
from instance.src.tools.session import SessionData, verifier


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in ("OAP_ADMIN_USERNAME", "OAP_ADMIN_PASSWORD", "OAP_ADMIN_PASSWORD_HASH"):
        monkeypatch.delenv(var, raising=False)
    security._login_failures.clear()
    yield
    security._login_failures.clear()


def _app_with_protected_route():
    app = FastAPI()
    app.add_middleware(CustomSessionMiddleware)
    app.include_router(security.security)

    @app.get("/protected")
    def protected(session: SessionData = Depends(require_admin)):
        return {"username": session.username, "role": session.role}

    # base_url https : le cookie de session est Secure (session.py), il faut un schéma https pour le renvoyer.
    return TestClient(app, base_url="https://testserver")


def test_admin_disabled_without_env():
    assert not auth.admin_enabled()
    assert not auth.check_admin_credentials("admin", "x")


def test_admin_credentials_with_plain_password(monkeypatch):
    monkeypatch.setenv("OAP_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("OAP_ADMIN_PASSWORD", "secret")
    assert auth.admin_enabled()
    assert auth.check_admin_credentials("admin", "secret")
    assert not auth.check_admin_credentials("admin", "wrong")
    assert not auth.check_admin_credentials("other", "secret")


def test_admin_credentials_with_bcrypt_hash(monkeypatch):
    monkeypatch.setenv("OAP_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("OAP_ADMIN_PASSWORD_HASH", bcrypt.hashpw(b"secret", bcrypt.gensalt()).decode())
    assert auth.admin_enabled()
    assert auth.check_admin_credentials("admin", "secret")
    assert not auth.check_admin_credentials("admin", "wrong")


def test_invalid_bcrypt_hash_is_rejected(monkeypatch):
    monkeypatch.setenv("OAP_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("OAP_ADMIN_PASSWORD_HASH", "not-a-bcrypt-hash")
    assert not auth.check_admin_credentials("admin", "secret")


def test_users_table_and_setup_are_no_longer_used():
    # La table users reste en base mais n'est plus consultée par le routeur security.
    assert not hasattr(security, "count_users")
    assert not hasattr(security, "create_user")
    paths = {route.path for route in security.security.routes}
    assert "/setup" not in paths
    assert "/session/bootstrap" not in paths


def test_require_admin_403_when_no_admin_configured():
    client = _app_with_protected_route()
    assert client.get("/protected").status_code == 403


def test_require_admin_401_when_anonymous(monkeypatch):
    monkeypatch.setenv("OAP_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("OAP_ADMIN_PASSWORD", "secret")
    client = _app_with_protected_route()
    assert client.get("/protected").status_code == 401


def test_login_then_admin_access_then_logout(monkeypatch):
    monkeypatch.setenv("OAP_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("OAP_ADMIN_PASSWORD", "secret")
    client = _app_with_protected_route()
    response = client.post("/login", data={
        "username_input": "admin", "password_input": "secret", "nextUrl": "/app/",
    }, follow_redirects=False)
    assert response.status_code == 302
    assert client.get("/protected").json() == {"username": "admin", "role": "admin"}
    client.get("/logout")
    assert client.get("/protected").status_code == 401
    assert client.get("/whoami").json()["role"] == "anonymous"


def test_session_expires_after_max_age():
    fresh = SessionData(username="admin", role="admin")
    old = SessionData(
        username="admin", role="admin",
        created_at=datetime.now(timezone.utc) - timedelta(hours=2),
    )
    assert verifier.verify_session(fresh)
    assert not verifier.verify_session(old)
