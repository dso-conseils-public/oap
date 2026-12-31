"""Execution contract between the OAP core and integration package code."""

import importlib
import logging
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Protocol

from sqlalchemy.orm import Session

from instance.core.integration_catalog import PACKAGE_DIRECTORY, IntegrationModel, load_manifests
from instance.core.integration_imports import ImportDefinition
from instance.src.db.models import IntegrationDB


PACKAGE_MODULE = "instance.integration_packages"
EXTERNAL_PACKAGE_MODULE = "oap_external_integrations"


@dataclass(frozen=True)
class IntegrationInstance:
    """Configured instance passed to a package; ``id`` is the source identifier."""

    id: str
    name: str
    server: str


class Collector(Protocol):
    def __call__(
        self, session: Session, *, definition: ImportDefinition, instance: IntegrationInstance
    ) -> Mapping[str, int]: ...


class StagedPublisher(Protocol):
    def __call__(
        self, session: Session, *, definition: ImportDefinition, instance_id: str,
        import_key: str, run_id: str,
    ) -> Mapping[str, int]: ...


class EmbeddedChildrenApplier(Protocol):
    def __call__(
        self, session: Session, *, instance_id: str, child_type: str, parent_type: str,
        parent_ids: list[str],
    ) -> Iterable[str]: ...


class PackageInitializer(Protocol):
    def __call__(self, database_url: str) -> None: ...


@dataclass(frozen=True)
class CollectionSourceIdentity:
    scope: tuple[str, ...] = field(repr=False)
    credentials: tuple[str, ...] = field(repr=False)


class SourceIdentityProvider(Protocol):
    def __call__(self, session: Session, instance: IntegrationDB) -> CollectionSourceIdentity: ...


class InstanceAdmin(Protocol):
    def list_instances(self, session: Session) -> Sequence[Mapping[str, object]]: ...
    def test_connection(self, values: dict[str, str]) -> str: ...
    def save(self, session: Session, values: dict[str, str], instance_id: str | None) -> Mapping[str, object]: ...
    def delete(self, session: Session, instance_id: str) -> None: ...


class PackageSettings(Protocol):
    def get(self, session: Session) -> dict[str, object]: ...
    def save(self, session: Session, payload: dict[str, object]) -> dict[str, object]: ...


class SavedConnectionTester(Protocol):
    def __call__(self, session: Session, instance_id: str) -> str: ...


class InstanceAlerts(Protocol):
    def __call__(self, session: Session, instance: IntegrationDB) -> list[str]: ...


class MockCredentialPolicy(Protocol):
    def __call__(self, method: str, suffix: str) -> bool: ...


@dataclass(frozen=True)
class InstanceFormDefaults:
    values: Mapping[str, str] = field(default_factory=dict, repr=False)
    managed_fields: tuple[str, ...] = ()


class InstanceDefaultsProvider(Protocol):
    def __call__(self, session: Session, instance_id: str | None) -> InstanceFormDefaults: ...


@dataclass(frozen=True)
class IntegrationPackage:
    """Capabilities provided by the code of an integration package.

    ``collect`` runs one configured import for one instance without committing.
    The core calls it in a transaction locked for that instance, then commits.
    ``apply_embedded_children`` stores the children embedded in published parent
    documents and returns the parents it covered; their child work is acknowledged.
    Packages expose no HTTP routes: OAP serves the object types declared by the
    manifest through its common inventory API.
    ``initialize`` prepares package-specific resources before schedulers start;
    any failure prevents application startup.
    ``test_saved_connection`` is required with ``instances``: it tests the
    stored credentials of one instance, as collection uses them.
    ``source_identity`` is required for collectors. Its scope identifies the
    accessible inventory; its credentials identify changes to the connection.
    Components must have a stable order and count across runs.
    """

    id: str
    collect: Collector | None = None
    publish_staged: StagedPublisher | None = None
    instances: InstanceAdmin | None = None
    full_child_coverage: Mapping[str, str] = field(default_factory=dict)
    apply_embedded_children: EmbeddedChildrenApplier | None = None
    initialize: PackageInitializer | None = None
    source_identity: SourceIdentityProvider | None = None
    settings: PackageSettings | None = None
    test_saved_connection: SavedConnectionTester | None = None
    instance_alerts: InstanceAlerts | None = None
    mock_credential_policy: MockCredentialPolicy | None = None
    instance_defaults: InstanceDefaultsProvider | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise TypeError("A package id must be a non-empty string")
        if self.collect is not None and not callable(self.collect):
            raise TypeError("A package collector must be callable")
        if self.publish_staged is not None and not callable(self.publish_staged):
            raise TypeError("A staged publisher must be callable")
        if self.apply_embedded_children is not None and not callable(self.apply_embedded_children):
            raise TypeError("An embedded children applier must be callable")
        if self.initialize is not None and not callable(self.initialize):
            raise TypeError("A package initializer must be callable")
        if self.source_identity is not None and not callable(self.source_identity):
            raise TypeError("A source identity provider must be callable")
        if self.test_saved_connection is not None and not callable(self.test_saved_connection):
            raise TypeError("A saved connection tester must be callable")
        if self.instance_alerts is not None and not callable(self.instance_alerts):
            raise TypeError("An instance alert provider must be callable")
        if self.instance_defaults is not None and not callable(self.instance_defaults):
            raise TypeError("An instance defaults provider must be callable")
        if self.instance_defaults is not None and self.instances is None:
            raise TypeError("Instance defaults require instance administration")
        if self.mock_credential_policy is not None and not callable(self.mock_credential_policy):
            raise TypeError("A mock credential policy must be callable")
        if self.mock_credential_policy is not None and self.instances is None:
            raise TypeError("A mock credential policy requires instance administration")
        if self.settings is not None and any(
            not callable(getattr(self.settings, name, None)) for name in ("get", "save")
        ):
            raise TypeError("Package settings must provide get and save operations")
        if any(not isinstance(child, str) or not child or not isinstance(parent, str) or not parent
               for child, parent in self.full_child_coverage.items()):
            raise TypeError("Child coverage must map non-empty object types to parent types")


@dataclass(frozen=True)
class LoadedIntegrationPackage:
    model: IntegrationModel
    package: IntegrationPackage


def initialize_integration_packages(packages: Iterable[LoadedIntegrationPackage], database_url: str) -> None:
    for loaded in packages:
        if loaded.package.initialize is not None:
            logging.getLogger("uvicorn.error").info("Initializing integration package %s", loaded.model.id)
            loaded.package.initialize(database_url)


def _import(module_prefix: str, directory: Path, module: str, model_id: str) -> ModuleType:
    if not directory.name.isidentifier():
        raise RuntimeError(f"Nom de répertoire invalide pour le package {model_id} : {directory.name}")
    try:
        return importlib.import_module(f"{module_prefix}.{directory.name}.{module}")
    except Exception as error:
        raise RuntimeError(f"Package d'intégration impossible à charger : {model_id}") from error


def _module_prefix(path: Path, directory: Path | None, module_prefix: str) -> str:
    if directory is not None or path.parent == PACKAGE_DIRECTORY:
        return module_prefix
    root = str(path.parent)
    namespace = sys.modules.get(EXTERNAL_PACKAGE_MODULE)
    if namespace is None:
        namespace = ModuleType(EXTERNAL_PACKAGE_MODULE)
        namespace.__path__ = [root]
        sys.modules[EXTERNAL_PACKAGE_MODULE] = namespace
    elif getattr(namespace, "__path__", None) != [root]:
        raise RuntimeError("Le répertoire des packages externes a changé : redémarrage nécessaire.")
    return EXTERNAL_PACKAGE_MODULE


_startup_packages: list[LoadedIntegrationPackage] | None = None


def load_integration_packages_cached(
    directory: Path | None = None, module_prefix: str = PACKAGE_MODULE
) -> list[LoadedIntegrationPackage]:
    """Startup cache of ``load_integration_packages``: package code is read from
    disk once at startup and never re-read per request."""
    global _startup_packages
    if _startup_packages is None:
        _startup_packages = load_integration_packages(directory, module_prefix)
    return _startup_packages


def load_integration_packages(
    directory: Path | None = None, module_prefix: str = PACKAGE_MODULE
) -> list[LoadedIntegrationPackage]:
    """Load the code of packages whose manifest declares a supported ``package_api``."""
    loaded = []
    for path, model in load_manifests(directory):
        if model.package_api is None:
            continue
        prefix = _module_prefix(path, directory, module_prefix)
        if (path / "models.py").is_file():
            _import(prefix, path, "models", model.id)
        package = getattr(_import(prefix, path, "package", model.id), "PACKAGE", None)
        if not isinstance(package, IntegrationPackage) or package.id != model.id:
            raise RuntimeError(f"Le package {model.id} n'expose pas de PACKAGE conforme.")
        if package.collect is not None and package.source_identity is None:
            raise RuntimeError(f"Le package {model.id} ne définit pas l'identité de sa source de collecte.")
        if (model.instance_fields is None) != (package.instances is None):
            raise RuntimeError(f"Administration des instances incohérente pour {model.id}.")
        if (model.settings_fields is None) != (package.settings is None):
            raise RuntimeError(f"Configuration du package incohérente pour {model.id}.")
        if (package.instances is None) != (package.test_saved_connection is None):
            raise RuntimeError(f"Test de connexion incohérent pour {model.id}.")
        if model.instance_defaults != (package.instance_defaults is not None):
            raise RuntimeError(f"Valeurs initiales des instances incohérentes pour {model.id}.")
        loaded.append(LoadedIntegrationPackage(model=model, package=package))
    return loaded


def import_integration_package_models(
    directory: Path | None = None, module_prefix: str = PACKAGE_MODULE
) -> None:
    """Register package tables without loading their routes or connectors."""
    for path, model in load_manifests(directory):
        if model.package_api is not None and (path / "models.py").is_file():
            _import(_module_prefix(path, directory, module_prefix), path, "models", model.id)
