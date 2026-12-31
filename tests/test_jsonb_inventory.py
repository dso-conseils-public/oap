import json

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from instance.core import inventory_query
from instance.core.integration_catalog import IntegrationModel, load_integration_models
from instance.core.integration_packages import import_integration_package_models
from instance.src.routers.inventory import inventory_router

import_integration_package_models()


def vra_model(**object_type):
    return IntegrationModel.model_validate({
        "manifest_version": 1, "id": "vra", "version": "1.0.0", "name": "vRA", "icon": "vRA",
        "description": "vRA", "object_types": [{"id": "item", "name": "Items", **object_type}],
    })


@pytest.fixture
def calls(monkeypatch):
    calls = []

    def query(req, params):
        calls.append((req, dict(params)))
        if "jsonb_each" in req:
            return [
                {"column_name": "status", "data_type": "text"},
                {"column_name": "createdAt", "data_type": "text"},
                {"column_name": "new'field", "data_type": "text"},
                {"column_name": "Project", "data_type": "jsonb"},
                {"column_name": "properties", "data_type": "jsonb"},
            ]
        if "count(*)" in req:
            return [{"count": 1}]
        return [{"data": {
            "id": "parent", "new'field": "value", "instance_id": "a",
            "Project": {"id": "child", "private": "details"},
            "properties": {"private": "details"}, "items": [1, 2],
        }}]

    monkeypatch.setattr(inventory_query, "db_request_table", query)
    return calls


def client(*models):
    app = FastAPI()
    app.include_router(inventory_router(models or load_integration_models()))
    return TestClient(app)


def test_columns_merge_declared_types_and_discovered_fields(calls):
    response = client().get("/inventory/vra/deployment/columns")
    assert response.status_code == 200
    columns = {item["column_name"]: item["data_type"] for item in response.json()["columns"]}
    assert list(columns)[:2] == ["id", "name"]
    assert columns["createdAt"] == "timestamptz"
    assert columns["deleted"] == "boolean" and columns["resources"] == "jsonb"
    assert columns["new'field"] == "text"
    assert response.json()["storage_mode"] == "jsonb"
    assert calls[0][1] == {"object_type": "deployment"}
    assert "new'field" not in calls[0][0]


def test_unknown_integration_or_object_type_is_not_found(calls):
    assert client().get("/inventory/vra/unknown/columns").status_code == 404
    assert client().get("/inventory/other/deployment/objects").status_code == 404
    assert calls == []


def test_objects_return_references_and_parameterized_filters(calls):
    response = client().get("/inventory/vra/resource/objects", params={
        "filters": json.dumps([
            {"field": "new'field", "type": "equals", "filter": "value"},
            {"field": "name", "type": "contains", "filter": "vm%_"},
        ]),
        "order_by": json.dumps({"column": "createdAt", "dir": "desc"}),
        "instance": "a", "deleted": "false", "created_from": "2026-01-01", "created_to": "2026-01-31",
    })
    assert response.status_code == 200
    row = response.json()["data"][0]
    assert response.json()["total"] == 1
    assert row["Project"] == {"__oap_json_reference__": "child"}
    assert row["properties"] == {"__oap_json_reference__": "parent"}
    assert row["items"] == {"__oap_json_reference__": "parent"}
    assert "private" not in str(row)
    sql, params = calls[1]
    assert "public.vra_objects" in sql and "new'field" not in sql
    assert params["field_0"] == "new'field" and params["value_0"] == "value"
    assert params["value_1"] == "%vm\\%\\_%"
    assert params["required_0"] == "{deployment,id}"
    assert params["object_type"] == "resource" and params["instance"] == "a"
    assert params["deleted"] is False and params["created_field"] == "createdAt"
    assert "CAST(:created_to AS date) + INTERVAL '1 day'" in sql
    assert "ORDER BY (data->>:sort_field)::timestamptz desc, id ASC" in sql

    full = client().get("/inventory/vra/resource/objects", params={"page_size": -1, "full_documents": True})
    assert full.json()["data"][0]["properties"] == {"private": "details"}
    assert " LIMIT " not in calls[-2][0]


def test_objects_accept_or_filter_groups(calls):
    response = client().get("/inventory/vra/resource/objects", params={
        "filters": json.dumps([
            {"field": "status", "type": "equals", "filter": "OK"},
            {"or": [
                {"field": "name", "type": "contains", "filter": "vm"},
                {"field": "id", "type": "contains", "filter": "abc"},
            ]},
        ]),
    })
    assert response.status_code == 200
    sql, params = calls[1]
    assert " OR " in sql and "field_1_0" in params and params["value_1_1"] == "%abc%"
    assert params["field_0"] == "status" and params["value_0"] == "OK"


@pytest.mark.parametrize("params", [
    {"filters": json.dumps([{"or": []}])},
    {"filters": json.dumps([{"or": [{"field": "properties", "type": "equals", "filter": "x"}]}])},
    {"filters": json.dumps([{"or": "name"}])},
    {"filters": json.dumps([{"or": [{"field": "name", "type": "matches", "filter": "x"}]}])},
])
def test_invalid_or_filter_groups_are_rejected(calls, params):
    response = client().get("/inventory/vra/resource/objects", params=params)
    assert response.status_code == 400


@pytest.mark.parametrize("params", [
    {"filters": json.dumps([{"field": "id; DROP TABLE vra_objects;--", "type": "equals", "filter": "x"}])},
    {"filters": json.dumps({"name": "x"})},
    {"filters": json.dumps([{"field": "name", "type": "matches", "filter": "x"}])},
    {"filters": json.dumps([{"field": "properties", "type": "equals", "filter": "x"}])},
    {"filters": "["},
    {"order_by": json.dumps({"column": "id", "dir": "desc; DROP TABLE vra_objects;--"})},
    {"order_by": json.dumps({"column": "properties", "dir": "desc"})},
    {"created_from": "2026-02-01", "created_to": "2026-01-01"},
])
def test_invalid_filters_and_sort_are_rejected(calls, params):
    assert client().get("/inventory/vra/resource/objects", params=params).status_code == 400


def test_creation_dates_require_a_declared_creation_field(calls):
    response = client(vra_model()).get("/inventory/vra/item/objects", params={"created_from": "2026-01-01"})
    assert response.status_code == 400


@pytest.mark.parametrize("params,status", [
    ({"date_kind": "created", "date_from": "2026-01-01T12:00:00"}, 422),
    ({"date_kind": "created", "date_to": "2026-01-01"}, 422),
    ({"date_kind": "invalid"}, 422),
    ({"date_from": "2026-01-01T12:00:00Z"}, 400),
    ({"date_kind": "updated", "date_from": "2026-01-01T12:00:00Z"}, 400),
    ({"date_kind": "deleted", "deleted": "false"}, 400),
    ({"date_kind": "created", "created_from": "2026-01-01"}, 400),
    ({"date_kind": "created", "date_from": "2026-01-01T12:00:01Z",
      "date_to": "2026-01-01T13:00:00+01:00"}, 400),
])
def test_invalid_timestamp_filters_are_rejected(calls, params, status):
    assert client().get("/inventory/vra/resource/objects", params=params).status_code == status


def test_filter_options_list_instances_and_declared_filter_values(monkeypatch):
    calls = []

    def query(req, params):
        calls.append(params)
        if "collection_runs" in req:
            return [{"instance_id": "a", "last_collection": "2026-12-31T10:00:00+00:00"}]
        return [{"id": "a", "name": "Instance A"}] if "integrations" in req else [{"value": "OK"}]

    monkeypatch.setattr(inventory_query, "db_request_table", query)
    response = client().get("/inventory/vra/resource/filter-options")
    assert response.status_code == 200
    assert response.json()["instances"] == [
        {"id": "a", "name": "Instance A", "last_collection": "2026-12-31T10:00:00+00:00"},
    ]
    assert response.json()["values"] == {"type": ["OK"], "syncStatus": ["OK"]}
    assert calls[0] == {"integration": "vra"}
    assert calls[1] == {"integration": "vra"}
    assert [call["field"] for call in calls[2:]] == ["type", "syncStatus"]


def test_document_reports_missing_ambiguous_and_database_errors(monkeypatch):
    inventory = inventory_query.Inventory(load_integration_models())
    target = inventory.target("vra", "resource")
    for result, status in (([], 404), ([{"data": {}}, {"data": {}}], 409), ({"status": "error"}, 500)):
        monkeypatch.setattr(inventory_query, "db_request_table", lambda result=result, **kwargs: result)
        with pytest.raises(HTTPException) as error:
            inventory.document(target, "missing")
        assert error.value.status_code == status


def test_related_objects_follow_declared_relations_in_the_same_instance(monkeypatch):
    calls = []

    def query(req, params):
        calls.append(params)
        if "identity" in params and "path" not in params:
            return [{"data": {"id": "dep", "instance_id": "a"}}]
        ids = {"resource": "res", "request": "req", "blueprint_request": "bpr", "request_tracker": "trk"}
        return [{"data": {"id": ids[params["object_type"]], "instance_id": "a"}}]

    monkeypatch.setattr(inventory_query, "db_request_table", query)
    response = client().get("/inventory/vra/deployment/objects/dep/related", params={"instance": "a"})
    assert response.status_code == 200
    assert response.json() == {
        "data": {"id": "dep", "instance_id": "a"},
        "relations": {
            "resources": [{"id": "res", "instance_id": "a"}],
            "requests": [{"id": "req", "instance_id": "a"}],
            "blueprint_requests": [{"id": "bpr", "instance_id": "a"}],
            "request_trackers": [{"id": "trk", "instance_id": "a"}],
        },
    }
    assert calls[1] == {
        "object_type": "resource", "instance": "a",
        "path": "{deployment,id}", "identity": "dep",
    }
    assert calls[2] == {
        "object_type": "request", "instance": "a",
        "path": "{deploymentId}", "identity": "dep",
    }


def test_object_types_require_the_integration_table():
    model = vra_model().model_copy(update={"id": "missing"})
    with pytest.raises(RuntimeError, match="missing_objects"):
        inventory_query.Inventory([model])
