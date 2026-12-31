import os

from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from pytz import utc

from instance.src.externalservices.integration_scheduler import sched_collect_integration_objects

scheduler = AsyncIOScheduler(jobstores={"default": MemoryJobStore()}, timezone=utc)


def configure_integration_scheduler(packages, enabled=True):
    scheduler.configure(jobstores={"default": MemoryJobStore()})
    if enabled:
        scheduler.add_job(
            sched_collect_integration_objects,
            trigger="cron",
            minute="*",
            second=5,
            id="collect_integration_objects",
            kwargs={"sched_name": "collect_integration_objects", "packages": tuple(packages)},
            max_instances=1,
        )


def configure_jsonb_mock_scheduler(packages):
    configure_integration_scheduler(
        packages, enabled=os.environ.get("OAP_VRA_OBJECTS_MOCK_COLLECT") == "true"
    )