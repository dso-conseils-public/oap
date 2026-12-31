from sqlalchemy.orm import Session
from urllib.parse import urlsplit

from instance.core.integration_imports import ImportDefinition
from instance.core.collection_observer import current_observer, observe_request
from instance.core.integration_packages import IntegrationInstance
from instance.core.inventory_collector import InventoryHTTPError, collect_import
from instance.integration_packages.vra.processors import (
    deleted_deployment_last_request, mark_deleted_resources, vro_attributes, vro_href_id,
)
from instance.integration_packages.vra.storage import upsert_vra_custom_objects, upsert_vra_objects
from instance.src.db.models import CollectionStageDB
from instance.integration_packages.vra.base_url import vra_base_url
from instance.integration_packages.vra.deployments import vraGetAllDeployments, vraGetAllResources
from instance.src.db.integration_objects import lock_integration_instance
from instance.integration_packages.vra.credentials import get_vra_cred_values
from instance.src.tools.tools import invoke_apiV3


def _objects(documents: list) -> list[tuple[str, dict]]:
    if not isinstance(documents, list):
        raise ValueError("A vRA inventory response must be a list")
    result = []
    for document in documents:
        if not isinstance(document, dict):
            raise ValueError("A vRA object must be a document")
        identity = document.get("id")
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError("A vRA object must have a non-empty id")
        result.append((identity, document))
    return result


def _require_text(**values: str) -> None:
    for field, value in values.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty string")


def collect(
    session: Session, *, definition: ImportDefinition, instance: IntegrationInstance
) -> dict[str, int]:
    """Package collector hook: resolve the instance credentials, then run the import."""
    vra_base_url(instance.server)
    cred = get_vra_cred_values(environment=instance.name, db_session=session)
    if cred.get("org_id") != instance.id or cred.get("server") != instance.server:
        raise ValueError("vRA integration changed during collection")
    return collect_vra_import(
        session, definition=definition,
        instance_id=instance.id, server=instance.server, bearer_token=cred["bearerToken"],
    )


def collect_vra_import(
    session: Session, *, definition: ImportDefinition,
    instance_id: str, server: str, bearer_token: str,
) -> dict[str, int]:
    """Run one configured import for one vRA instance without committing.

    The caller holds the instance lock (see ``lock_integration_instance``).
    """
    _require_text(instance_id=instance_id, server=server, bearer_token=bearer_token)
    base = vra_base_url(server)

    def fetch(path: str, accept: str = "application/json") -> object:
        response = observe_request(lambda timeout: invoke_apiV3(
            method="GET", uri=base + path,
            headers={"Authorization": f"Bearer {bearer_token}", "Accept": accept},
            timeout=timeout,
        ))
        if not response.ok or response.status_code >= 300:
            raise InventoryHTTPError(response.status_code)
        return response.json()

    def store(object_type, objects, deleted):
        observer = current_observer()
        if observer and observer.stage_objects:
            return observer.stage_objects(object_type, objects, deleted)
        if definition.custom_object_type:
            if deleted is not None:
                raise ValueError("Custom imports cannot apply a deletion policy")
            return upsert_vra_custom_objects(
                session, instance_id=instance_id, object_type=object_type, objects=objects,
            )
        return upsert_vra_objects(
            session, instance_id=instance_id,
            object_type=object_type, objects=objects, deleted=deleted,
            version_field=definition.version_field or None,
        )

    def skip_missing_parent(variant, parent):
        return (
            urlsplit(definition.path).path == "/deployment/api/deployments/{parent_id}/requests"
            and definition.parent is not None
            and urlsplit(definition.parent.path).path == "/deployment/api/deployments"
            and variant.query.get("deleted") == "true" and parent.get("deleted") is True
        )

    return collect_import(
        definition, fetch=fetch, store=store,
        post_processors={
            "vra_mark_deleted_resources": lambda: mark_deleted_resources(session, instance_id)
        },
        pre_processors={"vra_vro_attributes": vro_attributes, "vra_vro_href_id": vro_href_id},
        skip_missing_parent=skip_missing_parent,
        missing_parent_documents=lambda parent_id: deleted_deployment_last_request(
            session, instance_id, parent_id,
        ),
    )


def publish_staged(
    session: Session, *, definition: ImportDefinition, instance_id: str,
    import_key: str, run_id: str,
) -> dict[str, int]:
    # Keyset pagination on object_id: bounded memory whatever the staged volume.
    stored = 0
    staged = 0
    last_id = ""
    while True:
        rows = session.query(CollectionStageDB).filter(
            CollectionStageDB.run_id == run_id,
            CollectionStageDB.integration_type == "vra",
            CollectionStageDB.instance_id == instance_id,
            CollectionStageDB.import_key == import_key,
            CollectionStageDB.object_type == definition.object_type,
            CollectionStageDB.object_id > last_id,
        ).order_by(CollectionStageDB.object_id).limit(500).all()
        if not rows:
            break
        last_id = rows[-1].object_id
        staged += len(rows)
        if definition.custom_object_type:
            stored += upsert_vra_custom_objects(
                session, instance_id=instance_id, object_type=definition.object_type,
                objects=[(row.object_id, row.data) for row in rows],
            )
        else:
            by_deleted: dict[bool | None, list[tuple[str, dict]]] = {}
            for row in rows:
                by_deleted.setdefault(row.deleted, []).append((row.object_id, row.data))
            for deleted, objects in by_deleted.items():
                stored += upsert_vra_objects(
                    session, instance_id=instance_id, object_type=definition.object_type,
                    objects=objects, deleted=deleted, version_field=definition.version_field or None,
                )
    return {"stored": stored, "staged": staged}


def collect_vra_objects(
    session: Session,
    *,
    instance_id: str,
    server: str,
    bearer_token: str,
) -> dict[str, int]:
    """Collect a full vRA inventory in the caller's transaction."""
    _require_text(instance_id=instance_id, server=server, bearer_token=bearer_token)
    lock_integration_instance(session, integration_type="vra", instance_id=instance_id)

    params = {"serverfqdn": server, "bearerToken": bearer_token}
    active = _objects(vraGetAllDeployments(**params, deleted=False))
    deleted = _objects(vraGetAllDeployments(**params, deleted=True))
    resources = _objects(vraGetAllResources(**params))
    if {identity for identity, _ in active} & {identity for identity, _ in deleted}:
        raise ValueError("A deployment occurs in both active and deleted lists")

    scope = {"instance_id": instance_id}
    active_count = upsert_vra_objects(
        session, **scope, object_type="deployment", objects=active, deleted=False,
        version_field="lastUpdatedAt",
    )
    deleted_count = upsert_vra_objects(
        session, **scope, object_type="deployment", objects=deleted, deleted=True,
        version_field="lastUpdatedAt",
    )
    resource_count = upsert_vra_objects(
        session, **scope, object_type="resource", objects=resources
    )

    marked = mark_deleted_resources(session, instance_id)
    return {
        "active_deployments": active_count,
        "deleted_deployments": deleted_count,
        "resources": resource_count,
        "resources_marked_deleted": marked,
    }