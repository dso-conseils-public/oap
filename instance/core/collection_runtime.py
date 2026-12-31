"""Atomic inventory publication, experimental delta checkpoints and durable audit."""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from time import perf_counter
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import uuid4

from sqlalchemy import Engine, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from instance.core.api_call_stats import ORIGIN_COLLECTION, api_call_context, flush_api_calls
from instance.core.collection_observer import CollectionBudgetExceeded, CollectionObserver, observe_collection
from instance.core.integration_imports import (
    ImportDefinition, OrderedDateUpdate, TimeWindowUpdate, UpdateDateField,
)
from instance.core.integration_packages import CollectionSourceIdentity, IntegrationInstance, LoadedIntegrationPackage
from instance.src.db.integration_objects import lock_integration_import
from instance.src.db.models import (
    CollectionRunDB, CollectionStageDB, CollectionStateDB, CollectionWorkDB, IntegrationDB,
)
from instance.src.tools.logger import get_api_logger

logger = get_api_logger()


class CollectionConfigurationChanged(RuntimeError):
    pass


class CollectionSourceGap(RuntimeError):
    pass


def _utc(value: datetime) -> datetime:
    # SQLite drops timezone metadata from columns that store UTC.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _source_identity(session: Session, loaded: LoadedIntegrationPackage, row: IntegrationDB) -> CollectionSourceIdentity:
    provider = loaded.package.source_identity
    if provider is None:
        raise ValueError(f"Package {loaded.model.id} has no collection source identity provider")
    identity = provider(session, row)
    if (not isinstance(identity, CollectionSourceIdentity)
            or not isinstance(identity.scope, tuple) or not isinstance(identity.credentials, tuple)
            or any(not isinstance(value, str) for value in (*identity.scope, *identity.credentials))):
        raise ValueError(f"Package {loaded.model.id} returned an invalid collection source identity")
    return identity


def _source_hash(session: Session, loaded: LoadedIntegrationPackage, row: IntegrationDB) -> str:
    identity = _source_identity(session, loaded, row)
    return _hash([row.id, row.server, *identity.scope])


def status_source_hash(session: Session, loaded: LoadedIntegrationPackage, row: IntegrationDB) -> str:
    """Conservatively invalidate freshness after changing the stored connection."""
    identity = _source_identity(session, loaded, row)
    return _hash([row.id, row.server, *identity.scope, *identity.credentials])


def import_key(definition: ImportDefinition) -> str:
    return _hash([definition.method, definition.path])


def collection_contract_hash(definition: ImportDefinition) -> str:
    config = definition.model_dump(mode="json", exclude={"name", "schedule"})
    if config["custom_object_type"] is False:
        del config["custom_object_type"]
    for source in (config, config.get("parent")):
        if source is not None:
            if source["count_parameter"] is True:
                del source["count_parameter"]
            if source["require_total"] is False:
                del source["require_total"]
            if source["verify_first_page"] is False:
                del source["verify_first_page"]
    parent = config.get("parent")
    if parent is not None:
        for key, default in (
            ("where", {}), ("detail", None), ("link_field", ""),
            ("child_document", False), ("skip_missing_child", False),
        ):
            if parent[key] == default:
                del parent[key]
    for detail in (config.get("detail"), (parent or {}).get("detail")):
        if detail is not None and detail["accept"] is None:
            del detail["accept"]
    if config["update"]:
        # Operational budgets can be tuned without discarding established coverage.
        config["update"] = {
            key: value for key, value in config["update"].items()
            if key in {"strategy", "qualification", "created", "modified", "date", "dependents"}
        }
    if config["parent_delta"] is False:
        del config["parent_delta"]
    return _hash(config)


def _date(value: datetime) -> str:
    return _utc(value).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _filtered(
    definition: ImportDefinition, field: UpdateDateField, lower: datetime, upper: datetime
) -> ImportDefinition:
    parsed = urlsplit(definition.path)
    query = [*parse_qsl(parsed.query, keep_blank_values=True),
             (field.query_parameter, f"[{_date(lower)},{_date(upper)}]")]
    return definition.model_copy(update={"path": parsed.path + "?" + urlencode(query), "update": None})


def _ordered(definition: ImportDefinition, policy: OrderedDateUpdate) -> ImportDefinition:
    parsed = urlsplit(definition.path)
    query = [*parse_qsl(parsed.query, keep_blank_values=True),
             (policy.date.query_parameter, f"{policy.date.source_field},DESC")]
    return definition.model_copy(update={"path": parsed.path + "?" + urlencode(query), "update": None})


def _enqueue(
    session: Session, scope: dict[str, str], definition: ImportDefinition,
    observer: CollectionObserver, now: datetime,
) -> int:
    if not definition.update or not definition.update.dependents:
        return 0
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        insert = postgresql_insert
    elif dialect == "sqlite":
        insert = sqlite_insert
    else:
        raise RuntimeError(f"Unsupported collection queue dialect: {dialect}")
    rows = [
        {**scope, "object_type": child, "parent_type": kind, "parent_id": identity,
         "parent_deleted": (kind, identity) in observer.deleted_identities,
         "generation": 1, "applied_generation": 0, "requested_at": now}
        for kind, identity in sorted(observer.identities)
        for child in definition.update.dependents
    ]
    for offset in range(0, len(rows), 500):
        statement = insert(CollectionWorkDB).values(rows[offset:offset + 500])
        session.execute(statement.on_conflict_do_update(
            index_elements=list(CollectionWorkDB.__table__.primary_key.columns),
            set_={
                "generation": CollectionWorkDB.generation + 1,
                "parent_deleted": statement.excluded.parent_deleted,
                "requested_at": now,
            },
        ))
    return len(rows)


def has_backlog(
    session: Session, integration_type: str, instance_id: str,
    definition: ImportDefinition, now: datetime,
) -> bool:
    if definition.parent_delta:
        return session.scalar(select(CollectionWorkDB.parent_id).where(
            CollectionWorkDB.integration_type == integration_type,
            CollectionWorkDB.instance_id == instance_id,
            CollectionWorkDB.object_type == definition.object_type,
            CollectionWorkDB.generation > CollectionWorkDB.applied_generation,
        ).limit(1)) is not None
    if not definition.update:
        return False
    state = session.get(CollectionStateDB, (integration_type, instance_id, import_key(definition)))
    return state is not None and (
        _utc(now) - timedelta(seconds=definition.update.settle_seconds) - _utc(state.covered_until)
    ).total_seconds() >= definition.update.max_window_seconds


def _pending_parent_records(
    session: Session, loaded: LoadedIntegrationPackage, instance_id: str, definition: ImportDefinition,
) -> list[tuple[str, bool]]:
    parent_type = loaded.package.full_child_coverage.get(definition.object_type)
    if parent_type is None:
        raise ValueError("Parent-delta import has no declared full child coverage")
    parents = [item for item in loaded.model.default_imports if item.object_type == parent_type]
    if len(parents) != 1:
        raise ValueError("Parent-delta import requires one default parent import")
    rows = session.execute(select(
        CollectionWorkDB.parent_id, CollectionWorkDB.parent_deleted,
    ).where(
        CollectionWorkDB.integration_type == loaded.model.id,
        CollectionWorkDB.instance_id == instance_id,
        CollectionWorkDB.import_key == import_key(parents[0]),
        CollectionWorkDB.object_type == definition.object_type,
        CollectionWorkDB.parent_type == parent_type,
        CollectionWorkDB.generation > CollectionWorkDB.applied_generation,
    ).order_by(CollectionWorkDB.parent_id)).all()
    return [(parent_id, parent_deleted) for parent_id, parent_deleted in rows]


def _complete_child_work(
    session: Session, loaded: LoadedIntegrationPackage, instance: IntegrationInstance,
    definition: ImportDefinition, observer: CollectionObserver, *, full_collection: bool,
) -> int:
    parent_type = loaded.package.full_child_coverage.get(definition.object_type)
    if parent_type is None or (definition.update is not None and not full_collection):
        return 0
    children = [item for item in loaded.model.default_imports if item.object_type == definition.object_type]
    parents = [item for item in loaded.model.default_imports if item.object_type == parent_type]
    if len(children) != 1 or len(parents) != 1:
        raise ValueError("Child coverage requires one default import for each object type")
    if collection_contract_hash(definition) != collection_contract_hash(children[0]):
        return 0
    parent_key = import_key(parents[0])
    state = session.get(CollectionStateDB, (loaded.model.id, instance.id, parent_key))
    instance_row = session.get(IntegrationDB, (loaded.model.id, instance.id))
    if (state is None or instance_row is None
            or state.source_hash != _source_hash(session, loaded, instance_row)):
        return 0
    conditions = (
        CollectionWorkDB.integration_type == loaded.model.id,
        CollectionWorkDB.instance_id == instance.id,
        CollectionWorkDB.import_key == parent_key,
        CollectionWorkDB.object_type == definition.object_type,
        CollectionWorkDB.parent_type == parent_type,
        CollectionWorkDB.generation > CollectionWorkDB.applied_generation,
    )
    statement = update(CollectionWorkDB).where(*conditions)
    if definition.parent is None:
        return session.execute(statement.values(applied_generation=CollectionWorkDB.generation)).rowcount
    count = 0
    parents_completed = sorted(observer.completed_parents)
    for offset in range(0, len(parents_completed), 500):
        count += session.execute(statement.where(
            CollectionWorkDB.parent_id.in_(parents_completed[offset:offset + 500])
        ).values(applied_generation=CollectionWorkDB.generation)).rowcount
    return count


def _complete_embedded_children(
    session: Session, loaded: LoadedIntegrationPackage, scope: dict[str, str], definition: ImportDefinition,
) -> int:
    """Apply children embedded in the published parents, then acknowledge those parents."""
    apply = loaded.package.apply_embedded_children
    if apply is None or not definition.update or not definition.update.dependents:
        return 0
    count = 0
    for child in definition.update.dependents:
        if loaded.package.full_child_coverage.get(child) != definition.object_type:
            continue
        conditions = (
            CollectionWorkDB.integration_type == scope["integration_type"],
            CollectionWorkDB.instance_id == scope["instance_id"],
            CollectionWorkDB.import_key == scope["import_key"],
            CollectionWorkDB.object_type == child,
            CollectionWorkDB.parent_type == definition.object_type,
            CollectionWorkDB.generation > CollectionWorkDB.applied_generation,
        )
        pending = list(session.scalars(
            select(CollectionWorkDB.parent_id).where(*conditions).order_by(CollectionWorkDB.parent_id)
        ))
        if not pending:
            continue
        covered = sorted(set(apply(
            session, instance_id=scope["instance_id"], child_type=child,
            parent_type=definition.object_type, parent_ids=pending,
        )) & set(pending))
        for offset in range(0, len(covered), 500):
            count += session.execute(update(CollectionWorkDB).where(
                *conditions, CollectionWorkDB.parent_id.in_(covered[offset:offset + 500]),
            ).values(applied_generation=CollectionWorkDB.generation)).rowcount
    return count


def execute_import(
    engine: Engine, loaded: LoadedIntegrationPackage, instance: IntegrationInstance,
    definition: ImportDefinition, *, now: datetime | None = None,
) -> dict[str, int]:
    """Own the transaction; a checkpoint is never committed without its data and work."""
    with api_call_context(ORIGIN_COLLECTION, instance_id=instance.id, import_key=import_key(definition)):
        try:
            return _execute_import(engine, loaded, instance, definition, now=now)
        finally:
            flush_api_calls(engine)


def _execute_import(
    engine: Engine, loaded: LoadedIntegrationPackage, instance: IntegrationInstance,
    definition: ImportDefinition, *, now: datetime | None = None,
) -> dict[str, int]:
    collect = loaded.package.collect
    if collect is None:
        raise ValueError("The package does not provide an inventory collector")
    requested_now = now
    scope = {
        "integration_type": loaded.model.id, "instance_id": instance.id,
        "import_key": import_key(definition),
    }
    run_id = str(uuid4())
    observer: CollectionObserver
    before = lower = upper = None
    mode = "full" if definition.update is None and not definition.parent_delta else "bootstrap"
    contract_hash = collection_contract_hash(definition)
    audit_identity: dict[str, str] = {"contract_hash": contract_hash}
    if definition.update:
        audit_identity["qualification"] = definition.update.qualification

    with Session(engine) as session:
        # One import at a time per instance: models collect independently of each other.
        lock_integration_import(
            session, integration_type=loaded.model.id, instance_id=instance.id,
            import_key=scope["import_key"],
        )
        now = _utc(requested_now or datetime.now(timezone.utc))
        now = now.replace(microsecond=(now.microsecond // 1000) * 1000)
        observer = CollectionObserver(policy=definition.update)
        # The instance lock is held while a separate transaction makes RUNNING durable.
        with Session(engine) as audit:
            stale = audit.execute(select(
                CollectionStageDB.run_id, func.count(),
            ).where(
                CollectionStageDB.integration_type == loaded.model.id,
                CollectionStageDB.instance_id == instance.id,
                CollectionStageDB.import_key == scope["import_key"],
            ).group_by(CollectionStageDB.run_id)).all()
            if stale:
                logger.warning(
                    "Discarding %d unpublished staged row(s) left by previous run(s) %s "
                    "(import %s of %s/%s): they were never published to the inventory",
                    sum(count for _, count in stale), [run_id for run_id, _ in stale],
                    scope["import_key"], loaded.model.id, instance.id,
                )
            audit.execute(delete(CollectionStageDB).where(
                CollectionStageDB.integration_type == loaded.model.id,
                CollectionStageDB.instance_id == instance.id,
                CollectionStageDB.import_key == scope["import_key"],
            ))
            audit_row = audit.get(IntegrationDB, (loaded.model.id, instance.id))
            if audit_row is not None:
                audit_identity["source_hash"] = status_source_hash(audit, loaded, audit_row)
            audit.execute(update(CollectionRunDB).where(
                CollectionRunDB.integration_type == loaded.model.id,
                CollectionRunDB.instance_id == instance.id,
                CollectionRunDB.import_key == scope["import_key"],
                CollectionRunDB.status == "RUNNING",
            ).values(status="ABANDONED", finished_at=now, error_type="InterruptedCollection"))
            audit.add(CollectionRunDB(
                id=run_id, **scope, import_name=definition.name, object_type=definition.object_type,
                mode=mode, status="RUNNING", started_at=now, metrics=dict(audit_identity),
            ))
            audit.commit()

        try:
            policy = definition.update
            row = session.get(IntegrationDB, (loaded.model.id, instance.id))
            if row is None or row.server != instance.server or row.name != instance.name:
                raise CollectionConfigurationChanged("The source instance changed before collection")
            source_hash = _source_hash(session, loaded, row)
            state = session.get(CollectionStateDB, tuple(scope.values())) if policy else None
            if policy:
                upper = now - timedelta(seconds=policy.settle_seconds)
                if state:
                    before = _utc(state.covered_until)
                    if state.contract_hash != contract_hash or state.source_hash != source_hash:
                        raise CollectionConfigurationChanged("The saved collection contract or source changed")
                    gap = (upper - before).total_seconds()
                    if gap < 0:
                        raise CollectionSourceGap("The collection clock moved behind its checkpoint")
                    if gap > policy.max_gap_seconds:
                        raise CollectionSourceGap("The interruption exceeds the configured source coverage")
                    upper = min(upper, before + timedelta(seconds=policy.max_window_seconds))
                    lower = before - timedelta(seconds=policy.overlap_seconds)
                    mode = "delta" if upper > before else "caught_up"
            elif definition.parent_delta:
                state = session.get(CollectionStateDB, tuple(scope.values()))
                if state:
                    if state.contract_hash != contract_hash or state.source_hash != source_hash:
                        raise CollectionConfigurationChanged("The saved collection contract or source changed")
                    observer.parent_records = _pending_parent_records(
                        session, loaded, instance.id, definition,
                    )
                    mode = "parent_delta" if observer.parent_records else "caught_up"
                upper = now

            counts: dict[str, int] = {}

            published_total = {"stored": 0}

            if loaded.package.publish_staged:
                observer.run_id = run_id

                def stage_objects(
                    object_type: str, objects: list[tuple[str, dict]], deleted: bool | None,
                ) -> int:
                    unique: dict[str, dict] = {}
                    for object_id, document in objects:
                        if object_id in unique:
                            observer.add("staged_duplicates")
                        unique[object_id] = dict(document)
                    if not unique:
                        return 0
                    dialect = engine.dialect.name
                    insert = (
                        postgresql_insert if dialect == "postgresql"
                        else sqlite_insert if dialect == "sqlite" else None
                    )
                    if insert is None:
                        raise RuntimeError(f"Unsupported collection staging dialect: {dialect}")
                    rows = [
                        {**scope, "run_id": run_id, "object_type": object_type,
                         "object_id": object_id, "deleted": deleted, "data": document}
                        for object_id, document in unique.items()
                    ]

                    def write(staging: Session) -> None:
                        for offset in range(0, len(rows), 500):
                            statement = insert(CollectionStageDB).values(rows[offset:offset + 500])
                            staging.execute(statement.on_conflict_do_update(
                                index_elements=[
                                    CollectionStageDB.run_id, CollectionStageDB.object_type,
                                    CollectionStageDB.object_id,
                                ],
                                set_={"data": statement.excluded.data, "deleted": statement.excluded.deleted},
                            ))

                    def drain(target: Session) -> dict[str, int]:
                        # The drain runs in parallel with the push: each page is applied to the
                        # inventory as soon as it is staged, so the UI fills during collection.
                        published = dict(loaded.package.publish_staged(
                            target, definition=definition, instance_id=instance.id,
                            import_key=scope["import_key"], run_id=run_id,
                        ))
                        target.execute(delete(CollectionStageDB).where(CollectionStageDB.run_id == run_id))
                        published_total["stored"] += published.get("stored", 0)
                        return published

                    if dialect == "sqlite":
                        write(session)
                        session.flush()
                        drain(session)
                    else:
                        # own committed transaction per page: visible to readers immediately
                        with Session(engine) as page:
                            write(page)
                            drain(page)
                            page.commit()
                    observer.add("staged_objects", len(unique))
                    return len(unique)

                observer.stage_objects = stage_objects

            def collect_observed(selected: ImportDefinition) -> dict[str, int]:
                counters = ("inventory_http_requests", "list_pages")
                previous = {key: observer.counts.get(key, 0) for key in counters}
                result = dict(collect(session, definition=selected, instance=instance))
                if policy and any(observer.counts.get(key, 0) <= previous[key] for key in counters):
                    raise RuntimeError("The package collector did not instrument its requests and pages")
                return result

            partial = False
            enqueued = completed = 0
            with observe_collection(observer):
                try:
                    if mode == "delta" and policy and lower is not None and upper is not None:
                        if isinstance(policy, TimeWindowUpdate):
                            for field in (policy.created, policy.modified):
                                observer.condition = (field.source_field, lower, upper)
                                result = collect_observed(_filtered(definition, field, lower, upper))
                                for key, value in result.items():
                                    counts[key] = counts.get(key, 0) + value
                        else:
                            observer.ordered_condition = (policy.date.source_field, lower, upper)
                            counts = collect_observed(_ordered(definition, policy))
                    elif mode != "caught_up":
                        counts = collect_observed(definition.model_copy(update={"update": None}))
                    else:
                        counts = {"stored": 0}
                    if mode != "caught_up" and loaded.package.publish_staged:
                        published = dict(loaded.package.publish_staged(
                            session, definition=definition, instance_id=instance.id,
                            import_key=scope["import_key"], run_id=run_id,
                        ))
                        counts["stored"] = published_total["stored"] + published.get("stored", 0)
                        counts["staged"] = observer.counts.get("staged_objects", 0) + published.get("staged", 0)
                        for name, processor in observer.deferred_post_processors:
                            counts[name] = processor()
                        session.execute(delete(CollectionStageDB).where(CollectionStageDB.run_id == run_id))
                    observer.check_time()
                except CollectionBudgetExceeded:
                    # Partial is better than nothing: publish the pages staged so far.
                    # The checkpoint is not advanced, so the next run re-reads the window.
                    partial = True
                    logger.warning(
                        "Collection budget exhausted on run %s (%s/%s import %s): "
                        "publishing the staged pages as a partial result",
                        run_id, loaded.model.id, instance.id, scope["import_key"],
                    )
                    if mode != "caught_up" and loaded.package.publish_staged:
                        published = dict(loaded.package.publish_staged(
                            session, definition=definition, instance_id=instance.id,
                            import_key=scope["import_key"], run_id=run_id,
                        ))
                        counts["stored"] = published_total["stored"] + published.get("stored", 0)
                        counts["staged"] = observer.counts.get("staged_objects", 0) + published.get("staged", 0)
                        for name, processor in observer.deferred_post_processors:
                            counts[name] = processor()
                        session.execute(delete(CollectionStageDB).where(CollectionStageDB.run_id == run_id))
                if not partial:
                    enqueued = _enqueue(session, scope, definition, observer, now)
                    completed = _complete_child_work(
                        session, loaded, instance, definition, observer,
                        full_collection=mode in {"full", "bootstrap"},
                    ) + _complete_embedded_children(session, loaded, scope, definition)
                if policy and upper is not None and not partial:
                    if state is None:
                        state = CollectionStateDB(**scope, contract_hash=contract_hash, source_hash=source_hash)
                        session.add(state)
                    state.covered_until, state.updated_at = upper, now
                elif definition.parent_delta and upper is not None and mode != "caught_up" and not partial:
                    if state is None:
                        state = CollectionStateDB(**scope, contract_hash=contract_hash, source_hash=source_hash)
                        session.add(state)
                    state.covered_until, state.updated_at = upper, now
                if not partial:
                    observer.check_time()
                session.execute(update(CollectionRunDB).where(CollectionRunDB.id == run_id).values(
                    status="PARTIAL" if partial else "SUCCESS", mode=mode,
                    finished_at=datetime.now(timezone.utc),
                    window_from=lower, window_to=upper,
                    checkpoint_before=before, checkpoint_after=before if partial else upper,
                    error_type="BudgetExceeded" if partial else None,
                    metrics={
                        **audit_identity,
                        "inventory": observer.counts, "result": counts,
                        "observed_objects": len(observer.identities), "work_enqueued": enqueued,
                        "work_completed": completed,
                        "committed": "partial" if partial else True,
                        "duration_ms": round((perf_counter() - observer.started) * 1000),
                    },
                ))
                session.commit()
        except Exception as error:
            session.rollback()
            try:
                with Session(engine) as audit:
                    audit.execute(update(CollectionRunDB).where(CollectionRunDB.id == run_id).values(
                        status="FAILED", mode=mode, finished_at=datetime.now(timezone.utc),
                        window_from=lower, window_to=upper,
                        checkpoint_before=before, checkpoint_after=before,
                        error_type=type(error).__name__,
                        metrics={**audit_identity, "inventory": observer.counts, "committed": False,
                                 "duration_ms": round((perf_counter() - observer.started) * 1000)},
                    ))
                    audit.commit()
            except Exception:
                logger.exception("Could not persist failed collection audit %s", run_id)
            raise
    return counts
