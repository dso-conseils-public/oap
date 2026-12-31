import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from instance.src.routers import root


def test_frontend_is_public_and_serves_only_its_build(tmp_path, monkeypatch):
    build = tmp_path / "build"
    build.mkdir()
    (build / "index.html").write_text("<html>frontend</html>", encoding="utf-8")
    (build / "main.js").write_text("app", encoding="utf-8")
    (build / "chunk-ABC12345.js").write_text("chunk", encoding="utf-8")
    (build / "logo.svg").write_text("<svg></svg>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    monkeypatch.setattr(root, "FRONTEND_PATH", build)

    app = FastAPI()
    app.include_router(root.root)

    client = TestClient(app)
    assert client.get("/app", follow_redirects=False).headers["location"] == "/app/"
    index = client.get("/app/")
    assert index.text == "<html>frontend</html>"
    assert index.headers["cache-control"] == "private, no-cache"
    assert client.get("/app/deployments").headers["cache-control"] == "private, no-cache"
    assert client.get("/app/chunk-ABC12345.js").headers["cache-control"] == (
        "private, max-age=31536000, immutable"
    )
    assert client.get("/app/main.js").text == "app"
    assert client.get("/app/main.js").headers["cache-control"] == "private, no-cache"
    assert client.get("/app/logo.svg").headers["content-type"] == "image/svg+xml"
    assert client.get("/app/missing.js").status_code == 404
    assert client.get("/app/%2E%2E%2Fsecret.txt").status_code == 404


def test_missing_frontend_build_reports_error(tmp_path, monkeypatch):
    monkeypatch.setattr(root, "FRONTEND_PATH", tmp_path / "missing")
    app = FastAPI()
    app.include_router(root.root)
    response = TestClient(app).get("/app/")
    assert response.status_code == 503
    assert "build not found" in response.text


def test_frontend_index_symlink_cannot_escape_build(tmp_path, monkeypatch):
    build = tmp_path / "build"
    build.mkdir()
    secret = tmp_path / "secret.html"
    secret.write_text("secret", encoding="utf-8")
    try:
        (build / "index.html").symlink_to(secret)
    except OSError:
        pytest.skip("Creating symlinks is not permitted")
    monkeypatch.setattr(root, "FRONTEND_PATH", build)
    assert root.frontend("").status_code == 503
