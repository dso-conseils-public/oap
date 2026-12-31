"""Bounded deployment initialization; never imports or starts the web server."""

import argparse
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import requests
from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from instance.core.env_loader import load_env_if_local
from instance.core.mock_credentials import get_mock_credentials
from instance.core.runtime_mode import deployment_mode, is_allowed_mock_server, locked_mock_url


logger = logging.getLogger("oap.deployment")
ROOT = Path(__file__).resolve().parent.parent


def wait_for_database(engine: Engine, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            return
        except OperationalError:
            if time.monotonic() >= deadline:
                raise RuntimeError("Database did not become available before the deadline") from None
            logger.info("Waiting for PostgreSQL (%d seconds remaining)", max(0, int(deadline - time.monotonic())))
            time.sleep(3)


def _wait_for_mock(target: str, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            response = requests.get(f"{target}/healthz", timeout=(5, 10), allow_redirects=False)
            if response.status_code == 200:
                return
            if response.status_code < 500:
                raise RuntimeError(f"Mock readiness returned HTTP {response.status_code}")
        except (requests.ConnectionError, requests.Timeout):
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError("Mock did not become available before the deadline")
        logger.info("Waiting for the mock and its initial fixtures")
        time.sleep(3)


def bootstrap_mock(engine: Engine, timeout: int) -> None:
    from instance.core.instance_imports import copying_manifest_imports
    from instance.core.integration_catalog import load_integration_models
    from instance.core.integration_packages import load_integration_packages
    from instance.integration_packages.vra.instances import save, test_connection
    from instance.integration_packages.vra.credentials import get_stored_credentials
    from instance.integration_packages.vra.secrets import decrypt_vra_secret
    from instance.src.db.models import IntegrationDB

    target = locked_mock_url()
    if target is None:
        raise ValueError("Mock bootstrap requires OAP_DEPLOYMENT_MODE=mock")
    auth = get_mock_credentials()
    if auth["username"] != auth["username"].upper():
        raise ValueError("Mock authentication username must be uppercase, as expected by the vRA client")
    _wait_for_mock(target, timeout)
    values = {
        "name": "mock", "server": target,
        "user_name": auth["username"], "password": auth["password"],
    }
    logger.info("Checking the locked mock integration")
    org_id = test_connection(values)
    with engine.begin() as connection, Session(bind=connection) as session:
        connection.execute(text("SELECT pg_advisory_xact_lock(hashtext('oap-deployment-bootstrap'))"))
        rows = session.query(IntegrationDB).all()
        mock_packages = {
            loaded.model.id for loaded in load_integration_packages()
            if loaded.package.mock_credential_policy is not None
        }
        if any(
            (row.integration_type == "vra" and (row.id != org_id or row.server != target))
            or (row.integration_type != "vra" and (
                row.integration_type not in mock_packages or not is_allowed_mock_server(row.server)
            ))
            for row in rows
        ):
            raise RuntimeError("Existing integrations do not belong to this locked mock installation")
        row = next((item for item in rows if item.integration_type == "vra"), None)
        model = next(model for model in load_integration_models() if model.id == "vra")
        if row is None:
            with copying_manifest_imports(session, model):
                save(session, values, None)
        else:
            credential = get_stored_credentials(session, row.id)
            if (
                credential.user_name != auth["username"].upper()
                or decrypt_vra_secret(credential.password) != auth["password"]
                or decrypt_vra_secret(credential.token) != auth["refresh_token"]
            ):
                values["name"] = row.name
                save(session, values, row.id)


def migrate(timeout: int) -> None:
    logger.info("Loading OAP configuration and validating its encryption key")
    if not os.environ.get("APP_TENANT"):
        raise ValueError("APP_TENANT is required by the deployment initializer")
    mode = deployment_mode()
    if mode == "mock":
        locked_mock_url()
    load_env_if_local()
    engine = create_engine(os.environ["DATABASE_URL"], connect_args={
        "connect_timeout": 5, "options": f"-c statement_timeout={timeout * 1000}",
    })
    try:
        logger.info("Waiting for the OAP database")
        wait_for_database(engine, timeout)
        logger.info("Applying OAP migrations")
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, check=False,
            timeout=timeout, env={
                **os.environ, "PGCONNECT_TIMEOUT": "5",
                "PGOPTIONS": os.environ.get("PGOPTIONS", "") + f" -c statement_timeout={timeout * 1000}",
            },
        )
        if result.returncode:
            raise RuntimeError(f"OAP migrations failed (exit {result.returncode}); startup blocked")
        if mode == "mock":
            bootstrap_mock(engine, timeout)
        logger.info("OAP initialization complete")
    finally:
        engine.dispose()


def provision_databases(timeout: int) -> None:
    logger.info("Loading credentials for the bundled PostgreSQL databases")
    tenant = os.environ["APP_TENANT"]
    # Un seul compte de connexion : postgres-oap (secret <release>-postgres-oap).
    databases = ["oap"]
    if deployment_mode() == "mock":
        databases.append("oap_mock")
    if any(name in {"postgres", "template0", "template1"} for name in databases):
        raise ValueError("Application databases must not use reserved names")
    url = URL.create(
        "postgresql+psycopg2", username=os.environ.get("POSTGRES_ADMIN_USERNAME", "postgres"),
        password=os.environ["POSTGRES_ADMIN_PASSWORD"],
        host=os.environ["APP_DATABASE_HOST"], port=5432, database="postgres",
    )
    engine = create_engine(url, isolation_level="AUTOCOMMIT", connect_args={"connect_timeout": 5})
    try:
        wait_for_database(engine, timeout)
        with engine.connect() as connection:
            quote = connection.dialect.identifier_preparer.quote
            connection.execute(text("SET statement_timeout = :timeout"), {"timeout": timeout * 1000})
            connection.execute(text("SELECT pg_advisory_lock(hashtext('oap-database-provisioning'))"))
            try:
                for name in databases:
                    logger.info("Preparing application database %s", name)
                    exists = connection.execute(text(
                        "SELECT 1 FROM pg_database WHERE datname = :name"
                    ), {"name": name}).scalar()
                    if not exists:
                        connection.execute(text(f"CREATE DATABASE {quote(name)}"))
                    logger.info("Database %s ready, data preserved", name)
            finally:
                connection.execute(text("SELECT pg_advisory_unlock(hashtext('oap-database-provisioning'))"))
    finally:
        engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("migrate", "provision-databases"))
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if args.command == "migrate":
            migrate(args.timeout)
        else:
            provision_databases(args.timeout)
    except (SQLAlchemyError, HTTPException, subprocess.TimeoutExpired) as error:
        # Driver exceptions may include SQL parameters or secret backend responses.
        logger.error("Initialization failed (%s); inspect the preceding stage", type(error).__name__)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
