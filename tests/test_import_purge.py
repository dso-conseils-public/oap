from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from instance.core import instance_imports
from instance.core.collection_runtime import import_key
from instance.core.integration_imports import ImportDefinition
from instance.src.db.models import (
    ApiCallStatDB, Base, CollectionRunDB, CollectionStageDB, CollectionStateDB, CollectionWorkDB,
    InstanceImportDB, IntegrationDB,
)
from instance.src.routers import integration_catalog as router
from instance.src.security.auth import require_admin


BASE = "/integrations/models/vra/instances/org-1/imports"


def custom_item(path="/custom/api/items", name="Choses", object_type="custom_thing", custom_object_type=None):
    return {
        "name": name, "method": "GET", "path": path, "schedule": "*/5 * * * *",
        "items_path": "content", "id_field": "id", "object_type": object_type,
        "custom_object_type": (object_type not in ("deployment",)) if custom_object_type is None else custom_object_type,
    }


@pytest.fixture
def api(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=[
        IntegrationDB.__table__, InstanceImportDB.__table__,
        CollectionStateDB.__table__, CollectionRunDB.__table__,
        CollectionStageDB.__table__, CollectionWorkDB.__table__, ApiCallStatDB.__table__,
    ])
    session = Session(engine)
    session.execute(text(
        "CREATE TABLE vra_objects (instance_id TEXT, object_type TEXT, object_id TEXT, data TEXT)"
    ))
    session.execute(text(
        "INSERT INTO vra_objects VALUES "
        "('org-1','custom_thing','a','{}'),('org-1','custom_thing','b','{}'),('org-1','deployment','c','{}')"
    ))
    session.add(IntegrationDB(integration_type="vra", id="org-1", name="Production", server="http://source"))
    session.commit()
    monkeypatch.setattr(router, "db", SimpleNamespace(session=session))
    monkeypatch.setattr(instance_imports, "object_table", lambda _model: "vra_objects")
    app = FastAPI()
    app.include_router(router.catalog)
    app.dependency_overrides[require_admin] = lambda: None
    yield TestClient(app), session
    session.close()
    engine.dispose()


def objects(session):
    return sorted(session.execute(text("SELECT object_type, object_id FROM vra_objects")).all())


def add_custom_import(client, session, item):
    response = client.post(BASE, json={"definition": item})
    assert response.status_code == 201, response.text
    row = response.json()
    definition = ImportDefinition.model_validate(row["definition"])
    session.add(CollectionStateDB(
        integration_type="vra", instance_id="org-1", import_key=import_key(definition),
        contract_hash="x", source_hash="y",
        covered_until=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc),
    ))
    session.commit()
    return row, definition


def test_purge_deletes_objects_and_collection_state(api):
    client, session = api
    row, definition = add_custom_import(client, session, custom_item())
    assert ("custom_thing", "a") in objects(session)
    response = client.delete(f"{BASE}/{row['id']}?revision=1&purge=true")
    assert response.status_code == 200, response.text
    assert "supprimés" in response.json()["message"]
    assert objects(session) == [("deployment", "c")]
    key = import_key(definition)
    assert session.execute(
        text("SELECT count(*) FROM collection_states WHERE import_key = :k"), {"k": key}
    ).scalar() == 0
    assert client.get(BASE).json() == []


def test_remove_without_purge_keeps_data(api):
    client, session = api
    row, _definition = add_custom_import(client, session, custom_item())
    response = client.delete(f"{BASE}/{row['id']}?revision=1")
    assert response.status_code == 200
    assert "conservées" in response.json()["message"]
    assert ("custom_thing", "a") in objects(session)
    assert client.get(BASE).json() == []


def test_purge_refused_when_another_import_shares_the_object_type(api):
    client, session = api
    first = client.post(BASE, json={"definition": custom_item(path="/x", object_type="deployment", custom_object_type=False)})
    assert first.status_code == 201, first.text
    second = client.post(BASE, json={"definition": custom_item(path="/y", object_type="deployment", custom_object_type=False)})
    assert second.status_code == 201, second.text
    response = client.delete(f"{BASE}/{first.json()['id']}?revision=1&purge=true")
    assert response.status_code == 422
    assert "collecte encore le type" in response.json()["detail"]
    assert ("deployment", "c") in objects(session)
    assert len(client.get(BASE).json()) == 2
