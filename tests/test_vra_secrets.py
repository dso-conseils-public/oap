import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, text

from instance.integration_packages.vra import secrets as vra_secrets


def _database(tmp_path):
    url = f"sqlite:///{(tmp_path / 'database.db').as_posix()}"
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE app_secrets (name TEXT PRIMARY KEY, value TEXT NOT NULL)"
        ))
        connection.execute(text(
            "CREATE TABLE integrations (id TEXT, integration_type TEXT, password TEXT, token TEXT)"
        ))
    engine.dispose()
    return url


@pytest.fixture(autouse=True)
def clear_cache():
    vra_secrets.get_oap_cipher.cache_clear()
    yield
    vra_secrets.get_oap_cipher.cache_clear()


@pytest.fixture
def database_url(tmp_path, monkeypatch):
    url = _database(tmp_path)
    monkeypatch.setenv("DATABASE_URL", url)
    return url


def test_key_is_generated_once_and_encrypts(database_url):
    vra_secrets.initialize_fernet_key(database_url)
    engine = create_engine(database_url)
    with engine.connect() as connection:
        first = connection.execute(
            text("SELECT value FROM app_secrets WHERE name = 'fernet_key'")
        ).scalar_one()
    engine.dispose()

    password = vra_secrets.encrypt_secret("password")
    token = vra_secrets.encrypt_secret("refresh-token")
    assert password != "password"
    assert vra_secrets.decrypt_secret(password) == "password"
    assert vra_secrets.decrypt_secret(token) == "refresh-token"

    vra_secrets.initialize_fernet_key(database_url)
    engine = create_engine(database_url)
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT value FROM app_secrets WHERE name = 'fernet_key'")
        ).scalar_one() == first
    engine.dispose()


def test_env_key_restores_historical_key_on_fresh_database(database_url, monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("OAP_FERNET_KEY", key)
    vra_secrets.initialize_fernet_key(database_url)
    engine = create_engine(database_url)
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT value FROM app_secrets WHERE name = 'fernet_key'")
        ).scalar_one() == key
    engine.dispose()
    token = vra_secrets.encrypt_secret("x")
    assert vra_secrets.decrypt_secret(token) == "x"


def test_existing_database_key_is_kept_over_env(database_url, monkeypatch):
    vra_secrets.initialize_fernet_key(database_url)
    engine = create_engine(database_url)
    with engine.connect() as connection:
        first = connection.execute(
            text("SELECT value FROM app_secrets WHERE name = 'fernet_key'")
        ).scalar_one()
    engine.dispose()
    monkeypatch.setenv("OAP_FERNET_KEY", Fernet.generate_key().decode("ascii"))
    vra_secrets.initialize_fernet_key(database_url)
    engine = create_engine(database_url)
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT value FROM app_secrets WHERE name = 'fernet_key'")
        ).scalar_one() == first
    engine.dispose()


def test_wrong_key_fails(database_url):
    vra_secrets.initialize_fernet_key(database_url)
    encrypted = vra_secrets.encrypt_secret("password")

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE app_secrets SET value = :key WHERE name = 'fernet_key'"),
            {"key": Fernet.generate_key().decode()},
        )
    engine.dispose()
    vra_secrets.get_oap_cipher.cache_clear()

    with pytest.raises(Exception):
        vra_secrets.decrypt_secret(encrypted)


def test_missing_key_raises(database_url):
    with pytest.raises(RuntimeError, match="initialisation requise"):
        vra_secrets.get_oap_cipher()


def test_aliases_compatibility(database_url):
    vra_secrets.initialize_fernet_key(database_url)
    encrypted = vra_secrets.encrypt_vra_secret("token")
    assert vra_secrets.decrypt_vra_secret(encrypted) == "token"
    assert vra_secrets.get_vra_cipher is vra_secrets.get_oap_cipher
    assert vra_secrets.initialize_vra_secret_key is vra_secrets.initialize_fernet_key
