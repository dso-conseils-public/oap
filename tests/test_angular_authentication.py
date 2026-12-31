import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from instance.src.routers import root, security
from instance.src.tools.middleware import CustomSessionMiddleware


@pytest.fixture(autouse=True)
def _clear_login_failures():
    security._login_failures.clear()
    yield
    security._login_failures.clear()


def make_client(monkeypatch, tmp_path):
    build = tmp_path / "auth"
    build.mkdir()
    (build / "index.html").write_text("<html>login</html>", encoding="utf-8")
    (build / "main.js").write_text("auth code", encoding="utf-8")
    (build / "private.txt").write_text("private", encoding="utf-8")
    monkeypatch.setattr(security, "AUTH_FRONTEND_PATH", build)
    app = FastAPI()
    app.add_middleware(CustomSessionMiddleware)
    app.include_router(security.security)
    app.include_router(root.root)
    # base_url https : le cookie de session est Secure (session.py), il faut un schéma https pour le renvoyer.
    return TestClient(app, base_url="https://testserver")


def test_auth_assets_are_public_and_frontend_is_anonymous(monkeypatch, tmp_path):
    client = make_client(monkeypatch, tmp_path)
    assert client.get("/auth/login").text == "<html>login</html>"
    assert client.get("/auth/main.js").text == "auth code"
    assert client.get("/auth/private.txt").status_code == 404
    assert client.get("/auth/%2E%2E%2Fprivate.txt").status_code == 404
    assert client.get("/app", follow_redirects=False).status_code == 307


def test_login_redirects_to_angular_and_preserves_return_url(monkeypatch, tmp_path):
    client = make_client(monkeypatch, tmp_path)
    response = client.get("/login", params={"nextUrl": "/app/projects?x=1"}, follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/auth/login?error=false&nextUrl=%2Fapp%2Fprojects%3Fx%3D1"


def test_login_checks_env_admin_and_creates_admin_session(monkeypatch, tmp_path):
    monkeypatch.setenv("OAP_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("OAP_ADMIN_PASSWORD", "secret")
    client = make_client(monkeypatch, tmp_path)
    response = client.post("/login", data={
        "username_input": "admin", "password_input": "secret", "nextUrl": "/app/projects",
    }, follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/app/projects"
    assert "set-cookie" in response.headers
    who = client.get("/whoami").json()
    assert who == {"role": "admin", "username": "admin", "admin_enabled": True}

    response = client.post("/login", data={
        "username_input": "admin", "password_input": "wrong", "nextUrl": "/app/projects",
    }, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login?error=true")


def test_login_without_admin_configured_is_rejected(monkeypatch, tmp_path):
    client = make_client(monkeypatch, tmp_path)
    response = client.post("/login", data={
        "username_input": "admin", "password_input": "secret", "nextUrl": "/app/",
    }, follow_redirects=False)
    assert response.status_code == 303
    assert "set-cookie" not in response.headers
    assert client.get("/whoami").json() == {"role": "anonymous", "username": None, "admin_enabled": False}


def test_login_is_rate_limited_after_five_failures(monkeypatch, tmp_path):
    monkeypatch.setenv("OAP_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("OAP_ADMIN_PASSWORD", "secret")
    client = make_client(monkeypatch, tmp_path)
    for _ in range(5):
        response = client.post("/login", data={
            "username_input": "admin", "password_input": "wrong", "nextUrl": "/app/",
        }, follow_redirects=False)
        assert response.status_code == 303
    # Même avec les bons identifiants, la 6e tentative est rejetée dans la fenêtre de 300 s.
    response = client.post("/login", data={
        "username_input": "admin", "password_input": "secret", "nextUrl": "/app/",
    }, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login?error=true")
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize("target", ["https://example.test/", "//example.test/", "/%2fexample.test/", "/\\example.test/", "http://["])
def test_login_rejects_external_return_urls(monkeypatch, tmp_path, target):
    client = make_client(monkeypatch, tmp_path)
    response = client.post("/login", data={
        "username_input": "admin", "password_input": "secret", "nextUrl": target,
    }, follow_redirects=False)
    assert response.status_code == 400
