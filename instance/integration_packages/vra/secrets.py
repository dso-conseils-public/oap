"""Clé de chiffrement Fernet unique pour toute l'installation OAP, stockée en base."""


import os
import re
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Connection

from instance.src.db.models import AppSecretDB


PREFIX = "oap-vra-v1:"
SECRET_NAME = "fernet_key"


def _cipher_from_key(key: str) -> Fernet:
    if not isinstance(key, str):
        raise RuntimeError("La clé de chiffrement est absente de la base.")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as error:
        raise RuntimeError("La clé de chiffrement configurée est invalide.") from error


@lru_cache(maxsize=1)
def get_oap_cipher() -> Fernet:
    engine = create_engine(os.environ["DATABASE_URL"])
    try:
        with engine.connect() as connection:
            row = connection.execute(
                text("SELECT value FROM app_secrets WHERE name = :name"),
                {"name": SECRET_NAME},
            ).first()
    finally:
        engine.dispose()
    if row is None:
        raise RuntimeError("Clé Fernet absente de la base : initialisation requise.")
    return _cipher_from_key(row[0])


def encrypt_secret(value: str) -> str:
    return PREFIX + get_oap_cipher().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(value: str) -> str:
    return get_oap_cipher().decrypt(value[len(PREFIX):].encode("ascii")).decode("utf-8")


def initialize_fernet_key_in_transaction(connection: Connection) -> None:
    """Crée la clé Fernet unique si elle n'existe pas encore.

    Priorité à la variable d'environnement OAP_FERNET_KEY (provisionnée par le
    hook pre-install 35-secrets depuis le secret OKMS consolidé) : une base
    neuve est ainsi restaurée avec la clé historique au lieu d'en générer une
    nouvelle, ce qui invaliderait tous les credentials déjà chiffrés. Si la
    base a déjà une clé, elle est conservée telle quelle.
    """
    inspector = inspect(connection)
    if not inspector.has_table("app_secrets"):
        raise RuntimeError("Table app_secrets absente : migrations non appliquées.")
    existing = connection.execute(
        text("SELECT value FROM app_secrets WHERE name = :name"),
        {"name": SECRET_NAME},
    ).first()
    if existing is None:
        env_key = os.environ.get("OAP_FERNET_KEY", "").strip()
        key = env_key or Fernet.generate_key().decode("ascii")
        connection.execute(
            text("INSERT INTO app_secrets (name, value) VALUES (:name, :value)"),
            {"name": SECRET_NAME, "value": key},
        )
        connection.commit()


def initialize_fernet_key(database_url: str) -> None:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            initialize_fernet_key_in_transaction(connection)
    finally:
        engine.dispose()
    get_oap_cipher.cache_clear()


# Alias de compatibilité pour les appels existants.
encrypt_vra_secret = encrypt_secret
decrypt_vra_secret = decrypt_secret
get_vra_cipher = get_oap_cipher
initialize_vra_secret_key = initialize_fernet_key
