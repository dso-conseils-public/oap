"""Extract selectable operations from an OpenAPI document without fetching references."""

import yaml
from pydantic import BaseModel


class OpenApiOperation(BaseModel):
    name: str
    method: str
    path: str


def _resolve_reference(document: dict, item: dict) -> dict:
    seen = set()
    while "$ref" in item:
        ref = item["$ref"]
        if set(item) - {"$ref", "summary", "description"}:
            raise ValueError("Référence OpenAPI avec propriétés supplémentaires non prise en charge.")
        if not isinstance(ref, str) or not ref.startswith("#/") or ref in seen:
            raise ValueError("Référence OpenAPI externe, invalide ou cyclique non prise en charge.")
        seen.add(ref)
        node = document
        for token in ref[2:].split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            if not isinstance(node, dict) or token not in node:
                raise ValueError("Référence OpenAPI locale introuvable.")
            node = node[token]
        if not isinstance(node, dict):
            raise ValueError("Référence OpenAPI locale invalide.")
        item = node
    return item


def _supported_parameters(document: dict, path_item: dict, operation: dict) -> bool:
    parameters = {}
    for source in (path_item, operation):
        definitions = source.get("parameters", [])
        if not isinstance(definitions, list):
            raise ValueError("Liste de paramètres OpenAPI invalide.")
        for definition in definitions:
            if not isinstance(definition, dict):
                raise ValueError("Paramètre OpenAPI invalide.")
            definition = _resolve_reference(document, definition)
            name, location = definition.get("name"), definition.get("in")
            required = definition.get("required", False)
            if not isinstance(name, str) or not name or location not in ("path", "query", "header", "cookie", "body", "formData"):
                raise ValueError("Paramètre OpenAPI invalide.")
            if not isinstance(required, bool):
                raise ValueError("Attribut required OpenAPI invalide.")
            parameters[(name, location)] = required
    return all(
        location not in ("path", "body", "formData") and not required
        for (_, location), required in parameters.items()
    )


def extract_operations(content: bytes) -> list[OpenApiOperation]:
    try:
        document = yaml.safe_load(content.decode("utf-8-sig"))
    except (UnicodeError, yaml.YAMLError) as error:
        raise ValueError("Fichier OpenAPI JSON ou YAML invalide.") from error
    if not isinstance(document, dict):
        raise ValueError("Le fichier OpenAPI doit contenir un objet.")
    version = document.get("openapi")
    if not ((isinstance(version, str) and version.startswith("3.")) or document.get("swagger") == "2.0"):
        raise ValueError("Version OpenAPI non prise en charge : utiliser OpenAPI 3 ou Swagger 2.")
    paths = document.get("paths")
    if not isinstance(paths, dict):
        raise ValueError("Le fichier OpenAPI ne contient pas de section paths valide.")
    operations = []
    for path, path_item in paths.items():
        if not isinstance(path, str) or not isinstance(path_item, dict):
            raise ValueError("Chemin OpenAPI invalide.")
        if not path.startswith("/") or path.startswith("//") or "?" in path or "#" in path:
            raise ValueError("Chemin OpenAPI invalide : seuls les chemins relatifs sont acceptés.")
        if "{" in path or "}" in path:
            continue
        path_item = _resolve_reference(document, path_item)
        if "get" not in path_item:
            continue
        operation = path_item["get"]
        if not isinstance(operation, dict):
            raise ValueError("Opération OpenAPI invalide.")
        if "requestBody" in operation or not _supported_parameters(document, path_item, operation):
            continue
        name = operation.get("summary") or operation.get("operationId") or f"GET {path}"
        if not isinstance(name, str):
            raise ValueError("Nom d'opération OpenAPI invalide.")
        if len(path) > 2048:
            raise ValueError("Chemin OpenAPI trop long.")
        operations.append(OpenApiOperation(name=name.strip()[:120] or f"GET {path}"[:120],
                                           method="GET", path=path))
        if len(operations) > 5000:
            raise ValueError("Le fichier OpenAPI contient trop d'opérations.")
    return operations
