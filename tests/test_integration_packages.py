import json
import sys
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from instance.core import integration_catalog
from instance.core.integration_packages import (
    EXTERNAL_PACKAGE_MODULE,
    IntegrationPackage,
    import_integration_package_models,
    initialize_integration_packages,
    load_integration_packages,
)
from instance.src.db.models import Base

PACKAGE_CODE = """
from instance.core.integration_packages import CollectionSourceIdentity, IntegrationPackage


def collect(session, *, definition, instance):
    return {{}}


def source_identity(session, instance):
    return CollectionSourceIdentity(scope=(), credentials=())


PACKAGE = IntegrationPackage(id="{package_id}", collect=collect, source_identity=source_identity)
"""


@pytest.fixture
def packages(tmp_path, monkeypatch):
    prefix = f"oap_test_packages_{uuid4().hex}"
    root = tmp_path / prefix
    root.mkdir()
    (root / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    yield root, prefix
    for name in [name for name in sys.modules if name.startswith(prefix)]:
        del sys.modules[name]


def add_package(root, folder, package_api=1, code=None, models=None, model_id=None, extra=None):
    path = root / folder
    path.mkdir()
    manifest = {
        "manifest_version": 1, "id": model_id or folder, "version": "1.0.0",
        "name": folder, "icon": folder, "description": folder, **(extra or {}),
    }
    if package_api is not None:
        manifest["package_api"] = package_api
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (path / "__init__.py").write_text("", encoding="utf-8")
    if code is not None:
        (path / "package.py").write_text(code, encoding="utf-8")
    if models is not None:
        (path / "models.py").write_text(models, encoding="utf-8")


def test_packages_are_loaded_and_catalogue_only_models_are_skipped(packages):
    root, prefix = packages
    add_package(root, "good", code=PACKAGE_CODE.format(package_id="good"), models="")
    add_package(root, "catalogue", package_api=None)

    import_integration_package_models(root, prefix)
    assert f"{prefix}.good.models" in sys.modules
    assert f"{prefix}.good.package" not in sys.modules

    loaded = load_integration_packages(root, prefix)
    assert [item.model.id for item in loaded] == ["good"]
    assert loaded[0].package.collect is not None


@pytest.mark.parametrize("code", [
    "",
    PACKAGE_CODE.format(package_id="other"),
    "PACKAGE = object()",
])
def test_package_without_conforming_entry_point_is_rejected(packages, code):
    root, prefix = packages
    add_package(root, "pkg", code=code)
    with pytest.raises(RuntimeError, match="PACKAGE conforme"):
        load_integration_packages(root, prefix)


def test_package_import_errors_are_reported(packages):
    root, prefix = packages
    add_package(root, "pkg", code="raise ImportError('missing dependency')")
    with pytest.raises(RuntimeError, match="impossible à charger") as error:
        load_integration_packages(root, prefix)
    assert isinstance(error.value.__cause__, ImportError)


def test_collector_without_source_identity_is_rejected_at_loading(packages):
    root, prefix = packages
    add_package(root, "pkg", code="""
from instance.core.integration_packages import IntegrationPackage
PACKAGE = IntegrationPackage(id="pkg", collect=lambda *args, **kwargs: {})
""")
    with pytest.raises(RuntimeError, match="identité de sa source"):
        load_integration_packages(root, prefix)


def test_instance_administration_requires_a_saved_connection_test(packages):
    root, prefix = packages
    add_package(root, "pkg", extra={"instance_fields": [{"name": "key", "label": "Clé", "type": "password"}]}, code="""
from types import SimpleNamespace
from instance.core.integration_packages import IntegrationPackage
PACKAGE = IntegrationPackage(id="pkg", instances=SimpleNamespace())
""")
    with pytest.raises(RuntimeError, match="Test de connexion incohérent"):
        load_integration_packages(root, prefix)


def test_package_directory_must_be_importable(packages):
    root, prefix = packages
    add_package(root, "bad-name", code="", model_id="bad")
    with pytest.raises(RuntimeError, match="Nom de répertoire invalide"):
        load_integration_packages(root, prefix)


def test_package_initializers_run_at_startup_and_propagate_errors(packages):
    root, prefix = packages
    add_package(root, "first", code="""
from instance.core.integration_packages import IntegrationPackage
calls = []
def initialize(database_url):
    calls.append(database_url)
PACKAGE = IntegrationPackage(id="first", initialize=initialize)
""")
    add_package(root, "second", code="""
from instance.core.integration_packages import IntegrationPackage
def initialize(database_url):
    raise RuntimeError("initialization failed")
PACKAGE = IntegrationPackage(id="second", initialize=initialize)
""")
    loaded = load_integration_packages(root, prefix)
    with pytest.raises(RuntimeError, match="initialization failed"):
        initialize_integration_packages(loaded, "sqlite://")
    assert sys.modules[f"{prefix}.first.package"].calls == ["sqlite://"]


def test_package_initializer_must_be_callable():
    with pytest.raises(TypeError, match="initializer"):
        IntegrationPackage(id="invalid", initialize="not callable")


def test_builtin_vra_package_provides_collection_and_instance_administration():
    loaded = load_integration_packages()
    assert [item.model.id for item in loaded] == ["vra"]
    assert loaded[0].package.collect is not None
    assert loaded[0].package.instances is not None
    assert [item.id for item in loaded[0].model.object_types] == [
        "deployment", "resource", "project", "tag", "blueprint", "catalog_item", "request", "workflow",
        "catalog_source", "entitlement", "property_group", "blueprint_resource_type", "terraform_version",
        "blueprint_request", "deployment_resource_type", "policy", "subscription", "event_topic",
        "custom_resource_type", "custom_resource_action", "vro_action", "vro_category", "vro_configuration",
        "workflow_execution", "event_log", "request_tracker",
        "cloud_account", "region", "zone", "integration", "image_profile", "network_profile", "storage_profile",
        "flavor_profile", "network_ip_range", "network_domain", "network", "security_group", "naming",
        "vro_package", "vro_resource", "vro_task", "workflow_statistic", "catalog_form",
    ]


@pytest.fixture
def external_packages(tmp_path, monkeypatch):
    monkeypatch.setenv("OAP_INTEGRATIONS_PATH", str(tmp_path))
    integration_catalog._runtime_manifests.cache_clear()
    yield tmp_path
    integration_catalog._runtime_manifests.cache_clear()
    for name in [name for name in sys.modules if name == EXTERNAL_PACKAGE_MODULE
                 or name.startswith(EXTERNAL_PACKAGE_MODULE + ".")]:
        del sys.modules[name]
    table = Base.metadata.tables.get("external_objects")
    if table is not None:
        Base.metadata.remove(table)


def test_external_package_is_discovered_with_models_and_requires_restart(external_packages):
    from instance.core.inventory_query import Inventory

    root = external_packages
    add_package(root, "a_external", model_id="external", code=PACKAGE_CODE.format(package_id="external"), models="""
from instance.src.db.integration_objects import IntegrationObjectMixin
from instance.src.db.models import Base
class ExternalObjectDB(IntegrationObjectMixin, Base):
    __tablename__ = "external_objects"
""")
    path = root / "a_external" / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["object_types"] = [{"id": "item", "name": "Items"}]
    path.write_text(json.dumps(manifest), encoding="utf-8")

    assert [model.id for model in integration_catalog.load_integration_models()] == ["vra", "external"]
    packages = load_integration_packages()
    assert [item.model.id for item in packages] == ["vra", "external"]
    assert Inventory([packages[1].model]).target("external", "item").table == "external_objects"

    add_package(root, "later", code=PACKAGE_CODE.format(package_id="later"))
    assert [model.id for model in integration_catalog.load_integration_models()] == ["vra", "external"]
    integration_catalog._runtime_manifests.cache_clear()
    assert [item.model.id for item in load_integration_packages()] == ["vra", "external", "later"]


def test_external_package_cannot_duplicate_builtin_id(external_packages):
    add_package(external_packages, "external", model_id="vra", code=PACKAGE_CODE.format(package_id="vra"))
    with pytest.raises(RuntimeError, match="dupliqué"):
        load_integration_packages()


def test_incompatible_package_blocks_startup_before_external_imports(external_packages):
    add_package(external_packages, "first", code=PACKAGE_CODE.format(package_id="first"))
    incompatible = external_packages / "last"
    incompatible.mkdir()
    (incompatible / "manifest.yaml").write_text(
        "schema_version: 1\npackage_api: 2\nid: last\nname: Test\nicon: T\nversion: 1.0.0\n"
        "description: Test\nrequires: {oap: 0.3.0, capabilities: [collect.future]}\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="last.*collect.future"):
        load_integration_packages()
    assert f"{EXTERNAL_PACKAGE_MODULE}.first.package" not in sys.modules


def test_removing_external_package_does_not_remove_inventory(external_packages, monkeypatch):
    from instance.core.inventory_query import Inventory
    from instance.integration_packages.vra.models import VraObjectDB

    root = external_packages
    add_package(root, "external", code=PACKAGE_CODE.format(package_id="external"), models="""
from instance.src.db.integration_objects import IntegrationObjectMixin
from instance.src.db.models import Base
class ExternalObjectDB(IntegrationObjectMixin, Base):
    __tablename__ = "external_objects"
""")
    path = root / "external" / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["object_types"] = [{"id": "item", "name": "Items"}]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    load_integration_packages()
    external_table = Base.metadata.tables["external_objects"]
    engine = create_engine("sqlite://")
    VraObjectDB.__table__.create(engine)
    external_table.create(engine)
    with engine.begin() as connection:
        for table in (VraObjectDB.__table__, external_table):
            connection.execute(table.insert().values(
                instance_id="one", object_type="item", object_id="one", data={"name": "kept"},
            ))
    empty = root / "empty"
    empty.mkdir()
    monkeypatch.setenv("OAP_INTEGRATIONS_PATH", str(empty))
    integration_catalog._runtime_manifests.cache_clear()
    inventory = Inventory(integration_catalog.load_integration_models())
    with pytest.raises(HTTPException) as error:
        inventory.target("external", "item")
    assert error.value.status_code == 404
    with Session(engine) as session:
        assert len(session.execute(select(external_table)).all()) == 1
        assert len(session.scalars(select(VraObjectDB)).all()) == 1
    engine.dispose()


def test_missing_external_directory_is_reported(external_packages, monkeypatch):
    monkeypatch.setenv("OAP_INTEGRATIONS_PATH", str(external_packages / "missing"))
    with pytest.raises(RuntimeError, match="introuvable"):
        load_integration_packages()
