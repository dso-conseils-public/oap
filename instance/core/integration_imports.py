"""Configuration of imports shared by instances of an integration model."""

import re
from collections.abc import Iterable
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


FIELD_NAME = r"^[A-Za-z_][A-Za-z0-9_]*$"
FIELD_PATH = r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*"
Pagination = Literal["none", "page_size", "top_skip", "start_index"]


def relative_path(value: str) -> str:
    parsed = urlsplit(value)
    if (not value.startswith("/") or value.startswith("//") or parsed.scheme or parsed.netloc
            or parsed.fragment or "\\" in value or any(ord(char) < 32 for char in value)):
        raise ValueError("L'endpoint doit être un chemin relatif commençant par /, sans fragment.")
    return value


def validate_template(value: str, placeholder: str | None = None) -> None:
    remaining = value.replace(placeholder, "") if placeholder else value
    if "{" in remaining or "}" in remaining or (placeholder and placeholder not in value):
        raise ValueError(f"Paramètre de chemin attendu : {placeholder or 'aucun'}.")


def validate_parent_template(value: str) -> None:
    names = re.findall(r"\{([^{}]*)\}", value)
    remaining = re.sub(r"\{[^{}]*\}", "", value)
    if "{" in remaining or "}" in remaining or not names or any(
        name != "parent_id" and not re.fullmatch(r"parent\." + FIELD_PATH, name) for name in names
    ):
        raise ValueError("Paramètres de chemin attendus : {parent_id} ou {parent.champ}.")


class ImportVariant(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    query: dict[str, str] = Field(default_factory=dict)
    deleted: bool | None = None


class ImportSource(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    path: str = Field(min_length=1, max_length=2048)
    items_path: str = Field(default="", max_length=240)
    id_field: str = Field(default="", max_length=240)
    pagination: Pagination = "none"
    count_parameter: bool = True
    require_total: bool = False
    verify_first_page: bool = False
    variants: list[ImportVariant] = Field(default_factory=list, max_length=20)
    pre_process: list[str] = Field(default_factory=list, max_length=20)

    _relative_path = field_validator("path")(relative_path)

    @model_validator(mode="after")
    def unique_variants(self):
        names = [variant.name for variant in self.variants]
        if len(names) != len(set(names)):
            raise ValueError("Les noms de variantes doivent être uniques.")
        return self


class ImportDetail(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    path: str = Field(min_length=1, max_length=2048)
    id_field: str = Field(default="id", min_length=1, max_length=240)
    # Media type requested for the detail when the source default is not the JSON description.
    accept: str | None = Field(
        default=None, max_length=120, pattern=r"^[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+$",
    )

    _relative_path = field_validator("path")(relative_path)

    @model_validator(mode="after")
    def detail_path(self):
        validate_template(self.path, "{id}")
        return self


class ImportParent(ImportSource):
    id_field: str = Field(default="id", min_length=1, max_length=240)
    # Child field holding the parent identity; empty when the child does not reference its parent.
    field: str = Field(default="", max_length=240)
    # Only the parents whose fields hold these values are walked.
    where: dict[str, str] = Field(default_factory=dict, max_length=10)
    detail: ImportDetail | None = None
    # Child field receiving the parent identity, for children that do not carry it.
    link_field: str = Field(default="", max_length=120, pattern=r"^([A-Za-z_][A-Za-z0-9_]*)?$")
    # The child path returns one document per parent instead of a list.
    child_document: bool = False
    # A parent without child document (404 or missing path value) is counted instead of failing.
    skip_missing_child: bool = False

    @model_validator(mode="after")
    def unparameterized_path(self):
        validate_template(self.path)
        if any(not re.fullmatch(FIELD_PATH, key) or not value for key, value in self.where.items()):
            raise ValueError("Les filtres des parents exigent un chemin de champ et une valeur.")
        if self.skip_missing_child and not self.child_document:
            raise ValueError("Seul un document enfant unique peut être absent.")
        return self


class UpdateDateField(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_field: str = Field(min_length=1, max_length=120, pattern=FIELD_NAME)
    query_parameter: str = Field(min_length=1, max_length=120, pattern=FIELD_NAME)


class TimeWindowUpdate(BaseModel):
    """Source-side intervals, enabled only with an explicit qualification."""

    model_config = ConfigDict(extra="forbid")

    strategy: Literal["time_windows"]
    qualification: Literal["mock_only", "source_verified"]
    created: UpdateDateField
    modified: UpdateDateField
    max_window_seconds: int = Field(ge=1, le=86400)
    overlap_seconds: int = Field(default=3600, ge=1, le=86400)
    settle_seconds: int = Field(ge=0, le=86400)
    max_gap_seconds: int = Field(ge=1)
    max_requests: int = Field(ge=1, le=100000)
    max_run_seconds: int = Field(ge=1, le=3600)
    max_objects: int = Field(ge=1, le=1000000)
    dependents: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def valid_windows(self):
        if self.created.query_parameter == self.modified.query_parameter:
            raise ValueError("Creation and modification require separate query parameters")
        if self.max_gap_seconds < self.max_window_seconds + self.overlap_seconds:
            raise ValueError("The permitted source gap must cover a window and its overlap")
        if len(set(self.dependents)) != len(self.dependents) or any(
            not value.strip() for value in self.dependents
        ):
            raise ValueError("Dependent object types must be distinct and non-empty")
        return self


class OrderedDateUpdate(BaseModel):
    """Incremental list read ordered newest-first until its saved overlap."""

    model_config = ConfigDict(extra="forbid")

    strategy: Literal["ordered"]
    qualification: Literal["mock_only", "source_verified"]
    date: UpdateDateField
    max_window_seconds: int = Field(ge=1, le=86400)
    overlap_seconds: int = Field(default=3600, ge=1, le=86400)
    settle_seconds: int = Field(ge=0, le=86400)
    max_gap_seconds: int = Field(ge=1)
    max_requests: int = Field(ge=1, le=100000)
    max_run_seconds: int = Field(ge=1, le=3600)
    max_objects: int = Field(ge=1, le=1000000)
    dependents: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def valid_ordered_window(self):
        if self.date.query_parameter != "sort":
            raise ValueError("Ordered date updates require the sort query parameter")
        if self.max_gap_seconds < self.max_window_seconds + self.overlap_seconds:
            raise ValueError("The permitted source gap must cover a window and its overlap")
        if len(set(self.dependents)) != len(self.dependents) or any(
            not value.strip() for value in self.dependents
        ):
            raise ValueError("Dependent object types must be distinct and non-empty")
        return self


UpdatePolicy = TimeWindowUpdate | OrderedDateUpdate


class ImportDefinition(ImportSource):
    name: str = Field(min_length=1, max_length=120)
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    schedule: str = Field(min_length=1, max_length=120)
    object_type: str = Field(default="", max_length=120)
    custom_object_type: bool = False
    # Root field holding the source modification date; without it the last received version wins.
    version_field: str = Field(default="", max_length=120, pattern=r"^([A-Za-z_][A-Za-z0-9_]*)?$")
    post_process: list[str] = Field(default_factory=list, max_length=20)
    detail: ImportDetail | None = None
    parent: ImportParent | None = None
    update: UpdatePolicy | None = None
    parent_delta: bool = False

    @field_validator("schedule")
    @classmethod
    def valid_schedule(cls, value: str) -> str:
        try:
            CronTrigger.from_crontab(value, timezone="UTC")
        except ValueError as error:
            raise ValueError("La fréquence doit être une expression cron valide à cinq champs.") from error
        return value

    @model_validator(mode="after")
    def import_path(self):
        if self.parent:
            validate_parent_template(self.path)
        else:
            validate_template(self.path)
        if self.parent and self.parent.child_document and (
            self.pagination != "none" or self.items_path or self.variants
            or self.require_total or self.verify_first_page
        ):
            raise ValueError("A child document is read alone, without list options")
        if self.custom_object_type:
            if (self.method != "GET" or not self.id_field
                    or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", self.object_type)):
                raise ValueError("A custom object type requires a GET, an identity and a valid type identifier")
            if (self.version_field or self.update or self.pre_process or self.post_process or self.detail
                    or self.parent_delta or (self.parent and (self.parent.pre_process or self.parent.link_field))
                    or any(variant.deleted is not None for variant in self.variants)):
                raise ValueError("Custom object types require full collection without transformations or deletion policies")
        if self.parent_delta and (
            self.method != "GET" or self.parent is None or not self.object_type or not self.id_field
        ):
            raise ValueError("Parent deltas require a GET inventory with a configured parent")
        if self.parent_delta and (self.parent.where or self.parent.detail or "{parent." in self.path):
            raise ValueError("Parent deltas only provide the parent identity")
        if self.parent_delta and self.update is not None:
            raise ValueError("Parent deltas and source-date deltas are separate strategies")
        if self.update:
            if self.method != "GET" or self.parent or not self.object_type or not self.id_field:
                raise ValueError("Incremental updates require a direct GET object collection")
            if self.pagination != "page_size":
                raise ValueError("Only page/size is available for incremental list updates")
            if isinstance(self.update, TimeWindowUpdate):
                if self.version_field != self.update.modified.source_field:
                    raise ValueError("The version field must match the source modification date")
                reserved = {self.update.created.query_parameter, self.update.modified.query_parameter}
                if reserved & {"page", "size"}:
                    raise ValueError("Update date parameters cannot replace pagination parameters")
            else:
                if self.version_field != self.update.date.source_field:
                    raise ValueError("The version field must match the ordered source date")
                if self.update.date.source_field not in {"createdAt", "updatedAt", "lastUpdatedAt"}:
                    raise ValueError("Ordered updates require a supported root date field")
                if self.update.date.query_parameter in {"page", "size"}:
                    raise ValueError("The sort parameter cannot replace pagination parameters")
            supplied = {key for key, _ in parse_qsl(urlsplit(self.path).query)}
            supplied.update(key for variant in self.variants for key in variant.query)
            reserved = (
                {self.update.created.query_parameter, self.update.modified.query_parameter}
                if isinstance(self.update, TimeWindowUpdate)
                else {self.update.date.query_parameter}
            )
            if reserved & supplied:
                raise ValueError("Update date parameters cannot also be supplied in the source query")
        return self


MAX_IMPORTS = 200


def check_unique_operations(imports: Iterable[ImportDefinition]) -> None:
    """La clé de collecte d'un import est sa méthode et son chemin complet : deux imports ne la partagent pas."""
    operations = [(item.method, item.path) for item in imports]
    if len(operations) != len(set(operations)):
        raise ValueError("Une méthode et un endpoint ne peuvent être configurés qu'une seule fois.")


class ImportConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=0)
    imports: list[ImportDefinition] = Field(max_length=MAX_IMPORTS)

    @model_validator(mode="after")
    def unique_operations(self):
        check_unique_operations(self.imports)
        return self
