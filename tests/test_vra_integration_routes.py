from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from instance.integration_packages.vra import secrets as vra_secrets
from instance.core.integration_catalog import IntegrationModel
from instance.core.integration_packages import IntegrationPackage, LoadedIntegrationPackage, load_integration_packages
from instance.integration_packages.vra import instances
from instance.src.db.models import AppSecretDB, InstanceImportDB, IntegrationDB
from instance.src.routers import credentials as router
from instance.integration_packages.vra import credentials
from instance.integration_packages.vra.models import VraCredentialsDB
from instance.src.tools.tools import APIException


@pytest.fixture
def api(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
    IntegrationDB.__table__.create(engine)
    InstanceImportDB.__table__.create(engine)
    VraCredentialsDB.__table__.create(engine)
    AppSecretDB.__table__.create(engine)
    from cryptography.fernet import Fernet
    from sqlalchemy import text as _text
    with engine.begin() as conn:
        conn.execute(_text("INSERT INTO app_secrets (name, value) VALUES ('fernet_key', :k)"), {"k": Fernet.generate_key().decode()})
    session = Session(engine)
    monkeypatch.setattr(router, "db", SimpleNamespace(session=session))
    monkeypatch.setattr(instances, "_lock", lambda session: None)
    monkeypatch.setenv("OAP_JSONB_MOCK_SCHEDULERS", "true")
    cipher = Fernet(Fernet.generate_key())
    monkeypatch.setattr(credentials, "vraRenewToken", lambda **kwargs: "refresh")
    monkeypatch.setattr(credentials, "vraGenerateBearerToken", lambda **kwargs: "bearer")
    monkeypatch.setattr(credentials, "vraGetOrgId", lambda **kwargs: "org-1")
    app = FastAPI()
    app.include_router(router.credentials_router(load_integration_packages()))
    yield TestClient(app), session
    session.close()
    engine.dispose()


def body(name="dev", user="OAP", password="secret", server="127.0.0.1:8080"):
    return {"name": name, "user_name": user, "password": password, "server": server}


def test_connection_checks_identity_without_persisting_or_returning_credentials(api, monkeypatch):
    client, session = api
    response = client.post("/cred/integrations/vra/test", json=body())
    assert response.status_code == 200 and response.json() == {"account_key": "org-1"}
    assert session.query(IntegrationDB).count() == 0
    assert client.post("/cred/integrations/vra", json=body()).status_code == 200
    before = session.query(VraCredentialsDB).one().token
    monkeypatch.setattr(credentials, "vraRenewToken", MagicMock(side_effect=ConnectionError()))
    response = client.post("/cred/integrations/vra/test", json=body("other", password="wrong"))
    assert response.status_code == 400 and "wrong" not in response.text
    assert session.query(VraCredentialsDB).one().token == before
    assert client.post("/cred/integrations/unknown/test", json=body()).status_code == 404
    invalid = client.post("/cred/integrations/vra", json={**body(), "unexpected": True})
    assert invalid.status_code == 422 and "secret" not in invalid.text


def test_saved_connection_checks_the_stored_token_used_by_collection(api, monkeypatch):
    from instance.integration_packages.vra.iaas import VraApiError
    client, _ = api
    assert client.post("/cred/integrations/vra/org-1/test").status_code == 404
    assert client.post("/cred/integrations/vra", json=body()).status_code == 200
    monkeypatch.setattr(credentials, "vraRenewToken", MagicMock(side_effect=AssertionError("password login")))
    bearer = MagicMock(return_value="bearer")
    monkeypatch.setattr(credentials, "vraGenerateBearerToken", bearer)
    response = client.post("/cred/integrations/vra/org-1/test")
    assert response.status_code == 200 and response.json() == {"account_key": "org-1"}
    bearer.assert_called_once_with(serverfqdn="http://127.0.0.1:8080", token="refresh")
    bearer.side_effect = VraApiError("Obtention du jeton vRA", 400)
    response = client.post("/cred/integrations/vra/org-1/test")
    assert response.status_code == 400
    assert response.json()["detail"]["error"] == "Connexion à vRA impossible : Obtention du jeton vRA : HTTP 400."
    bearer.side_effect = None
    monkeypatch.setattr(credentials, "vraGetOrgId", lambda **kwargs: "org-2")
    response = client.post("/cred/integrations/vra/org-1/test")
    assert response.status_code == 409 and "tenant a changé" in response.json()["detail"]["error"]


def test_instance_routes_use_the_selected_packages_own_fields(api):
    _, session = api
    model = IntegrationModel.model_validate({
        "id": "lab", "name": "Laboratoire", "description": "Test", "icon": "L",
        "manifest_version": 1, "version": "1.0.0", "package_api": 1, "instance_fields": [
            {"name": "key", "label": "Clé", "type": "password"}],
    })
    lab = MagicMock()
    lab.test_connection.return_value = "lab-id"
    lab.save.return_value = {"account_key": "lab-id", "name": "Labo"}
    app = FastAPI()
    app.include_router(router.credentials_router([LoadedIntegrationPackage(model, IntegrationPackage("lab", instances=lab))]))
    client = TestClient(app)
    values = {"name": "Labo", "key": " only a test "}
    assert client.post("/cred/integrations/lab/test", json=values).json() == {"account_key": "lab-id"}
    lab.test_connection.assert_called_once_with(values)
    assert client.post("/cred/integrations/lab", json=values).json() == lab.save.return_value
    lab.save.assert_called_once_with(session, values, None)
    assert client.post("/cred/integrations/lab", json=body()).status_code == 422
    assert client.post("/cred/integrations/vra", json=body()).status_code == 404


def test_crud_persists_encrypted_secrets_and_uses_tenant_id(api, monkeypatch):
    client, session = api
    created = client.post("/cred/integrations/vra", json=body())
    assert created.status_code == 200
    assert created.json() == {
        "account_key": "org-1", "account_type": "vraAccount", "name": "dev",
        "org_id": "org-1", "server": "http://127.0.0.1:8080", "user_name": "OAP",
    }
    assert "secret" not in created.text
    stored = session.query(IntegrationDB).one()
    credential = session.query(VraCredentialsDB).one()
    assert credential.password != "secret" and credential.token != "refresh"
    assert vra_secrets.decrypt_vra_secret(credential.password) == "secret"
    assert vra_secrets.decrypt_vra_secret(credential.token) == "refresh"
    assert client.get("/cred/integrations/vra").json() == [created.json()]
    model = next(item.model for item in load_integration_packages() if item.model.id == "vra")
    copied = session.query(InstanceImportDB).order_by(InstanceImportDB.position).all()
    assert [(row.instance_id, row.position, row.manifest_ref, row.state, row.revision, row.definition)
            for row in copied] == [
        ("org-1", position, item.name, item.state, 1, item.model_dump(mode="json"))
        for position, item in enumerate(item for item in model.default_imports if item.state != "excluded")
    ]

    auth = MagicMock(return_value="new-refresh")
    monkeypatch.setattr(credentials, "vraRenewToken", auth)
    updated = client.put("/cred/integrations/vra/org-1", json=body("renamed", "other", "new-secret"))
    assert updated.status_code == 200
    assert updated.json()["account_key"] == "org-1"
    assert updated.json()["user_name"] == "OTHER"
    assert "new-secret" not in updated.text
    auth.assert_called_once_with(user_name="OTHER", password="new-secret", server=stored.server)
    session.refresh(credential)
    assert vra_secrets.decrypt_vra_secret(credential.password) == "new-secret"
    assert vra_secrets.decrypt_vra_secret(credential.token) == "new-refresh"

    assert client.delete("/cred/integrations/vra/org-1").status_code == 200
    assert session.query(IntegrationDB).count() == 0
    assert session.query(VraCredentialsDB).count() == 0
    assert session.query(InstanceImportDB).count() == 0
    assert client.delete("/cred/integrations/vra/org-1").status_code == 404


def test_delete_instance_can_purge_the_collected_data(api, monkeypatch):
    from datetime import datetime, timezone

    from instance.integration_packages.vra.models import VraObjectDB
    from instance.src.db.models import ApiCallStatDB, CollectionStateDB

    client, session = api
    engine = session.get_bind()
    VraObjectDB.__table__.create(engine)
    CollectionStateDB.__table__.create(engine)
    ApiCallStatDB.__table__.create(engine)
    assert client.post("/cred/integrations/vra", json=body()).status_code == 200
    session.add(VraObjectDB(instance_id="org-1", object_type="deployment", object_id="dep-1", data={"id": "dep-1"}))
    session.add(CollectionStateDB(
        integration_type="vra", instance_id="org-1", import_key="deployments",
        contract_hash="c" * 64, source_hash="s" * 64,
        covered_until=datetime(2026, 1, 1, tzinfo=timezone.utc),
        updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    ))
    session.add(ApiCallStatDB(
        hour=datetime(2026, 1, 1, tzinfo=timezone.utc), host="h", origin="collecte", instance_id="org-1",
        import_key="deployments", method="GET", endpoint="/x", status_class="2xx", service="x",
        calls=1, duration_ms=1, response_bytes=1,
    ))
    session.commit()

    # Sans purge : les objets collectés et les stats d'appels restent (l'état de collecte
    # part en CASCADE avec l'instance, comme avant).
    assert client.delete("/cred/integrations/vra/org-1").status_code == 200
    assert session.query(VraObjectDB).count() == 1
    assert session.query(ApiCallStatDB).count() == 1
    assert session.query(CollectionStateDB).count() == 0

    # Avec purge : tout part.
    assert client.post("/cred/integrations/vra", json=body()).status_code == 200
    response = client.delete("/cred/integrations/vra/org-1", params={"purge": True})
    assert response.status_code == 200
    assert "données collectées supprimées" in response.json()["message"]
    assert session.query(IntegrationDB).count() == 0
    assert session.query(VraObjectDB).count() == 0
    assert session.query(ApiCallStatDB).count() == 0


def test_names_and_tenants_are_unique_on_create_and_update(api, monkeypatch):
    client, session = api
    assert client.post("/cred/integrations/vra", json=body("Production")).status_code == 200
    assert client.post("/cred/integrations/vra", json=body(" production ")).status_code == 409
    duplicate = client.post("/cred/integrations/vra", json=body("other"))
    assert duplicate.status_code == 409 and "tenant" in duplicate.json()["detail"]
    monkeypatch.setattr(credentials, "vraGetOrgId", lambda **kwargs: "org-2")
    assert client.post("/cred/integrations/vra", json=body("other")).status_code == 200
    monkeypatch.setattr(credentials, "vraGetOrgId", lambda **kwargs: "org-1")
    response = client.put("/cred/integrations/vra/org-2", json=body("other", password="changed"))
    assert response.status_code == 409
    assert session.get(IntegrationDB, ("vra", "org-2")).name == "other"


def test_changing_tenant_moves_credentials_with_the_instance(api, monkeypatch):
    client, session = api
    assert client.post("/cred/integrations/vra", json=body()).status_code == 200
    monkeypatch.setattr(credentials, "vraGetOrgId", lambda **kwargs: "org-2")
    response = client.put("/cred/integrations/vra/org-1", json=body(password="new-secret"))
    assert response.status_code == 200 and response.json()["org_id"] == "org-2"
    assert session.get(VraCredentialsDB, "org-1") is None
    assert vra_secrets.decrypt_vra_secret(session.get(VraCredentialsDB, "org-2").password) == "new-secret"
    assert {row.instance_id for row in session.query(InstanceImportDB)} == {"org-2"}


def test_database_constraints_prevent_duplicate_tenant_and_name(api):
    client, session = api
    assert client.post("/cred/integrations/vra", json=body()).status_code == 200
    original = session.get(IntegrationDB, ("vra", "org-1"))
    session.add(IntegrationDB(
        integration_type="vra", id="org-2", name=" DEV ",
        server=original.server,
    ))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()
    session.add(IntegrationDB(
        integration_type="vra", id="org-1", name="other",
        server=original.server,
    ))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


@pytest.mark.parametrize("operation", ["create", "update"])
def test_failed_authentication_never_changes_data(api, monkeypatch, operation):
    client, session = api
    if operation == "update":
        assert client.post("/cred/integrations/vra", json=body()).status_code == 200
        before = session.query(VraCredentialsDB).one().password
    monkeypatch.setattr(credentials, "vraRenewToken", MagicMock(side_effect=ConnectionError()))
    response = (
        client.post("/cred/integrations/vra", json=body())
        if operation == "create"
        else client.put("/cred/integrations/vra/org-1", json=body("changed", password="wrong"))
    )
    assert response.status_code == 400
    assert "wrong" not in response.text and "secret" not in response.text
    if operation == "create":
        assert session.query(IntegrationDB).count() == 0
    else:
        stored = session.query(IntegrationDB).one()
        assert stored.name == "dev" and session.query(VraCredentialsDB).one().password == before


@pytest.mark.parametrize("field,value", [
    ("password", None), ("password", ""), ("user_name", None),
    ("user_name", ""), ("user_name", "   "),
])
def test_missing_credentials_are_rejected(api, field, value):
    client, session = api
    assert client.post("/cred/integrations/vra", json=body()).status_code == 200
    update = body()
    if value is None:
        del update[field]
    else:
        update[field] = value
    assert client.put("/cred/integrations/vra/org-1", json=update).status_code == 422
    assert session.query(IntegrationDB).count() == 1


def test_timeout_and_http_status_are_reported_without_saving(api, monkeypatch):
    from instance.integration_packages.vra.iaas import VraApiError
    from instance.src.tools import tools
    client, session = api
    from instance.integration_packages.vra.iaas import vraRenewToken
    monkeypatch.setattr(credentials, "vraRenewToken", vraRenewToken)
    request = MagicMock(side_effect=requests.Timeout())
    monkeypatch.setattr(tools.requests, "post", request)
    response = client.post("/cred/integrations/vra", json=body())
    assert response.status_code == 400
    assert "délai" in response.json()["detail"]["error"]
    assert request.call_args.kwargs["timeout"] == (5, 15)
    monkeypatch.setattr(credentials, "vraRenewToken", MagicMock(side_effect=VraApiError("Authentification vRA", 401)))
    response = client.post("/cred/integrations/vra", json=body())
    assert response.status_code == 400 and "HTTP 401" in response.json()["detail"]["error"]
    assert session.query(IntegrationDB).count() == 0


def test_collector_credentials_read_the_integration_and_follow_updates(api, monkeypatch):
    client, session = api
    credentials.get_vra_cred_values.cache_clear()
    try:
        with pytest.raises(APIException):
            credentials.get_vra_cred_values("dev", session)
        bearer = MagicMock(return_value="bearer")
        monkeypatch.setattr(credentials, "vraGenerateBearerToken", bearer)
        assert client.post("/cred/integrations/vra", json=body()).status_code == 200
        values = credentials.get_vra_cred_values("dev", session)
        assert values["server"] == "http://127.0.0.1:8080"
        assert values["org_id"] == "org-1" and values["bearerToken"] == "bearer"
        assert "password" not in values
        assert bearer.call_args.kwargs["token"] == "refresh"

        assert client.put("/cred/integrations/vra/org-1", json=body(server="localhost:8080")).status_code == 200
        assert credentials.get_vra_cred_values("dev", session)["server"] == "http://localhost:8080"
    finally:
        credentials.get_vra_cred_values.cache_clear()


@pytest.mark.parametrize("response,expected", [
    ({"results": [{"id": "tenant-123"}]}, "tenant-123"),
    ({"refLinks": ["/csp/gateway/am/api/orgs/acme-org-0001"]}, "acme-org-0001"),
])
def test_vra_tenant_response_formats(monkeypatch, response, expected):
    from instance.integration_packages.vra import iaas
    monkeypatch.delenv("OAP_JSONB_MOCK_SCHEDULERS", raising=False)
    result = MagicMock(ok=True, status_code=200)
    result.json.return_value = response
    request = MagicMock(return_value=result)
    monkeypatch.setattr(iaas, "invoke_apiV3", request)
    assert iaas.vraGetOrgId(serverfqdn="https://vra.example.test", bearerToken="bearer") == expected
    assert request.call_args.args[2] == {"csp-auth-token": "bearer"}


def test_api_logger_redacts_passwords(monkeypatch):
    from instance.src.tools import logger
    messages = []
    sink = MagicMock()
    sink.info.side_effect = messages.append
    sink.debug.side_effect = messages.append
    monkeypatch.setattr(logger, "get_api_logger", lambda: sink)
    @logger.log
    def operation(**kwargs):
        return "ok"
    assert operation(password="secret", token="refresh") == "ok"
    assert "secret" not in "\n".join(messages)
    assert "refresh" not in "\n".join(messages)
