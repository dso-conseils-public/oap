"""Credentials of the vRA instances configured in OAP."""

from enum import Enum

from cachetools.func import ttl_cache
from fastapi_sqlalchemy import db
from sqlalchemy.orm import Session

from instance.core.integration_packages import CollectionSourceIdentity
from instance.integration_packages.vra.models import VraCredentialsDB
from instance.integration_packages.vra.secrets import decrypt_vra_secret
from instance.integration_packages.vra.iaas import (
    vraRenewToken,
    vraGenerateBearerToken,
    vraGetOrgId,
)
from instance.src.db.models import IntegrationDB
from instance.src.tools.logger import log
from instance.src.tools.tools import APIException

# The vRA authentication helpers are re-exported for the credentials router.
__all__ = [
    "VraEnv",
    "get_vra_cred_values",
    "vraGenerateBearerToken",
    "vraGetOrgId",
    "vraRenewToken",
]


class VraEnv(str, Enum):
    """Instance names still iterated by the historical schedulers."""

    dev = "dev"
    sandbox = "sandbox"
    prod = "prod"
    preprod = "preprod"


def collection_source_identity(session: Session, instance: IntegrationDB) -> CollectionSourceIdentity:
    credential = get_stored_credentials(session, instance.id)
    return CollectionSourceIdentity(scope=(credential.user_name,), credentials=(credential.password,))


def get_stored_credentials(session: Session, instance_id: str) -> VraCredentialsDB:
    credential = session.get(VraCredentialsDB, instance_id)
    if credential is None:
        raise RuntimeError(f"Credentials vRA absents pour l'instance {instance_id}")
    return credential


# cache info during one hour
@ttl_cache(maxsize=128, ttl=3600)
@log
def get_vra_cred_values(environment, db_session=None):
    session = db_session if db_session is not None else db.session
    integration = (
        session.query(IntegrationDB)
        .filter_by(integration_type="vra", name=environment)
        .one_or_none()
    )
    if integration is None:
        raise APIException(f"no vRA instance found for {environment}")

    credential = get_stored_credentials(session, integration.id)
    token = decrypt_vra_secret(credential.token)
    bearerToken = vraGenerateBearerToken(serverfqdn=integration.server, token=token)
    if not bearerToken:
        raise APIException("no api bearerToken found")

    return {
        "environment": integration.name,
        "user_name": credential.user_name,
        "server": integration.server,
        "org_id": integration.id,
        "token": token,
        "bearerToken": bearerToken,
    }
