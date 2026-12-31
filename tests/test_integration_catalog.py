import json

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from instance.core.integration_catalog import load_integration_models
from instance.src.routers import integration_catalog


def manifest(**changes):
    return {
        "manifest_version": 1, "id": "vra", "version": "0.1.0",
        "name": "VMware Aria Automation", "icon": "vRA",
        "description": "Gérer les connexions vRA", **changes,
    }


def write_manifest(root, folder, data):
    path = root / folder
    path.mkdir()
    (path / "manifest.json").write_text(json.dumps(data), encoding="utf-8")


def test_catalog_discovers_models_and_exposes_their_metadata(tmp_path, monkeypatch):
    write_manifest(tmp_path, "one", manifest())
    write_manifest(tmp_path, "two", manifest(id="vcenter", name="vCenter"))
    monkeypatch.setattr(integration_catalog, "load_integration_models", lambda: load_integration_models(tmp_path))
    app = FastAPI()
    app.include_router(integration_catalog.catalog)
    response = TestClient(app).get("/integrations/models")
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == ["vra", "vcenter"]
    assert response.json()[0] == {**manifest(), "default_imports": [], "object_types": [],
                                  "package_api": None, "instance_fields": None, "supports_custom_imports": False,
                                  "connection_test": "before_save", "settings_fields": None, "instance_defaults": False}


def object_type(**changes):
    return {
        "id": "item", "name": "Items",
        "fields": [{"name": "status", "type": "string"}, {"name": "createdAt", "type": "datetime"}],
        **changes,
    }


def test_catalog_exposes_optional_field_labels(tmp_path, monkeypatch):
    write_manifest(tmp_path, "one", manifest(object_types=[object_type(fields=[
        {"name": "title", "type": "string", "label": "Titre"},
        {"name": "details", "type": "object"},
        {"name": "removedAt", "type": "datetime", "source": "last.date", "when": {"last.kind": "Delete"}},
        {"name": "totalTime", "type": "number", "source": "r.total-time", "when": {"r.token-state": "done"}},
    ])]))
    monkeypatch.setattr(integration_catalog, "load_integration_models", lambda: load_integration_models(tmp_path))
    app = FastAPI()
    app.include_router(integration_catalog.catalog)
    fields = TestClient(app).get("/integrations/models").json()[0]["object_types"][0]["fields"]
    assert fields == [
        {"name": "title", "type": "string", "label": "Titre", "source": None, "when": {}},
        {"name": "details", "type": "object", "label": None, "source": None, "when": {}},
        {"name": "removedAt", "type": "datetime", "label": None, "source": "last.date",
         "when": {"last.kind": "Delete"}},
        {"name": "totalTime", "type": "number", "label": None, "source": "r.total-time",
         "when": {"r.token-state": "done"}},
    ]


@pytest.mark.parametrize("object_types", [
    [object_type(), object_type()],
    [object_type(fields=[{"name": "id", "type": "string"}])],
    [object_type(fields=[{"name": "title", "type": "string", "label": ""}])],
    [object_type(fields=[{"name": "a", "type": "string"}, {"name": "a", "type": "number"}])],
    [object_type(filters=["createdAt"])],
    [object_type(filters=["missing"])],
    [object_type(created_field="status")],
    [object_type(updated_field="status")],
    [object_type(deleted_field="missing")],
    [object_type(fields=[{"name": "__oap_deleted_at", "type": "datetime"}])],
    [object_type(fields=[{"name": "a", "type": "datetime", "when": {"last.kind": "Delete"}}])],
    [object_type(fields=[{"name": "a", "type": "datetime", "source": "last date"}])],
    [object_type(fields=[{"name": "a", "type": "number", "source": "-total.time"}])],
    [object_type(fields=[{"name": "a", "type": "datetime", "source": "last.date", "when": {"last.kind": ""}}])],
    [object_type(relations=[{"name": "children", "object_type": "other", "field": "parent.id"}])],
    [object_type(relations=[{"name": "children", "object_type": "item", "field": "parent id"}])],
    [object_type(relations=[{"name": "children", "object_type": "item", "field": "parent-id"}])],
])
def test_invalid_object_types_are_rejected(tmp_path, object_types):
    write_manifest(tmp_path, "invalid", manifest(object_types=object_types))
    with pytest.raises(RuntimeError, match="Manifeste d'intégration invalide"):
        load_integration_models(tmp_path)


def test_imports_must_target_declared_object_types(tmp_path):
    item = {"name": "Items", "method": "GET", "path": "/items", "schedule": "* * * * *", "object_type": "other"}
    write_manifest(tmp_path, "invalid", manifest(object_types=[object_type()], default_imports=[item]))
    with pytest.raises(RuntimeError, match="Manifeste d'intégration invalide"):
        load_integration_models(tmp_path)
    item["object_type"] = "item"
    write_manifest(tmp_path, "valid", manifest(id="valid", object_types=[object_type(
        filters=["status"], created_field="createdAt",
        relations=[{"name": "children", "object_type": "item", "field": "parent.id"}],
    )], default_imports=[item]))
    (tmp_path / "invalid" / "manifest.json").unlink()
    (tmp_path / "invalid").rmdir()
    assert load_integration_models(tmp_path)[0].object_type("item").filters == ["status"]


@pytest.mark.parametrize("changes", [
    {"manifest_version": 2},
    {"id": "../vra"},
    {"version": "not-a-version"},
    {"name": ""},
    {"unexpected": True},
    {"instance_fields": [{"name": "url", "label": "Address", "type": "text"}]},
    {"package_api": 1, "instance_fields": [{"name": "name", "label": "Name", "type": "text"}]},
])
def test_invalid_manifest_is_rejected(tmp_path, changes):
    write_manifest(tmp_path, "invalid", manifest(**changes))
    with pytest.raises(RuntimeError, match="Manifeste d'intégration invalide"):
        load_integration_models(tmp_path)


def test_duplicate_ids_are_rejected(tmp_path):
    write_manifest(tmp_path, "one", manifest())
    write_manifest(tmp_path, "two", manifest())
    with pytest.raises(RuntimeError, match="dupliqué"):
        load_integration_models(tmp_path)


def test_import_names_are_unique_in_a_manifest(tmp_path):
    items = [{"name": "Items", "method": "GET", "path": path, "schedule": "* * * * *", "object_type": "item"}
             for path in ("/items", "/archives")]
    write_manifest(tmp_path, "one", manifest(object_types=[object_type()], default_imports=items))
    with pytest.raises(RuntimeError, match="Noms d'imports dupliqués"):
        load_integration_models(tmp_path)
    items[1]["name"] = "Archives"
    (tmp_path / "one" / "manifest.json").write_text(
        json.dumps(manifest(object_types=[object_type()], default_imports=items)), encoding="utf-8",
    )
    assert [item.name for item in load_integration_models(tmp_path)[0].default_imports] == ["Items", "Archives"]


def test_missing_catalog_directory_is_reported(tmp_path):
    with pytest.raises(RuntimeError, match="introuvable"):
        load_integration_models(tmp_path / "missing")


def test_missing_package_manifest_is_reported(tmp_path):
    (tmp_path / "incomplete").mkdir()
    with pytest.raises(RuntimeError, match="Manifeste d'intégration invalide"):
        load_integration_models(tmp_path)


def test_unsupported_package_api_is_rejected(tmp_path):
    write_manifest(tmp_path, "future", manifest(package_api=99))
    with pytest.raises(RuntimeError, match="non prise en charge"):
        load_integration_models(tmp_path)


def test_builtin_vra_manifest_is_available():
    assert [model.id for model in load_integration_models()] == ["vra"]


def native_manifest(**changes):
    data = manifest(id="lab", package_api=2, schema_version=1,
                    requires={"oap": "0.3.0", "capabilities": ["collect.detail"]})
    del data["manifest_version"]
    return yaml.safe_dump({**data, **changes}, sort_keys=False)


def test_native_yaml_and_legacy_json_share_the_catalogue(tmp_path, monkeypatch):
    write_manifest(tmp_path, "one", manifest(package_api=1))
    package = tmp_path / "two"
    package.mkdir()
    source = native_manifest() + """
object_types:
  - &item {id: item, name: Item}
  - {<<: *item, id: other}
"""
    (package / "manifest.yaml").write_text(source, encoding="utf-8")
    monkeypatch.setattr(integration_catalog, "load_integration_models", lambda: load_integration_models(tmp_path))
    app = FastAPI()
    app.include_router(integration_catalog.catalog)
    legacy, native = TestClient(app).get("/integrations/models").json()
    assert legacy["package_api"] == 1 and "requires" not in legacy
    assert native["package_api"] == 2 and native["schema_version"] == 1
    assert native["requires"] == {"oap": "0.3.0", "capabilities": ["collect.detail"]}
    assert [(item["id"], item["name"]) for item in native["object_types"]] == [("item", "Item"), ("other", "Item")]


@pytest.mark.parametrize(("source", "diagnostic"), [
    (native_manifest(schema_version=2), "schema_version"),
    (native_manifest(package_api=1), "package_api"),
    (native_manifest(requires={"oap": "0.3.0-rc1", "capabilities": []}), "requires.oap"),
    (native_manifest(requires={"oap": "0.10.0", "capabilities": []}), "lab.*0.10.0"),
    (native_manifest(requires={"oap": "0.3.0", "capabilities": ["auth.future"]}), "lab.*auth.future"),
    (native_manifest(requires=None), "requires"),
    (native_manifest(extra=True), "extra"),
    (native_manifest() + "object_types: [{id: first, id: second}]", "Clé dupliquée"),
    (native_manifest() + "object_types: !!python/tuple []", "invalide"),
])
def test_native_manifest_is_validated_before_use(tmp_path, source, diagnostic):
    package = tmp_path / "lab"
    package.mkdir()
    (package / "manifest.yaml").write_text(source, encoding="utf-8")
    with pytest.raises(RuntimeError, match=diagnostic):
        load_integration_models(tmp_path)


def test_ambiguous_manifest_or_api_two_without_requirements_is_rejected(tmp_path):
    write_manifest(tmp_path, "lab", manifest(package_api=2))
    with pytest.raises(RuntimeError, match="requires"):
        load_integration_models(tmp_path)
    (tmp_path / "lab" / "manifest.yaml").write_text(native_manifest(), encoding="utf-8")
    with pytest.raises(RuntimeError, match="Un seul manifeste"):
        load_integration_models(tmp_path)
