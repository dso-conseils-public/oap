import importlib.util
import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from threading import Event
from time import monotonic, sleep
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from requests import Response
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from instance.core import collection_runtime as runtime
from instance.core.collection_observer import CollectionBudgetExceeded
from instance.core.integration_imports import ImportDefinition
from instance.core.integration_packages import CollectionSourceIdentity, IntegrationInstance, load_integration_packages
from instance.integration_packages.vra import collector
from instance.integration_packages.vra.models import VraCredentialsDB, VraObjectDB
from instance.integration_packages.vra.storage import upsert_vra_custom_objects
from instance.src.db.models import (
    ApiCallStatDB, CollectionAlertConfigDB, CollectionRunDB, CollectionStageDB, CollectionStateDB, CollectionWorkDB,
    InstanceImportDB, IntegrationDB,
)
from instance.src.routers import integration_catalog as router
from instance.src.routers import metrics
from instance.src.security.auth import require_admin
from instance.src.tools import tools


START = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
POLICY = {
    "strategy": "time_windows", "qualification": "mock_only",
    "created": {"source_field": "createdAt", "query_parameter": "createdAt"},
    "modified": {"source_field": "lastUpdatedAt", "query_parameter": "lastUpdatedAt"},
    "max_window_seconds": 3600, "overlap_seconds": 60, "settle_seconds": 0,
    "max_gap_seconds": 604800, "max_requests": 1000, "max_run_seconds": 120,
    "max_objects": 50000, "dependents": ["resource", "request"],
}


def set_imports(session, *definitions):
    """Remplace la liste des imports de l'instance « tenant »."""
    session.query(InstanceImportDB).filter_by(integration_type="vra", instance_id="tenant").delete()
    session.add_all(
        InstanceImportDB(
            integration_type="vra", instance_id="tenant", position=position, manifest_ref=None,
            state="active", revision=1, definition=definition.model_dump(mode="json"),
        )
        for position, definition in enumerate(definitions)
    )
    session.commit()


def test_default_pagination_options_preserve_existing_contract_hash():
    definition = ImportDefinition.model_validate({
        "name": "children", "method": "GET", "path": "/parents/{parent_id}/children",
        "schedule": "*/5 * * * *", "object_type": "child", "id_field": "id",
        "detail": {"path": "/children/{id}"},
        "parent": {"path": "/parents", "field": "parentId"},
    })
    old_contract = definition.model_dump(mode="json", exclude={"name", "schedule"})
    del old_contract["custom_object_type"]
    del old_contract["parent_delta"]
    del old_contract["detail"]["accept"]
    for key in ("where", "detail", "link_field", "child_document", "skip_missing_child"):
        del old_contract["parent"][key]
    for source in (old_contract, old_contract["parent"]):
        del source["count_parameter"]
        del source["require_total"]
        del source["verify_first_page"]
    assert runtime.collection_contract_hash(definition) == runtime._hash(old_contract)
    assert runtime.collection_contract_hash(definition.model_copy(update={"require_total": True})) != runtime._hash(old_contract)


def test_vra_manifest_declares_date_delta_and_full_scan_policies():
    loaded = next(package for package in load_integration_packages() if package.model.id == "vra")
    definitions = {item.object_type: item for item in loaded.model.default_imports if item.object_type}
    assert definitions["deployment"].update.strategy == "time_windows"
    assert definitions["resource"].update.date.source_field == "createdAt"
    assert definitions["blueprint"].update.date.source_field == "updatedAt"
    assert definitions["catalog_item"].update.date.source_field == "lastUpdatedAt"
    assert definitions["request"].parent_delta
    assert definitions["project"].update is None
    assert definitions["tag"].update is None
    assert definitions["workflow"].update is None


def test_vra_source_hashes_preserve_existing_checkpoints_and_freshness(setup):
    setup.source.documents["one"] = document("one")
    execute(setup)
    with Session(setup.engine) as session:
        row = session.get(IntegrationDB, ("vra", "tenant"))
        credential = session.get(VraCredentialsDB, "tenant")
        state = session.scalars(select(CollectionStateDB)).one()
        run = session.scalars(select(CollectionRunDB)).one()
        assert state.source_hash == runtime._hash([row.id, row.server, credential.user_name])
        assert run.metrics["source_hash"] == runtime._hash([row.id, row.server, credential.user_name, credential.password])


def test_package_controls_scope_and_credential_revision_for_collection(setup):
    identity = {"scope": "scope-a", "credential": "secret-a"}

    def source_identity(session, instance):
        return CollectionSourceIdentity(scope=(identity["scope"],), credentials=(identity["credential"],))

    setup.loaded = replace(setup.loaded, package=replace(setup.loaded.package, source_identity=source_identity))
    setup.source.documents["one"] = document("one")
    execute(setup)
    identity["credential"] = "secret-b"
    execute(setup, START + timedelta(minutes=5))
    with Session(setup.engine) as session:
        state = session.scalars(select(CollectionStateDB)).one()
        runs = session.scalars(select(CollectionRunDB).order_by(CollectionRunDB.started_at)).all()
        assert [run.mode for run in runs] == ["bootstrap", "delta"]
        assert state.source_hash == runtime._hash(["tenant", setup.instance.server, "scope-a"])
        assert runs[0].metrics["source_hash"] != runs[1].metrics["source_hash"]
        assert "secret" not in repr(source_identity(session, session.get(IntegrationDB, ("vra", "tenant"))))
    identity["scope"] = "scope-b"
    with pytest.raises(runtime.CollectionConfigurationChanged):
        execute(setup, START + timedelta(minutes=10))


def test_invalid_package_source_identity_fails_explicitly(setup):
    setup.loaded = replace(
        setup.loaded,
        package=replace(setup.loaded.package, source_identity=lambda session, instance: None),
    )
    with pytest.raises(ValueError, match="invalid collection source identity"):
        execute(setup)


def test_ordered_date_import_uses_overlap_stops_before_older_pages(setup, monkeypatch):
    definition = next(item for item in setup.loaded.model.default_imports if item.object_type == "resource")

    def resource(identity, created):
        return {"id": identity, "name": identity, "createdAt": stamp(created)}

    rows = {
        f"old-{index:03}": resource(f"old-{index:03}", START - timedelta(days=1, seconds=index))
        for index in range(205)
    }

    def invoke(**kwargs):
        parsed = urlsplit(kwargs["uri"])
        assert parsed.path == "/deployment/api/resources"
        query = parse_qs(parsed.query)
        current = list(rows.values())
        if query.get("sort") == ["createdAt,DESC"]:
            current.sort(key=lambda item: (item["createdAt"], item["id"]), reverse=True)
        else:
            current.sort(key=lambda item: item["id"])
        page, size = int(query["page"][0]), int(query["size"][0])
        selected = current[page * size:(page + 1) * size]
        response = Response()
        response.status_code = 200
        response._content = json.dumps({
            "content": selected, "totalElements": len(current),
            "totalPages": max(1, (len(current) + size - 1) // size),
        }).encode()
        return response

    monkeypatch.setattr(collector, "invoke_apiV3", invoke)
    initial = runtime.execute_import(setup.engine, setup.loaded, setup.instance, definition, now=START)
    assert initial["stored"] == 205 and initial["staged"] == 205
    assert checkpoint_for(setup, definition) == START

    for index in range(201):
        identity = f"new-{index:03}"
        rows[identity] = resource(identity, START + timedelta(seconds=60))
    result = runtime.execute_import(
        setup.engine, setup.loaded, setup.instance, definition, now=START + timedelta(minutes=5),
    )
    assert result["stored"] == 201 and result["staged"] == 201
    assert checkpoint_for(setup, definition) == START + timedelta(minutes=5)
    with Session(setup.engine) as session:
        stored = {row.object_id for row in session.scalars(select(VraObjectDB))}
        assert stored == set(rows)
        assert session.scalars(select(CollectionStageDB)).all() == []
        latest = session.scalars(select(CollectionRunDB).order_by(CollectionRunDB.started_at.desc())).first()
        assert latest.metrics["inventory"]["list_pages"] == 3


def test_run_timestamp_is_captured_after_instance_lock(setup, monkeypatch):
    acquired_at = START + timedelta(seconds=17)
    lock_acquired = False

    def acquire_lock(*args, **kwargs):
        nonlocal lock_acquired
        lock_acquired = True

    class LockedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert lock_acquired
            return acquired_at if tz is not None else acquired_at.replace(tzinfo=None)

    monkeypatch.setattr(runtime, "lock_integration_import", acquire_lock)
    monkeypatch.setattr(runtime, "datetime", LockedClock)
    setup.source.documents = {"one": document("one")}

    runtime.execute_import(setup.engine, setup.loaded, setup.instance, setup.definition)

    assert checkpoint(setup) == acquired_at
    with Session(setup.engine) as session:
        run = session.scalars(select(CollectionRunDB)).one()
        started = run.started_at
        assert (started.replace(tzinfo=timezone.utc) if started.tzinfo is None else started) == acquired_at


def checkpoint_for(setup, definition):
    with Session(setup.engine) as session:
        state = session.get(CollectionStateDB, ("vra", "tenant", runtime.import_key(definition)))
        value = state.covered_until
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def stamp(date):
    return date.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def document(identity, *, created=None, modified=None, name="before", deleted=False):
    return {
        "id": identity, "name": name, "deleted": deleted,
        "createdAt": stamp(created or START - timedelta(days=1)),
        "lastUpdatedAt": stamp(modified or START - timedelta(days=1)),
    }


class Source:
    def __init__(self):
        self.documents = {}
        self.calls = []
        self.ignore_filter = False

    def invoke(self, **kwargs):
        parsed = urlsplit(kwargs["uri"])
        assert parsed.path == "/deployment/api/deployments"
        query = parse_qs(parsed.query)
        assert not ({"createdAt", "lastUpdatedAt"} <= query.keys())
        self.calls.append(query)
        deleted = query.get("deleted") == ["true"]
        rows = [item for item in self.documents.values() if item["deleted"] == deleted]
        if not self.ignore_filter:
            for name in ("createdAt", "lastUpdatedAt"):
                if name in query:
                    lower, upper = query[name][0][1:-1].split(",")
                    rows = [item for item in rows if lower <= item[name] <= upper]
        rows.sort(key=lambda item: item["id"])
        page, size = int(query["page"][0]), int(query["size"][0])
        response = Response()
        response.status_code = 200
        response._content = json.dumps({
            "content": rows[page * size:(page + 1) * size],
            "totalElements": len(rows), "totalPages": max(1, (len(rows) + size - 1) // size),
        }).encode()
        return response


@pytest.fixture(params=["sqlite", "postgresql"])
def setup(request, monkeypatch):
    admin = None
    schema = "test_collection_" + uuid4().hex
    if request.param == "postgresql":
        url = os.environ.get("OAP_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("OAP_TEST_POSTGRES_URL absent")
        admin = create_engine(url)
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_engine(url, connect_args={
            "options": f"-csearch_path={schema}", "application_name": schema,
        })
    else:
        engine = create_engine(
            f"sqlite:///file:{schema}?mode=memory&cache=shared&uri=true",
            connect_args={"check_same_thread": False},
        )

    def cleanup():
        engine.dispose()
        if admin is not None:
            with admin.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()

    request.addfinalizer(cleanup)
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            for name in ("1300_oap_baseline", "1301_instance_imports"):
                path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / f"{name}.py"
                spec = importlib.util.spec_from_file_location(path.stem, path)
                assert spec and spec.loader
                migration = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(migration)
                migration.upgrade()
    instance = IntegrationInstance(id="tenant", name="mock", server="http://127.0.0.1:8080")
    with Session(engine) as session:
        session.add(IntegrationDB(
            integration_type="vra", id=instance.id, name=instance.name, server=instance.server,
        ))
        session.flush()
        session.add(VraCredentialsDB(
            instance_id=instance.id, user_name="unused-user", password="unused-password", token="unused-token",
        ))
        session.commit()
    loaded = next(package for package in load_integration_packages() if package.model.id == "vra")
    original = next(item for item in loaded.model.default_imports if item.object_type == "deployment")
    definition = ImportDefinition.model_validate({**original.model_dump(), "update": POLICY})
    source = Source()
    monkeypatch.setenv("OAP_JSONB_MOCK_SCHEDULERS", "true")
    monkeypatch.setattr(collector, "invoke_apiV3", source.invoke)
    monkeypatch.setattr(collector, "get_vra_cred_values", lambda **kwargs: {
        "org_id": instance.id, "server": instance.server, "bearerToken": "synthetic",
    })
    yield SimpleNamespace(
        engine=engine, loaded=loaded, instance=instance, definition=definition, source=source, schema=schema,
    )


def execute(setup, now=START, definition=None):
    return runtime.execute_import(
        setup.engine, setup.loaded, setup.instance, definition or setup.definition, now=now,
    )


def checkpoint(setup):
    with Session(setup.engine) as session:
        state = session.scalars(select(CollectionStateDB)).one()
        value = state.covered_until
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def test_large_bootstrap_then_paged_creation_and_modification_without_full_scan(setup):
    setup.source.documents = {f"old-{i:05}": document(f"old-{i:05}") for i in range(10000)}
    assert execute(setup)["stored"] == 10000
    assert len(setup.source.calls) == 51
    for i in range(201):
        setup.source.documents[f"new-{i:05}"] = document(
            f"new-{i:05}", created=START + timedelta(seconds=60), modified=START + timedelta(seconds=60),
        )
        setup.source.documents[f"old-{i:05}"] = document(
            f"old-{i:05}", modified=START + timedelta(seconds=60), name="after",
        )
    setup.source.calls.clear()
    execute(setup, START + timedelta(minutes=5))
    assert len(setup.source.calls) == 7
    assert all("createdAt" in q or "lastUpdatedAt" in q for q in setup.source.calls)
    assert checkpoint(setup) == START + timedelta(minutes=5)
    with Session(setup.engine) as session:
        objects = {row.object_id: row.data for row in session.scalars(select(VraObjectDB))}
        assert set(objects) == set(setup.source.documents)
        assert all(objects[f"old-{i:05}"]["name"] == "after" for i in range(201))
        assert objects["old-00201"]["name"] == "before"
        run = session.scalars(select(CollectionRunDB).order_by(CollectionRunDB.started_at.desc())).first()
        assert run.status == "SUCCESS" and run.mode == "delta"
        assert run.metrics["observed_objects"] == 402
        assert run.metrics["inventory"]["inventory_http_requests"] == 7
        assert run.metrics["inventory"]["inventory_response_bytes"] > 0
        assert run.metrics["work_enqueued"] == 804
        pending = session.get(CollectionWorkDB, (
            "vra", "tenant", runtime.import_key(setup.definition), "resource", "deployment", "old-00000",
        ))
        assert pending.generation == 2 and pending.applied_generation == 0
        assert session.scalars(select(CollectionStageDB)).all() == []

    setup.source.calls.clear()
    execute(setup, START + timedelta(minutes=10))
    assert len(setup.source.calls) == 4  # empty creation/modification x active/deleted
    assert all("createdAt" in q or "lastUpdatedAt" in q for q in setup.source.calls)


def test_default_hour_overlap_recovers_late_objects_without_duplicates(setup):
    definition = ImportDefinition.model_validate({
        **setup.definition.model_dump(),
        "update": {
            **{key: value for key, value in POLICY.items() if key != "overlap_seconds"},
            "max_window_seconds": 300,
        },
    })
    setup.source.documents = {
        "old": document("old"), "unchanged": document("unchanged"),
    }
    execute(setup, definition=definition)
    assert checkpoint(setup) == START

    late = START - timedelta(minutes=45)
    boundary = START - timedelta(hours=1)
    future = START + timedelta(minutes=7)
    setup.source.documents.update({
        "old": document("old", modified=late, name="updated"),
        "late-created": document("late-created", created=late, modified=late),
        "boundary": document("boundary", created=boundary, modified=boundary),
        "too-old": document("too-old", created=boundary - timedelta(seconds=1),
                            modified=boundary - timedelta(seconds=1)),
        "future": document("future", created=future, modified=future),
    })
    setup.source.calls.clear()
    execute(setup, START + timedelta(minutes=5), definition)
    interval = f"[{stamp(boundary)},{stamp(START + timedelta(minutes=5))}]"
    assert len(setup.source.calls) == 4
    for query in setup.source.calls:
        assert query.get("createdAt", query.get("lastUpdatedAt")) == [interval]
        assert query["size"] == ["200"]
    with Session(setup.engine) as session:
        rows = {row.object_id: row.data for row in session.scalars(select(VraObjectDB))}
        assert set(rows) == {"old", "unchanged", "late-created", "boundary"}
        assert rows["old"]["name"] == "updated"
    assert checkpoint(setup) == START + timedelta(minutes=5)

    execute(setup, START + timedelta(minutes=10), definition)
    with Session(setup.engine) as session:
        rows = session.scalars(select(VraObjectDB)).all()
        assert len(rows) == 5
        assert {row.object_id for row in rows} == {
            "old", "unchanged", "late-created", "boundary", "future",
        }
    assert checkpoint(setup) == START + timedelta(minutes=10)


def test_failure_after_writes_preserves_data_checkpoint_and_child_work(setup, monkeypatch):
    setup.source.documents["one"] = document("one")
    execute(setup)
    setup.source.documents["one"] = document("one", name="after", modified=START + timedelta(minutes=1))
    enqueue = runtime._enqueue

    def fail_queue(*args, **kwargs):
        raise RuntimeError("synthetic queue failure")

    monkeypatch.setattr(runtime, "_enqueue", fail_queue)
    with pytest.raises(RuntimeError, match="queue failure"):
        execute(setup, START + timedelta(minutes=5))
    assert checkpoint(setup) == START
    with Session(setup.engine) as session:
        # PostgreSQL commits each staged page as soon as it is read, so the pages published
        # before the failure stay; SQLite stages them in the run transaction. Either way the
        # checkpoint stays behind and the next run re-reads the window.
        published = "after" if setup.engine.dialect.name == "postgresql" else "before"
        assert session.get(VraObjectDB, ("tenant", "deployment", "one")).data["name"] == published
        assert all(work.generation == 1 for work in session.scalars(select(CollectionWorkDB)))
        failed = session.scalars(select(CollectionRunDB).where(CollectionRunDB.status == "FAILED")).one()
        assert failed.metrics["committed"] is False
        assert failed.checkpoint_after == failed.checkpoint_before

    monkeypatch.setattr(runtime, "_enqueue", enqueue)
    execute(setup, START + timedelta(minutes=5))
    assert checkpoint(setup) == START + timedelta(minutes=5)
    with Session(setup.engine) as session:
        assert session.get(VraObjectDB, ("tenant", "deployment", "one")).data["name"] == "after"
    setup.source.calls.clear()
    execute(setup, START + timedelta(minutes=5))
    assert setup.source.calls == []


def test_catchup_uses_last_success_and_bounded_windows_not_last_five_minutes(setup):
    execute(setup)
    setup.source.documents["missing"] = document(
        "missing", created=START + timedelta(minutes=20), modified=START + timedelta(minutes=20),
    )
    setup.source.documents["later"] = document(
        "later", created=START + timedelta(days=2, minutes=20),
        modified=START + timedelta(days=2, minutes=20),
    )
    execute(setup, START + timedelta(days=3))
    assert checkpoint(setup) == START + timedelta(hours=1)
    with Session(setup.engine) as session:
        assert session.get(VraObjectDB, ("tenant", "deployment", "missing")) is not None
        assert session.get(VraObjectDB, ("tenant", "deployment", "later")) is None
        assert runtime.has_backlog(session, "vra", "tenant", setup.definition, START + timedelta(days=3))
    for _ in range(71):
        execute(setup, START + timedelta(days=3))
    assert checkpoint(setup) == START + timedelta(days=3)
    with Session(setup.engine) as session:
        assert session.get(VraObjectDB, ("tenant", "deployment", "later")) is not None
        assert not runtime.has_backlog(session, "vra", "tenant", setup.definition, START + timedelta(days=3))


def test_budget_exhaustion_publishes_staged_pages_as_partial_without_confirming_the_delta(setup):
    execute(setup)
    setup.source.documents["new"] = document(
        "new", created=START + timedelta(minutes=1), modified=START + timedelta(minutes=1),
    )
    limited = ImportDefinition.model_validate({
        **setup.definition.model_dump(), "update": {**POLICY, "max_requests": 2},
    })
    # no exception: partial beats nothing — the staged pages are published
    execute(setup, START + timedelta(minutes=5), limited)
    assert checkpoint(setup) == START
    with Session(setup.engine) as session:
        partial = session.scalars(select(CollectionRunDB).where(CollectionRunDB.status == "PARTIAL")).one()
        assert partial.error_type == "BudgetExceeded"
        assert partial.metrics["committed"] == "partial"
        assert partial.checkpoint_after == partial.checkpoint_before
        assert session.scalars(select(CollectionStageDB)).all() == []
        assert session.scalars(select(CollectionWorkDB)).all() == []
        assert session.get(VraObjectDB, ("tenant", "deployment", "new")) is not None
    execute(setup, START + timedelta(minutes=5))
    assert checkpoint(setup) == START + timedelta(minutes=5)
    with Session(setup.engine) as session:
        successes = session.scalars(select(CollectionRunDB).where(CollectionRunDB.status == "SUCCESS")).all()
        assert len(successes) == 2


def test_stale_staging_from_an_interrupted_run_is_logged_before_being_discarded(setup):
    import logging

    records = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    execute(setup)
    with Session(setup.engine) as session:
        # the interrupted run left its RUNNING audit row, which its staged rows reference
        session.add(CollectionRunDB(
            id="stale-run", integration_type="vra", instance_id="tenant",
            import_key=runtime.import_key(setup.definition), import_name=setup.definition.name,
            object_type="deployment", mode="delta", status="RUNNING", started_at=START, metrics={},
        ))
        session.flush()
        session.add(CollectionStageDB(
            integration_type="vra", instance_id="tenant",
            import_key=runtime.import_key(setup.definition), run_id="stale-run",
            object_type="deployment", object_id="x", deleted=False, data={"id": "x"},
        ))
        session.commit()
    api_logger = logging.getLogger("api")  # propagate=False: caplog cannot see it, attach directly
    handler = Capture()
    api_logger.addHandler(handler)
    try:
        execute(setup, START + timedelta(minutes=5))
    finally:
        api_logger.removeHandler(handler)
    assert any(
        "unpublished staged" in record.getMessage() and "stale-run" in record.getMessage()
        for record in records
    )
    with Session(setup.engine) as session:
        assert session.scalars(select(CollectionStageDB)).all() == []


def test_each_staged_page_is_drained_during_the_run_not_only_at_the_end(setup):
    setup.source.documents = {f"d-{i:03}": document(f"d-{i:03}") for i in range(450)}
    original = setup.loaded.package.publish_staged
    calls = []

    def counting(session, **kwargs):
        result = dict(original(session, **kwargs))
        calls.append(result)
        return result

    setup.loaded = replace(setup.loaded, package=replace(setup.loaded.package, publish_staged=counting))
    result = execute(setup)
    assert result["stored"] == 450 and result["staged"] == 450
    # 450 objects = 3 pages of the active variant drained one by one, plus the final (empty) drain
    assert len(calls) == 4
    assert sum(call["staged"] for call in calls[:-1]) == 450
    assert calls[-1]["staged"] == 0
    with Session(setup.engine) as session:
        assert session.scalars(select(CollectionStageDB)).all() == []


def test_ignored_source_filter_and_retention_gap_are_explicit_failures(setup):
    setup.source.documents["old"] = document("old")
    execute(setup)
    setup.source.ignore_filter = True
    with pytest.raises(ValueError, match="outside the requested"):
        execute(setup, START + timedelta(minutes=5))
    assert checkpoint(setup) == START
    setup.source.calls.clear()
    with pytest.raises(runtime.CollectionSourceGap):
        execute(setup, START + timedelta(days=8))
    assert setup.source.calls == []
    assert checkpoint(setup) == START


def test_contract_and_source_principal_change_prevent_unsafe_resume(setup):
    execute(setup)
    changed = ImportDefinition.model_validate({
        **setup.definition.model_dump(), "update": {**POLICY, "dependents": ["resource"]},
    })
    setup.source.calls.clear()
    with pytest.raises(runtime.CollectionConfigurationChanged):
        execute(setup, START + timedelta(minutes=5), changed)
    assert setup.source.calls == []
    with Session(setup.engine) as session:
        row = session.get(VraCredentialsDB, "tenant")
        row.user_name = "different-scope"
        session.commit()
    setup.source.calls.clear()
    with pytest.raises(runtime.CollectionConfigurationChanged):
        execute(setup, START + timedelta(minutes=5))
    assert setup.source.calls == [] and checkpoint(setup) == START


@pytest.mark.parametrize("qualification", ["source_verified", "mock_only"])
def test_update_policy_runs_without_mock_mode_whatever_its_qualification(setup, monkeypatch, qualification):
    monkeypatch.delenv("OAP_JSONB_MOCK_SCHEDULERS")
    setup.instance = replace(setup.instance, server="https://source.example")
    monkeypatch.setattr(collector, "get_vra_cred_values", lambda **kwargs: {
        "org_id": setup.instance.id, "server": setup.instance.server, "bearerToken": "synthetic",
    })
    with Session(setup.engine) as session:
        session.get(IntegrationDB, ("vra", "tenant")).server = setup.instance.server
        session.commit()
    definition = ImportDefinition.model_validate({
        **setup.definition.model_dump(), "update": {**POLICY, "qualification": qualification},
    })
    setup.source.documents["item"] = document("item")
    execute(setup, definition=definition)
    setup.source.documents["item"] = document("item", modified=START + timedelta(minutes=1), name="updated")
    execute(setup, START + timedelta(minutes=5), definition)
    with Session(setup.engine) as session:
        assert session.get(VraObjectDB, ("tenant", "deployment", "item")).data["name"] == "updated"
        runs = session.scalars(select(CollectionRunDB).order_by(CollectionRunDB.started_at)).all()
        assert [run.mode for run in runs] == ["bootstrap", "delta"]
        assert all(run.metrics["qualification"] == qualification for run in runs)
        set_imports(session, definition)
        monkeypatch.setattr(router, "db", SimpleNamespace(session=session))
        app = FastAPI()
        app.include_router(router.catalog)
        with TestClient(app) as client:
            response = client.get("/integrations/models/vra/instances/tenant/collection")
            assert response.json()["states"][0]["qualification"] == qualification


def test_audit_survives_abandoned_run_and_status_api_is_scoped_and_bounded(setup, monkeypatch):
    setup.source.documents["one"] = document("one")
    execute(setup)
    with Session(setup.engine) as session:
        original = session.scalars(select(CollectionRunDB)).one()
        original.status = "RUNNING"
        original.finished_at = None
        session.commit()
    execute(setup, START + timedelta(minutes=5))
    with Session(setup.engine) as session:
        monkeypatch.setattr(router, "db", SimpleNamespace(session=session))
        app = FastAPI()
        app.include_router(router.catalog)
        with TestClient(app) as client:
            url = "/integrations/models/vra/instances/tenant/collection"
            response = client.get(url, params={"limit": 1})
            assert response.status_code == 200
            result = response.json()
            assert len(result["runs"]) == 1 and result["runs"][0]["status"] == "SUCCESS"
            assert result["pending"] == {"request": 1, "resource": 1}
            assert result["states"][0]["qualification"] is None
            assert "unused-password" not in response.text and "unused-token" not in response.text
            assert client.get(url, params={"limit": 101}).status_code == 422
            assert client.get(url.replace("/tenant/", "/other/")).status_code == 404
        abandoned = session.scalars(select(CollectionRunDB).where(CollectionRunDB.status == "ABANDONED")).one()
        assert abandoned.error_type == "InterruptedCollection"


def test_status_distinguishes_actual_success_caught_up_and_source_change(setup, monkeypatch):
    with Session(setup.engine) as session:
        set_imports(session, setup.definition)
    setup.source.documents["one"] = document("one")
    execute(setup)
    with Session(setup.engine) as session:
        session.scalars(select(CollectionRunDB)).one().started_at = START - timedelta(seconds=1)
        session.commit()
    execute(setup)
    with Session(setup.engine) as session:
        monkeypatch.setattr(router, "db", SimpleNamespace(session=session))
        app = FastAPI()
        app.include_router(router.catalog)
        with TestClient(app) as client:
            url = "/integrations/models/vra/instances/tenant/collection"
            response = client.get(url)
            assert response.status_code == 200
            item = response.json()["imports"][0]
            assert item["latest"]["mode"] == "caught_up"
            assert item["last_success"]["mode"] == "bootstrap"
            assert item["pending"] == {"request": 1, "resource": 1}
            assert "pending_children" in item["alerts"]
            assert "contract_hash" not in response.text and "source_hash" not in response.text
            row = session.scalars(select(InstanceImportDB)).one()
            row.definition = {**setup.definition.model_dump(mode="json"), "require_total": True}
            session.commit()
            item = client.get(url).json()["imports"][0]
            assert item["latest"] is None and item["last_success"] is None
            row.definition = setup.definition.model_dump(mode="json")
            credentials = session.get(VraCredentialsDB, "tenant")
            credentials.password = "different-encrypted-credential"
            session.commit()
            item = client.get(url).json()["imports"][0]
            assert item["latest"] is None and item["last_success"] is None


def test_collection_counts_every_source_call_per_import(setup, monkeypatch):
    monkeypatch.setattr(collector, "invoke_apiV3", tools.invoke_apiV3)
    monkeypatch.setattr(tools, "requests", SimpleNamespace(
        get=lambda url, **kwargs: setup.source.invoke(uri=url),
    ))
    monkeypatch.setenv("OAP_METRICS_TOKEN", "scrape-secret")
    with Session(setup.engine) as session:
        set_imports(session, setup.definition)
    setup.source.documents = {f"d-{index:03}": document(f"d-{index:03}") for index in range(250)}
    execute(setup)
    key = runtime.import_key(setup.definition)
    with Session(setup.engine) as session:
        rows = session.scalars(select(ApiCallStatDB)).all()
        sent = session.scalars(select(CollectionRunDB)).one().metrics["inventory"]["inventory_http_requests"]
        assert sent > 1
        assert {(row.host, row.origin, row.instance_id, row.import_key, row.method, row.endpoint,
                 row.status_class, row.service) for row in rows} == {
            ("127.0.0.1:8080", "collecte", "tenant", key, "GET", "/deployment/api/deployments", "2xx", "deployment"),
        }
        assert sum(row.calls for row in rows) == sent
        monkeypatch.setattr(router, "db", SimpleNamespace(session=session))
        monkeypatch.setattr(metrics, "db", SimpleNamespace(session=session))
        app = FastAPI()
        app.include_router(router.catalog)
        app.include_router(metrics.metrics_router)
        with TestClient(app) as client:
            status = client.get("/integrations/models/vra/instances/tenant/collection").json()
            item = next(entry for entry in status["imports"] if entry["import_key"] == key)
            assert item["api_calls"] == {"day": sent, "week": sent}
            assert item["latest"]["http_requests"] == sent and item["latest"]["http_errors"] == 0
            report = client.get("/integrations/api-calls", params={"hours": 24}).json()
            assert report["total"]["calls"] == sent and report["bucket"] == "hour"
            assert report["endpoints"][0]["statuses"] == {"2xx": sent}
            assert report["imports"][0]["instance_name"] == "mock"
            assert report["imports"][0]["import_name"] == setup.definition.name
            assert {"host": "127.0.0.1:8080", "instances": ["mock"]} in report["hosts"]
            assert client.get("/integrations/api-calls", params={"host": "other"}).json()["total"]["calls"] == 0
            week = client.get("/integrations/api-calls", params={"hours": 168}).json()
            assert week["bucket"] == "day" and "T00:00:00" in week["since"] and week["total"]["calls"] == sent
            assert client.get("/metrics").status_code == 401
            scrape = client.get("/metrics", headers={"Authorization": "Bearer scrape-secret"})
            assert scrape.status_code == 200 and "unused-token" not in scrape.text
            assert (
                'oap_integration_api_requests_total{integration="vra/mock",host="127.0.0.1:8080",'
                f'service="deployment",method="GET",'
                f'endpoint="/deployment/api/deployments",origin="collecte",status="2xx"}} {sent}'
            ) in scrape.text.splitlines()
            monkeypatch.delenv("OAP_METRICS_TOKEN")
            # Sans OAP_METRICS_TOKEN, le token par défaut est dérivé de APP_TENANT.
            import hashlib as _hl
            default_token = _hl.sha256(f"oap-metrics:{os.environ['APP_TENANT']}".encode()).hexdigest()
            assert client.get("/metrics", headers={"Authorization": f"Bearer {default_token}"}).status_code == 200
            assert client.get("/metrics").status_code == 401


def test_status_and_call_report_read_the_list_of_each_instance_with_suspended_imports(setup, monkeypatch):
    request = next(item for item in setup.loaded.model.default_imports if item.object_type == "request")
    renamed = ImportDefinition.model_validate({**request.model_dump(), "name": "renamed"})
    hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    with Session(setup.engine) as session:
        session.add(IntegrationDB(integration_type="vra", id="other", name="other", server="http://127.0.0.1:8081"))
        session.flush()
        session.add(InstanceImportDB(
            integration_type="vra", instance_id="other", position=0, manifest_ref=None, state="active",
            revision=1, definition=renamed.model_dump(mode="json"),
        ))
        session.add_all(
            ApiCallStatDB(
                hour=hour, host="127.0.0.1:8080", origin="collecte", instance_id=instance,
                import_key=runtime.import_key(request), method="GET", endpoint="/requests", status_class="2xx",
                service="request", calls=3, duration_ms=30, response_bytes=300,
            )
            for instance in ("tenant", "other")
        )
        set_imports(session, setup.definition, request)
        suspension = session.query(InstanceImportDB).filter_by(instance_id="tenant", position=1)
        suspension.update({"state": "suspended"})
        session.commit()
        monkeypatch.setattr(router, "db", SimpleNamespace(session=session))
        app = FastAPI()
        app.include_router(router.catalog)
        with TestClient(app) as client:
            url = "/integrations/models/vra/instances/tenant/collection"
            imports = client.get(url).json()["imports"]
            assert [(item["name"], item["state"]) for item in imports] == [
                (setup.definition.name, "active"), (request.name, "suspended"),
            ]
            assert "never_collected" in imports[0]["alerts"] and imports[1]["alerts"] == []
            suspension.update({"state": "active"})
            session.commit()
            assert "never_collected" in client.get(url).json()["imports"][1]["alerts"]
            report = client.get("/integrations/api-calls", params={"hours": 24}).json()
            assert {(item["instance_id"], item["import_name"]) for item in report["imports"]} == {
                ("tenant", request.name), ("other", "renamed"),
            }


def test_global_alert_options_are_versioned_and_apply_to_all_imports(setup, monkeypatch):
    with Session(setup.engine) as session:
        set_imports(session, setup.definition)
        monkeypatch.setattr(router, "db", SimpleNamespace(session=session))
        app = FastAPI()
        app.include_router(router.catalog)
        app.dependency_overrides[require_admin] = lambda: None
        with TestClient(app) as client:
            url = "/integrations/models/vra/instances/tenant/collection"
            item = client.get(url).json()["imports"][0]
            assert "never_collected" in item["alerts"]
            defaults = client.get("/integrations/collection-alerts").json()
            assert defaults["revision"] == 0 and defaults["missed_occurrences"] == 2
            changed = {**defaults, "never_collected": False, "pending_children": False}
            assert client.put("/integrations/collection-alerts", json=changed).json()["revision"] == 1
            assert client.put("/integrations/collection-alerts", json=changed).status_code == 409
            assert "never_collected" not in client.get(url).json()["imports"][0]["alerts"]
            assert client.get(url).json()["pending_alert_enabled"] is False
            assert client.put("/integrations/collection-alerts", json={
                **changed, "revision": 1, "missed_occurrences": 0,
            }).status_code == 422


def test_alert_deadline_follows_cron_in_utc():
    from instance.core.collection_alerts import stale_after
    assert stale_after("*/5 * * * *", START, 2) == START + timedelta(minutes=10)
    assert stale_after("0 * * * *", START + timedelta(minutes=30), 2) == START + timedelta(minutes=120)


def test_custom_documents_upsert_and_rollback_without_vra_normalization(setup):
    original = {"key": "id-1", "deleted": "source", "createdAt": 17}
    with Session(setup.engine) as session:
        assert upsert_vra_custom_objects(
            session, instance_id="tenant", object_type="custom", objects=[("id-1", original)],
        ) == 1
        session.commit()
        assert upsert_vra_custom_objects(
            session, instance_id="tenant", object_type="custom", objects=[("id-1", {"key": "changed"})],
        ) == 1
        session.rollback()
    with Session(setup.engine) as session:
        assert session.get(VraObjectDB, ("tenant", "custom", "id-1")).data == original


def test_deleted_parent_404_completes_work_with_its_last_request(setup, monkeypatch):
    definition = next(item for item in setup.loaded.model.default_imports if item.object_type == "request")
    deployment = next(item for item in setup.loaded.model.default_imports if item.object_type == "deployment")
    with Session(setup.engine) as session:
        set_imports(session, definition)
    state = {"deleted": False, "status": "INPROGRESS", "updated": stamp(START)}
    last_request = {
        "id": "req", "deploymentId": "dep", "status": "SUCCESSFUL", "completedTasks": 3,
        "updatedAt": stamp(START + timedelta(minutes=8)),
    }

    def invoke(**kwargs):
        parsed = urlsplit(kwargs["uri"])
        query = parse_qs(parsed.query)
        response = Response()
        response.status_code = 200
        if parsed.path == "/deployment/api/deployments":
            deleted = query.get("deleted") == ["true"]
            items = ([{**document("dep"), "deleted": True, "lastRequest": last_request}]
                     if deleted and state["deleted"] else
                     [{"id": "dep", **document("dep")}] if not deleted and not state["deleted"] else [])
            modified = START + timedelta(minutes=9) if state["deleted"] else START
            items = [
                {**item, "createdAt": stamp(START), "lastUpdatedAt": stamp(modified)}
                for item in items
            ]
        else:
            assert parsed.path == "/deployment/api/deployments/dep/requests"
            if state["deleted"]:
                response.status_code, response._content = 404, b""
                return response
            items = [{
                "id": "req", "deploymentId": "dep", "status": state["status"], "updatedAt": state["updated"],
                "cancelable": True, "inputs": {"size": 1},
            }]
        response._content = json.dumps({
            "content": items, "totalPages": 1, "totalElements": len(items),
        }).encode()
        return response

    monkeypatch.setattr(collector, "invoke_apiV3", invoke)
    runtime.execute_import(setup.engine, setup.loaded, setup.instance, deployment, now=START)
    runtime.execute_import(setup.engine, setup.loaded, setup.instance, definition, now=START)

    key = ("vra", "tenant", runtime.import_key(deployment), "request", "deployment", "dep")
    with Session(setup.engine) as session:
        row = session.get(CollectionWorkDB, key)
        row.generation += 1
        row.requested_at = START + timedelta(minutes=5)
        session.commit()
    state["updated"] = stamp(START + timedelta(minutes=5))
    runtime.execute_import(setup.engine, setup.loaded, setup.instance, definition, now=START + timedelta(minutes=5))
    state["deleted"] = True
    runtime.execute_import(setup.engine, setup.loaded, setup.instance, deployment, now=START + timedelta(minutes=10))
    result = runtime.execute_import(
        setup.engine, setup.loaded, setup.instance, definition, now=START + timedelta(minutes=10),
    )
    assert result == {
        "stored": 1, "staged": 1, "unavailable_deleted_parents": 1, "recovered_from_deleted_parents": 1,
    }
    with Session(setup.engine) as session:
        stored = session.get(VraObjectDB, ("tenant", "request", "req"))
        assert stored.data["status"] == "SUCCESSFUL" and stored.data["completedTasks"] == 3
        assert stored.data["cancelable"] is False and stored.data["inputs"] == {"size": 1}
        row = session.get(CollectionWorkDB, key)
        assert row.parent_deleted and row.applied_generation == row.generation
        assert not runtime.has_backlog(session, "vra", "tenant", definition, START + timedelta(minutes=11))
        monkeypatch.setattr(router, "db", SimpleNamespace(session=session))
        app = FastAPI()
        app.include_router(router.catalog)
        with TestClient(app) as client:
            item = client.get("/integrations/models/vra/instances/tenant/collection").json()["imports"][0]
            assert item["latest"]["status"] == "SUCCESS"
            assert item["latest"]["unavailable_deleted_parents"] == 1
            assert item["latest"]["recovered_from_deleted_parents"] == 1
            assert item["latest"]["missing_children"] == 0
            assert "partial" not in item["alerts"]


def test_deployment_import_applies_embedded_resources_and_completes_their_work(setup):
    def deployment(modified, cpu):
        return {
            **document("dep", modified=modified), "orgId": "org", "project": {"id": "proj"},
            "resources": [{"id": "res", "name": "vm", "createdAt": stamp(START - timedelta(days=1)),
                           "properties": {"cpu": cpu}}],
        }

    setup.source.documents = {
        "dep": deployment(START - timedelta(days=1), 1),
        "gone": {**document("gone", deleted=True), "resources": []},
    }
    execute(setup)
    with Session(setup.engine) as session:
        resource = session.get(VraObjectDB, ("tenant", "resource", "res"))
        assert resource.data["deployment"] == {"id": "dep"} and resource.data["project"] == {"id": "proj"}
        assert resource.data["orgId"] == "org" and resource.data["properties"] == {"cpu": 1}
        resource.data = {**resource.data, "billable": True, "deployment": {"id": "dep", "name": "dep"}}
        rows = {(row.object_type, row.parent_id): row for row in session.scalars(select(CollectionWorkDB))}
        assert all(rows[("resource", parent)].applied_generation == 1 for parent in ("dep", "gone"))
        assert all(rows[("request", parent)].applied_generation == 0 for parent in ("dep", "gone"))
        session.commit()

    setup.source.documents["dep"] = deployment(START + timedelta(minutes=4), 2)
    execute(setup, START + timedelta(minutes=5))
    with Session(setup.engine) as session:
        resource = session.get(VraObjectDB, ("tenant", "resource", "res"))
        assert resource.data["properties"] == {"cpu": 2} and resource.data["billable"] is True
        assert resource.data["deployment"] == {"id": "dep", "name": "dep"}
        row = session.get(CollectionWorkDB, (
            "vra", "tenant", runtime.import_key(setup.definition), "resource", "deployment", "dep",
        ))
        assert row.generation == 2 and row.applied_generation == 2


def test_full_child_collections_complete_only_covered_parent_generations(setup, monkeypatch):
    setup.source.documents = {
        "active": document("active"),
        "deleted": {**document("deleted", deleted=True), "lastRequest": {
            "id": "req-delete", "deploymentId": "deleted", "status": "SUCCESSFUL", "updatedAt": stamp(START),
        }},
    }
    execute(setup)
    resource = next(item for item in setup.loaded.model.default_imports if item.object_type == "resource")
    request = next(item for item in setup.loaded.model.default_imports if item.object_type == "request")

    def invoke(**kwargs):
        parsed = urlsplit(kwargs["uri"])
        query = parse_qs(parsed.query)
        response = Response()
        response.status_code = 200
        if parsed.path == "/deployment/api/resources":
            items = [{"id": "res", "deployment": {"id": "active"}}]
        elif parsed.path == "/deployment/api/deployments":
            deleted = query.get("deleted") == ["true"]
            items = [{"id": "deleted", "deleted": True}] if deleted else [{"id": "active", "deleted": False}]
        elif parsed.path == "/deployment/api/deployments/deleted/requests":
            response.status_code, response._content = 404, b""
            return response
        else:
            assert parsed.path == "/deployment/api/deployments/active/requests"
            items = [{"id": "req", "deploymentId": "active"}]
        response._content = json.dumps({
            "content": items, "totalPages": 1, "totalElements": len(items),
        }).encode()
        return response

    monkeypatch.setattr(collector, "invoke_apiV3", invoke)
    runtime.execute_import(setup.engine, setup.loaded, setup.instance, resource, now=START + timedelta(minutes=1))
    result = runtime.execute_import(setup.engine, setup.loaded, setup.instance, request, now=START + timedelta(minutes=2))
    assert result["unavailable_deleted_parents"] == 1 and result["recovered_from_deleted_parents"] == 1
    with Session(setup.engine) as session:
        assert all(row.applied_generation == row.generation for row in session.scalars(select(CollectionWorkDB)))
        run = session.scalars(select(CollectionRunDB).where(CollectionRunDB.object_type == "request")).one()
        assert run.status == "SUCCESS" and run.metrics["work_completed"] == 2
        recovered = session.get(VraObjectDB, ("tenant", "request", "req-delete"))
        assert recovered.data["deploymentId"] == "deleted" and recovered.data["status"] == "SUCCESSFUL"

    setup.source.documents["active"] = document("active", modified=START + timedelta(minutes=4))
    monkeypatch.setattr(collector, "invoke_apiV3", setup.source.invoke)
    execute(setup, START + timedelta(minutes=5))
    with Session(setup.engine) as session:
        row = session.get(CollectionWorkDB, (
            "vra", "tenant", runtime.import_key(setup.definition), "request", "deployment", "active",
        ))
        assert row.generation == 2 and row.applied_generation == 1


def test_filtered_or_rolled_back_child_collection_does_not_confirm_work(setup, monkeypatch):
    setup.source.documents = {"active": document("active")}
    execute(setup)
    resource = next(item for item in setup.loaded.model.default_imports if item.object_type == "resource")

    def invoke(**kwargs):
        response = Response()
        response.status_code = 200
        response._content = json.dumps({
            "content": [{"id": "res", "deployment": {"id": "active"}}],
            "totalPages": 1, "totalElements": 1,
        }).encode()
        return response

    monkeypatch.setattr(collector, "invoke_apiV3", invoke)
    filtered = resource.model_copy(update={"path": resource.path + "&syncStatus=MISSING"})
    runtime.execute_import(setup.engine, setup.loaded, setup.instance, filtered, now=START + timedelta(minutes=1))
    original = runtime._complete_child_work

    def fail_after_acknowledgement(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("interrupted after acknowledgement")

    monkeypatch.setattr(runtime, "_complete_child_work", fail_after_acknowledgement)
    with pytest.raises(RuntimeError, match="interrupted after acknowledgement"):
        runtime.execute_import(setup.engine, setup.loaded, setup.instance, resource, now=START + timedelta(minutes=2))
    with Session(setup.engine) as session:
        row = session.get(CollectionWorkDB, (
            "vra", "tenant", runtime.import_key(setup.definition), "resource", "deployment", "active",
        ))
        assert row.applied_generation == 0
        session.get(VraCredentialsDB, "tenant").user_name = "changed-source-principal"
        session.commit()
    monkeypatch.setattr(runtime, "_complete_child_work", original)
    runtime.execute_import(setup.engine, setup.loaded, setup.instance, resource, now=START + timedelta(minutes=3))
    with Session(setup.engine) as session:
        row = session.get(CollectionWorkDB, (
            "vra", "tenant", runtime.import_key(setup.definition), "resource", "deployment", "active",
        ))
        assert row.applied_generation == 0


def test_scheduler_logs_configured_stale_and_pending_alerts(setup, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg2://unused@127.0.0.1/unused")
    from instance.src.externalservices import integration_scheduler

    setup.source.documents = {"active": document("active")}
    definition = setup.definition.model_copy(update={"update": None})
    runtime.execute_import(setup.engine, setup.loaded, setup.instance, definition, now=START)
    with Session(setup.engine) as session:
        session.add(CollectionWorkDB(
            integration_type="vra", instance_id="tenant", import_key=runtime.import_key(definition),
            object_type="request", parent_type="deployment", parent_id="active",
            generation=1, applied_generation=0, requested_at=START,
        ))
        session.commit()
    log = Mock()
    monkeypatch.setattr(integration_scheduler, "get_engine", lambda: setup.engine)
    monkeypatch.setattr(integration_scheduler, "logger", log)
    integration_scheduler._log_collection_alerts(
        setup.loaded, setup.instance, [definition], START + timedelta(minutes=11),
    )
    assert {call.args[4] for call in log.warning.call_args_list} == {"stale", "pending_children"}
    assert all(call.args[5] == {"request": 1} for call in log.warning.call_args_list)

    with Session(setup.engine) as session:
        session.add(CollectionAlertConfigDB(id=1, revision=1, options={"stale": False, "pending_children": False}))
        session.commit()
    log.reset_mock()
    integration_scheduler._log_collection_alerts(
        setup.loaded, setup.instance, [definition], START + timedelta(minutes=11),
    )
    log.warning.assert_not_called()


def test_stale_and_failed_alerts_retain_last_real_success(setup, monkeypatch):
    with Session(setup.engine) as session:
        set_imports(session, setup.definition)
    start = datetime.now(timezone.utc) - timedelta(minutes=16)
    execute(setup, start)
    response = Response()
    response.status_code, response._content = 503, b"synthetic error"
    monkeypatch.setattr(collector, "invoke_apiV3", lambda **kwargs: response)
    with pytest.raises(RuntimeError):
        execute(setup, start + timedelta(minutes=5))
    with Session(setup.engine) as session:
        monkeypatch.setattr(router, "db", SimpleNamespace(session=session))
        app = FastAPI()
        app.include_router(router.catalog)
        app.dependency_overrides[require_admin] = lambda: None
        with TestClient(app) as client:
            url = "/integrations/models/vra/instances/tenant/collection"
            item = client.get(url).json()["imports"][0]
            assert item["latest"]["status"] == "FAILED"
            assert item["last_success"]["status"] == "SUCCESS"
            assert {"failed", "stale"} <= set(item["alerts"])
            config = client.get("/integrations/collection-alerts").json()
            assert client.put("/integrations/collection-alerts", json={
                **config, "failed": False, "stale": False,
            }).status_code == 200
            assert not ({"failed", "stale"} & set(client.get(url).json()["imports"][0]["alerts"]))


def test_uninstrumented_collector_cannot_claim_incremental_coverage(setup):
    setup.loaded = replace(setup.loaded, package=replace(
        setup.loaded.package, collect=lambda *args, **kwargs: {"stored": 0},
    ))
    with pytest.raises(RuntimeError, match="did not instrument"):
        execute(setup)
    with Session(setup.engine) as session:
        assert session.scalars(select(CollectionStateDB)).all() == []
        assert session.scalars(select(CollectionRunDB)).one().status == "FAILED"


def test_http_error_is_audited_without_advancing_coverage(setup, monkeypatch):
    execute(setup)
    response = Response()
    response.status_code, response._content = 503, b"synthetic error"
    monkeypatch.setattr(collector, "invoke_apiV3", lambda **kwargs: response)
    with pytest.raises(RuntimeError, match="503"):
        execute(setup, START + timedelta(minutes=5))
    assert checkpoint(setup) == START
    with Session(setup.engine) as session:
        failed = session.scalars(select(CollectionRunDB).where(CollectionRunDB.status == "FAILED")).one()
        assert failed.metrics["inventory"]["inventory_http_errors"] == 1
        assert failed.metrics["inventory"]["inventory_http_requests"] == 1


def test_direct_collector_cannot_bypass_durable_update_runtime(setup):
    with Session(setup.engine) as session:
        with pytest.raises(ValueError, match="durable collection runtime"):
            setup.loaded.package.collect(session, definition=setup.definition, instance=setup.instance)
    assert setup.source.calls == []


def test_same_source_identity_is_isolated_between_instances(setup, monkeypatch):
    setup.source.documents["same"] = document("same")
    execute(setup)
    other = IntegrationInstance(id="other", name="other-mock", server=setup.instance.server)
    with Session(setup.engine) as session:
        session.add(IntegrationDB(integration_type="vra", id=other.id, name=other.name,
                                  server=other.server))
        session.flush()
        session.add(VraCredentialsDB(instance_id=other.id, user_name="unused", password="", token=""))
        session.commit()
    setup.source.documents["same"] = document("same", name="other-data")
    monkeypatch.setattr(collector, "get_vra_cred_values", lambda **kwargs: {
        "org_id": other.id, "server": other.server, "bearerToken": "synthetic",
    })
    runtime.execute_import(setup.engine, setup.loaded, other, setup.definition, now=START)
    with Session(setup.engine) as session:
        assert session.get(VraObjectDB, ("tenant", "deployment", "same")).data["name"] == "before"
        assert session.get(VraObjectDB, ("other", "deployment", "same")).data["name"] == "other-data"
        assert {state.instance_id for state in session.scalars(select(CollectionStateDB))} == {"tenant", "other"}
        assert len(session.scalars(select(CollectionWorkDB)).all()) == 4


def test_mock_bootstrap_reads_and_updates_package_credentials(setup, monkeypatch):
    if setup.engine.dialect.name != "postgresql":
        pytest.skip("Mock bootstrap uses PostgreSQL advisory locks")
    from cryptography.fernet import Fernet
    from instance import deployment
    from instance.integration_packages.vra import credentials, instances, secrets

    cipher = Fernet(Fernet.generate_key())
    auth = {"username": "OAP", "password": "old-password", "refresh_token": "old-token", "bearer_token": "bearer"}
    with Session(setup.engine) as session:
        credential = session.get(VraCredentialsDB, "tenant")
        credential.user_name = auth["username"]
        credential.password = secrets.encrypt_vra_secret(auth["password"])
        credential.token = secrets.encrypt_vra_secret(auth["refresh_token"])
        session.commit()
    monkeypatch.setenv("APP_TENANT", "test")
    monkeypatch.setattr(deployment, "locked_mock_url", lambda: setup.instance.server)
    monkeypatch.setattr(deployment, "get_mock_credentials", lambda: auth)
    monkeypatch.setattr(deployment, "_wait_for_mock", lambda *args: None)
    monkeypatch.setattr(instances, "test_connection", lambda values: "tenant")
    monkeypatch.setattr(credentials, "vraRenewToken", lambda **kwargs: auth["refresh_token"])
    monkeypatch.setattr(credentials, "vraGenerateBearerToken", lambda **kwargs: "bearer")
    monkeypatch.setattr(credentials, "vraGetOrgId", lambda **kwargs: "tenant")
    save = Mock(wraps=instances.save)
    monkeypatch.setattr(instances, "save", save)

    from instance.core import integration_packages
    mock_package = SimpleNamespace(
        model=SimpleNamespace(id="vcfa"), package=SimpleNamespace(mock_credential_policy=lambda *_: True),
    )
    monkeypatch.setattr(integration_packages, "load_integration_packages", lambda: [mock_package])
    with Session(setup.engine) as session:
        session.add(IntegrationDB(integration_type="vcfa", id="vcfa-one", name="vcfa",
                                  server=setup.instance.server))
        session.commit()
    deployment.bootstrap_mock(setup.engine, 5)
    save.assert_not_called()
    with Session(setup.engine) as session:
        assert session.get(IntegrationDB, ("vcfa", "vcfa-one")).server == setup.instance.server
    auth.update(password="new-password", refresh_token="new-token")
    deployment.bootstrap_mock(setup.engine, 5)
    assert save.call_count == 1
    with Session(setup.engine) as session:
        credential = session.get(VraCredentialsDB, "tenant")
        assert secrets.decrypt_vra_secret(credential.password) == "new-password"
        assert secrets.decrypt_vra_secret(credential.token) == "new-token"
        row = session.get(IntegrationDB, ("vcfa", "vcfa-one"))
        row.server = "http://other:8080"
        session.commit()
    with pytest.raises(RuntimeError, match="locked mock"):
        deployment.bootstrap_mock(setup.engine, 5)
    with Session(setup.engine) as session:
        row = session.get(IntegrationDB, ("vcfa", "vcfa-one"))
        row.server = setup.instance.server
        session.add(IntegrationDB(integration_type="unknown", id="unknown", name="unknown",
                                  server=setup.instance.server))
        session.commit()
    with pytest.raises(RuntimeError, match="locked mock"):
        deployment.bootstrap_mock(setup.engine, 5)
    with Session(setup.engine) as session:
        session.delete(session.get(IntegrationDB, ("unknown", "unknown")))
        session.delete(session.get(IntegrationDB, ("vra", "tenant")))
        session.commit()
    deployment.bootstrap_mock(setup.engine, 5)
    with Session(setup.engine) as session:
        assert session.get(IntegrationDB, ("vra", "tenant")) is not None
        assert session.get(IntegrationDB, ("vcfa", "vcfa-one")) is not None
        assert session.query(InstanceImportDB).filter_by(integration_type="vra", instance_id="tenant").count() == (
            len(setup.loaded.model.default_imports)
        )


def test_source_id_change_invalidates_cascaded_checkpoint_on_postgresql(setup, monkeypatch):
    if setup.engine.dialect.name != "postgresql":
        pytest.skip("This test exercises PostgreSQL foreign-key cascades")
    execute(setup)
    with Session(setup.engine) as session:
        session.get(IntegrationDB, ("vra", "tenant")).id = "changed-organization"
        session.commit()
        assert session.get(CollectionStateDB, (
            "vra", "changed-organization", runtime.import_key(setup.definition),
        )) is not None
    setup.instance = replace(setup.instance, id="changed-organization")
    monkeypatch.setattr(collector, "get_vra_cred_values", lambda **kwargs: {
        "org_id": setup.instance.id, "server": setup.instance.server, "bearerToken": "synthetic",
    })
    setup.source.calls.clear()
    with pytest.raises(runtime.CollectionConfigurationChanged):
        execute(setup, START + timedelta(minutes=5))
    assert setup.source.calls == []

