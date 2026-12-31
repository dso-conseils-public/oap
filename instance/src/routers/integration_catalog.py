from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi_sqlalchemy import db
from pydantic import BaseModel
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from instance.core.api_call_stats import api_call_report, flush_api_calls, host_of, import_call_totals
from instance.core.integration_catalog import IntegrationModel, YamlIntegrationModel, load_integration_models
from instance.core.collection_alerts import CollectionAlertConfig, import_alerts, latest_collection_runs
from instance.core.collection_runtime import collection_contract_hash, import_key, status_source_hash
from instance.core.instance_imports import (
    ACTIVE, SUSPENDED, ImportConflict, ImportNotFound, ImportRefused, InstanceImport, InstanceImportChange,
    InstanceImportState, NewInstanceImport, add_import, list_instance_imports, listed_imports, remove_import,
    replace_import, set_import_state,
)
from instance.core.integration_imports import ImportDefinition
from instance.core.integration_packages import load_integration_packages_cached
from instance.core.inventory_query import object_table
from instance.core.openapi_imports import OpenApiOperation, extract_operations
from instance.src.db.models import (
    CollectionAlertConfigDB, CollectionRunDB, CollectionStateDB, CollectionWorkDB, InstanceImportDB,
    IntegrationDB,
)
from instance.src.security.auth import require_admin
from instance.src.tools.logger import log


catalog = APIRouter(prefix="/integrations", tags=["integrations"])


@catalog.get("/collection-alerts", response_model=CollectionAlertConfig)
def get_collection_alert_config() -> CollectionAlertConfig:
    row = db.session.get(CollectionAlertConfigDB, 1)
    if row is None:
        return CollectionAlertConfig(revision=0)
    return CollectionAlertConfig(revision=row.revision, **row.options)


@catalog.put("/collection-alerts", response_model=CollectionAlertConfig, dependencies=[Depends(require_admin)])
def save_collection_alert_config(payload: CollectionAlertConfig) -> CollectionAlertConfig:
    options = payload.model_dump(exclude={"revision"})
    revision = payload.revision + 1
    if payload.revision == 0:
        db.session.add(CollectionAlertConfigDB(id=1, revision=revision, options=options))
        try:
            db.session.commit()
        except IntegrityError as error:
            db.session.rollback()
            raise HTTPException(409, "Configuration modifiée ailleurs : rechargez-la.") from error
    else:
        result = db.session.execute(update(CollectionAlertConfigDB).where(
            CollectionAlertConfigDB.id == 1, CollectionAlertConfigDB.revision == payload.revision,
        ).values(revision=revision, options=options))
        if result.rowcount != 1:
            db.session.rollback()
            raise HTTPException(409, "Configuration modifiée ailleurs : rechargez-la.")
        db.session.commit()
    return CollectionAlertConfig(revision=revision, **options)


@catalog.get("/api-calls")
def get_api_calls(
    hours: int = Query(24, ge=1, le=720), host: str | None = Query(None, max_length=255),
    integration: str | None = Query(None, max_length=255),
):
    """Outgoing integration API calls per endpoint, per collection import and over time."""
    flush_api_calls(db.session.get_bind())
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=hours - 1)
    days, rest = divmod(hours, 24)
    if hours > 48 and not rest:
        # Whole UTC days, so the first daily bar is not a partial day.
        since = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    report = api_call_report(db.session, since=since, host=host or None, integration=integration or None)
    hosts: dict[str, list[str]] = {name: [] for name in report["hosts"]}
    instance_names: dict[str, str] = {}
    for instance_id, name, server in db.session.execute(
        select(IntegrationDB.id, IntegrationDB.name, IntegrationDB.server)
    ):
        hosts.setdefault(host_of(server), []).append(name)
        instance_names[instance_id] = name
    imports: dict[tuple[str, str], dict[str, str]] = {}
    for instance_id, definition in db.session.execute(
        select(InstanceImportDB.instance_id, InstanceImportDB.definition)
    ):
        item = ImportDefinition.model_validate(definition)
        imports[(instance_id, import_key(item))] = {"name": item.name, "path": item.path}
    for item in report["imports"]:
        known = imports.get((item["instance_id"], item["import_key"]), {})
        item["import_name"] = known.get("name")
        item["path"] = known.get("path")
        item["instance_name"] = instance_names.get(item["instance_id"])
    report["hosts"] = [{"host": name, "instances": sorted(hosts[name])} for name in sorted(hosts)]
    report["hours"] = hours
    report["generated_at"] = now
    return report


@catalog.get("/models", response_model=list[YamlIntegrationModel | IntegrationModel])
@log
def list_integration_models() -> list[IntegrationModel]:
    return load_integration_models()


class MenuObjectType(BaseModel):
    """Une entrée du menu d'inventaire : volumétrie du type et état des imports qui l'alimentent."""

    object_type: str
    name: str
    custom: bool
    total: int
    has_active_import: bool
    active_imports: int
    suspended_imports: int


class MenuSummary(BaseModel):
    model_id: str
    object_types: list[MenuObjectType]


@catalog.get("/models/{model_id}/menu-summary", response_model=MenuSummary)
def get_menu_summary(model_id: str) -> MenuSummary:
    """Résumé du menu d'inventaire d'une intégration, lu par le navigateur pour n'afficher
    que les pages ayant des données ou un import actif.

    N'expose ni chemin ni définition d'import (réservés à l'administration) : seuls le type,
    son libellé, le nombre d'objets et les compteurs d'imports par état.
    """
    model = _model(model_id)
    try:
        table = object_table(model)
    except RuntimeError:
        counts = {}
    else:
        counts = dict(db.session.execute(
            text(f"SELECT object_type, count(*) FROM {table} GROUP BY object_type")
        ).all())
    imports_by_type: dict[str, dict[str, int]] = {}
    custom_names: dict[str, str] = {}
    rows = db.session.execute(
        select(InstanceImportDB.definition, InstanceImportDB.state)
        .where(InstanceImportDB.integration_type == model_id)
    )
    for definition, state in rows:
        parsed = ImportDefinition.model_validate(definition)
        if not parsed.object_type:
            continue
        bucket = imports_by_type.setdefault(parsed.object_type, {})
        bucket[state] = bucket.get(state, 0) + 1
        if parsed.custom_object_type:
            custom_names.setdefault(parsed.object_type, parsed.name)

    def entry(object_type: str, name: str, custom: bool) -> MenuObjectType:
        bucket = imports_by_type.get(object_type, {})
        active = bucket.get(ACTIVE, 0)
        return MenuObjectType(
            object_type=object_type, name=name, custom=custom, total=counts.get(object_type, 0),
            has_active_import=active > 0, active_imports=active,
            suspended_imports=bucket.get(SUSPENDED, 0),
        )

    declared = {item.id: item.name for item in model.object_types}
    entries = [entry(object_type, name, False) for object_type, name in declared.items()]
    entries.extend(
        entry(object_type, custom_names.get(object_type, object_type), True)
        for object_type in imports_by_type if object_type not in declared
    )
    return MenuSummary(model_id=model_id, object_types=entries)


def _model(model_id: str) -> IntegrationModel:
    for model in load_integration_models():
        if model.id == model_id:
            return model
    raise HTTPException(status_code=404, detail="Intégration introuvable.")


def _instance(model_id: str, instance_id: str) -> IntegrationModel:
    model = _model(model_id)
    if db.session.get(IntegrationDB, (model_id, instance_id)) is None:
        raise HTTPException(404, "Instance d'intégration introuvable.")
    return model


def _child_coverage(model_id: str) -> dict[str, str]:
    loaded = next((item for item in load_integration_packages_cached() if item.model.id == model_id), None)
    return dict(loaded.package.full_child_coverage) if loaded is not None else {}


@catalog.get("/models/{model_id}/instances/{instance_id}/imports", response_model=list[InstanceImport])
def get_instance_imports(model_id: str, instance_id: str) -> list[InstanceImport]:
    _instance(model_id, instance_id)
    return list_instance_imports(db.session, model_id, instance_id)


@catalog.put(
    "/models/{model_id}/instances/{instance_id}/imports/{import_id}/state",
    response_model=InstanceImport, dependencies=[Depends(require_admin)],
)
def change_instance_import_state(
    model_id: str, instance_id: str, import_id: int, payload: InstanceImportState,
) -> InstanceImport:
    _instance(model_id, instance_id)
    try:
        changed = set_import_state(db.session, model_id, instance_id, import_id, payload.state, payload.revision)
    except ImportNotFound as error:
        raise HTTPException(404, "Import introuvable.") from error
    except ImportConflict as error:
        db.session.rollback()
        raise HTTPException(409, "Import modifié ailleurs : rechargez la liste.") from error
    db.session.commit()
    return changed


@catalog.put(
    "/models/{model_id}/instances/{instance_id}/imports/{import_id}",
    response_model=InstanceImport, dependencies=[Depends(require_admin)],
)
def change_instance_import(
    model_id: str, instance_id: str, import_id: int, payload: InstanceImportChange,
) -> InstanceImport:
    model = _instance(model_id, instance_id)
    try:
        changed = replace_import(
            db.session, model, _child_coverage(model_id), instance_id, import_id, payload.revision, payload.definition,
        )
    except ImportNotFound as error:
        db.session.rollback()
        raise HTTPException(404, "Import introuvable.") from error
    except ImportConflict as error:
        db.session.rollback()
        raise HTTPException(409, "Import modifié ailleurs : rechargez la liste.") from error
    except ImportRefused as error:
        db.session.rollback()
        raise HTTPException(422, str(error)) from error
    db.session.commit()
    return changed


@catalog.post(
    "/models/{model_id}/instances/{instance_id}/imports",
    response_model=InstanceImport, status_code=201, dependencies=[Depends(require_admin)],
)
def create_instance_import(model_id: str, instance_id: str, payload: NewInstanceImport) -> InstanceImport:
    model = _instance(model_id, instance_id)
    try:
        created = add_import(db.session, model, instance_id, payload.definition)
    except ImportRefused as error:
        db.session.rollback()
        raise HTTPException(422, str(error)) from error
    db.session.commit()
    return created


@catalog.delete(
    "/models/{model_id}/instances/{instance_id}/imports/{import_id}", dependencies=[Depends(require_admin)],
)
def delete_instance_import(
    model_id: str, instance_id: str, import_id: int, revision: int = Query(..., ge=1),
    purge: bool = Query(False, description="Supprimer aussi les données collectées et l'état de collecte"),
):
    model = _instance(model_id, instance_id)
    try:
        remove_import(db.session, model_id, instance_id, import_id, revision, purge=purge, model=model)
    except ImportNotFound as error:
        db.session.rollback()
        raise HTTPException(404, "Import introuvable.") from error
    except ImportConflict as error:
        db.session.rollback()
        raise HTTPException(409, "Import modifié ailleurs : rechargez la liste.") from error
    except ImportRefused as error:
        db.session.rollback()
        raise HTTPException(422, str(error)) from error
    db.session.commit()
    if purge:
        return {"message": "Import retiré ; données collectées et état de collecte supprimés."}
    return {"message": "Import retiré. Données conservées."}


@catalog.get("/models/{model_id}/instances/{instance_id}/collection")
def get_collection_status(model_id: str, instance_id: str, limit: int = Query(20, ge=1, le=100)):
    _model(model_id)
    loaded = next((item for item in load_integration_packages_cached() if item.model.id == model_id), None)
    if loaded is None:
        raise HTTPException(404, "Package d'intégration introuvable.")
    flush_api_calls(db.session.get_bind())
    instance = db.session.get(IntegrationDB, (model_id, instance_id))
    if instance is None:
        raise HTTPException(404, "Instance d'intégration introuvable.")
    listed = listed_imports(db.session, model_id, instance_id)
    definitions = [definition for definition, _ in listed]
    states = db.session.scalars(select(CollectionStateDB).where(
        CollectionStateDB.integration_type == model_id, CollectionStateDB.instance_id == instance_id,
    ).order_by(CollectionStateDB.import_key)).all()
    runs = db.session.scalars(select(CollectionRunDB).where(
        CollectionRunDB.integration_type == model_id, CollectionRunDB.instance_id == instance_id,
    ).order_by(CollectionRunDB.started_at.desc(), CollectionRunDB.id.desc()).limit(limit)).all()
    pending = db.session.execute(select(CollectionWorkDB.object_type, func.count()).where(
        CollectionWorkDB.integration_type == model_id, CollectionWorkDB.instance_id == instance_id,
        CollectionWorkDB.generation > CollectionWorkDB.applied_generation,
    ).group_by(CollectionWorkDB.object_type)).all()
    pending_imports = db.session.execute(
        select(CollectionWorkDB.import_key, CollectionWorkDB.object_type, func.count()).where(
            CollectionWorkDB.integration_type == model_id, CollectionWorkDB.instance_id == instance_id,
            CollectionWorkDB.generation > CollectionWorkDB.applied_generation,
        ).group_by(CollectionWorkDB.import_key, CollectionWorkDB.object_type)
    ).all()
    pending_by_import: dict[str, dict[str, int]] = {}
    for key, kind, count in pending_imports:
        pending_by_import.setdefault(key, {})[kind] = count
    contracts = [(import_key(item), collection_contract_hash(item)) for item in definitions]
    qualifications = {
        key: (contract, item.update.qualification)
        for item, (key, contract) in zip(definitions, contracts) if item.update is not None
    }

    source_hash = status_source_hash(db.session, loaded, instance)
    latest = latest_collection_runs(db.session, model_id, instance_id, definitions, source_hash, success_only=False)
    successes = latest_collection_runs(db.session, model_id, instance_id, definitions, source_hash, success_only=True)
    alert_config = get_collection_alert_config()
    now = datetime.now(timezone.utc)
    calls_day = import_call_totals(db.session, instance_id=instance_id, since=now - timedelta(hours=23))
    calls_week = import_call_totals(db.session, instance_id=instance_id, since=now - timedelta(hours=167))

    def summary(run: CollectionRunDB | None):
        if run is None:
            return None
        def utc(value):
            return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value
        inventory = run.metrics.get("inventory", {})
        return {
            "status": run.status, "mode": run.mode, "started_at": utc(run.started_at),
            "finished_at": utc(run.finished_at), "error_type": run.error_type,
            "unavailable_deleted_parents": run.metrics.get("result", {}).get("unavailable_deleted_parents", 0),
            "recovered_from_deleted_parents": run.metrics.get("result", {}).get("recovered_from_deleted_parents", 0),
            "missing_children": run.metrics.get("result", {}).get("missing_children", 0),
            "http_requests": inventory.get("inventory_http_requests", 0),
            "list_pages": inventory.get("list_pages", 0),
            "detail_requests": inventory.get("detail_requests", 0),
            "http_errors": inventory.get("inventory_http_errors", 0),
            "duration_ms": run.metrics.get("duration_ms", 0),
        }

    return {
        "states": [
            {"import_key": state.import_key, "covered_until": state.covered_until,
             "updated_at": state.updated_at,
             "qualification": qualifications[state.import_key][1]
             if state.import_key in qualifications and qualifications[state.import_key][0] == state.contract_hash
             else None}
            for state in states
        ],
        "pending": {kind: count for kind, count in pending},
        "pending_alert_enabled": alert_config.pending_children,
        "imports": [
            {"import_key": key, "name": item.name, "method": item.method, "path": item.path,
             "object_type": item.object_type, "state": state,
             "executable": item.method == "GET" and bool(item.object_type and item.id_field),
             "latest": summary(latest.get(key)),
             "alerts": [] if state == SUSPENDED else import_alerts(
                 item, latest.get(key), successes.get(key), pending_by_import.get(key, {}), alert_config, now
             ),
             "last_success": summary(successes.get(key)), "pending": pending_by_import.get(key, {}),
             "api_calls": {"day": calls_day.get(key, 0), "week": calls_week.get(key, 0)}}
            for (item, state), (key, _) in zip(listed, contracts)
        ],
        "runs": [
            {**{name: getattr(run, name) for name in (
                "id", "import_key", "import_name", "object_type", "mode", "status",
                "started_at", "finished_at", "window_from", "window_to",
                "checkpoint_before", "checkpoint_after", "error_type",
            )}, "metrics": {key: value for key, value in run.metrics.items()
                            if key not in {"contract_hash", "source_hash"}}}
            for run in runs
        ],
    }


@catalog.post("/models/{model_id}/openapi", response_model=list[OpenApiOperation])
async def inspect_openapi(model_id: str, file: UploadFile = File(...)) -> list[OpenApiOperation]:
    _model(model_id)
    content = await file.read(2 * 1024 * 1024 + 1)
    if len(content) > 2 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Le fichier OpenAPI dépasse 2 Mo.")
    try:
        return extract_operations(content)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
