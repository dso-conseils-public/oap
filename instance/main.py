import uvicorn, os

from instance.core.env_loader import load_env_if_local
from instance.core.tenant_identity import verify_tenant_identity
from instance.core.runtime_mode import collector_mode, deployment_mode, locked_mock_url

load_env_if_local()
if os.environ.get("APP_TENANT"):
    from sqlalchemy import create_engine

    engine = create_engine(os.environ["DATABASE_URL"])
    try:
        with engine.begin() as connection:
            verify_tenant_identity(connection)
    finally:
        engine.dispose()

from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi_sqlalchemy import DBSessionMiddleware, db
from fastapi import FastAPI, Request, Depends
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
import logging

from instance.src.security.auth import require_admin
from instance.src.tools.middleware import CustomSessionMiddleware
from instance.src.tools.scheduler import (
    configure_integration_scheduler,
    configure_jsonb_mock_scheduler,
    scheduler,
)
from instance.src.routers.security import security
from instance.src.routers.root import root
from instance.src.routers.credentials import credentials_router
from instance.src.routers.integration_catalog import catalog
from instance.src.routers.metrics import metrics_router
from instance.src.routers.inventory import inventory_router
from instance.core.integration_packages import (
    initialize_integration_packages, load_integration_packages_cached,
)
from instance.core.instance_imports import copy_existing_instances_at_startup

from instance.core.config import settings
from instance.core.mock_route_policy import is_mock_credential_request

integration_packages = load_integration_packages_cached()


def include_routers(app):
    app.include_router(security)
    app.include_router(metrics_router)
    # Racine et inventaire sont anonymes ; la gestion des instances exige le rôle admin.
    app.include_router(root)
    app.include_router(inventory_router([loaded.model for loaded in integration_packages]))
    app.include_router(credentials_router(integration_packages), dependencies=[Depends(require_admin)])
    app.include_router(catalog)


def configure_middlewares(app):
    app.add_middleware(CustomSessionMiddleware)
    app.add_middleware(DBSessionMiddleware, db_url=os.environ.get("DATABASE_URL"))

    # securise les requetes
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


def start_oap():
    app = FastAPI(
        title=settings.PROJECT_NAME, version=settings.PROJECT_VERSION, docs_url=None
    )
    include_routers(app)
    configure_middlewares(app)
    if os.environ.get("OAP_JSONB_PROTOTYPE") == "true" or deployment_mode() == "mock":
        @app.middleware("http")
        async def block_external_integrations(request: Request, call_next):
            mock_credentials = is_mock_credential_request(
                request.method, request.url.path, integration_packages
            )
            if request.url.path.startswith("/cred/") and not mock_credentials:
                locked = deployment_mode() == "mock"
                return JSONResponse(
                    status_code=403 if locked else 503,
                    content={"detail": (
                        "This integration is managed by the locked mock deployment"
                        if locked else "External integrations are disabled in the JSONB prototype"
                    )},
                )
            return await call_next(request)
    return app


app = start_oap()


@app.get("/healthz", include_in_schema=False)
def healthz():
    try:
        db.session.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logging.getLogger("uvicorn.error").error("OAP readiness: database unavailable")
        return JSONResponse(status_code=503, content={"status": "database unavailable"})
    return {"status": "ok"}


# Register an event for application startup
@app.on_event("startup")
def startup_event():
    initialize_integration_packages(integration_packages, os.environ["DATABASE_URL"])
    copy_existing_instances_at_startup(
        os.environ["DATABASE_URL"], [loaded.model for loaded in integration_packages]
    )
    if collector_mode() == "external":
        if deployment_mode() == "mock":
            locked_mock_url()
        return
    if deployment_mode() == "mock":
        locked_mock_url()
        configure_integration_scheduler(integration_packages, enabled=True)
        scheduler.start()
    elif os.environ.get("OAP_JSONB_MOCK_SCHEDULERS") == "true":
        if os.environ.get("OAP_JSONB_PROTOTYPE") != "true":
            raise RuntimeError("JSONB mock schedulers require OAP_JSONB_PROTOTYPE=true")
        configure_jsonb_mock_scheduler(integration_packages)
        scheduler.start()
    elif os.environ.get("OAP_JSONB_PROTOTYPE") != "true":
        configure_integration_scheduler(
            integration_packages, enabled=os.environ.get("OAP_VRA_OBJECTS_INVENTORY") == "true"
        )
        scheduler.start()

# Unregister an event for application shutdown
@app.on_event("shutdown")
def shutdown_event():
    if scheduler.running:
        scheduler.shutdown()


if __name__ == "__main__":
    uvicorn.run("main:app", host="127.0.0.1", port=3000, log_level="info")
