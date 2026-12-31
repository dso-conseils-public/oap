"""Common inventory endpoints for every object type declared by integration manifests."""

from collections.abc import Iterable
from datetime import date

from fastapi import APIRouter, Query
from pydantic import AwareDatetime

from instance.core.config import settings
from instance.core.integration_catalog import IntegrationModel
from instance.core.inventory_query import DateKind, Inventory
from instance.src.tools.logger import log


def inventory_router(models: Iterable[IntegrationModel]) -> APIRouter:
    inventory = Inventory(models)
    router = APIRouter(prefix="/inventory/{integration}/{object_type}", tags=["inventory"])

    @router.get("/columns")
    @log
    def columns(integration: str, object_type: str):
        target = inventory.target(integration, object_type)
        return {"tenant": settings.PROJECT_NAME, "columns": inventory.columns(target), "storage_mode": "jsonb"}

    @router.get("/filter-options")
    @log
    def filter_options(integration: str, object_type: str):
        target = inventory.target(integration, object_type)
        return {"tenant": settings.PROJECT_NAME, **inventory.filter_options(target)}

    @router.get("/objects")
    @log
    def objects(
        integration: str,
        object_type: str,
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=10, ge=-1),
        filters: str = Query(default=""),
        order_by: str = Query(default=""),
        instance: str | None = None,
        deleted: bool | None = None,
        created_from: date | None = None,
        created_to: date | None = None,
        date_kind: DateKind | None = None,
        date_from: AwareDatetime | None = None,
        date_to: AwareDatetime | None = None,
        full_documents: bool = False,
    ):
        return inventory.objects(
            inventory.target(integration, object_type), page=page, page_size=page_size,
            filters=filters, order_by=order_by, instance=instance, deleted=deleted,
            created_from=created_from, created_to=created_to, full_documents=full_documents,
            date_kind=date_kind, date_from=date_from, date_to=date_to,
        )

    @router.get("/objects/{identity}")
    @log
    def document(integration: str, object_type: str, identity: str, instance: str | None = None):
        return {"data": inventory.document(inventory.target(integration, object_type), identity, instance)}

    @router.get("/objects/{identity}/related")
    @log
    def related(integration: str, object_type: str, identity: str, instance: str | None = None):
        return inventory.related(inventory.target(integration, object_type), identity, instance)

    return router
