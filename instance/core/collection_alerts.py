"""Global, configurable warnings for collection status."""

from datetime import datetime, timedelta, timezone

from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from instance.core.collection_runtime import collection_contract_hash, import_key
from instance.core.integration_imports import ImportDefinition
from instance.src.db.models import CollectionRunDB


class CollectionAlertConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    revision: int = Field(ge=0)
    missed_occurrences: int = Field(default=2, ge=1, le=100)
    never_collected: bool = True
    failed: bool = True
    partial: bool = True
    interrupted: bool = True
    stale: bool = True
    pending_children: bool = True


def stale_after(schedule: str, started_at: datetime, occurrences: int) -> datetime | None:
    start = started_at.replace(tzinfo=timezone.utc) if started_at.tzinfo is None else started_at.astimezone(timezone.utc)
    trigger = CronTrigger.from_crontab(schedule, timezone="UTC")
    previous = None
    now = start + timedelta(microseconds=1)
    for _ in range(occurrences):
        previous = trigger.get_next_fire_time(previous, now)
        if previous is None:
            return None
        now = previous + timedelta(microseconds=1)
    return previous


def latest_collection_runs(
    session: Session, integration_type: str, instance_id: str,
    definitions: list[ImportDefinition], source_hash: str, *, success_only: bool,
) -> dict[str, CollectionRunDB]:
    contracts = [(import_key(item), collection_contract_hash(item)) for item in definitions]
    if not contracts:
        return {}
    matches = or_(*[
        and_(CollectionRunDB.import_key == key, CollectionRunDB.metrics["contract_hash"].as_string() == contract)
        for key, contract in contracts
    ])
    query = select(
        CollectionRunDB.id,
        func.row_number().over(
            partition_by=CollectionRunDB.import_key,
            order_by=(CollectionRunDB.started_at.desc(), CollectionRunDB.id.desc()),
        ).label("position"),
    ).where(
        CollectionRunDB.integration_type == integration_type,
        CollectionRunDB.instance_id == instance_id,
        CollectionRunDB.metrics["source_hash"].as_string() == source_hash,
        matches,
    )
    if success_only:
        query = query.where(
            CollectionRunDB.status == "SUCCESS", CollectionRunDB.mode != "caught_up",
            CollectionRunDB.metrics["committed"].as_boolean().is_(True),
        )
    ranked = query.subquery()
    rows = session.scalars(select(CollectionRunDB).where(
        CollectionRunDB.id.in_(select(ranked.c.id).where(ranked.c.position == 1))
    )).all()
    return {run.import_key: run for run in rows}


def import_alerts(
    definition: ImportDefinition, run: CollectionRunDB | None, success: CollectionRunDB | None,
    pending: dict[str, int], config: CollectionAlertConfig, now: datetime,
) -> list[str]:
    if definition.method != "GET" or not definition.object_type or not definition.id_field:
        return []
    result = []
    if success is None and config.never_collected:
        result.append("never_collected")
    if run and run.status == "FAILED" and config.failed:
        result.append("failed")
    if run and run.status == "PARTIAL" and config.partial:
        result.append("partial")
    if run and run.status == "ABANDONED" and config.interrupted:
        result.append("interrupted")
    if success and config.stale:
        deadline = stale_after(definition.schedule, success.started_at, config.missed_occurrences)
        if deadline is None:
            result.append("invalid_schedule")
        elif now >= deadline:
            result.append("stale")
    if pending and config.pending_children:
        result.append("pending_children")
    return result
