from urllib.parse import unquote, urlsplit

from sqlalchemy import exists, select, update
from sqlalchemy.orm import Session, aliased

from instance.integration_packages.vra.models import VraObjectDB
from instance.integration_packages.vra.storage import upsert_vra_objects
from instance.src.db.integration_objects import deleted_document

_BATCH_SIZE = 500
# Statuses the source always publishes as non-cancelable.
_FINISHED_REQUEST_STATUSES = {"SUCCESSFUL", "FAILED"}


def vro_attributes(item: dict) -> dict:
    attributes = item.get("attributes")
    if not isinstance(attributes, list):
        raise ValueError("A vRO inventory link must contain attributes")
    result = dict(item)
    names = set()
    for attribute in attributes:
        if not isinstance(attribute, dict) or not isinstance(attribute.get("name"), str):
            raise ValueError("Invalid vRO inventory attribute")
        name = attribute["name"]
        if name in names:
            raise ValueError("Duplicate vRO inventory attribute")
        names.add(name)
        if "value" in attribute:
            result[name] = attribute["value"]
    return result


def vro_href_id(item: dict) -> dict | None:
    """Take the identity of a vRO link from its href ``.../vco/api/<collection>/<id>/``.

    A link to the collection itself (such as the task creation link) is not an object.
    """
    href = item.get("href")
    if not isinstance(href, str):
        raise ValueError("A vRO inventory link must contain an href")
    segments = [segment for segment in urlsplit(href).path.split("/") if segment]
    if "api" not in segments:
        raise ValueError("A vRO inventory link must point to the vRO API")
    remaining = segments[segments.index("api") + 1:]
    if len(remaining) < 2:
        return None
    identity = unquote(remaining[-1])
    if "id" in item and item["id"] != identity:
        raise ValueError("The vRO link identity does not match its href")
    return {**item, "id": identity}


def mark_deleted_resources(session: Session, instance_id: str) -> int:
    deployment = aliased(VraObjectDB)
    deleted_deployment = exists(
        select(1).where(
            deployment.instance_id == VraObjectDB.instance_id,
            deployment.object_type == "deployment",
            deployment.object_id == VraObjectDB.data["deployment"]["id"].as_string(),
            deployment.data["deleted"].as_boolean().is_(True),
        )
    )
    return session.execute(
        update(VraObjectDB)
        .where(
            VraObjectDB.instance_id == instance_id,
            VraObjectDB.object_type == "resource",
            VraObjectDB.data["deleted"].as_boolean().is_(False),
            deleted_deployment,
        )
        .values(data=deleted_document(session, VraObjectDB.data))
    ).rowcount


def apply_embedded_resources(
    session: Session, *, instance_id: str, child_type: str, parent_type: str, parent_ids: list[str],
) -> set[str]:
    """Refresh resources from the ``resources`` expanded in the stored deployments.

    Fields absent from the embedded form are kept from the stored resource. A new
    resource takes its deployment, project and organization from the deployment until
    the resource import reads it. Deleted deployments are covered by
    ``mark_deleted_resources``.
    """
    if child_type != "resource" or parent_type != "deployment":
        return set()
    covered: set[str] = set()
    seen: set[str] = set()
    for offset in range(0, len(parent_ids), _BATCH_SIZE):
        deployments = session.execute(select(VraObjectDB.object_id, VraObjectDB.data).where(
            VraObjectDB.instance_id == instance_id,
            VraObjectDB.object_type == "deployment",
            VraObjectDB.object_id.in_(parent_ids[offset:offset + _BATCH_SIZE]),
        )).all()
        embedded: dict[str, tuple[str, dict, dict]] = {}
        for deployment_id, deployment in deployments:
            resources = deployment.get("resources")
            if not isinstance(resources, list):
                continue
            covered.add(deployment_id)
            if deployment.get("deleted") is True:
                continue
            for item in resources:
                identity = item.get("id") if isinstance(item, dict) else None
                if not isinstance(identity, str) or not identity.strip():
                    raise ValueError("An embedded resource must have a non-empty id")
                if identity in seen:
                    raise ValueError("A resource is embedded in several deployments")
                seen.add(identity)
                embedded[identity] = (deployment_id, item, deployment)
        identities = sorted(embedded)
        stored: dict[str, dict] = {}
        for start in range(0, len(identities), _BATCH_SIZE):
            stored.update(session.execute(select(VraObjectDB.object_id, VraObjectDB.data).where(
                VraObjectDB.instance_id == instance_id,
                VraObjectDB.object_type == "resource",
                VraObjectDB.object_id.in_(identities[start:start + _BATCH_SIZE]),
            )).tuples().all())
        documents = []
        for identity in identities:
            deployment_id, item, deployment = embedded[identity]
            current = stored.get(identity)
            if current is None:
                current = {key: deployment[key] for key in ("orgId", "project") if key in deployment}
            document = {**current, **item}
            linked = document.get("deployment")
            if not isinstance(linked, dict) or linked.get("id") != deployment_id:
                document["deployment"] = {"id": deployment_id}
            documents.append((identity, document))
        upsert_vra_objects(
            session, instance_id=instance_id, object_type="resource",
            objects=documents, version_field="createdAt",
        )
    return covered


def deleted_deployment_last_request(session: Session, instance_id: str, deployment_id: str) -> list[dict]:
    """Rebuild the last request of a deleted deployment whose request list is gone."""
    deployment = session.get(VraObjectDB, (instance_id, "deployment", deployment_id))
    last = deployment.data.get("lastRequest") if deployment is not None else None
    if not isinstance(last, dict) or last.get("deploymentId") != deployment_id:
        return []
    identity = last.get("id")
    if not isinstance(identity, str) or not identity.strip():
        return []
    stored = session.get(VraObjectDB, (instance_id, "request", identity))
    # lastRequest omits inputs, blueprint and catalog fields: keep the stored ones.
    document = {**(stored.data if stored is not None else {}), **last}
    if "cancelable" in document and document.get("status") in _FINISHED_REQUEST_STATUSES:
        document["cancelable"] = False
    return [document]
