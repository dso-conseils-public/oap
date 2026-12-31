import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from instance.core import inventory_query
from instance.core.integration_catalog import IntegrationModel
from instance.core.integration_packages import load_integration_packages
from instance.integration_packages.vra.models import VraObjectDB
from instance.src.routers.inventory import inventory_router


def test_timestamp_ranges_and_source_or_observed_deletions(monkeypatch):
    target_file = os.environ.get("OAP_JSONB_TEST_TARGET")
    if not target_file:
        pytest.skip("An explicit local OAP target is required")
    url = make_url(json.loads(Path(target_file).read_text(encoding="utf-8"))["DATABASE_URL"])
    if url.host not in ("localhost", "127.0.0.1", "::1"):
        pytest.fail("The inventory test requires local PostgreSQL")
    model = IntegrationModel.model_validate({
        "manifest_version": 1, "id": "vra", "version": "1.0.0", "name": "Test",
        "icon": "T", "description": "Test", "object_types": [{
            "id": "item", "name": "Items",
            "fields": [{"name": name, "type": "datetime"} for name in ("created", "modified", "removed")],
            "created_field": "created", "updated_field": "modified", "deleted_field": "removed",
        }, {
            # Like the vRA types: no source deletion date, only OAP's observation.
            "id": "plain", "name": "Plain", "fields": [{"name": "created", "type": "datetime"}],
            "created_field": "created",
            "relations": [{"name": "children", "object_type": "computed", "field": "parent"}],
        }, {
            # Like vRA deployments: the date of the successful deletion request.
            "id": "computed", "name": "Computed", "fields": [{
                "name": "deletedAt", "type": "datetime", "source": "lastRequest.updatedAt",
                "when": {"lastRequest.actionId": "Deployment.Delete", "lastRequest.status": "SUCCESSFUL"},
            }],
            "deleted_field": "deletedAt",
        }],
    })
    app = FastAPI()
    app.include_router(inventory_router([model]))
    engine = create_engine(url, connect_args={"connect_timeout": 5})
    schema = "test_dates_" + uuid4().hex
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            try:
                conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
                conn.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
                VraObjectDB.__table__.create(conn)
                documents = {
                    "early": {"created": "2026-01-15T10:14:59.999999Z"},
                    "boundary": {"created": "2026-01-15T10:15:00Z", "modified": "2026-01-15T10:20:00Z"},
                    "late": {"created": "2026-01-15T10:15:00.000001Z"},
                    "source": {"deleted": True, "removed": "2026-01-15T10:15:00Z",
                               "__oap_deleted_at": "2026-01-15T11:00:00Z"},
                    "observed": {"deleted": True, "__oap_deleted_at": "2026-01-15T10:15:00Z"},
                    "unknown": {"deleted": True, "modified": "2026-01-15T10:15:00Z"},
                    "restored": {"deleted": False, "removed": "2026-01-15T10:15:00Z"},
                }
                plain = {
                    "plain-observed": {"deleted": True, "__oap_deleted_at": "2026-01-15T10:15:00Z"},
                    "plain-late": {"deleted": True, "__oap_deleted_at": "2026-01-15T10:15:00.000001Z"},
                    "plain-unknown": {"deleted": True, "__oap_deleted_at": None},
                    "plain-active": {"created": "2026-01-15T10:15:00Z"},
                }

                def request(action, status):
                    return {"actionId": action, "status": status, "updatedAt": "2026-01-15T10:15:00Z"}

                computed = {
                    "delete-successful": {"deleted": True, "__oap_deleted_at": "2026-01-15T11:00:00Z",
                                          "parent": "plain-active",
                                          "lastRequest": request("Deployment.Delete", "SUCCESSFUL")},
                    "delete-failed": {"deleted": True, "__oap_deleted_at": "2026-01-15T10:15:00Z",
                                      "deletedAt": "2026-01-15T10:15:00Z",
                                      "lastRequest": request("Deployment.Delete", "FAILED")},
                    "other-action": {"deleted": True, "__oap_deleted_at": "2026-01-15T11:00:00Z",
                                     "lastRequest": request("Deployment.Update", "SUCCESSFUL")},
                }
                for object_type, values in (("item", documents), ("plain", plain), ("computed", computed)):
                    for identity, data in values.items():
                        conn.execute(VraObjectDB.__table__.insert(), {
                            "instance_id": "a", "object_type": object_type, "object_id": identity,
                            "data": {"deleted": False, **data},
                        })

                def query(req, params):
                    sql = req.replace("public.vra_objects", f'"{schema}".vra_objects')
                    return [dict(row._mapping) for row in conn.execute(text(sql), params)]

                monkeypatch.setattr(inventory_query, "db_request_table", query)
                with TestClient(app) as client:
                    endpoint = "/inventory/vra/item/objects"
                    response = client.get(endpoint, params={
                        "date_kind": "created", "date_from": "2026-01-15T11:15:00+01:00",
                        "date_to": "2026-01-15T10:15:00Z",
                    })
                    assert response.status_code == 200
                    assert [row["id"] for row in response.json()["data"]] == ["boundary"]
                    assert response.json()["total"] == 1
                    response = client.get(endpoint, params={
                        "date_kind": "updated", "date_from": "2026-01-15T12:20:00+02:00",
                    })
                    assert [row["id"] for row in response.json()["data"]] == ["boundary"]
                    period = {
                        "date_kind": "deleted", "date_from": "2026-01-15T10:15:00Z",
                        "date_to": "2026-01-15T10:15:00Z",
                    }
                    response = client.get(endpoint, params={**period, "page_size": 1})
                    assert response.json()["total"] == 2
                    assert len(response.json()["data"]) == 1
                    exported = client.get(endpoint, params={**period, "page_size": -1, "full_documents": True})
                    assert exported.json()["total"] == 2
                    assert [row["id"] for row in exported.json()["data"]] == ["observed", "source"]
                    # The observation must not override an available source deletion date.
                    response = client.get(endpoint, params={**period, "date_to": "2026-01-15T11:00:00Z",
                                                          "date_from": "2026-01-15T11:00:00Z"})
                    assert response.json() == {"data": [], "total": 0}
                    assert client.get(endpoint, params={"date_kind": "deleted"}).json()["total"] == 3

                    endpoint = "/inventory/vra/plain/objects"
                    response = client.get(endpoint, params=period)
                    assert response.status_code == 200
                    assert response.json()["total"] == 1
                    assert [row["id"] for row in response.json()["data"]] == ["plain-observed"]
                    response = client.get(endpoint, params={"date_kind": "deleted"})
                    assert response.json()["total"] == 3
                    response = client.get(endpoint, params={"date_kind": "updated"})
                    assert response.status_code == 400

                    endpoint = "/inventory/vra/computed/objects"
                    columns = client.get("/inventory/vra/computed/columns").json()["columns"]
                    assert {"column_name": "deletedAt", "data_type": "timestamptz"} in columns
                    exported = client.get(endpoint, params={**period, "page_size": -1, "full_documents": True})
                    # A failed request is ignored: its object falls back on OAP's observation.
                    assert {row["id"]: row["deletedAt"] for row in exported.json()["data"]} == {
                        "delete-failed": None, "delete-successful": "2026-01-15T10:15:00Z",
                    }
                    response = client.get(endpoint, params={
                        "date_kind": "deleted", "date_from": "2026-01-15T11:00:00Z",
                        "order_by": json.dumps({"column": "deletedAt", "dir": "desc"}),
                    })
                    assert [row["id"] for row in response.json()["data"]] == ["other-action"]
                    response = client.get(endpoint, params={
                        "order_by": json.dumps({"column": "deletedAt", "dir": "asc"}),
                    })
                    assert [row["id"] for row in response.json()["data"]][0] == "delete-successful"
                    related = client.get("/inventory/vra/plain/objects/plain-active/related").json()
                    assert [row["deletedAt"] for row in related["relations"]["children"]] == [
                        "2026-01-15T10:15:00Z"
                    ]
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


def test_vra_inventory_is_scoped_and_uses_stored_deletion_state(monkeypatch):
    target_file = os.environ.get("OAP_JSONB_TEST_TARGET")
    if not target_file:
        pytest.skip("An explicit local OAP target is required")
    target = json.loads(Path(target_file).read_text(encoding="utf-8"))
    url = make_url(target["DATABASE_URL"])
    if url.host not in ("localhost", "127.0.0.1", "::1"):
        pytest.fail("The inventory test requires a local database")
    engine = create_engine(url, connect_args={"connect_timeout": 5})
    prefix = "test_" + uuid4().hex
    same = f"{prefix}_same"
    instances = {"a": f"{prefix}_a", "b": f"{prefix}_b"}
    app = FastAPI()
    app.include_router(inventory_router([loaded.model for loaded in load_integration_packages()]))
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            try:
                for label, deleted in (("a", True), ("b", False)):
                    for kind in ("deployment", "resource"):
                        document = {
                            "id": same, "name": label, "deleted": deleted, "status": "OK",
                            "createdAt": "2026-01-15T10:00:00.000000Z",
                            "deployment": {"id": same}, "custom": {"instance": label},
                        }
                        conn.execute(text(
                            "INSERT INTO public.vra_objects "
                            "(instance_id, object_type, object_id, data) "
                            "VALUES (:instance, :kind, :object_id, CAST(:data AS jsonb))"
                        ), {"instance": instances[label], "kind": kind, "object_id": same,
                            "data": json.dumps(document)})
                    conn.execute(text(
                        "INSERT INTO public.vra_objects "
                        "(instance_id, object_type, object_id, data) "
                        "VALUES (:instance, 'resource', :object_id, CAST('{\"name\": \"b-orphan\"}' AS jsonb))"
                    ), {"instance": instances[label], "object_id": f"{prefix}_orphan"})

                def query(req, params):
                    return [dict(row._mapping) for row in conn.execute(text(req), params)]

                monkeypatch.setattr(inventory_query, "db_request_table", query)
                with TestClient(app) as client:
                    columns = client.get("/inventory/vra/deployment/columns").json()["columns"]
                    assert {"column_name": "deleted", "data_type": "boolean"} in columns
                    assert {"column_name": "custom", "data_type": "jsonb"} in columns
                    assert {"column_name": "createdAt", "data_type": "timestamptz"} in columns

                    response = client.get("/inventory/vra/deployment/objects", params={
                        "instance": instances["a"], "deleted": "true",
                        "order_by": json.dumps({"column": "createdAt", "dir": "desc"}),
                        "created_from": "2026-01-15", "created_to": "2026-01-15",
                        "filters": json.dumps([{"field": "status", "type": "equals", "filter": "OK"}]),
                    })
                    assert response.status_code == 200
                    assert response.json()["total"] == 1
                    row = response.json()["data"][0]
                    assert row["instance_id"] == instances["a"] and row["deleted"] is True
                    assert row["custom"] == {"__oap_json_reference__": same}

                    response = client.get("/inventory/vra/resource/objects", params={
                        "instance": instances["b"], "full_documents": "true", "page_size": -1,
                        "filters": json.dumps([{"field": "name", "type": "startsWith", "filter": "b"}]),
                    })
                    assert response.json()["total"] == 1
                    assert response.json()["data"][0]["custom"] == {"instance": "b"}

                    options = client.get("/inventory/vra/deployment/filter-options").json()
                    assert "OK" in options["values"]["status"]

                    assert client.get(f"/inventory/vra/deployment/objects/{same}").status_code == 409
                    response = client.get(
                        f"/inventory/vra/resource/objects/{same}", params={"instance": instances["b"]}
                    )
                    assert response.json()["data"]["deleted"] is False

                    related = client.get(
                        f"/inventory/vra/deployment/objects/{same}/related", params={"instance": instances["a"]}
                    ).json()
                    assert related["data"]["deleted"] is True
                    assert [
                        item["instance_id"] for item in related["relations"]["resources"]
                    ] == [instances["a"]]
            finally:
                transaction.rollback()
    finally:
        engine.dispose()
