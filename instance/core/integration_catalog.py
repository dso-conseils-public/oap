"""Versioned integration manifests and host compatibility checks."""

from collections.abc import Iterable
from functools import lru_cache
import os
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from instance.core.config import settings
from instance.core.integration_imports import FIELD_NAME, ImportDefinition, ImportConfiguration
from instance.src.db.integration_objects import DELETION_OBSERVED_FIELD


PACKAGE_DIRECTORY = Path(__file__).resolve().parents[1] / "integration_packages"
SUPPORTED_PACKAGE_APIS = frozenset({1, 2})
OAP_CAPABILITIES = frozenset({
    "instances.defaults", "instances.after_save",
    "collect.variants", "collect.detail", "collect.parent", "collect.parent_delta",
    "collect.pagination.page_size", "collect.pagination.top_skip", "collect.pagination.start_index",
    "collect.update.ordered", "collect.update.time_windows",
})
VERSION_PATTERN = r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$"
FIELD_PATH = r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$"
# Computed-field paths are only read in SQL, so source keys such as ``total-time`` are accepted.
SOURCE_PATH = r"^[A-Za-z_][A-Za-z0-9_-]*(\.[A-Za-z_][A-Za-z0-9_-]*)*$"
# Fields maintained by OAP for every stored object.
RESERVED_FIELDS = frozenset({"id", "deleted", DELETION_OBSERVED_FIELD})

FieldPath = Annotated[str, Field(pattern=FIELD_PATH, max_length=240)]
SourcePath = Annotated[str, Field(pattern=SOURCE_PATH, max_length=240)]


class ObjectField(BaseModel):
    """A root field; ``source`` computes it from another path of the stored document."""

    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(pattern=FIELD_NAME, max_length=120)
    type: Literal["string", "number", "boolean", "datetime", "object", "array"]
    label: str | None = Field(default=None, min_length=1, max_length=120)
    source: SourcePath | None = None
    # Text equalities required for the source value; otherwise the field is null.
    when: dict[SourcePath, Annotated[str, Field(min_length=1, max_length=240)]] = Field(
        default_factory=dict, max_length=10,
    )

    @model_validator(mode="after")
    def conditions_need_a_source(self):
        if self.when and self.source is None:
            raise ValueError(f"Les conditions du champ {self.name} exigent une source.")
        return self


class ObjectRelation(BaseModel):
    """Objects of ``object_type`` whose ``field`` holds the identifier of the current object."""

    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(pattern=FIELD_NAME, max_length=64)
    object_type: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    field: FieldPath


class ObjectTypeDefinition(BaseModel):
    """Inventory requirements of one object type; OAP provides its API and screens."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    name: str = Field(min_length=1, max_length=120)
    fields: list[ObjectField] = Field(default_factory=list, max_length=200)
    filters: list[str] = Field(default_factory=list, max_length=20)
    created_field: str | None = None
    updated_field: str | None = None
    deleted_field: str | None = None
    required_fields: list[FieldPath] = Field(default_factory=list, max_length=20)
    relations: list[ObjectRelation] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def consistent_fields(self):
        types = {field.name: field.type for field in self.fields}
        if len(types) != len(self.fields):
            raise ValueError(f"Champs dupliqués dans le type d'objet {self.id}.")
        if RESERVED_FIELDS & types.keys():
            raise ValueError(f"Les champs id, deleted et {DELETION_OBSERVED_FIELD} sont gérés par OAP ({self.id}).")
        if any(types.get(name) != "string" for name in self.filters) or len(set(self.filters)) != len(self.filters):
            raise ValueError(f"Les filtres de {self.id} doivent être des champs texte déclarés, sans doublon.")
        for field in (self.created_field, self.updated_field, self.deleted_field):
            if field is not None and types.get(field) != "datetime":
                raise ValueError(f"Le champ de date {field} de {self.id} doit être un champ datetime déclaré.")
        names = [relation.name for relation in self.relations]
        if len(names) != len(set(names)):
            raise ValueError(f"Relations dupliquées dans le type d'objet {self.id}.")
        return self


class InstanceField(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    label: str = Field(min_length=1, max_length=120)
    type: Literal["text", "password", "number"]
    hint: str | None = Field(default=None, max_length=240)


class PackageSettingField(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    label: str = Field(min_length=1, max_length=120)
    type: Literal["integer"]
    minimum: int
    maximum: int
    default: int

    @model_validator(mode="after")
    def valid_range(self):
        if not self.minimum <= self.default <= self.maximum:
            raise ValueError("Valeur par défaut hors limites.")
        return self


class ManifestImport(ImportDefinition):
    """Import déclaré par un manifeste, avec l'état qu'il prend dans chaque nouvelle instance.

    ``excluded`` : l'import reste dans le manifeste mais n'est pas recopié dans la liste de l'instance.
    L'état n'est jamais sérialisé : ni dans la définition recopiée, ni dans l'empreinte du contrat de
    collecte, ni dans les réponses de l'API.
    """

    state: Literal["active", "suspended", "excluded"] = Field(default="active", exclude=True)


class IntegrationModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    manifest_version: Literal[1]
    id: str = Field(pattern=r"^[a-z][a-z0-9-]*$", max_length=64)
    version: str = Field(pattern=VERSION_PATTERN)
    name: str = Field(min_length=1, max_length=120)
    icon: str = Field(min_length=1, max_length=16)
    description: str = Field(min_length=1, max_length=240)
    default_imports: list[ManifestImport] = Field(default_factory=list, max_length=200)
    object_types: list[ObjectTypeDefinition] = Field(default_factory=list, max_length=50)
    # None = no instance administration. OAP provides the instance name.
    instance_fields: list[InstanceField] | None = Field(default=None, max_length=32)
    connection_test: Literal["before_save", "after_save"] = "before_save"
    instance_defaults: bool = False
    settings_fields: list[PackageSettingField] | None = Field(default=None, max_length=32)
    # Version of the Python contract implemented by the package code; absent for catalogue-only models.
    package_api: int | None = None
    supports_custom_imports: bool = False

    def model_post_init(self, __context: object) -> None:
        ImportConfiguration(revision=0, imports=self.default_imports)

    @model_validator(mode="after")
    def declared_object_types(self):
        if self.instance_defaults and self.instance_fields is None:
            raise ValueError("Les valeurs initiales exigent l'administration des instances.")
        if self.settings_fields is not None:
            names = [field.name for field in self.settings_fields]
            if (self.package_api is None or self.instance_fields is None or not names or len(names) != len(set(names))
                    or {"constructor", "prototype"} & set(names)):
                raise ValueError("Champs de configuration du package invalides.")
        if self.connection_test == "after_save" and self.instance_fields is None:
            raise ValueError("Le test après enregistrement exige l'administration des instances.")
        if self.instance_fields is not None:
            names = [field.name for field in self.instance_fields]
            if self.package_api is None or len(names) != len(set(names)) or (
                {"name", "account_key", "constructor", "prototype"} & set(names)
            ):
                raise ValueError("Champs d'instance invalides ou dupliqués dans le manifeste.")
        identifiers = [item.id for item in self.object_types]
        if self.supports_custom_imports and self.package_api is None:
            raise ValueError("Les imports personnalisés exigent un package exécutable.")
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("Types d'objets dupliqués dans le manifeste.")
        names = [item.name for item in self.default_imports]
        if len(names) != len(set(names)):
            raise ValueError("Noms d'imports dupliqués dans le manifeste : chaque import y est référencé par son nom.")
        unknown = {
            relation.object_type for item in self.object_types for relation in item.relations
        } - set(identifiers)
        if unknown:
            raise ValueError(f"Relations vers des types d'objets non déclarés : {', '.join(sorted(unknown))}")
        self.check_imports(self.default_imports)
        return self

    def object_type(self, identifier: str) -> ObjectTypeDefinition | None:
        return next((item for item in self.object_types if item.id == identifier), None)

    def check_imports(self, imports: Iterable[ImportDefinition]) -> None:
        """Validate declared and explicitly supported custom object types."""
        imports = list(imports)
        declared = {item.id for item in self.object_types}
        custom = [item.object_type for item in imports if item.custom_object_type]
        if custom and not self.supports_custom_imports:
            raise ValueError("Ce package ne prend pas en charge les imports personnalisés.")
        if (len(custom) != len(set(custom)) or set(custom) & declared
                or any(item.object_type in custom and not item.custom_object_type for item in imports)):
            raise ValueError("Un type personnalisé doit être distinct et utilisé par un seul import.")
        if any(set(item.update.dependents) & set(custom) for item in imports if item.update):
            raise ValueError("Les types personnalisés ne peuvent pas être des dépendances incrémentales.")
        unknown = {
            object_type for item in imports
            for object_type in [item.object_type, *(item.update.dependents if item.update else [])]
            if object_type
        } - declared - set(custom)
        if unknown:
            raise ValueError(
                f"Types d'objets non déclarés dans le manifeste {self.id} : {', '.join(sorted(unknown))}"
            )


class PackageRequirements(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    oap: str = Field(pattern=VERSION_PATTERN, max_length=32)
    capabilities: list[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$", max_length=120)]]

    def check(self, package_id: str) -> None:
        missing = sorted(set(self.capabilities) - OAP_CAPABILITIES)
        actual = settings.PROJECT_VERSION
        if tuple(map(int, actual.split("."))) < tuple(map(int, self.oap.split("."))) or missing:
            reason = f"Package {package_id} incompatible avec OAP {actual} : OAP {self.oap} minimum"
            if missing:
                reason += f" ; capacités manquantes : {', '.join(missing)}"
            raise RuntimeError(reason)


class YamlIntegrationModel(IntegrationModel):
    # The catalogue API keeps its original envelope even for native YAML sources.
    manifest_version: Literal[1] = 1
    schema_version: Literal[1]
    requires: PackageRequirements


class ManifestLoader(yaml.SafeLoader):
    def compose_mapping_node(self, anchor: str | None) -> yaml.MappingNode:
        # Check explicit keys before YAML merges expand inherited defaults.
        node = super().compose_mapping_node(anchor)
        seen = set()
        for key, _ in node.value:
            if key.tag not in ("tag:yaml.org,2002:str", "tag:yaml.org,2002:merge"):
                raise ValueError(f"Clé non textuelle ligne {key.start_mark.line + 1}")
            if key.value in seen:
                raise ValueError(f"Clé dupliquée ligne {key.start_mark.line + 1} : {key.value}")
            seen.add(key.value)
        return node


def load_manifest(package: Path) -> IntegrationModel:
    """Read one package before importing any of its Python modules."""
    native = package / "manifest.yaml"
    legacy = package / "manifest.json"
    path = native if native.is_file() else legacy
    try:
        if path == native:
            if legacy.exists():
                raise ValueError("Un seul manifeste attendu : manifest.yaml ou manifest.json.")
            data = yaml.load(path.read_text(encoding="utf-8"), Loader=ManifestLoader)
            if not isinstance(data, dict) or "manifest_version" in data:
                raise ValueError("Le manifeste YAML attend un objet avec schema_version.")
            if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
                raise ValueError(f"schema_version non prise en charge par OAP {settings.PROJECT_VERSION} : 1 attendue.")
            model = YamlIntegrationModel.model_validate(data, strict=True)
        else:
            model = IntegrationModel.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as error:
        issue = error.errors(include_input=False, include_url=False)[0]
        field = ".".join(map(str, issue["loc"]))
        raise RuntimeError(f"Manifeste d'intégration invalide : {path} ({field} : {issue['msg']})") from error
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise RuntimeError(f"Manifeste d'intégration invalide : {path} ({error})") from error

    if model.package_api is not None and model.package_api not in SUPPORTED_PACKAGE_APIS:
        raise RuntimeError(
            f"Version d'API {model.package_api} du package {model.id} non prise en charge par OAP {settings.PROJECT_VERSION}."
        )
    if isinstance(model, YamlIntegrationModel):
        if model.package_api != 2:
            raise RuntimeError(f"Le manifeste YAML de {model.id} exige package_api: 2.")
        model.requires.check(model.id)
    elif model.package_api == 2:
        raise RuntimeError(f"Le package {model.id} en API 2 exige manifest.yaml avec schema_version et requires.")
    return model


def _read_manifests(directory: Path) -> list[tuple[Path, IntegrationModel]]:
    if not directory.is_dir():
        raise RuntimeError(f"Répertoire du catalogue d'intégrations introuvable : {directory}")

    manifests = []
    seen = set()
    for package in sorted(
        path for path in directory.iterdir() if path.is_dir() and path.name != "__pycache__"
    ):
        model = load_manifest(package)
        if model.id in seen:
            raise RuntimeError(f"Identifiant de modèle d'intégration dupliqué : {model.id}")
        seen.add(model.id)
        manifests.append((package, model))
    return manifests


@lru_cache(maxsize=1)
def _runtime_manifests() -> tuple[tuple[Path, IntegrationModel], ...]:
    manifests = _read_manifests(PACKAGE_DIRECTORY)
    external = os.environ.get("OAP_INTEGRATIONS_PATH")
    if external:
        manifests.extend(_read_manifests(Path(external).resolve()))
    identifiers = [model.id for _, model in manifests]
    if len(identifiers) != len(set(identifiers)):
        raise RuntimeError("Identifiant de modèle d'intégration dupliqué entre les répertoires.")
    return tuple(manifests)


def load_manifests(directory: Path | None = None) -> list[tuple[Path, IntegrationModel]]:
    return list(_runtime_manifests()) if directory is None else _read_manifests(directory)


def load_integration_models(directory: Path | None = None) -> list[IntegrationModel]:
    return [model for _, model in load_manifests(directory)]
