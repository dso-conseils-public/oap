import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from instance.core.integration_catalog import load_integration_models
from instance.src.routers import integration_catalog


def manifest(**changes):
    return {
        "manifest_version": 1, "id": "vra", "version": "0.1.0",
        "name": "VMware Aria Automation", "icon": "vRA", "description": "Gérer les connexions vRA",
        "object_types": [
            {"id": "deployment", "name": "Déploiements", "fields": [{"name": "status", "type": "string"}]},
            {"id": "project", "name": "Projets", "fields": [{"name": "status", "type": "string"}]},
        ],
        **changes,
    }


def import_definition(object_type, name="Import", custom=False, **changes):
    return {
        "name": name, "method": "GET", "path": f"/{object_type}", "schedule": "*/5 * * * *",
        "items_path": "content", "id_field": "id", "object_type": object_type,
        "custom_object_type": custom, **changes,
    }


class FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows

    def __iter__(self):
        return iter(self._rows)


class FakeSession:
    """Une file de résultats : compteurs par type (si table présente), puis imports (définition, état)."""

    def __init__(self, results):
        self._results = list(results)

    def execute(self, _stmt, *_args, **_kwargs):
        return self._results.pop(0)


def make_client(monkeypatch, tmp_path, counts, imports, table="vra_objects"):
    path = tmp_path / "one"
    path.mkdir()
    (path / "manifest.json").write_text(json.dumps(manifest()), encoding="utf-8")
    monkeypatch.setattr(integration_catalog, "load_integration_models", lambda: load_integration_models(tmp_path))
    results = []
    if table is None:
        monkeypatch.setattr(
            integration_catalog, "object_table",
            lambda _model: (_ for _ in ()).throw(RuntimeError("pas de table")),
        )
    else:
        monkeypatch.setattr(integration_catalog, "object_table", lambda _model: table)
        results.append(FakeResult(counts))
    results.append(FakeResult(imports))
    monkeypatch.setattr(integration_catalog, "db", SimpleNamespace(session=FakeSession(results)))
    app = FastAPI()
    app.include_router(integration_catalog.catalog)
    return TestClient(app)


def test_menu_summary_counts_objects_and_imports(monkeypatch, tmp_path):
    client = make_client(
        monkeypatch, tmp_path,
        counts=[("deployment", 20026)],
        imports=[
            (import_definition("deployment", name="Déploiements"), "active"),
            (import_definition("deployment", name="Déploiements suspendus"), "suspended"),
            (import_definition("custom_thing", name="Choses perso", custom=True), "active"),
        ],
    )
    response = client.get("/integrations/models/vra/menu-summary")
    assert response.status_code == 200
    data = response.json()
    assert data["model_id"] == "vra"
    by_type = {entry["object_type"]: entry for entry in data["object_types"]}
    assert by_type["deployment"] == {
        "object_type": "deployment", "name": "Déploiements", "custom": False,
        "total": 20026, "has_active_import": True, "active_imports": 1, "suspended_imports": 1,
    }
    assert by_type["project"]["total"] == 0
    assert by_type["project"]["has_active_import"] is False
    assert by_type["project"]["active_imports"] == 0
    custom = by_type["custom_thing"]
    assert custom["custom"] is True
    assert custom["name"] == "Choses perso"
    assert custom["has_active_import"] is True
    # Aucun chemin ni définition d'import n'est exposé (réservé à l'administration).
    assert "path" not in json.dumps(data)
    assert "schedule" not in json.dumps(data)


def test_menu_summary_without_object_table_reports_zero_totals(monkeypatch, tmp_path):
    client = make_client(
        monkeypatch, tmp_path, counts=[], table=None,
        imports=[(import_definition("deployment"), "active")],
    )
    entry = client.get("/integrations/models/vra/menu-summary").json()["object_types"][0]
    assert entry["object_type"] == "deployment"
    assert entry["total"] == 0
    assert entry["has_active_import"] is True


def test_menu_summary_unknown_model_is_404(monkeypatch, tmp_path):
    client = make_client(monkeypatch, tmp_path, counts=[], imports=[])
    assert client.get("/integrations/models/inconnu/menu-summary").status_code == 404
