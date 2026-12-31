import json
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from instance.integration_packages.vra.models import VraObjectDB
from instance.integration_packages.vra.processors import mark_deleted_resources
from instance.integration_packages.vra.storage import (
    mark_vra_resources_deleted,
    upsert_vra_objects,
)


@pytest.fixture
def engine():
    database = create_engine("sqlite://")
    VraObjectDB.__table__.create(database)
    yield database
    database.dispose()


def _import(session, instance, object_type, document, **options):
    return upsert_vra_objects(
        session,
        instance_id=instance,
        object_type=object_type,
        objects=[("source-1", document)],
        **options,
    )


def test_deployment_moves_from_active_to_deleted_and_rejects_older_import(engine):
    with Session(engine) as session:
        current = {"id": "source-1", "lastUpdatedAt": "2024-01-02T00:00:00Z", "name": "active"}
        assert _import(session, "tenant-a", "deployment", current, deleted=False, version_field="lastUpdatedAt") == 1
        assert _import(session, "tenant-b", "deployment", current, deleted=False, version_field="lastUpdatedAt") == 1
        deleted = {**current, "name": "deleted"}
        assert _import(session, "tenant-a", "deployment", deleted, deleted=True, version_field="lastUpdatedAt") == 1
        stale = {**current, "lastUpdatedAt": "2024-01-01T00:00:00Z"}
        assert _import(session, "tenant-a", "deployment", stale, deleted=False, version_field="lastUpdatedAt") == 0
        assert _import(session, "tenant-a", "deployment", current, deleted=False, version_field="lastUpdatedAt") == 0

        active = session.scalars(select(VraObjectDB).where(VraObjectDB.data["deleted"].as_boolean().is_(False))).all()
        removed = session.scalars(select(VraObjectDB).where(VraObjectDB.data["deleted"].as_boolean().is_(True))).all()
        assert [(row.instance_id, row.data["name"]) for row in active] == [("tenant-b", "active")]
        assert [(row.instance_id, row.data["name"]) for row in removed] == [("tenant-a", "deleted")]


def test_newer_active_deployment_can_replace_deleted_version(engine):
    with Session(engine) as session:
        deleted = {"lastUpdatedAt": "2024-01-01T00:00:00Z"}
        active = {"lastUpdatedAt": "2024-01-02T00:00:00Z"}
        _import(session, "tenant-a", "deployment", deleted, deleted=True, version_field="lastUpdatedAt")
        assert _import(session, "tenant-a", "deployment", active, deleted=False, version_field="lastUpdatedAt") == 1
        row = session.get(VraObjectDB, ("tenant-a", "deployment", "source-1"))
        assert row.data == {"lastUpdatedAt": "2024-01-02T00:00:00.000000Z", "deleted": False}


def test_resource_updates_and_soft_deletion_preserve_document(engine):
    with Session(engine) as session:
        first = {"id": "source-1", "createdAt": "2024-01-01T00:00:00Z", "name": "before"}
        _import(session, "tenant-a", "resource", first)
        _import(session, "tenant-b", "resource", first)
        _import(session, "tenant-a", "deployment", first)
        modified = {**first, "name": "after"}
        assert _import(session, "tenant-a", "resource", modified) == 1
        session.expire_all()
        resource = session.get(VraObjectDB, ("tenant-a", "resource", "source-1"))
        assert resource.data == {**modified, "createdAt": "2024-01-01T00:00:00.000000Z", "deleted": False}

        assert mark_vra_resources_deleted(
            session, instance_id="tenant-a", object_ids=["source-1"]
        ) == 1
        session.expire_all()
        observed_at = resource.data["__oap_deleted_at"]
        assert _import(session, "tenant-a", "resource", modified) == 1
        session.expire_all()
        resource = session.get(VraObjectDB, ("tenant-a", "resource", "source-1"))
        assert resource.data == {
            **modified, "createdAt": "2024-01-01T00:00:00.000000Z",
            "deleted": True, "__oap_deleted_at": observed_at,
        }
        assert session.get(VraObjectDB, ("tenant-b", "resource", "source-1")).data["deleted"] is False
        assert session.get(VraObjectDB, ("tenant-a", "deployment", "source-1")).data["deleted"] is False


@pytest.mark.parametrize("kind", ["deployment", "resource", "project"])
def test_deletion_observation_is_owned_by_oap_and_not_reset_on_reimport(engine, kind):
    with Session(engine) as session:
        before = datetime.now(timezone.utc)
        document = {"__oap_deleted_at": "2000-01-01T00:00:00Z"}
        _import(session, "a", kind, document, deleted=True)
        row = session.get(VraObjectDB, ("a", kind, "source-1"))
        observed_at = row.data["__oap_deleted_at"]
        assert datetime.fromisoformat(observed_at.replace("Z", "+00:00")) >= before
        _import(session, "a", kind, {"name": "new"}, deleted=True)
        session.expire_all()
        assert row.data["__oap_deleted_at"] == observed_at
        assert row.data["name"] == "new"

        row.data = {"deleted": True}
        session.flush()
        _import(session, "a", kind, {"name": "legacy"}, deleted=True)
        session.expire_all()
        assert row.data.get("__oap_deleted_at") is None


def test_explicitly_deleted_resource_is_marked_without_deleting_its_document(engine):
    with Session(engine) as session:
        _import(session, "tenant-a", "resource", {"id": "source-1", "deleted": False})
        _import(session, "tenant-b", "resource", {"id": "source-1", "deleted": False})
        _import(session, "tenant-a", "resource", {"id": "source-1", "deleted": True, "name": "retained"})
        session.expire_all()
        row = session.get(VraObjectDB, ("tenant-a", "resource", "source-1"))
        assert row.data["deleted"] is True
        assert row.data["name"] == "retained"
        assert session.get(VraObjectDB, ("tenant-b", "resource", "source-1")).data["deleted"] is False


def test_resource_rejects_an_older_modification_timestamp(engine):
    with Session(engine) as session:
        recent = {"name": "recent", "updatedAt": "2024-01-02T00:00:00Z"}
        older = {"name": "older", "updatedAt": "2024-01-01T00:00:00Z"}
        assert _import(session, "tenant-a", "resource", recent, version_field="updatedAt") == 1
        assert _import(session, "tenant-a", "resource", older, version_field="updatedAt") == 0
        row = session.get(VraObjectDB, ("tenant-a", "resource", "source-1"))
        assert row.data == {"name": "recent", "updatedAt": "2024-01-02T00:00:00.000000Z", "deleted": False}


def test_root_dates_are_normalized_without_mutating_other_fields(engine):
    document = {
        "id": "source-1",
        "createdAt": "2024-01-01T10:30:00+01:00",
        "lastUpdatedAt": "2024-01-02T01:02:03.123+02:00",
        "updatedAt": "2024-01-03",
        "leaseExpireAt": None,
        "custom": {"date": "2024-01-01T10:30:00+01:00"},
    }
    with Session(engine) as session:
        _import(session, "tenant-a", "deployment", document)
        row = session.get(VraObjectDB, ("tenant-a", "deployment", "source-1"))
        assert row.data == {
            **document,
            "createdAt": "2024-01-01T09:30:00.000000Z",
            "lastUpdatedAt": "2024-01-01T23:02:03.123000Z",
            "updatedAt": "2024-01-03T00:00:00.000000Z",
            "deleted": False,
        }
        assert document["createdAt"] == "2024-01-01T10:30:00+01:00"


def test_unknown_fields_are_retained_in_full_including_nulls_and_nested_values(engine):
    document = {
        "id": "source-1",
        "unknown": None,
        "vendor": {"unknown": [None, False, 0, {"field": "value"}]},
    }
    with Session(engine) as session:
        _import(session, "tenant-a", "resource", document)
        row = session.get(VraObjectDB, ("tenant-a", "resource", "source-1"))
        assert row.data == {**document, "deleted": False}


def test_equal_instants_with_different_offsets_do_not_restore_deleted_deployment(engine):
    with Session(engine) as session:
        _import(session, "tenant-a", "deployment", {"updatedAt": "2024-01-01T12:00:00+02:00"}, deleted=True, version_field="updatedAt")
        assert _import(session, "tenant-a", "deployment", {"updatedAt": "2024-01-01T10:00:00Z"}, deleted=False, version_field="updatedAt") == 0
        row = session.get(VraObjectDB, ("tenant-a", "deployment", "source-1"))
        assert row.data["deleted"] is True


def test_without_version_field_last_import_wins_and_deleted_deployment_stays_deleted(engine):
    with Session(engine) as session:
        recent = {"name": "recent", "lastUpdatedAt": "2024-01-02T00:00:00Z"}
        older = {"name": "older", "lastUpdatedAt": "2024-01-01T00:00:00Z"}
        assert _import(session, "tenant-a", "resource", recent) == 1
        assert _import(session, "tenant-a", "resource", older) == 1
        assert session.get(VraObjectDB, ("tenant-a", "resource", "source-1")).data["name"] == "older"

        _import(session, "tenant-a", "deployment", older, deleted=True)
        assert _import(session, "tenant-a", "deployment", recent, deleted=False) == 0
        assert session.get(VraObjectDB, ("tenant-a", "deployment", "source-1")).data["deleted"] is True


def test_declared_version_field_is_normalized_and_rejects_older_versions(engine):
    with Session(engine) as session:
        recent = {"name": "recent", "modifiedOn": "2024-01-02T02:00:00+02:00"}
        older = {"name": "older", "modifiedOn": "2024-01-01T23:30:00Z"}
        assert _import(session, "tenant-a", "resource", recent, version_field="modifiedOn") == 1
        assert _import(session, "tenant-a", "resource", older, version_field="modifiedOn") == 0
        row = session.get(VraObjectDB, ("tenant-a", "resource", "source-1"))
        assert row.data == {"name": "recent", "modifiedOn": "2024-01-02T00:00:00.000000Z", "deleted": False}

        assert _import(session, "tenant-a", "resource", {"modifiedOn": "2024-01-03"}, version_field="modifiedOn") == 1
        session.expire_all()
        assert row.data["modifiedOn"] == "2024-01-03T00:00:00.000000Z"
        with pytest.raises(ValueError):
            _import(session, "tenant-a", "resource", recent, version_field="data.modifiedOn")


def test_postgresql_lifecycle_in_temporary_schema():
    target_file = os.environ.get("OAP_JSONB_TEST_TARGET")
    if not target_file:
        pytest.skip("An explicit local OAP target is required")
    url = make_url(json.loads(Path(target_file).read_text(encoding="utf-8"))["DATABASE_URL"])
    if url.host not in ("localhost", "127.0.0.1", "::1"):
        pytest.fail("The test requires local PostgreSQL")
    database = create_engine(url, connect_args={"connect_timeout": 5})
    schema = "test_vra_" + uuid4().hex
    try:
        with database.connect() as connection:
            transaction = connection.begin()
            try:
                connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
                connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
                VraObjectDB.__table__.create(connection)
                with Session(bind=connection) as session:
                    _import(session, "tenant-a", "deployment", {
                        "updatedAt": "2024-01-02T01:00:00+01:00",
                    }, deleted=False, version_field="updatedAt")
                    _import(session, "tenant-a", "resource", {
                        "deployment": {"id": "source-1"}, "name": "old",
                    })
                    _import(session, "tenant-a", "deployment", {
                        "updatedAt": "2024-01-02T00:00:00Z",
                    }, deleted=True, version_field="updatedAt")
                    assert mark_deleted_resources(session, "tenant-a") == 1
                    resource = session.get(VraObjectDB, ("tenant-a", "resource", "source-1"))
                    observed_at = resource.data["__oap_deleted_at"]
                    assert _import(session, "tenant-a", "deployment", {
                        "updatedAt": "2024-01-01T23:00:00Z",
                    }, deleted=False, version_field="updatedAt") == 0
                    assert _import(session, "tenant-a", "resource", {
                        "deployment": {"id": "source-1"}, "name": "new",
                    }) == 1
                    session.expire_all()
                    deployment = session.get(VraObjectDB, ("tenant-a", "deployment", "source-1"))
                    resource = session.get(VraObjectDB, ("tenant-a", "resource", "source-1"))
                    assert deployment.data["updatedAt"] == "2024-01-02T00:00:00.000000Z"
                    assert deployment.data["deleted"] is True
                    assert resource.data["name"] == "new"
                    assert resource.data["deleted"] is True
                    assert resource.data["__oap_deleted_at"] == observed_at
                    assert mark_deleted_resources(session, "tenant-a") == 0
                    # Check PostgreSQL's JSON null handling for historical deletions.
                    resource.data = {"deleted": True}
                    session.flush()
                    _import(session, "tenant-a", "resource", {"name": "legacy"})
                    session.expire_all()
                    assert resource.data["deleted"] is True
                    assert resource.data.get("__oap_deleted_at") is None
            finally:
                transaction.rollback()
    finally:
        database.dispose()


def test_upsert_and_soft_delete_do_not_commit_the_callers_transaction(engine):
    with Session(engine) as session:
        _import(session, "tenant-a", "resource", {"id": "source-1"})
        session.commit()
        mark_vra_resources_deleted(
            session, instance_id="tenant-a", object_ids=["source-1"]
        )
        _import(session, "tenant-a", "deployment", {"id": "source-1"})
        session.rollback()

    with Session(engine) as session:
        objects = session.scalars(select(VraObjectDB)).all()
        assert len(objects) == 1
        assert objects[0].data["deleted"] is False


def test_upsert_splits_large_batches(engine):
    objects = [(f"source-{index}", {"id": f"source-{index}"}) for index in range(501)]
    with Session(engine) as session:
        assert upsert_vra_objects(
            session, instance_id="tenant-a",
            object_type="deployment", objects=objects,
        ) == 501
        assert len(session.scalars(select(VraObjectDB)).all()) == 501


@pytest.mark.parametrize("scope", [{"instance_id": ""}, {"object_type": ""}])
def test_upsert_rejects_empty_scope_values(engine, scope):
    identity = {"instance_id": "tenant-a", "object_type": "deployment"}
    identity.update(scope)
    with Session(engine) as session:
        with pytest.raises(ValueError, match="non-empty string"):
            upsert_vra_objects(session, **identity, objects=[("source-1", {"id": "source-1"})])


def test_upsert_rejects_duplicate_source_ids_in_one_batch(engine):
    with Session(engine) as session:
        with pytest.raises(ValueError, match="duplicate external IDs"):
            upsert_vra_objects(
                session, instance_id="tenant-a", object_type="deployment",
                objects=[("source-1", {"id": "source-1"}), ("source-1", {"id": "duplicate"})],
            )
        assert session.scalars(select(VraObjectDB)).all() == []


@pytest.mark.parametrize(
    "document",
    [
        {"updatedAt": "not-a-date"},
        {"updatedAt": "2024-01-01T00:00:00"},
        {"createdAt": "invalid"},
        {"leaseExpireAt": "2024-01-01T00:00:00"},
        {"updatedAt": 1700000000},
        {"deleted": "true"},
    ],
)
def test_upsert_rejects_invalid_lifecycle_fields(engine, document):
    with Session(engine) as session:
        with pytest.raises(ValueError):
            _import(session, "tenant-a", "resource", document)
        assert session.scalars(select(VraObjectDB)).all() == []
