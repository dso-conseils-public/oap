"""Imports d'une instance : recopie du manifeste de son intégration à la création de l'instance."""

import logging
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import create_engine, delete, event, exists, inspect, select, text, update
from sqlalchemy.orm import Session

from instance.core.collection_runtime import collection_contract_hash, import_key
from instance.core.integration_catalog import IntegrationModel
from instance.core.integration_imports import MAX_IMPORTS, ImportDefinition, check_unique_operations
from instance.core.inventory_query import object_table
from instance.src.db.models import (
    ApiCallStatDB, CollectionRunDB, CollectionStageDB, CollectionStateDB, CollectionWorkDB,
    InstanceImportDB, IntegrationDB,
)

ACTIVE = "active"
SUSPENDED = "suspended"
EXCLUDED = "excluded"


class InstanceImport(BaseModel):
    """Une ligne de la liste des imports d'une instance."""

    id: int
    position: int
    manifest_ref: str | None
    state: Literal["active", "suspended"]
    revision: int
    definition: ImportDefinition


class InstanceImportState(BaseModel):
    state: Literal["active", "suspended"]
    revision: int = Field(ge=1)


class InstanceImportChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    definition: ImportDefinition


class NewInstanceImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    definition: ImportDefinition


class ImportNotFound(LookupError):
    """L'import demandé ne fait pas partie de la liste de cette instance."""


class ImportConflict(RuntimeError):
    """L'import a été modifié depuis la lecture de sa révision."""


class ImportRefused(ValueError):
    """La liste obtenue ou l'opération demandée est refusée ; le message s'adresse à l'utilisateur."""


def manifest_rows(integration_type: str, instance_id: str, model: IntegrationModel) -> list[dict[str, object]]:
    """Lignes recopiées du manifeste, avec l'état qu'il déclare ; les imports exclus ne sont pas recopiés."""
    copied = [definition for definition in model.default_imports if definition.state != EXCLUDED]
    return [
        {
            "integration_type": integration_type, "instance_id": instance_id, "position": position,
            "manifest_ref": definition.name, "state": definition.state, "revision": 1,
            "definition": definition.model_dump(mode="json"),
        }
        for position, definition in enumerate(copied)
    ]


def listed_imports(
    session: Session, integration_type: str, instance_id: str, *, only_active: bool = False,
) -> list[tuple[ImportDefinition, str]]:
    """Imports d'une instance avec leur état, dans l'ordre de sa liste."""
    query = select(InstanceImportDB.definition, InstanceImportDB.state).where(
        InstanceImportDB.integration_type == integration_type,
        InstanceImportDB.instance_id == instance_id,
    )
    if only_active:
        query = query.where(InstanceImportDB.state == ACTIVE)
    return [
        (ImportDefinition.model_validate(definition), state)
        for definition, state in session.execute(query.order_by(InstanceImportDB.position, InstanceImportDB.id))
    ]


def active_imports(session: Session, integration_type: str, instance_id: str) -> list[ImportDefinition]:
    """Imports actifs d'une instance, dans l'ordre de sa liste ; les imports suspendus sont exclus."""
    return [
        definition
        for definition, _ in listed_imports(session, integration_type, instance_id, only_active=True)
    ]


def _as_instance_import(row: InstanceImportDB) -> InstanceImport:
    return InstanceImport(
        id=row.id, position=row.position, manifest_ref=row.manifest_ref, state=row.state,
        revision=row.revision, definition=ImportDefinition.model_validate(row.definition),
    )


def list_instance_imports(session: Session, integration_type: str, instance_id: str) -> list[InstanceImport]:
    """Lignes de la liste d'une instance, avec leur révision, dans l'ordre de la liste."""
    rows = session.scalars(
        select(InstanceImportDB).where(
            InstanceImportDB.integration_type == integration_type,
            InstanceImportDB.instance_id == instance_id,
        ).order_by(InstanceImportDB.position, InstanceImportDB.id)
    )
    return [_as_instance_import(row) for row in rows]


def set_import_state(
    session: Session, integration_type: str, instance_id: str, import_id: int, state: str, revision: int,
) -> InstanceImport:
    """Suspend ou réactive un import, si la révision lue est encore celle de la ligne.

    Une demande qui ne change pas l'état ne change pas la révision. La transaction reste
    à valider (ou à annuler) par l'appelant.
    """
    row = session.scalars(
        select(InstanceImportDB).where(
            InstanceImportDB.id == import_id,
            InstanceImportDB.integration_type == integration_type,
            InstanceImportDB.instance_id == instance_id,
        )
    ).one_or_none()
    if row is None:
        raise ImportNotFound(import_id)
    if row.revision != revision:
        raise ImportConflict(import_id)
    if row.state != state:
        changed = session.execute(
            update(InstanceImportDB)
            .where(InstanceImportDB.id == import_id, InstanceImportDB.revision == revision)
            .values(state=state, revision=revision + 1)
            .execution_options(synchronize_session=False)
        )
        if changed.rowcount != 1:
            raise ImportConflict(import_id)
        session.refresh(row)
    return _as_instance_import(row)


def _lock_list(session: Session, integration_type: str, instance_id: str) -> None:
    """Sérialise les changements de la liste d'une instance (autre verrou que celui des collectes)."""
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:scope), hashtext(:instance))"),
            {"scope": "oap-instance-imports-list", "instance": f"{integration_type}:{instance_id}"},
        )


def _list_rows(session: Session, integration_type: str, instance_id: str) -> list[InstanceImportDB]:
    return list(session.scalars(
        select(InstanceImportDB).where(
            InstanceImportDB.integration_type == integration_type,
            InstanceImportDB.instance_id == instance_id,
        ).order_by(InstanceImportDB.position, InstanceImportDB.id).execution_options(populate_existing=True)
    ))


def _check_list(model: IntegrationModel, definitions: list[ImportDefinition]) -> None:
    """Règles de la liste entière d'une instance, les mêmes que pour la configuration d'une intégration."""
    try:
        if len(definitions) > MAX_IMPORTS:
            raise ValueError(f"Une instance ne peut pas avoir plus de {MAX_IMPORTS} imports.")
        check_unique_operations(definitions)
        model.check_imports(definitions)
    except ValueError as error:
        raise ImportRefused(str(error)) from error


def _keep_collection_contract(
    model: IntegrationModel, child_coverage: Mapping[str, str], row: InstanceImportDB, definition: ImportDefinition,
) -> None:
    """Un import parent ou enfant du manifeste garde son contrat de collecte.

    Le travail des enfants est retrouvé par la clé de collecte (méthode et chemin) de l'import parent
    du manifeste, et n'est acquitté que si le contrat de l'enfant (``collection_contract_hash`` : tout
    sauf le nom et la fréquence) est celui du manifeste : changer l'un ou l'autre dans une instance
    rompt ce lien. Une ligne qui s'est déjà écartée du manifeste peut garder son contrat ou revenir à
    celui du manifeste.
    """
    manifest = next((item for item in model.default_imports if item.name == row.manifest_ref), None)
    if manifest is None or manifest.object_type not in {*child_coverage, *child_coverage.values()}:
        return
    allowed = {
        collection_contract_hash(ImportDefinition.model_validate(row.definition)), collection_contract_hash(manifest),
    }
    if collection_contract_hash(definition) not in allowed:
        raise ImportRefused(
            f"Le contrat de collecte de l'import « {manifest.name} » ne peut pas être changé : il est lié à "
            "d'autres imports du manifeste (parent ou enfant). Seuls son nom, sa fréquence et les budgets "
            "de sa mise à jour peuvent être changés."
        )


def replace_import(
    session: Session, model: IntegrationModel, child_coverage: Mapping[str, str], instance_id: str,
    import_id: int, revision: int, definition: ImportDefinition,
) -> InstanceImport:
    """Remplace la définition d'un import, si la révision lue est encore celle de la ligne.

    La liste obtenue doit respecter les règles de la liste d'une instance. Une définition identique à
    l'actuelle ne change pas la révision. La transaction reste à valider (ou à annuler) par l'appelant.
    """
    _lock_list(session, model.id, instance_id)
    rows = _list_rows(session, model.id, instance_id)
    row = next((item for item in rows if item.id == import_id), None)
    if row is None:
        raise ImportNotFound(import_id)
    if row.revision != revision:
        raise ImportConflict(import_id)
    if ImportDefinition.model_validate(row.definition) == definition:
        return _as_instance_import(row)
    _keep_collection_contract(model, child_coverage, row, definition)
    _check_list(model, [
        definition if item is row else ImportDefinition.model_validate(item.definition) for item in rows
    ])
    changed = session.execute(
        update(InstanceImportDB)
        .where(InstanceImportDB.id == import_id, InstanceImportDB.revision == revision)
        .values(definition=definition.model_dump(mode="json"), revision=revision + 1)
        .execution_options(synchronize_session=False)
    )
    if changed.rowcount != 1:
        raise ImportConflict(import_id)
    session.refresh(row)
    return _as_instance_import(row)


def add_import(
    session: Session, model: IntegrationModel, instance_id: str, definition: ImportDefinition,
) -> InstanceImport:
    """Ajoute à la main un import actif en fin de liste, sans référence du manifeste.

    La liste obtenue doit respecter les règles de la liste d'une instance. La transaction reste
    à valider (ou à annuler) par l'appelant.
    """
    _lock_list(session, model.id, instance_id)
    rows = _list_rows(session, model.id, instance_id)
    _check_list(model, [*(ImportDefinition.model_validate(item.definition) for item in rows), definition])
    row = InstanceImportDB(
        integration_type=model.id, instance_id=instance_id,
        position=max((item.position for item in rows), default=-1) + 1, manifest_ref=None, state=ACTIVE,
        revision=1, definition=definition.model_dump(mode="json"),
    )
    session.add(row)
    session.flush()
    return _as_instance_import(row)


def remove_import(
    session: Session, integration_type: str, instance_id: str, import_id: int, revision: int,
    *, purge: bool = False, model: IntegrationModel | None = None,
) -> None:
    """Retire de la liste un import ajouté à la main, si la révision lue est encore celle de la ligne.

    Un import du manifeste se suspend mais ne se retire pas. Par défaut les données collectées et
    l'état de collecte sont conservés ; ``purge=True`` les supprime avec la configuration, à condition
    qu'aucun autre import de l'instance ne collecte le même type d'objet (sinon ``ImportRefused``).
    ``model`` est requis pour purger. La transaction reste à valider (ou à annuler) par l'appelant.
    """
    _lock_list(session, integration_type, instance_id)
    rows = _list_rows(session, integration_type, instance_id)
    row = next((item for item in rows if item.id == import_id), None)
    if row is None:
        raise ImportNotFound(import_id)
    if row.manifest_ref is not None:
        raise ImportRefused(
            f"L'import « {row.manifest_ref} » vient du manifeste : il se suspend mais ne se retire pas."
        )
    if row.revision != revision:
        raise ImportConflict(import_id)
    if purge:
        if model is None:
            raise ImportRefused("La purge exige le modèle de l'intégration.")
        _purge_import_data(session, model, integration_type, instance_id, rows, row)
    removed = session.execute(
        delete(InstanceImportDB)
        .where(InstanceImportDB.id == import_id, InstanceImportDB.revision == revision)
        .execution_options(synchronize_session=False)
    )
    if removed.rowcount != 1:
        raise ImportConflict(import_id)
    session.expunge(row)


def _purge_import_data(
    session: Session, model: IntegrationModel, integration_type: str, instance_id: str,
    rows: list[InstanceImportDB], row: InstanceImportDB,
) -> None:
    """Supprime les objets et l'état de collecte d'un import retiré.

    Refusé si un autre import de la même instance collecte encore le même type d'objet : un objet
    stocké ne garde pas trace de l'import qui l'a collecté.
    """
    definition = ImportDefinition.model_validate(row.definition)
    object_type = definition.object_type
    if any(
        item.id != row.id and ImportDefinition.model_validate(item.definition).object_type == object_type
        for item in rows
    ):
        raise ImportRefused(
            f"Un autre import de l'instance collecte encore le type « {object_type} » : "
            "retirez cet autre import d'abord, ou choisissez de conserver les données."
        )
    key = import_key(definition)
    try:
        table = object_table(model)
    except RuntimeError:
        pass
    else:
        session.execute(
            text(f"DELETE FROM {table} WHERE instance_id = :iid AND object_type = :ot"),
            {"iid": instance_id, "ot": object_type},
        )
    for cls in (CollectionStateDB, CollectionRunDB, CollectionStageDB, CollectionWorkDB):
        session.execute(delete(cls).where(
            cls.integration_type == integration_type,
            cls.instance_id == instance_id,
            cls.import_key == key,
        ))
    session.execute(delete(ApiCallStatDB).where(
        ApiCallStatDB.instance_id == instance_id, ApiCallStatDB.import_key == key,
    ))


def purge_instance_data(session: Session, integration_type: str, instance_id: str) -> None:
    """Supprime toutes les données collectées d'une instance : objets de tous les types,
    état de collecte, runs, staging, travaux et statistiques d'appels.

    La configuration des imports est supprimée par la cascade de la suppression de l'instance.
    """
    existing = set(inspect(session.get_bind()).get_table_names())
    table = f"{integration_type.replace('-', '_')}_objects"
    if table in existing:
        session.execute(text(f"DELETE FROM {table} WHERE instance_id = :iid"), {"iid": instance_id})
    for cls in (CollectionStateDB, CollectionRunDB, CollectionStageDB, CollectionWorkDB):
        if cls.__tablename__ in existing:
            session.execute(delete(cls).where(
                cls.integration_type == integration_type, cls.instance_id == instance_id,
            ))
    if ApiCallStatDB.__tablename__ in existing:
        session.execute(delete(ApiCallStatDB).where(ApiCallStatDB.instance_id == instance_id))


@contextmanager
def copying_manifest_imports(session: Session, model: IntegrationModel) -> Iterator[None]:
    """Recopie le manifeste de ``model`` dans chaque instance créée par ``session`` pendant le bloc.

    La recopie suit l'insertion de l'instance dans la même transaction : si la création
    est annulée, la recopie l'est aussi.
    """

    def copy(flushed: Session, _flush_context: object) -> None:
        rows = [
            row for item in flushed.new
            if isinstance(item, IntegrationDB) and item.integration_type == model.id
            for row in manifest_rows(item.integration_type, item.id, model)
        ]
        if rows:
            flushed.connection().execute(InstanceImportDB.__table__.insert(), rows)

    event.listen(session, "after_flush", copy)
    try:
        yield
    finally:
        event.remove(session, "after_flush", copy)


def copy_existing_instances(session: Session, models: Iterable[IntegrationModel]) -> None:
    """Remplit la liste des imports des instances qui n'en ont encore aucune, avec le manifeste de leur intégration."""
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(hashtext('oap-instance-imports'))"))
    for model in models:
        missing = session.scalars(
            select(IntegrationDB.id).where(
                IntegrationDB.integration_type == model.id,
                ~exists().where(
                    InstanceImportDB.integration_type == IntegrationDB.integration_type,
                    InstanceImportDB.instance_id == IntegrationDB.id,
                ),
            ).order_by(IntegrationDB.id)
        ).all()
        if not missing:
            continue
        rows = [row for instance_id in missing for row in manifest_rows(model.id, instance_id, model)]
        if not rows:
            continue
        session.execute(InstanceImportDB.__table__.insert(), rows)
        logging.getLogger("uvicorn.error").info(
            "Imports of integration %s copied from the manifest to %d existing instance(s)", model.id, len(missing),
        )


def copy_existing_instances_at_startup(database_url: str, models: Iterable[IntegrationModel]) -> None:
    engine = create_engine(database_url)
    try:
        with Session(engine) as session, session.begin():
            copy_existing_instances(session, models)
    finally:
        engine.dispose()
