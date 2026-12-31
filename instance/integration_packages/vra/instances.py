from collections.abc import Iterator
from contextlib import contextmanager

import requests
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from instance.integration_packages.vra import credentials
from instance.integration_packages.vra.base_url import vra_base_url
from instance.integration_packages.vra.iaas import VraApiError
from instance.integration_packages.vra.models import VraCredentialsDB
from instance.integration_packages.vra.secrets import decrypt_vra_secret, encrypt_vra_secret
from instance.src.db.models import IntegrationDB


def _view(row: IntegrationDB, credential: VraCredentialsDB) -> dict[str, str]:
    # Keep the existing public vRA API without ever serializing the credential row.
    return {"account_key": row.id, "account_type": "vraAccount", "name": row.name,
            "org_id": row.id, "server": row.server, "user_name": credential.user_name}


def list_instances(session: Session) -> list[dict[str, str]]:
    return [_view(row, credentials.get_stored_credentials(session, row.id))
            for row in session.query(IntegrationDB).filter_by(integration_type="vra")]


@contextmanager
def _connection_errors() -> Iterator[None]:
    try:
        yield
    except VraApiError as error:
        raise HTTPException(400, {"error": f"Connexion à vRA impossible : {error}."}) from error
    except requests.Timeout as error:
        raise HTTPException(400, {"error": "Connexion à vRA impossible : délai de connexion dépassé."}) from error
    except (requests.RequestException, ConnectionError) as error:
        raise HTTPException(400, {"error": "Connexion à vRA impossible : serveur inaccessible."}) from error
    except (ValueError, KeyError, TypeError, IndexError) as error:
        raise HTTPException(400, {"error": "Réponse d'authentification ou de tenant vRA invalide."}) from error


def _tenant(server: str, token: object) -> str:
    with _connection_errors():
        bearer = credentials.vraGenerateBearerToken(serverfqdn=server, token=token)
        org_id = credentials.vraGetOrgId(serverfqdn=server, bearerToken=bearer)
    if not isinstance(token, str) or not token or not bearer or not isinstance(org_id, str) or not org_id.strip():
        raise HTTPException(400, {"error": "Connexion à vRA impossible : jeton ou tenant manquant."})
    return org_id.strip()


def _connect(values: dict[str, str]) -> tuple[str, str, str, str]:
    try:
        server = vra_base_url(values["server"])
    except ValueError as error:
        raise HTTPException(422, "URL ou nom d’hôte vRA invalide pour cette installation.") from error
    user = values["user_name"].upper()
    with _connection_errors():
        token = credentials.vraRenewToken(user_name=user, password=values["password"], server=server)
    return server, user, token, _tenant(server, token)


def test_connection(values: dict[str, str]) -> str:
    return _connect(values)[3]


def test_saved_connection(session: Session, instance_id: str) -> str:
    # Collection uses the stored token, not the password: test what it will use.
    row = _existing(session, instance_id)
    token = decrypt_vra_secret(credentials.get_stored_credentials(session, instance_id).token)
    if _tenant(row.server, token) != instance_id:
        raise HTTPException(409, {"error": "Connexion à vRA établie, mais le tenant a changé : modifiez l'instance pour la réassocier."})
    return instance_id


def _lock(session: Session) -> None:
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:scope))"), {"scope": "oap-vra-integrations"})


def _existing(session: Session, instance_id: str) -> IntegrationDB:
    row = session.get(IntegrationDB, ("vra", instance_id))
    if row is None:
        raise HTTPException(404, "Instance vRA introuvable.")
    return row


def _check_name(session: Session, name: str, except_id: str | None) -> None:
    if any(other.id != except_id and other.name.strip().casefold() == name.casefold()
           for other in session.query(IntegrationDB.id, IntegrationDB.name).filter_by(integration_type="vra")):
        raise HTTPException(409, "Une instance vRA porte déjà ce nom.")


def save(session: Session, values: dict[str, str], instance_id: str | None) -> dict[str, str]:
    if instance_id is not None:
        _existing(session, instance_id)
    _check_name(session, values["name"], instance_id)
    server, user, token, org_id = _connect(values)
    _lock(session)
    _check_name(session, values["name"], instance_id)
    row = _existing(session, instance_id) if instance_id is not None else IntegrationDB(integration_type="vra")
    if instance_id != org_id and session.get(IntegrationDB, ("vra", org_id)) is not None:
        raise HTTPException(409, "Ce tenant vRA est déjà associé à une instance.")
    try:
        if instance_id is None:
            row.id, row.name, row.server = org_id, values["name"], server
            session.add(row)
            session.flush()
            credential = VraCredentialsDB(instance_id=org_id, integration_type="vra")
            session.add(credential)
        else:
            credential = credentials.get_stored_credentials(session, instance_id)
        credential.user_name = user
        credential.password = encrypt_vra_secret(values["password"])
        credential.token = encrypt_vra_secret(token)
        session.flush()
        row.id, row.name, row.server = org_id, values["name"], server
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(409, "Ce nom ou ce tenant vRA est déjà utilisé.") from error
    credentials.get_vra_cred_values.cache_clear()
    return _view(row, credentials.get_stored_credentials(session, org_id))


def delete(session: Session, instance_id: str) -> None:
    _lock(session)
    session.delete(_existing(session, instance_id))
    session.commit()
    credentials.get_vra_cred_values.cache_clear()
