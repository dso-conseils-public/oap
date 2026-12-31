"""Generic read access to the objects declared by integration manifests.

Each integration stores all its object types in ``public.<id>_objects``; the
manifest declares their fields, filters and relations.
"""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from fastapi import HTTPException

from instance.core.integration_catalog import IntegrationModel, ObjectTypeDefinition
from instance.src.db.integration_objects import DELETION_OBSERVED_FIELD
from instance.src.db.models import Base
from instance.src.externalservices.postgres import db_request_table


JSON_REFERENCE = "__oap_json_reference__"
INSTANCE_FIELD = "instance_id"
DateKind = Literal["created", "updated", "deleted"]
SQL_TYPES = {
    "string": "text", "number": "numeric", "boolean": "boolean",
    "datetime": "timestamptz", "object": "jsonb", "array": "jsonb",
}
LIKE_PATTERNS = {"contains": "%{}%", "startsWith": "{}%", "endsWith": "%{}"}
OPERATIONS = {*LIKE_PATTERNS, "equals"}


@dataclass(frozen=True)
class InventoryTarget:
    integration: str
    table: str
    definition: ObjectTypeDefinition


def object_table(model: IntegrationModel) -> str:
    table = model.id.replace("-", "_") + "_objects"
    if table not in Base.metadata.tables:
        raise RuntimeError(f"L'intégration {model.id} déclare des objets sans table {table}.")
    return table


def _path(field: str) -> str:
    return "{" + ",".join(field.split(".")) + "}"


def _rows(result, detail: str) -> list[dict]:
    if not isinstance(result, list):
        raise HTTPException(status_code=500, detail=detail)
    return result


def _source(target: InventoryTarget) -> tuple[str, dict[str, object]]:
    """Return the ``inventory`` CTE of one object type, with its computed fields, and its parameters."""
    params: dict[str, object] = {"object_type": target.definition.id}
    data = "data"
    for index, field in enumerate(item for item in target.definition.fields if item.source):
        prefix = f"computed_{index}"
        params[f"{prefix}_name"] = field.name
        params[f"{prefix}_source"] = _path(field.source)
        value = f"data #> CAST(:{prefix}_source AS text[])"
        conditions = []
        for position, (path, expected) in enumerate(field.when.items()):
            params[f"{prefix}_path_{position}"] = _path(path)
            params[f"{prefix}_value_{position}"] = expected
            conditions.append(
                f"data #>> CAST(:{prefix}_path_{position} AS text[]) = :{prefix}_value_{position}"
            )
        if conditions:
            value = f"CASE WHEN {' AND '.join(conditions)} THEN {value} END"
        data += f" || jsonb_build_object(CAST(:{prefix}_name AS text), {value})"
    sql = (
        "WITH inventory AS (SELECT object_id AS id, instance_id, "
        f"{data} || jsonb_build_object('id', object_id, '{INSTANCE_FIELD}', instance_id) AS data "
        f"FROM public.{target.table} "
        "WHERE object_type = :object_type) "
    )
    return sql, params


def _scope(target: InventoryTarget) -> dict[str, str]:
    return {"object_type": target.definition.id}


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class Inventory:
    def __init__(self, models: Iterable[IntegrationModel]):
        self._targets = {}
        for model in models:
            if not model.object_types:
                continue
            table = object_table(model)
            for definition in model.object_types:
                self._targets[(model.id, definition.id)] = InventoryTarget(model.id, table, definition)

    def target(self, integration: str, object_type: str) -> InventoryTarget:
        target = self._targets.get((integration, object_type))
        if target is None:
            raise HTTPException(status_code=404, detail="Unknown object type")
        return target

    def columns(self, target: InventoryTarget) -> list[dict[str, str]]:
        rows = _rows(db_request_table(
            req=f"""
                SELECT field.key AS column_name,
                       CASE WHEN bool_or(jsonb_typeof(field.value) IN ('object', 'array')) THEN 'jsonb'
                            WHEN bool_and(jsonb_typeof(field.value) IN ('number', 'null'))
                                 AND bool_or(jsonb_typeof(field.value) = 'number') THEN 'numeric'
                            WHEN bool_and(jsonb_typeof(field.value) IN ('boolean', 'null'))
                                 AND bool_or(jsonb_typeof(field.value) = 'boolean') THEN 'boolean'
                            ELSE 'text' END AS data_type
                FROM public.{target.table} AS obj
                CROSS JOIN LATERAL jsonb_each(obj.data) AS field
                WHERE obj.object_type = :object_type
                  AND field.key <> '{INSTANCE_FIELD}'
                GROUP BY field.key
            """,
            params=_scope(target),
        ), "Unable to discover inventory fields")
        types = {row["column_name"]: row["data_type"] for row in rows}
        types.update({"id": "text", "deleted": "boolean", DELETION_OBSERVED_FIELD: "timestamptz"})
        types.update({field.name: SQL_TYPES[field.type] for field in target.definition.fields})
        names = sorted(types, key=lambda name: (
            {"id": 0, "name": 1, DELETION_OBSERVED_FIELD: 3}.get(name, 2), name.casefold(), name,
        ))
        return [{"column_name": name, "data_type": types[name]} for name in names]

    def filter_options(self, target: InventoryTarget) -> dict:
        source, scope = _source(target)
        instances = _rows(db_request_table(
            req="SELECT id, name FROM public.integrations "
                "WHERE integration_type = :integration ORDER BY name, id",
            params={"integration": target.integration},
        ), "Unable to load filter options")
        last_runs = _rows(db_request_table(
            req="SELECT instance_id, max(finished_at) AS last_collection FROM public.collection_runs "
                "WHERE integration_type = :integration AND status = 'SUCCESS' AND finished_at IS NOT NULL "
                "GROUP BY instance_id",
            params={"integration": target.integration},
        ), "Unable to load collection freshness")
        last_by_instance = {row["instance_id"]: row["last_collection"] for row in last_runs}
        for instance in instances:
            last = last_by_instance.get(instance["id"])
            instance["last_collection"] = last.isoformat() if hasattr(last, "isoformat") else last
        values = {}
        for field in target.definition.filters:
            rows = _rows(db_request_table(
                req=f"{source}SELECT DISTINCT data->>:field AS value FROM inventory "
                    "WHERE data->>:field IS NOT NULL ORDER BY value",
                params={**scope, "field": field},
            ), "Unable to load filter options")
            values[field] = [row["value"] for row in rows]
        return {"instances": instances, "values": values}

    def objects(
        self, target: InventoryTarget, *, page: int, page_size: int, filters: str = "",
        order_by: str = "", instance: str | None = None, deleted: bool | None = None,
        created_from: date | None = None, created_to: date | None = None,
        date_kind: DateKind | None = None,
        date_from: datetime | None = None, date_to: datetime | None = None,
        full_documents: bool = False,
    ) -> dict:
        types = {column["column_name"]: column["data_type"] for column in self.columns(target)}
        try:
            requested = json.loads(filters) if filters else []
            order = json.loads(order_by) if order_by else {}
        except json.JSONDecodeError as error:
            raise HTTPException(status_code=400, detail="Invalid filter or sort") from error
        if not isinstance(requested, list) or not isinstance(order, dict):
            raise HTTPException(status_code=400, detail="Invalid filter or sort")

        clauses = ["1=1"]
        source, params = _source(target)
        for index, field in enumerate(target.definition.required_fields):
            clauses.append(f"data #> CAST(:required_{index} AS text[]) IS NOT NULL")
            params[f"required_{index}"] = _path(field)
        def column_clause(item: dict, index: int) -> str:
            if not isinstance(item.get("filter"), str):
                raise HTTPException(status_code=400, detail="Invalid column filter")
            field, operation = item.get("field"), item.get("type")
            if not isinstance(field, str) or types.get(field, "jsonb") == "jsonb":
                raise HTTPException(status_code=400, detail="Invalid filter column")
            if operation not in OPERATIONS:
                raise HTTPException(status_code=400, detail="Invalid filter operation")
            params[f"field_{index}"] = field
            if operation == "equals":
                params[f"value_{index}"] = item["filter"]
                return f"data->>:field_{index} = :value_{index}"
            params[f"value_{index}"] = LIKE_PATTERNS[operation].format(_escape_like(item["filter"]))
            return f"data->>:field_{index} LIKE :value_{index} ESCAPE E'\\\\'"

        for index, item in enumerate(requested):
            if not isinstance(item, dict):
                raise HTTPException(status_code=400, detail="Invalid column filter")
            or_items = item.get("or")
            if or_items is not None:
                # Groupe OU (recherche multi-tags) : au moins un champ correspond.
                if not isinstance(or_items, list) or not or_items or not all(isinstance(sub, dict) for sub in or_items):
                    raise HTTPException(status_code=400, detail="Invalid filter group")
                group = [column_clause(sub, f"{index}_{sub_index}") for sub_index, sub in enumerate(or_items)]
                clauses.append("(" + " OR ".join(group) + ")")
            else:
                clauses.append(column_clause(item, index))
        if instance:
            clauses.append("instance_id = :instance")
            params["instance"] = instance
        if date_kind is not None or date_from is not None or date_to is not None:
            if created_from is not None or created_to is not None:
                raise HTTPException(status_code=400, detail="Cannot combine legacy and timestamp date filters")
            if date_kind not in ("created", "updated", "deleted"):
                raise HTTPException(status_code=400, detail="A date kind is required")
            if any(value is not None and value.utcoffset() is None for value in (date_from, date_to)):
                raise HTTPException(status_code=400, detail="Date bounds must include a timezone")
            if date_from is not None and date_to is not None and date_from > date_to:
                raise HTTPException(status_code=400, detail="Invalid date range")
            field = getattr(target.definition, f"{date_kind}_field")
            if date_kind != "deleted" and field is None:
                raise HTTPException(status_code=400, detail="No date of this kind for this object type")
            expression = "(data->>:date_field)::timestamptz"
            if field is not None:
                params["date_field"] = field
            if date_kind == "deleted":
                if deleted is False:
                    raise HTTPException(status_code=400, detail="Deletion dates require deleted objects")
                deleted = True
                observed = f"(data->>'{DELETION_OBSERVED_FIELD}')::timestamptz"
                expression = observed if field is None else f"COALESCE({expression}, {observed})"
            if date_from is not None:
                clauses.append(f"{expression} >= CAST(:date_from AS timestamptz)")
                params["date_from"] = date_from
            if date_to is not None:
                clauses.append(f"{expression} <= CAST(:date_to AS timestamptz)")
                params["date_to"] = date_to
        if deleted is not None:
            clauses.append("(data->>'deleted')::boolean = :deleted")
            params["deleted"] = deleted
        if created_from or created_to:
            if not target.definition.created_field:
                raise HTTPException(status_code=400, detail="No creation date for this object type")
            if created_from and created_to and created_from > created_to:
                raise HTTPException(status_code=400, detail="Invalid creation date range")
            params["created_field"] = target.definition.created_field
        if created_from:
            clauses.append("(data->>:created_field)::timestamptz >= CAST(:created_from AS date)")
            params["created_from"] = created_from
        if created_to:
            clauses.append(
                "(data->>:created_field)::timestamptz < CAST(:created_to AS date) + INTERVAL '1 day'"
            )
            params["created_to"] = created_to

        where = " AND ".join(clauses)
        sql = f"{source}SELECT data FROM inventory WHERE {where}"
        if order:
            field, direction = order.get("column"), order.get("dir")
            if (not isinstance(field, str) or types.get(field, "jsonb") == "jsonb"
                    or direction not in ("asc", "desc")):
                raise HTTPException(status_code=400, detail="Invalid sort")
            expression = "id"
            if field != "id":
                params["sort_field"] = field
                expression = "data->>:sort_field"
                if types[field] in ("numeric", "boolean", "timestamptz"):
                    expression = f"({expression})::{types[field]}"
            sql += f" ORDER BY {expression} {direction}" + (", id ASC" if field != "id" else "")
        else:
            sql += " ORDER BY id ASC"
        sql += ", instance_id ASC"
        if page_size != -1:
            params.update(page_size=page_size, offset=(page - 1) * page_size)
            sql += " LIMIT :page_size OFFSET :offset"
        rows = _rows(db_request_table(req=sql, params=params), "Unable to load inventory")
        total = _rows(db_request_table(
            req=f"{source}SELECT count(*) AS count FROM inventory WHERE {where}", params=params,
        ), "Unable to load inventory")
        if len(total) != 1 or not isinstance(total[0].get("count"), int):
            raise HTTPException(status_code=500, detail="Unable to count inventory")

        result = []
        for row in rows:
            document = row.get("data")
            if not isinstance(document, dict) or not isinstance(document.get("id"), str):
                raise HTTPException(status_code=500, detail="Invalid inventory object")
            result.append(document if full_documents else _with_references(document))
        return {"data": result, "total": total[0]["count"]}

    def document(self, target: InventoryTarget, identity: str, instance: str | None = None) -> dict:
        source, params = _source(target)
        params["identity"] = identity
        condition = "id = :identity"
        if instance:
            condition += " AND instance_id = :instance"
            params["instance"] = instance
        else:
            instances = _rows(db_request_table(
                req="SELECT id, name FROM public.integrations WHERE integration_type = :integration ORDER BY name, id",
                params={"integration": target.integration},
            ), "Unable to load instances")
            if len(instances) > 1:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": "Plusieurs instances contiennent potentiellement cet identifiant : précisez ?instance=.",
                        "instances": instances,
                    },
                )
        rows = _rows(db_request_table(
            req=f"{source}SELECT data FROM inventory WHERE {condition}", params=params,
        ), "Unable to load inventory document")
        if not rows:
            raise HTTPException(status_code=404, detail="Object not found")
        if len(rows) > 1:
            raise HTTPException(status_code=409, detail="Integration identifier required for this object")
        if not isinstance(rows[0].get("data"), dict):
            raise HTTPException(status_code=500, detail="Invalid inventory document")
        return rows[0]["data"]

    def related(self, target: InventoryTarget, identity: str, instance: str | None = None) -> dict:
        document = self.document(target, identity, instance)
        relations = {}
        for relation in target.definition.relations:
            source, params = _source(self.target(target.integration, relation.object_type))
            rows = _rows(db_request_table(
                req=f"{source}SELECT data FROM inventory WHERE instance_id = :instance "
                    "AND data #>> CAST(:path AS text[]) = :identity ORDER BY id",
                params={
                    **params, "instance": document[INSTANCE_FIELD],
                    "path": _path(relation.field), "identity": identity,
                },
            ), "Unable to load related objects")
            if not all(isinstance(row.get("data"), dict) for row in rows):
                raise HTTPException(status_code=500, detail="Invalid related object")
            relations[relation.name] = [row["data"] for row in rows]
        return {"data": document, "relations": relations}


def _with_references(document: dict) -> dict:
    """Replace nested values by a reference label; the full document is loaded on demand."""
    item = {}
    for field, value in document.items():
        if isinstance(value, (dict, list)):
            nested = value.get("id") if isinstance(value, dict) else None
            usable = isinstance(nested, (str, int)) and not isinstance(nested, bool) and str(nested)
            item[field] = {JSON_REFERENCE: str(nested) if usable else document["id"]}
        else:
            item[field] = value
    return item
