import os
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from apscheduler.triggers.cron import CronTrigger
from pydantic import ValidationError
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from instance.core.integration_imports import ImportDefinition
from instance.core.collection_alerts import CollectionAlertConfig, import_alerts, latest_collection_runs
from instance.core.collection_runtime import execute_import, has_backlog, import_key, status_source_hash
from instance.core.instance_imports import active_imports
from instance.core.integration_packages import IntegrationInstance, LoadedIntegrationPackage
from instance.src.db.models import (
    CollectionAlertConfigDB, CollectionWorkDB, IntegrationDB, SchedLogsDB,
)
from instance.src.tools.logger import get_api_logger

_engine = None


def get_engine():
    """Moteur SQLAlchemy cree au premier usage : DATABASE_URL est lue a ce moment,
    pas a l'import du module (les tests posent la variable via une fixture)."""
    global _engine
    if _engine is None:
        _engine = create_engine(
            os.environ["DATABASE_URL"], echo=False, pool_pre_ping=True, pool_recycle=1800,
            connect_args={"connect_timeout": 10},
        )
    return _engine
logger = get_api_logger()


def sched_log_to_db(sched_id, start_date, status, message=None):
    log = SchedLogsDB(
        scheduler_id=sched_id, date=start_date,
        duration_sec=(datetime.now() - start_date).seconds, status=status, message=message,
    )
    try:
        with Session(get_engine()) as session:
            session.add(log)
            session.flush()
            session.execute(text(
                "DELETE FROM public.schedulerlogs WHERE scheduler_id = :sched_id "
                "AND date < (SELECT max(date) FROM public.schedulerlogs "
                "WHERE scheduler_id = :sched_id) - interval '1 days'"
            ), {"sched_id": sched_id})
            session.execute(text(
                "DELETE FROM public.schedulerlogs WHERE id IN ("
                "SELECT id FROM public.schedulerlogs WHERE scheduler_id = :sched_id "
                "AND message LIKE '%0 rows on error' AND status = 'SUCCESS' "
                "ORDER BY id DESC OFFSET 2)"
            ), {"sched_id": sched_id})
            session.commit()
    except Exception:
        logger.exception("sched_log_to_db failed")


def _due_imports(imports: Iterable[ImportDefinition], minute: datetime) -> list[ImportDefinition]:
    return [
        item for item in imports
        if CronTrigger.from_crontab(item.schedule, timezone="UTC").get_next_fire_time(None, minute) == minute
    ]


def _log_collection_alerts(
    loaded: LoadedIntegrationPackage, instance: IntegrationInstance,
    definitions: list[ImportDefinition], now: datetime,
) -> None:
    with Session(get_engine()) as session:
        row = session.get(IntegrationDB, (loaded.model.id, instance.id))
        if row is None:
            logger.warning("Cannot evaluate collection alerts: integration %s no longer exists", instance.id)
            return
        if loaded.package.instance_alerts:
            for message in loaded.package.instance_alerts(session, row):
                logger.warning("%s integration %s: %s", loaded.model.id, instance.id, message)
        saved = session.get(CollectionAlertConfigDB, 1)
        config = CollectionAlertConfig(revision=saved.revision, **saved.options) if saved else CollectionAlertConfig(revision=0)
        if not config.stale and not config.pending_children:
            return
        successes = latest_collection_runs(
            session, loaded.model.id, instance.id, definitions, status_source_hash(session, loaded, row),
            success_only=True,
        ) if config.stale else {}
        pending: dict[str, dict[str, int]] = {}
        if config.pending_children:
            rows = session.execute(select(
                CollectionWorkDB.import_key, CollectionWorkDB.object_type, func.count(),
            ).where(
                CollectionWorkDB.integration_type == loaded.model.id,
                CollectionWorkDB.instance_id == instance.id,
                CollectionWorkDB.generation > CollectionWorkDB.applied_generation,
            ).group_by(CollectionWorkDB.import_key, CollectionWorkDB.object_type)).all()
            for key, object_type, count in rows:
                pending.setdefault(key, {})[object_type] = count
        for definition in definitions:
            key = import_key(definition)
            outstanding = pending.get(key, {})
            alerts = import_alerts(definition, None, successes.get(key), outstanding, config, now)
            for alert in ("stale", "pending_children"):
                if alert in alerts:
                    logger.warning(
                        "%s import %s integration %s: %s; pending=%s",
                        loaded.model.id, definition.name, instance.id, alert, outstanding,
                    )


def _collect_package(sched_name: str, loaded: LoadedIntegrationPackage, minute: datetime) -> None:
    integration_type = loaded.model.id
    instances: list[tuple[IntegrationInstance, list[ImportDefinition]]] = []
    with Session(get_engine()) as session:
        for row in session.execute(
            select(IntegrationDB.id, IntegrationDB.name, IntegrationDB.server).where(
                IntegrationDB.integration_type == integration_type,
            ).order_by(IntegrationDB.id)
        ):
            try:
                definitions = active_imports(session, integration_type, row.id)
            except ValidationError:
                logger.exception("%s integration %s: invalid import list", integration_type, row.id)
                continue
            instances.append((IntegrationInstance(id=row.id, name=row.name, server=row.server), definitions))
    if not instances:
        return

    jobs = []
    for instance, definitions in instances:
        due = _due_imports(definitions, minute)
        for definition in definitions:
            if not definition.object_type:
                logger.warning(
                    "%s import %s of integration %s is not configured for inventory collection",
                    integration_type, definition.name, instance.id,
                )
                continue
            if definition not in due:
                with Session(get_engine()) as session:
                    if not has_backlog(session, integration_type, instance.id, definition, minute):
                        continue
            jobs.append((instance, definition))

    def run_job(instance: IntegrationInstance, definition: ImportDefinition) -> None:
        start_date = datetime.now()
        sched_id = f"{sched_name}_{integration_type}_{instance.id}_{definition.name}"
        try:
            counts = execute_import(get_engine(), loaded, instance, definition)
        except Exception as exc:
            logger.exception(
                "%s import %s failed for integration %s",
                integration_type, definition.name, instance.id,
            )
            sched_log_to_db(sched_id, start_date, "FAILED", message=f"{type(exc).__name__}: {exc}")
            return
        sched_log_to_db(sched_id, start_date, "SUCCESS", message=str(dict(counts)))

    logger.info(
        "%s tick %s: %d due collection job(s) for package %s across %d instance(s)",
        sched_name, minute, len(jobs), integration_type, len(instances),
    )

    # Each model (import) of an instance collects independently; OAP_COLLECT_MAX_PARALLEL
    # bounds how many run at once (default 8; 1 = strictly sequential, in the current thread).
    max_workers = max(1, int(os.environ.get("OAP_COLLECT_MAX_PARALLEL", "8")))
    if max_workers == 1:
        for instance, definition in jobs:
            run_job(instance, definition)
    else:
        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="oap-collect") as pool:
            futures = [pool.submit(run_job, instance, definition) for instance, definition in jobs]
            for future in futures:
                future.result()
    for instance, definitions in instances:
        _log_collection_alerts(loaded, instance, definitions, datetime.now(timezone.utc))


def sched_collect_integration_objects(
    sched_name: str, packages: Iterable[LoadedIntegrationPackage]
) -> None:
    """Run the imports due this minute for every instance of every collecting package."""
    minute = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    for loaded in packages:
        if loaded.package.collect is None:
            continue
        try:
            _collect_package(sched_name, loaded, minute)
        except Exception:
            logger.exception("Collection of integration package %s failed", loaded.model.id)