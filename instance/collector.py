"""Dedicated scheduler process for one integration package."""

import logging
import os

from instance.core.env_loader import load_env_if_local

load_env_if_local()

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from instance.core.integration_packages import initialize_integration_packages, load_integration_packages_cached
from instance.core.runtime_mode import collector_mode, deployment_mode, locked_mock_url
from instance.core.tenant_identity import verify_tenant_identity
from instance.deployment import wait_for_database
from instance.src.tools.scheduler import configure_integration_scheduler, scheduler


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True, connect_args={"connect_timeout": 10})


def _database_startup_timeout() -> int:
    try:
        timeout = int(os.environ.get("OAP_DATABASE_STARTUP_TIMEOUT", "900"))
    except ValueError as exc:
        raise RuntimeError("OAP_DATABASE_STARTUP_TIMEOUT must be a positive integer") from exc
    if timeout <= 0:
        raise RuntimeError("OAP_DATABASE_STARTUP_TIMEOUT must be a positive integer")
    return timeout


@app.on_event("startup")
def startup_event() -> None:
    if collector_mode() != "external":
        raise RuntimeError("Dedicated collectors require OAP_COLLECTOR_MODE=external")
    if os.environ.get("OAP_JSONB_PROTOTYPE") == "true":
        raise RuntimeError("Dedicated collectors are not available in the JSONB prototype")
    package_id = os.environ.get("OAP_COLLECTOR_PACKAGE", "")
    if not package_id:
        raise RuntimeError("OAP_COLLECTOR_PACKAGE is required")
    if deployment_mode() == "mock":
        locked_mock_url()
    timeout = _database_startup_timeout()
    packages = [item for item in load_integration_packages_cached() if item.model.id == package_id]
    if len(packages) != 1 or packages[0].package.collect is None:
        raise RuntimeError(f"No collector is available for package {package_id}")
    wait_for_database(engine, timeout)
    with engine.begin() as connection:
        verify_tenant_identity(connection)
    initialize_integration_packages(packages, os.environ["DATABASE_URL"])
    configure_integration_scheduler(packages)
    scheduler.start()
    logging.getLogger("uvicorn.error").info("Collector started for integration package %s", package_id)


@app.get("/healthz", include_in_schema=False)
def healthz():
    if not scheduler.running:
        return JSONResponse(status_code=503, content={"status": "scheduler unavailable"})
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logging.getLogger("uvicorn.error").error("Collector readiness: database unavailable")
        return JSONResponse(status_code=503, content={"status": "database unavailable"})
    return {"status": "ok"}


@app.on_event("shutdown")
def shutdown_event() -> None:
    if scheduler.running:
        scheduler.shutdown()
    engine.dispose()
