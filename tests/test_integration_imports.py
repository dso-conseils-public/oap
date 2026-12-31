import json
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from sqlalchemy import inspect, text

from instance.core.instance_imports import manifest_rows
from instance.core.integration_catalog import load_integration_models
from instance.src.db.models import InstanceImportDB, IntegrationDB
from instance.src.routers import integration_catalog as router
from instance.src.security.auth import require_admin


INSTANCE_IMPORTS = "/integrations/models/vra/instances/org-1/imports"


@pytest.fixture
def api(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for model in (IntegrationDB, InstanceImportDB):
        model.__table__.create(engine)
    session = Session(engine)
    monkeypatch.setattr(router, "db", SimpleNamespace(session=session))
    app = FastAPI()
    app.include_router(router.catalog)
    app.dependency_overrides[require_admin] = lambda: None
    yield TestClient(app), session
    session.close()
    engine.dispose()


def empty_instance(session):
    session.add(IntegrationDB(integration_type="vra", id="org-1", name="Production", server="http://source"))
    session.commit()


def manifest_import():
    model = next(item for item in load_integration_models() if item.id == "vra")
    return model.default_imports[0].model_dump(mode="json")


def post(client, item):
    return client.post(INSTANCE_IMPORTS, json={"definition": item})


def test_instance_imports_are_listed_and_suspended_with_their_revision(api):
    client, session = api
    model = next(item for item in load_integration_models() if item.id == "vra")
    session.add(IntegrationDB(integration_type="vra", id="org-1", name="Production", server="http://source"))
    session.flush()
    session.execute(InstanceImportDB.__table__.insert(), manifest_rows("vra", "org-1", model)[:3])
    session.commit()
    base = "/integrations/models/vra/instances/org-1/imports"

    listed = client.get(base)
    assert listed.status_code == 200
    first = listed.json()[0]
    assert [item["state"] for item in listed.json()] == ["active"] * 3
    assert (first["revision"], first["manifest_ref"]) == (1, model.default_imports[0].name)
    assert first["definition"] == model.default_imports[0].model_dump(mode="json")

    suspended = client.put(f"{base}/{first['id']}/state", json={"state": "suspended", "revision": 1})
    assert suspended.status_code == 200
    assert (suspended.json()["state"], suspended.json()["revision"]) == ("suspended", 2)
    assert client.get(base).json()[0] == suspended.json()
    stale = client.put(f"{base}/{first['id']}/state", json={"state": "active", "revision": 1})
    assert stale.status_code == 409 and "rechargez" in stale.json()["detail"]
    assert client.get(base).json()[0]["state"] == "suspended"
    resumed = client.put(f"{base}/{first['id']}/state", json={"state": "active", "revision": 2})
    assert (resumed.json()["state"], resumed.json()["revision"]) == ("active", 3)

    assert client.put(f"{base}/9999/state", json={"state": "active", "revision": 1}).status_code == 404
    assert client.put(f"{base}/{first['id']}/state", json={"state": "deleted", "revision": 3}).status_code == 422
    assert client.put(f"{base}/{first['id']}/state", json={"state": "active", "revision": 0}).status_code == 422
    assert client.get("/integrations/models/vra/instances/unknown/imports").status_code == 404
    assert client.get("/integrations/models/unknown/instances/org-1/imports").status_code == 404


def test_instance_import_is_modified_by_revision_and_refusals_are_explained(api):
    client, session = api
    model = next(item for item in load_integration_models() if item.id == "vra")
    session.add(IntegrationDB(integration_type="vra", id="org-1", name="Production", server="http://source"))
    session.flush()
    session.execute(InstanceImportDB.__table__.insert(), manifest_rows("vra", "org-1", model)[:5])
    session.commit()
    base = "/integrations/models/vra/instances/org-1/imports"
    listed = {item["manifest_ref"]: item for item in client.get(base).json()}
    projects, tags, deployments = listed["Projets"], listed["Tags"], listed["Déploiements"]

    def put(item, revision=1, **changes):
        return client.put(
            f"{base}/{item['id']}", json={"revision": revision, "definition": {**item["definition"], **changes}},
        )

    changed = put(projects, schedule="5 4 * * *")
    assert changed.status_code == 200
    assert (changed.json()["revision"], changed.json()["definition"]["schedule"]) == (2, "5 4 * * *")
    assert [item["revision"] for item in client.get(base).json()] == [1, 1, 1, 2, 1]
    stale = put(projects, schedule="6 4 * * *")
    assert stale.status_code == 409 and "rechargez" in stale.json()["detail"]
    assert put(projects, revision=2, schedule="5 4 * * *").json()["revision"] == 2

    duplicate = put(tags, path=projects["definition"]["path"])
    assert duplicate.status_code == 422 and "qu'une seule fois" in duplicate.json()["detail"]
    undeclared = put(tags, object_type="unknown_type")
    assert undeclared.status_code == 422 and "non déclarés" in undeclared.json()["detail"]
    linked = put(deployments, path=deployments["definition"]["path"] + "&x=1")
    assert linked.status_code == 422 and "contrat de collecte" in linked.json()["detail"]
    contract = put(deployments, items_path="other")
    assert contract.status_code == 422 and "contrat de collecte" in contract.json()["detail"]
    budget = {**deployments["definition"]["update"], "max_requests": 500}
    tuned = put(deployments, name="Déploiements (test)", schedule="0 3 * * *", update=budget)
    assert tuned.status_code == 200
    assert (tuned.json()["revision"], tuned.json()["definition"]["update"]["max_requests"]) == (2, 500)
    assert put(tags, schedule="pas une fréquence").status_code == 422
    assert put(tags, revision=0).status_code == 422
    assert client.put(f"{base}/{tags['id']}", json={"revision": 1, "definition": tags["definition"], "id": 1}).status_code == 422
    assert [item["revision"] for item in client.get(base).json()] == [2, 1, 1, 2, 1]

    assert client.put(f"{base}/9999", json={"revision": 1, "definition": tags["definition"]}).status_code == 404
    unknown = "/integrations/models/vra/instances/unknown/imports"
    assert client.put(f"{unknown}/{tags['id']}", json={"revision": 1, "definition": tags["definition"]}).status_code == 404


def test_instance_import_is_added_and_removed_but_a_manifest_import_is_only_suspended(api):
    client, session = api
    model = next(item for item in load_integration_models() if item.id == "vra")
    session.add(IntegrationDB(integration_type="vra", id="org-1", name="Production", server="http://source"))
    session.flush()
    session.execute(InstanceImportDB.__table__.insert(), manifest_rows("vra", "org-1", model)[:5])
    session.commit()
    base = "/integrations/models/vra/instances/org-1/imports"
    listed = client.get(base).json()
    projects = listed[3]
    custom = {**projects["definition"], "name": "Personnalisé", "path": "/custom/api/items"}

    created = client.post(base, json={"definition": custom})
    assert created.status_code == 201
    item = created.json()
    assert (item["manifest_ref"], item["state"], item["revision"], item["position"]) == (None, "active", 1, 5)
    assert [row["id"] for row in client.get(base).json()] == [*(row["id"] for row in listed), item["id"]]

    duplicate = client.post(base, json={"definition": custom})
    assert duplicate.status_code == 422 and "qu'une seule fois" in duplicate.json()["detail"]
    undeclared = client.post(base, json={"definition": {**custom, "path": "/custom/other", "object_type": "unknown_type"}})
    assert undeclared.status_code == 422 and "non déclarés" in undeclared.json()["detail"]
    assert client.post(base, json={"definition": custom, "revision": 1}).status_code == 422
    assert client.post("/integrations/models/vra/instances/unknown/imports", json={"definition": custom}).status_code == 404

    from_manifest = client.delete(f"{base}/{projects['id']}", params={"revision": 1})
    assert from_manifest.status_code == 422 and "vient du manifeste" in from_manifest.json()["detail"]
    stale = client.delete(f"{base}/{item['id']}", params={"revision": 2})
    assert stale.status_code == 409 and "rechargez" in stale.json()["detail"]
    assert client.delete(f"{base}/{item['id']}").status_code == 422
    assert client.delete(f"{base}/9999", params={"revision": 1}).status_code == 404

    removed = client.delete(f"{base}/{item['id']}", params={"revision": 1})
    assert removed.status_code == 200
    assert [row["id"] for row in client.get(base).json()] == [row["id"] for row in listed]
    assert client.delete(f"{base}/{item['id']}", params={"revision": 1}).status_code == 404


def test_source_verified_update_configuration_round_trips(api):
    client, session = api
    empty_instance(session)
    item = manifest_import()
    item["update"] = {
        "strategy": "time_windows", "qualification": "source_verified",
        "created": {"source_field": "createdAt", "query_parameter": "createdAt"},
        "modified": {"source_field": "lastUpdatedAt", "query_parameter": "lastUpdatedAt"},
        "max_window_seconds": 3600, "overlap_seconds": 3600, "settle_seconds": 0,
        "max_gap_seconds": 604800, "max_requests": 500, "max_run_seconds": 120,
        "max_objects": 50000, "dependents": ["resource", "request"],
    }
    assert post(client, item).status_code == 201
    assert client.get(INSTANCE_IMPORTS).json()[0]["definition"]["update"] == item["update"]


def test_invalid_or_duplicate_imports_are_not_saved(api):
    client, session = api
    empty_instance(session)
    item = {
        "name": "Deployments", "method": "GET", "path": "/deployments",
        "schedule": "bad cron", "items_path": "content", "id_field": "id",
    }
    assert post(client, item).status_code == 422
    item["schedule"] = "*/5 * * * *"
    assert post(client, item).status_code == 201
    assert post(client, item).status_code == 422
    assert post(client, {**item, "path": "https://example.test/deployments"}).status_code == 422
    assert len(client.get(INSTANCE_IMPORTS).json()) == 1


def test_imports_must_target_declared_object_types_and_keep_their_version_field(api):
    client, session = api
    empty_instance(session)
    item = {
        "name": "Deployments", "method": "GET", "path": "/deployments", "schedule": "*/5 * * * *",
        "items_path": "content", "id_field": "id", "object_type": "unknown",
    }
    response = post(client, item)
    assert response.status_code == 422 and "unknown" in response.json()["detail"]
    item.update(object_type="deployment", version_field="lastUpdatedAt")
    assert post(client, item).status_code == 201
    assert client.get(INSTANCE_IMPORTS).json()[0]["definition"]["version_field"] == "lastUpdatedAt"
    other = {**item, "name": "Other", "path": "/other"}
    assert post(client, {**other, "version_field": "data.lastUpdatedAt"}).status_code == 422
    assert post(client, other).status_code == 201


def test_custom_import_requires_explicit_unique_supported_type(api):
    client, session = api
    empty_instance(session)
    item = {
        "name": "Custom", "method": "GET", "path": "/custom", "schedule": "*/5 * * * *",
        "items_path": "content", "id_field": "key", "object_type": "custom_kind", "custom_object_type": True,
    }
    response = post(client, item)
    assert response.status_code == 201 and response.json()["definition"]["custom_object_type"] is True
    assert client.get(INSTANCE_IMPORTS).json() == [response.json()]
    other = {**item, "name": "Other", "path": "/other", "object_type": "other_kind"}
    for changed in (
        {**other, "object_type": "deployment"},
        {**other, "object_type": "bad/type"},
        {**other, "version_field": "updatedAt"},
        {**other, "variants": [{"name": "deleted", "query": {}, "deleted": True}]},
        {**other, "post_process": ["vra_mark_deleted_resources"]},
        {**other, "detail": {"path": "/custom/{id}", "id_field": "key"}},
        {**other, "object_type": "custom_kind"},
    ):
        assert post(client, changed).status_code == 422
    assert post(client, other).status_code == 201


def test_detail_and_parent_configuration_round_trips(api):
    client, session = api
    empty_instance(session)
    model = next(item for item in load_integration_models() if item.id == "vra")
    selected = [
        item.model_dump(mode="json") for item in model.default_imports
        if item.object_type in {"project", "tag", "blueprint", "catalog_item", "request", "workflow"}
    ]
    for item in selected:
        response = post(client, item)
        assert response.status_code == 201 and response.json()["definition"] == item
    assert [row["definition"] for row in client.get(INSTANCE_IMPORTS).json()] == selected


@pytest.mark.parametrize("configured_overlap", [None, 60])
def test_update_configuration_round_trips_and_rejects_unsafe_combinations(api, configured_overlap):
    client, session = api
    empty_instance(session)
    item = manifest_import()
    item["update"] = {
        "strategy": "time_windows", "qualification": "mock_only",
        "created": {"source_field": "createdAt", "query_parameter": "createdAt"},
        "modified": {"source_field": "lastUpdatedAt", "query_parameter": "lastUpdatedAt"},
        "max_window_seconds": 3600, "overlap_seconds": 60, "settle_seconds": 10,
        "max_gap_seconds": 604800, "max_requests": 500, "max_run_seconds": 120,
        "max_objects": 50000, "dependents": ["resource", "request"],
    }
    if configured_overlap is None:
        del item["update"]["overlap_seconds"]
    else:
        item["update"]["overlap_seconds"] = configured_overlap
    saved = post(client, item)
    assert saved.status_code == 201
    expected_update = {
        **item["update"],
        "overlap_seconds": 3600 if configured_overlap is None else configured_overlap,
    }
    assert saved.json()["definition"]["update"] == expected_update
    assert client.get(INSTANCE_IMPORTS).json() == [saved.json()]

    other = {**item, "name": "Variante", "path": "/variante"}
    for unsafe in (
        {"qualification": "production"},
        {"dependents": ["undeclared"]},
        {"created": {"source_field": "createdAt", "query_parameter": "page"}},
    ):
        assert post(client, {**other, "update": {**item["update"], **unsafe}}).status_code == 422
    assert post(client, {**other, "path": "/variante?createdAt=[2026-01-01T00:00:00.000Z,]"}).status_code == 422
    assert post(client, other).status_code == 201


@pytest.mark.parametrize("changes", [
    {"detail": {"path": "https://example.test/{id}"}},
    {"detail": {"path": "//example.test/{id}"}},
    {"detail": {"path": "/objects/{unknown}"}},
    {"path": "/parents/{parent_id}/children"},
    {"parent": {"path": "/parents/{id}", "field": "parentId"}},
    {"path": "/forms/{parent.}", "parent": {"path": "/parents"}},
    {"path": "/forms/{other}", "parent": {"path": "/parents"}},
    {"path": "/forms", "parent": {"path": "/parents"}},
    {"path": "/forms/{parent_id}", "parent": {"path": "/parents", "where": {"type id": "x"}}},
    {"path": "/forms/{parent_id}", "parent": {"path": "/parents", "skip_missing_child": True}},
    {"path": "/forms/{parent_id}", "pagination": "page_size", "parent": {"path": "/parents", "child_document": True}},
    {"path": "/forms/{parent_id}", "parent_delta": True, "parent": {"path": "/parents", "where": {"type": "x"}}},
])
def test_invalid_detail_and_parent_paths_are_rejected(api, changes):
    client, session = api
    empty_instance(session)
    item = {
        "name": "Objects", "method": "GET", "path": "/objects", "schedule": "*/5 * * * *",
        "items_path": "content", "id_field": "id", "object_type": "workflow", **changes,
    }
    assert post(client, item).status_code == 422
    assert client.get(INSTANCE_IMPORTS).json() == []


@pytest.mark.parametrize("filename,content", [
    ("api.json", json.dumps({
        "openapi": "3.0.3",
        "paths": {"/items": {"get": {"summary": "Lister"}, "post": {"operationId": "creer"}}},
    })),
    ("api.yaml", "swagger: '2.0'\npaths:\n  /items:\n    get:\n      summary: Lister\n"),
])
def test_openapi_selection_does_not_save_or_execute(api, filename, content):
    client, session = api
    response = client.post(
        "/integrations/models/vra/openapi",
        files={"file": (filename, content, "application/octet-stream")},
    )
    assert response.status_code == 200
    assert response.json()[0] == {"name": "Lister", "method": "GET", "path": "/items"}
    assert len(response.json()) == 1
    assert session.query(InstanceImportDB).count() == 0


def test_openapi_only_offers_get_without_required_input_or_path_parameters(api):
    client, _ = api
    document = {
        "openapi": "3.0.3",
        "components": {"parameters": {
            "OptionalFilter": {"name": "filter", "in": "query", "required": False},
            "RequiredFilter": {"name": "tenant", "in": "query", "required": True},
        }},
        "paths": {
            "/all": {"get": {}, "post": {}},
            "/with-auth": {"get": {"security": [{"bearerAuth": []}]}},
            "/filtered": {"get": {"parameters": [{"$ref": "#/components/parameters/OptionalFilter"}]}},
            "/required": {"get": {"parameters": [{"$ref": "#/components/parameters/RequiredFilter"}]}},
            "/inherited": {"parameters": [{"name": "key", "in": "header", "required": True}], "get": {}},
            "/overridden": {
                "parameters": [{"name": "filter", "in": "query", "required": True}],
                "get": {"parameters": [{"name": "filter", "in": "query", "required": False}]},
            },
            "/items/{id}/resources": {"get": {}},
            "/items/{{id}}/resources": {"get": {}},
            "/body": {"get": {"requestBody": {"required": False}}},
            "/post-only": {"post": {}},
        },
    }
    response = client.post(
        "/integrations/models/vra/openapi",
        files={"file": ("api.json", json.dumps(document), "application/json")},
    )
    assert response.status_code == 200
    assert [(item["method"], item["path"]) for item in response.json()] == [
        ("GET", "/all"), ("GET", "/with-auth"), ("GET", "/filtered"), ("GET", "/overridden"),
    ]


def test_openapi_rejects_malformed_parameter_definitions(api):
    client, _ = api
    document = {"openapi": "3.0.3", "paths": {"/items": {"get": {"parameters": ["invalid"]}}}}
    response = client.post(
        "/integrations/models/vra/openapi",
        files={"file": ("api.json", json.dumps(document), "application/json")},
    )
    assert response.status_code == 422


def test_openapi_references_and_invalid_files(api):
    client, _ = api
    document = {
        "openapi": "3.1.0", "paths": {"/items": {"$ref": "#/components/pathItems/Items"}},
        "components": {"pathItems": {"Items": {"get": {"summary": "Lister"}}}},
    }
    response = client.post("/integrations/models/vra/openapi", files={"file": ("api.json", json.dumps(document))})
    assert response.status_code == 200 and response.json()[0]["path"] == "/items"
    document["paths"]["/items"]["$ref"] = "https://example.test/openapi.json"
    assert client.post("/integrations/models/vra/openapi", files={"file": ("api.json", json.dumps(document))}).status_code == 422
    document["paths"]["/items"] = {
        "$ref": "#/components/pathItems/Items",
        "parameters": [{"name": "id", "in": "query", "required": True}],
    }
    assert client.post("/integrations/models/vra/openapi", files={"file": ("api.json", json.dumps(document))}).status_code == 422
    assert client.post("/integrations/models/vra/openapi", files={"file": ("api.yaml", "not openapi")}).status_code == 422


def test_postgresql_migrated_schema_stores_instance_imports_without_the_shared_configuration(monkeypatch):
    url = os.environ.get("OAP_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("OAP_TEST_POSTGRES_URL absent")
    admin = create_engine(url)
    schema = "test_imports_" + uuid4().hex
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = None
    try:
        engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
        versions = Path(__file__).resolve().parents[1] / "alembic" / "versions"
        chain = []
        for name in ("1300_oap_baseline", "1301_instance_imports", "1302_drop_import_configs"):
            spec = importlib.util.spec_from_file_location(f"migration_{name}", versions / f"{name}.py")
            migration = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(migration)
            chain.append(migration)
        with engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                for migration in chain:
                    migration.upgrade()
        with Session(engine) as session:
            session.add(IntegrationDB(integration_type="vra", id="org-1", name="Production", server="http://source"))
            session.commit()
            monkeypatch.setattr(router, "db", SimpleNamespace(session=session))
            app = FastAPI()
            app.include_router(router.catalog)
            app.dependency_overrides[require_admin] = lambda: None
            client = TestClient(app)
            created = post(client, manifest_import())
            assert created.status_code == 201
            assert client.get(INSTANCE_IMPORTS).json() == [created.json()]
        with engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                with pytest.raises(RuntimeError, match="1302"):
                    chain[-1].downgrade()
        with engine.connect() as connection:
            assert inspect(connection).has_table("instance_imports")
            assert not inspect(connection).has_table("integration_import_configs")
    finally:
        if engine is not None:
            engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()
