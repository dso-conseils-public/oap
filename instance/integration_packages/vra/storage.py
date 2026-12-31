import re
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone

from sqlalchemy import and_, case, false, or_, true, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from instance.core.integration_imports import FIELD_NAME
from instance.integration_packages.vra.documents import VraDocument, utc_timestamp
from instance.integration_packages.vra.models import VraObjectDB
from instance.src.db.integration_objects import DELETION_OBSERVED_FIELD, deleted_document

_UPSERT_BATCH_SIZE = 500
_IDENTITY_COLUMNS = ("instance_id", "object_type", "object_id")


def upsert_vra_custom_objects(
    session: Session, *, instance_id: str, object_type: str,
    objects: Iterable[tuple[str, Mapping[str, object]]],
) -> int:
    """Store custom response documents unchanged; the caller owns the transaction."""
    if (not isinstance(instance_id, str) or not instance_id.strip()
            or not isinstance(object_type, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", object_type)):
        raise ValueError("A custom import requires a valid integration and object type")
    rows = []
    seen = set()
    for object_id, document in objects:
        if not isinstance(object_id, str) or not object_id.strip() or object_id in seen:
            raise ValueError("Each custom object must have a distinct non-empty identity")
        if not isinstance(document, Mapping) or not all(isinstance(key, str) for key in document):
            raise ValueError("Each imported document must be a string-keyed object")
        seen.add(object_id)
        rows.append({"instance_id": instance_id, "object_type": object_type,
                     "object_id": object_id, "data": dict(document)})
    if not rows:
        return 0
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        insert = postgresql_insert
    elif dialect == "sqlite":
        insert = sqlite_insert
    else:
        raise RuntimeError(f"Unsupported database dialect for object storage: {dialect}")
    count = 0
    for offset in range(0, len(rows), _UPSERT_BATCH_SIZE):
        statement = insert(VraObjectDB).values(rows[offset:offset + _UPSERT_BATCH_SIZE])
        result = session.execute(statement.on_conflict_do_update(
            index_elements=[getattr(VraObjectDB, column) for column in _IDENTITY_COLUMNS],
            set_={"data": statement.excluded.data},
        ))
        count += result.rowcount
    return count


def upsert_vra_objects(
    session: Session,
    *,
    instance_id: str,
    object_type: str,
    objects: Iterable[tuple[str, Mapping[str, object]]],
    deleted: bool | None = None,
    version_field: str | None = None,
) -> int:
    """Store normalized vRA documents without committing.

    ``version_field`` names the root date declared by the import: an older version is
    ignored and only a strictly newer one restores a deleted deployment. Without it,
    the last received version wins and deleted deployments are not restored.
    """
    if deleted is not None and not isinstance(deleted, bool):
        raise ValueError("deleted must be a boolean")
    if version_field is not None and (
        not isinstance(version_field, str) or not re.fullmatch(FIELD_NAME, version_field)
    ):
        raise ValueError("version_field must be a root field name")
    scope = {
        "instance_id": instance_id,
        "object_type": object_type,
    }
    for field, value in scope.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty string")

    rows = []
    observed_at = utc_timestamp(datetime.now(timezone.utc).isoformat())
    seen_object_ids = set()
    for object_id, document in objects:
        if not isinstance(object_id, str) or not object_id.strip():
            raise ValueError("object_id must be a non-empty string")
        if object_id in seen_object_ids:
            raise ValueError("An import batch cannot contain duplicate external IDs")
        if not isinstance(document, Mapping) or not all(isinstance(key, str) for key in document):
            raise ValueError("Each imported document must be a string-keyed object")
        source_deleted = document.get("deleted")
        if source_deleted is not None and not isinstance(source_deleted, bool):
            raise ValueError("The document deleted field must be a boolean")
        if deleted is not None and source_deleted is not None and deleted != source_deleted:
            raise ValueError("The document deleted field conflicts with the import")
        normalized = VraDocument.model_validate(document).model_dump(mode="json", exclude_unset=True)
        normalized["deleted"] = deleted if deleted is not None else source_deleted is True
        normalized.pop(DELETION_OBSERVED_FIELD, None)
        if normalized["deleted"]:
            normalized[DELETION_OBSERVED_FIELD] = observed_at
        if version_field and normalized.get(version_field) is not None:
            normalized[version_field] = utc_timestamp(normalized[version_field])
        seen_object_ids.add(object_id)
        rows.append({**scope, "object_id": object_id, "data": normalized})

    if not rows:
        return 0

    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        insert = postgresql_insert
    elif dialect == "sqlite":
        insert = sqlite_insert
    else:
        raise RuntimeError(f"Unsupported database dialect for object storage: {dialect}")

    identity_columns = [getattr(VraObjectDB, column) for column in _IDENTITY_COLUMNS]
    count = 0
    for offset in range(0, len(rows), _UPSERT_BATCH_SIZE):
        statement = insert(VraObjectDB).values(rows[offset : offset + _UPSERT_BATCH_SIZE])
        excluded = statement.excluded
        old_data, new_data = VraObjectDB.data, excluded.data
        old_deleted = old_data["deleted"].as_boolean()
        new_deleted = new_data["deleted"].as_boolean()
        if version_field:
            old_version = old_data[version_field].as_string()
            new_version = new_data[version_field].as_string()
            fresh = or_(old_version.is_(None), new_version.is_(None), new_version >= old_version)
            newer = and_(old_version.is_not(None), new_version.is_not(None), new_version > old_version)
        else:
            fresh, newer = true(), false()
        can_restore_deployment = or_(
            VraObjectDB.object_type != "deployment",
            old_deleted.is_(False),
            new_deleted.is_(True),
            newer,
        )
        stored_data = case(
            (
                and_(
                    old_deleted.is_(True),
                    or_(VraObjectDB.object_type == "resource", new_deleted.is_(True)),
                ),
                # Preserve the first deletion observation.
                deleted_document(session, new_data, old_data[DELETION_OBSERVED_FIELD].as_string()),
            ),
            else_=new_data,
        )
        result = session.execute(
            statement.on_conflict_do_update(
                index_elements=identity_columns,
                set_={"data": stored_data},
                where=and_(fresh, can_restore_deployment),
            )
        )
        count += result.rowcount
    return count


def mark_vra_resources_deleted(
    session: Session, *, instance_id: str, object_ids: Iterable[str]
) -> int:
    """Mark resources as deleted in their documents, without committing."""
    if not isinstance(instance_id, str) or not instance_id.strip():
        raise ValueError("instance_id must be a non-empty string")
    ids = list(object_ids)
    if any(not isinstance(value, str) or not value.strip() for value in ids):
        raise ValueError("object_id must be a non-empty string")
    count = 0
    for offset in range(0, len(ids), _UPSERT_BATCH_SIZE):
        result = session.execute(
            update(VraObjectDB)
            .where(
                VraObjectDB.instance_id == instance_id,
                VraObjectDB.object_type == "resource",
                VraObjectDB.object_id.in_(ids[offset : offset + _UPSERT_BATCH_SIZE]),
                VraObjectDB.data["deleted"].as_boolean().is_(False),
            )
            .values(data=deleted_document(session, VraObjectDB.data))
        )
        count += result.rowcount
    return count
