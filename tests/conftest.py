import pytest

from instance.core import api_call_stats


@pytest.fixture(autouse=True)
def isolated_api_call_recorder(monkeypatch):
    """Keep calls counted by a test out of the process-wide buffer flushed at exit."""
    fresh = api_call_stats.ApiCallRecorder(flush_seconds=float("inf"))
    monkeypatch.setattr(api_call_stats, "recorder", fresh)
    return fresh


@pytest.fixture(autouse=True)
def default_env(monkeypatch, tmp_path_factory):
    """Provide default environment variables for tests (shared sqlite file)."""
    db_file = tmp_path_factory.mktemp("db") / "test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("secret_key", "test-secret-key")
    monkeypatch.setenv("APP_TENANT", "test")
    from sqlalchemy import create_engine, text
    from cryptography.fernet import Fernet
    from instance.src.db.models import AppSecretDB, Base
    engine = create_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("INSERT OR IGNORE INTO app_secrets (name, value) VALUES ('fernet_key', :k)"),
                     {"k": Fernet.generate_key().decode()})
    engine.dispose()
