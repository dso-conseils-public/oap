import os
from collections import Counter
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from instance.core.integration_packages import IntegrationInstance
from instance.integration_packages.vra import collector
from instance.integration_packages.vra.models import VraObjectDB
from instance.integration_packages.vra.storage import upsert_vra_objects
from instance.integration_packages.vra import deployments as vra_client
from instance.core.integration_catalog import load_integration_models
from instance.core.integration_imports import ImportDefinition


@pytest.fixture
def engine():
    database = create_engine("sqlite://")
    VraObjectDB.__table__.create(database)
    yield database
    database.dispose()


def _mock_inventory(monkeypatch, active, deleted, resources):
    def deployments(*, serverfqdn, bearerToken, deleted=False):
        return deleted_documents if deleted else active

    deleted_documents = deleted
    monkeypatch.setattr(collector, "vraGetAllDeployments", deployments)
    monkeypatch.setattr(
        collector, "vraGetAllResources",
        lambda *, serverfqdn, bearerToken: resources,
    )


def _direct_import(object_type):
    # Update policies only run in the durable runtime (tests/test_collection_runtime.py).
    definition = next(
        item for item in load_integration_models()[0].default_imports if item.object_type == object_type
    )
    return ImportDefinition.model_validate({**definition.model_dump(), "update": None})


def _collect(session, instance_id="tenant-a"):
    return collector.collect_vra_objects(
        session, instance_id=instance_id,
        server="http://localhost:8080", bearer_token="mock-token",
    )


@pytest.mark.manual
def test_first_inventory_against_local_volume_mock(engine, monkeypatch):
    """Exercise the real package + HTTP API; only write to temporary SQLite."""
    server = os.environ.get("OAP_VOLUME_MOCK_URL")
    if not server:
        pytest.skip("Set OAP_VOLUME_MOCK_URL to a local, freshly seeded, stable mock.")
    monkeypatch.setenv("OAP_JSONB_MOCK_SCHEDULERS", "true")  # enforce loopback only
    model = next(m for m in load_integration_models() if m.id == "vra")
    imported: dict[str, set[str]] = {}
    pages: Counter[str] = Counter()
    request_parents = 0
    invoke = collector.invoke_apiV3

    def count_request(**kwargs):
        nonlocal request_parents
        parsed = urlsplit(kwargs["uri"])
        if {"page", "$skip", "startIndex"} & parse_qs(parsed.query).keys():
            pages[parsed.path] += 1
        if parsed.path.endswith("/requests") and parse_qs(parsed.query).get("page") == ["0"]:
            request_parents += 1
            if request_parents % 250 == 0:
                print(f"Requests : {request_parents} parents parcourus", flush=True)
        return invoke(**kwargs)

    monkeypatch.setattr(collector, "invoke_apiV3", count_request)
    with Session(engine) as session:
        for definition in (d for d in model.default_imports if d.object_type):
            pages.clear()
            counts = collector.collect_vra_import(
                session, definition=definition, instance_id="volume-test", server=server,
                bearer_token=os.environ.get("OAP_VOLUME_MOCK_TOKEN", "mock-token"),
            )
            session.commit()
            ids = set(session.scalars(select(VraObjectDB.object_id).where(
                VraObjectDB.object_type == definition.object_type)))
            assert len(ids) == counts["stored"] and len(ids) > 200, definition.name
            imported[definition.object_type] = ids
            if definition.object_type in {"deployment", "project"}:
                assert pages[urlsplit(definition.path).path] > 1
            print(f"{definition.object_type}: {len(ids)} unique IDs; {sum(pages.values())} list calls", flush=True)
        assert set(imported) == {t.id for t in model.object_types}
        assert len(imported["deployment"]) == 10_000
        for object_type, parent in (("resource", VraObjectDB.data["deployment"]["id"]),
                                    ("request", VraObjectDB.data["deploymentId"])):
            parents = set(session.scalars(select(parent.as_string()).distinct().where(
                VraObjectDB.object_type == object_type)))
            assert parents and parents <= imported["deployment"]


def test_vro_workflow_content_is_preserved_in_inventory(engine, monkeypatch):
    definition = next(
        item for model in load_integration_models() if model.id == "vra"
        for item in model.default_imports if item.object_type == "workflow"
    )
    paths = []

    def invoke(**kwargs):
        path = urlsplit(kwargs["uri"]).path
        paths.append(path)
        if path.endswith("/content"):
            payload = {"id": "workflow-1", "version": "1.0", "workflow-item": [{"script": {"value": "synthetic"}}]}
        else:
            payload = {"total": 1, "count": 1, "link": [{
                "attributes": [{"name": "id", "value": "workflow-1"}, {"name": "name", "value": "My workflow"}]
            }]}
        return MagicMock(ok=True, status_code=200, json=lambda: payload)

    monkeypatch.setattr(collector, "invoke_apiV3", invoke)
    with Session(engine) as session:
        result = collector.collect_vra_import(
            session, definition=definition, instance_id="one",
            server="http://localhost:8080", bearer_token="test",
        )
        assert result == {"stored": 1}
        row = session.execute(select(VraObjectDB)).scalar_one()
        assert row.data["name"] == "My workflow"
        assert row.data["workflow-item"][0]["script"]["value"] == "synthetic"
        assert paths == ["/vco/api/workflows", "/vco/api/workflows/workflow-1/content"]


def test_vro_links_without_attributes_take_their_identity_from_href(engine, monkeypatch):
    definitions = {
        item.object_type: item for model in load_integration_models() if model.id == "vra"
        for item in model.default_imports if item.object_type in {"vro_task", "vro_resource"}
    }
    base = "https://vra.example/vco/api"
    calls = []

    def invoke(**kwargs):
        path = urlsplit(kwargs["uri"]).path
        calls.append((path, kwargs["headers"]["Accept"]))
        payload = {
            "/vco/api/tasks": {"relations": {"link": [
                {"href": f"{base}/tasks/", "rel": "add"},
                {"href": f"{base}/tasks/task-1/", "rel": "down", "name": "Nightly"},
            ]}},
            "/vco/api/tasks/task-1": {"id": "task-1", "name": "Nightly", "state": "pending"},
            "/vco/api/resources": {"total": 1, "link": [{"href": f"{base}/resources/res-1/", "rel": "resource"}]},
            "/vco/api/resources/res-1": {"id": "res-1", "name": "template.xml", "mime-type": "text/xml"},
        }[path]
        return MagicMock(ok=True, status_code=200, json=lambda: payload)

    monkeypatch.setattr(collector, "invoke_apiV3", invoke)
    with Session(engine) as session:
        for object_type in ("vro_task", "vro_resource"):
            assert collector.collect_vra_import(
                session, definition=definitions[object_type], instance_id="one",
                server="http://localhost:8080", bearer_token="test",
            ) == {"stored": 1}
        rows = {row.object_type: row for row in session.scalars(select(VraObjectDB))}
        assert (rows["vro_task"].object_id, rows["vro_task"].data["state"]) == ("task-1", "pending")
        assert (rows["vro_resource"].object_id, rows["vro_resource"].data["mime-type"]) == ("res-1", "text/xml")
    assert calls == [
        ("/vco/api/tasks", "application/json"), ("/vco/api/tasks/task-1", "application/json"),
        ("/vco/api/resources", "application/json"),
        ("/vco/api/resources/res-1", "application/vnd.o11n.resource.metadata+json"),
    ]


def test_workflow_statistics_are_stored_unchanged_under_their_execution_id(engine, monkeypatch):
    definition = next(
        item for model in load_integration_models() if model.id == "vra"
        for item in model.default_imports if item.object_type == "workflow_statistic"
    )
    statistic = {"r": {"id": "token-1", "total-time": 10001, "activities": [{"id": "item1", "total-time": 10}]}}
    calls = []

    def invoke(**kwargs):
        calls.append(kwargs["uri"])
        return MagicMock(ok=True, status_code=200, json=lambda: {"statistics": [statistic]})

    monkeypatch.setattr(collector, "invoke_apiV3", invoke)
    with Session(engine) as session:
        assert collector.collect_vra_import(
            session, definition=definition, instance_id="one",
            server="http://localhost:8080", bearer_token="test",
        ) == {"stored": 1}
        row = session.execute(select(VraObjectDB)).scalar_one()
        assert (row.object_type, row.object_id, row.data) == (
            "workflow_statistic", "token-1", {**statistic, "deleted": False})
    assert calls == ["http://localhost:8080/vco/api/mgmt/statistics/workflow-execution?sort=totalTime&limit=100000"]


def test_catalog_forms_are_read_by_item_type_and_linked_to_their_item(engine, monkeypatch):
    definitions = [
        item for model in load_integration_models() if model.id == "vra"
        for item in model.default_imports if item.object_type == "catalog_form"
    ]
    workflow_type = {"id": "com.vmw.vro.workflow"}
    items = [
        {"id": "wf-item", "type": workflow_type},
        {"id": "bp-item", "type": {"id": "com.vmw.blueprint"}},
        {"id": "abx-item", "type": {"id": "com.vmw.abx.actions"}},
    ]
    workflow_form = {"id": "wf-form", "sourceType": "com.vmw.vro.workflow", "providerRef": "workflow-1"}
    blueprint_form = {"id": "bp-form", "sourceType": "com.vmw.blueprint", "sourceId": "bp-item"}
    calls = []

    def invoke(**kwargs):
        parts = urlsplit(kwargs["uri"])
        calls.append(parts.path + "?" + parts.query)
        payload = {
            "/catalog/api/items": {"content": items, "totalPages": 1, "totalElements": 3},
            "/catalog/api/items/wf-item": {"id": "wf-item", "type": workflow_type, "formId": "wf-form"},
            "/form-service/api/forms/wf-form": workflow_form,
            "/form-service/api/forms/fetchBySourceAndType": blueprint_form,
        }[parts.path]
        return MagicMock(ok=True, status_code=200, json=lambda: payload)

    monkeypatch.setattr(collector, "invoke_apiV3", invoke)
    with Session(engine) as session:
        for definition in definitions:
            assert collector.collect_vra_import(
                session, definition=definition, instance_id="one",
                server="http://localhost:8080", bearer_token="test",
            ) == {"stored": 1}
        rows = {row.object_id: row.data for row in session.scalars(select(VraObjectDB))}
    assert rows == {
        "wf-form": {**workflow_form, "catalogItemId": "wf-item", "deleted": False},
        "bp-form": {**blueprint_form, "catalogItemId": "bp-item", "deleted": False},
    }
    assert calls == [
        "/catalog/api/items?page=0&size=200", "/catalog/api/items/wf-item?",
        "/form-service/api/forms/wf-form?formFormat=JSON",
        "/catalog/api/items?page=0&size=200",
        "/form-service/api/forms/fetchBySourceAndType?sourceType=com.vmw.blueprint&sourceId=bp-item"
        "&formType=requestForm&formFormat=JSON",
    ]


def test_custom_import_stores_unmodified_documents_by_instance_and_type(engine, monkeypatch):
    definition = ImportDefinition.model_validate({
        "name": "Custom", "method": "GET", "path": "/custom", "schedule": "*/5 * * * *",
        "items_path": "content", "id_field": "key", "object_type": "custom_kind",
        "custom_object_type": True, "pagination": "page_size",
    })
    document = {"key": "one", "createdAt": 17, "deleted": "source-value", "nested": {"x": 1}}
    monkeypatch.setattr(collector, "invoke_apiV3", lambda **kwargs: MagicMock(
        ok=True, status_code=200,
        json=lambda: {"content": [document], "totalPages": 1, "totalElements": 1},
    ))
    with Session(engine) as session:
        result = collector.collect_vra_import(
            session, definition=definition, instance_id="one",
            server="http://localhost:8080", bearer_token="test",
        )
        assert result == {"stored": 1}
        row = session.get(VraObjectDB, ("one", "custom_kind", "one"))
        assert row.data == document


def test_full_collection_updates_resources_and_marks_deleted_by_instance(engine, monkeypatch):
    active = [{"id": "deployment-1", "lastUpdatedAt": "2024-01-01T00:00:00Z"}]
    resources = [
        {"id": "resource-1", "name": "before", "createdAt": "2024-01-01T00:00:00Z",
         "deployment": {"id": "deployment-1"}}
    ]
    _mock_inventory(monkeypatch, active, [], resources)
    with Session(engine) as session:
        assert _collect(session)["resources"] == 1
        assert _collect(session, "tenant-b")["resources"] == 1
        session.commit()

        updated_resource = {**resources[0], "name": "after"}
        _mock_inventory(monkeypatch, active, [], [updated_resource])
        _collect(session)
        session.commit()
        stored = session.get(VraObjectDB, ("tenant-a", "resource", "resource-1"))
        assert stored.data["name"] == "after"
        assert stored.data["deleted"] is False

        _mock_inventory(monkeypatch, [], active, [])
        counts = _collect(session)
        session.commit()
        session.expire_all()
        assert counts["resources_marked_deleted"] == 1
        deployment = session.get(VraObjectDB, ("tenant-a", "deployment", "deployment-1"))
        stored = session.get(VraObjectDB, ("tenant-a", "resource", "resource-1"))
        other = session.get(VraObjectDB, ("tenant-b", "resource", "resource-1"))
        assert deployment.data["deleted"] is True
        assert stored.data["deleted"] is True
        assert stored.data["name"] == "after"
        assert other.data["deleted"] is False


def test_failed_fetch_does_not_change_stored_objects(engine, monkeypatch):
    with Session(engine) as session:
        upsert_vra_objects(
            session, instance_id="tenant-a",
            object_type="deployment", objects=[("deployment-1", {"name": "previous"})],
        )
        session.commit()
        _mock_inventory(monkeypatch, [{"id": "deployment-1", "name": "new"}], [], [])

        def fail_resources(**kwargs):
            raise RuntimeError("resource collection failed")

        monkeypatch.setattr(collector, "vraGetAllResources", fail_resources)
        with pytest.raises(RuntimeError, match="resource collection failed"):
            _collect(session)
        session.rollback()
        row = session.get(VraObjectDB, ("tenant-a", "deployment", "deployment-1"))
        assert row.data["name"] == "previous"


def test_conflicting_active_and_deleted_results_are_rejected(engine, monkeypatch):
    deployment = {"id": "deployment-1"}
    _mock_inventory(monkeypatch, [deployment], [deployment], [])
    with Session(engine) as session:
        with pytest.raises(ValueError, match="both active and deleted"):
            _collect(session)
        assert session.scalars(select(VraObjectDB)).all() == []


def test_invalid_empty_inventory_response_is_rejected(engine, monkeypatch):
    _mock_inventory(monkeypatch, [], [], {})
    with Session(engine) as session:
        with pytest.raises(ValueError, match="must be a list"):
            _collect(session)


def test_failed_write_rolls_back_and_an_empty_inventory_does_not_delete(engine, monkeypatch):
    with Session(engine) as session:
        _mock_inventory(monkeypatch, [{"id": "deployment-1", "name": "before"}], [], [])
        _collect(session)
        session.commit()

        duplicates = [{"id": "resource-1"}, {"id": "resource-1"}]
        _mock_inventory(monkeypatch, [{"id": "deployment-1", "name": "after"}], [], duplicates)
        with pytest.raises(ValueError, match="duplicate external IDs"):
            _collect(session)
        session.rollback()

        _mock_inventory(monkeypatch, [], [], [])
        _collect(session)
        session.commit()
        row = session.get(VraObjectDB, ("tenant-a", "deployment", "deployment-1"))
        assert row.data["name"] == "before"
        assert row.data["deleted"] is False


def test_collection_uses_vra_paged_endpoints_without_created_at_filter(engine, monkeypatch):
    seen = []

    class Response:
        ok = True
        status_code = 200

        def __init__(self, content):
            self.content = content

        def json(self):
            return {"totalPages": 1, "content": self.content}

    def request(method, uri, headers):
        parsed = urlsplit(uri)
        params = parse_qs(parsed.query)
        seen.append((parsed.path, params))
        if parsed.path.endswith("/resources"):
            return Response([{"id": "resource-1", "deployment": {"id": "deployment-1"}}])
        if params.get("deleted") == ["True"]:
            return Response([{"id": "deployment-2", "deleted": True}])
        return Response([{"id": "deployment-1", "deleted": False}])

    monkeypatch.setattr(vra_client, "invoke_apiV3", request)
    with Session(engine) as session:
        counts = _collect(session)
        assert counts["active_deployments"] == 1
        assert counts["deleted_deployments"] == 1
        assert counts["resources"] == 1
    resource_calls = [params for path, params in seen if path.endswith("/resources")]
    assert resource_calls
    assert all("createdAt" not in params for params in resource_calls)
    assert any(params.get("deleted") == ["True"] for _, params in seen)


def test_collection_rejects_malformed_page_instead_of_treating_it_as_empty(engine, monkeypatch):
    class Response:
        ok = True
        status_code = 200

        def json(self):
            return {"totalPages": 1, "content": {}}

    monkeypatch.setattr(vra_client, "invoke_apiV3", lambda *args, **kwargs: Response())
    monkeypatch.setattr(vra_client.time, "sleep", lambda delay: None)
    with Session(engine) as session:
        with pytest.raises(Exception, match="pagination errors"):
            _collect(session)
        assert session.scalars(select(VraObjectDB)).all() == []


def test_configured_imports_collect_and_mark_resources(engine, monkeypatch):
    deployments = _direct_import("deployment")
    resources = _direct_import("resource")
    state = {"deleted": False}

    class Response:
        ok = True
        status_code = 200

        def __init__(self, content):
            self.content = content

        def json(self):
            return {"totalPages": 1, "content": self.content, "totalElements": len(self.content)}

    def request(method, uri, headers, timeout):
        parsed = urlsplit(uri)
        params = parse_qs(parsed.query)
        if parsed.path.endswith("/resources"):
            return Response([{"id": "r", "name": "current", "deployment": {"id": "d"}}])
        deleted = params.get("deleted") == ["true"]
        return Response([{"id": "d", "deleted": deleted}] if deleted == state["deleted"] else [])

    monkeypatch.setattr(collector, "invoke_apiV3", request)
    with Session(engine) as session:
        scope = {"instance_id": "tenant-a",
                 "server": "http://localhost:8080", "bearer_token": "mock-token"}
        collector.collect_vra_import(session, definition=deployments, **scope)
        collector.collect_vra_import(session, definition=resources, **scope)
        session.commit()
        state["deleted"] = True
        collector.collect_vra_import(session, definition=deployments, **scope)
        session.commit()
        session.expire_all()
        deployment = session.get(VraObjectDB, ("tenant-a", "deployment", "d"))
        resource = session.get(VraObjectDB, ("tenant-a", "resource", "r"))
        assert deployment.data["deleted"] is True
        assert resource.data["deleted"] is True and resource.data["name"] == "current"


def test_configured_import_uses_its_version_field(engine, monkeypatch):
    deployments = _direct_import("deployment")
    assert deployments.version_field == "lastUpdatedAt"
    documents = [
        {"id": "d", "name": "recent", "lastUpdatedAt": "2024-01-02T00:00:00Z"},
        {"id": "d", "name": "older", "lastUpdatedAt": "2024-01-01T00:00:00Z"},
    ]

    class Response:
        ok = True
        status_code = 200

        def __init__(self, content):
            self.content = content

        def json(self):
            return {"totalPages": 1, "content": self.content, "totalElements": len(self.content)}

    def request(method, uri, headers, timeout):
        deleted = parse_qs(urlsplit(uri).query).get("deleted") == ["true"]
        return Response([] if deleted else [documents.pop(0)])

    monkeypatch.setattr(collector, "invoke_apiV3", request)
    with Session(engine) as session:
        scope = {"instance_id": "tenant-a",
                 "server": "http://localhost:8080", "bearer_token": "mock-token"}
        collector.collect_vra_import(session, definition=deployments, **scope)
        collector.collect_vra_import(session, definition=deployments, **scope)
        deployment = session.get(VraObjectDB, ("tenant-a", "deployment", "d"))
        assert deployment.data["name"] == "recent"

def test_package_hook_resolves_instance_credentials_and_rejects_changes(engine, monkeypatch):
    definition = load_integration_models()[0].default_imports[0]
    local = IntegrationInstance(
        id="tenant-a", name="vra_clienta", server="http://127.0.0.1:8080"
    )
    credentials = {"org_id": "tenant-a", "server": local.server, "bearerToken": "mock-token"}
    monkeypatch.setattr(collector, "get_vra_cred_values", lambda **kwargs: credentials)
    run = MagicMock(return_value={"stored": 1})
    monkeypatch.setattr(collector, "collect_vra_import", run)
    with Session(engine) as session:
        assert collector.collect(session, definition=definition, instance=local) == {"stored": 1}
        assert run.call_args.kwargs["bearer_token"] == "mock-token"
        assert run.call_args.kwargs["instance_id"] == "tenant-a"

        credentials["org_id"] = "tenant-b"
        with pytest.raises(ValueError, match="changed during collection"):
            collector.collect(session, definition=definition, instance=local)

        monkeypatch.setenv("OAP_JSONB_MOCK_SCHEDULERS", "true")
        remote = IntegrationInstance(
            id="tenant-b", name="vra_clientb", server="https://remote.example"
        )
        with pytest.raises(ValueError, match="only accepts"):
            collector.collect(session, definition=definition, instance=remote)
    assert run.call_count == 1
