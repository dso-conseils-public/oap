from datetime import datetime
from dataclasses import replace
from unittest.mock import MagicMock

import pytest
from apscheduler.jobstores.memory import MemoryJobStore
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from instance.core.integration_catalog import IntegrationModel
from instance.core.integration_packages import (
    CollectionSourceIdentity,
    IntegrationInstance,
    IntegrationPackage,
    LoadedIntegrationPackage,
)
from instance.integration_packages.vra.base_url import vra_base_url
from instance.src.db.models import (
    CollectionAlertConfigDB, CollectionRunDB, CollectionStageDB, CollectionStateDB,
    CollectionWorkDB, InstanceImportDB, IntegrationDB,
)
from instance.src.externalservices import integration_scheduler
from instance.src.tools import scheduler as scheduler_module
from instance.src.tools.scheduler import scheduler


def test_historical_jobs_are_not_registered():
    assert scheduler.get_jobs() == []


def test_mock_vra_base_url_only_accepts_local_servers(monkeypatch):
    monkeypatch.setenv("OAP_JSONB_MOCK_SCHEDULERS", "true")
    assert vra_base_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080"
    assert vra_base_url("127.0.0.1:8080") == "http://127.0.0.1:8080"
    assert vra_base_url("localhost:8080") == "http://localhost:8080"
    with pytest.raises(ValueError, match="only accepts"):
        vra_base_url("https://remote.example")


def test_vra_clients_use_each_account_server(monkeypatch):
    monkeypatch.delenv("OAP_JSONB_MOCK_SCHEDULERS", raising=False)
    assert vra_base_url("vra.example") == "https://vra.example"
    assert vra_base_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080"


def test_mock_scheduler_uses_isolated_jobs(monkeypatch):
    monkeypatch.delenv("OAP_VRA_OBJECTS_MOCK_COLLECT", raising=False)
    mock_scheduler = MagicMock()
    monkeypatch.setattr(scheduler_module, "scheduler", mock_scheduler)
    scheduler_module.configure_jsonb_mock_scheduler(())
    assert isinstance(mock_scheduler.configure.call_args.kwargs["jobstores"]["default"], MemoryJobStore)
    mock_scheduler.remove_job.assert_not_called()
    mock_scheduler.add_job.assert_not_called()


def test_vra_object_collection_is_opt_in_for_mock_scheduler(monkeypatch):
    mock_scheduler = MagicMock()
    monkeypatch.setattr(scheduler_module, "scheduler", mock_scheduler)
    monkeypatch.setenv("OAP_VRA_OBJECTS_MOCK_COLLECT", "true")
    packages = [_loaded_package("vra", MagicMock())]
    scheduler_module.configure_jsonb_mock_scheduler(packages)
    assert mock_scheduler.add_job.call_args.args[0] is integration_scheduler.sched_collect_integration_objects
    assert mock_scheduler.add_job.call_args.kwargs["id"] == "collect_integration_objects"
    assert mock_scheduler.add_job.call_args.kwargs["kwargs"]["packages"] == tuple(packages)
    assert mock_scheduler.add_job.call_args.kwargs["max_instances"] == 1


def test_dedicated_collector_initializes_and_schedules_only_its_package(monkeypatch):
    from instance import collector

    engine = create_engine("sqlite://")
    vra = _loaded_package("vra", MagicMock())
    vcfa = _loaded_package("vcfa", MagicMock())
    initialize = MagicMock()
    configure = MagicMock()
    scheduler = MagicMock()
    startup = []
    monkeypatch.setenv("OAP_COLLECTOR_MODE", "external")
    monkeypatch.setenv("OAP_COLLECTOR_PACKAGE", "vcfa")
    monkeypatch.setenv("OAP_DATABASE_STARTUP_TIMEOUT", "73")
    monkeypatch.delenv("APP_TENANT", raising=False)
    monkeypatch.setattr(collector, "engine", engine)
    monkeypatch.setattr(collector, "load_integration_packages_cached", lambda: [vra, vcfa])
    monkeypatch.setattr(collector, "wait_for_database", lambda actual_engine, timeout: startup.append(
        ("database", actual_engine, timeout),
    ))
    monkeypatch.setattr(collector, "verify_tenant_identity", lambda connection: startup.append(
        ("identity", connection.dialect.name),
    ))
    monkeypatch.setattr(collector, "initialize_integration_packages", initialize)
    monkeypatch.setattr(collector, "configure_integration_scheduler", configure)
    monkeypatch.setattr(collector, "scheduler", scheduler)
    collector.startup_event()
    assert startup == [("database", engine, 73), ("identity", "sqlite")]
    assert initialize.call_args.args[0] == [vcfa]
    configure.assert_called_once_with([vcfa])
    scheduler.start.assert_called_once()
    engine.dispose()


def test_dedicated_collector_database_wait_failure_blocks_startup(monkeypatch):
    from instance import collector

    engine = create_engine("sqlite://")
    loaded = _loaded_package("vcfa", MagicMock())
    initialize = MagicMock()
    scheduler = MagicMock()
    monkeypatch.setenv("OAP_COLLECTOR_MODE", "external")
    monkeypatch.setenv("OAP_COLLECTOR_PACKAGE", "vcfa")
    monkeypatch.delenv("APP_TENANT", raising=False)
    monkeypatch.setattr(collector, "engine", engine)
    monkeypatch.setattr(collector, "load_integration_packages_cached", lambda: [loaded])
    wait_for_database = MagicMock(
        side_effect=RuntimeError("Database did not become available before the deadline"),
    )
    monkeypatch.setattr(collector, "wait_for_database", wait_for_database)
    monkeypatch.setattr(collector, "initialize_integration_packages", initialize)
    monkeypatch.setattr(collector, "scheduler", scheduler)

    with pytest.raises(RuntimeError, match="Database did not become available"):
        collector.startup_event()

    wait_for_database.assert_called_once_with(engine, 900)
    initialize.assert_not_called()
    scheduler.start.assert_not_called()
    engine.dispose()


def test_dedicated_collector_rejects_an_invalid_database_startup_timeout(monkeypatch):
    from instance import collector

    engine = create_engine("sqlite://")
    load_packages = MagicMock()
    wait_for_database = MagicMock()
    monkeypatch.setenv("OAP_COLLECTOR_MODE", "external")
    monkeypatch.setenv("OAP_COLLECTOR_PACKAGE", "vcfa")
    monkeypatch.setenv("OAP_DATABASE_STARTUP_TIMEOUT", "0")
    monkeypatch.setattr(collector, "engine", engine)
    monkeypatch.setattr(collector, "load_integration_packages_cached", load_packages)
    monkeypatch.setattr(collector, "wait_for_database", wait_for_database)

    with pytest.raises(RuntimeError, match="OAP_DATABASE_STARTUP_TIMEOUT"):
        collector.startup_event()

    load_packages.assert_not_called()
    wait_for_database.assert_not_called()
    engine.dispose()


def test_dedicated_collector_refuses_unknown_package_or_embedded_mode(monkeypatch):
    from instance import collector

    engine = create_engine("sqlite://")
    wait_for_database = MagicMock()
    monkeypatch.setattr(collector, "engine", engine)
    monkeypatch.setattr(collector, "wait_for_database", wait_for_database)
    monkeypatch.delenv("APP_TENANT", raising=False)
    monkeypatch.setenv("OAP_COLLECTOR_PACKAGE", "unknown")
    monkeypatch.setenv("OAP_COLLECTOR_MODE", "embedded")
    with pytest.raises(RuntimeError, match="OAP_COLLECTOR_MODE"):
        collector.startup_event()
    monkeypatch.setenv("OAP_COLLECTOR_MODE", "external")
    monkeypatch.setattr(collector, "load_integration_packages_cached", lambda: [])
    with pytest.raises(RuntimeError, match="No collector"):
        collector.startup_event()
    wait_for_database.assert_not_called()
    engine.dispose()


def test_vra_scheduler_records_log_with_parameterized_cleanup(monkeypatch):
    session = MagicMock()
    session.__enter__.return_value = session
    monkeypatch.setattr(integration_scheduler, "Session", lambda engine: session)
    integration_scheduler.sched_log_to_db("instance'quoted", datetime.now(), "SUCCESS", "ok")
    session.add.assert_called_once()
    assert session.execute.call_count == 2
    for call in session.execute.call_args_list:
        assert call.args[1] == {"sched_id": "instance'quoted"}
    session.commit.assert_called_once()


def test_package_instance_alerts_are_logged_even_when_collection_alerts_are_disabled(monkeypatch):
    engine = create_engine("sqlite://")
    IntegrationDB.__table__.create(engine)
    CollectionAlertConfigDB.__table__.create(engine)
    with Session(engine) as session:
        session.add(IntegrationDB(integration_type="example", id="one", name="one", server="https://example"))
        session.add(CollectionAlertConfigDB(id=1, revision=1, options={"stale": False, "pending_children": False}))
        session.commit()
    loaded = _loaded_package("example", MagicMock())
    loaded = replace(loaded, package=replace(loaded.package, instance_alerts=lambda session, row: ["token expires"]))
    logger = MagicMock()
    monkeypatch.setattr(integration_scheduler, "get_engine", lambda: engine)
    monkeypatch.setattr(integration_scheduler, "logger", logger)
    integration_scheduler._log_collection_alerts(
        loaded, IntegrationInstance(id="one", name="one", server="https://example"), [], datetime.now(),
    )
    logger.warning.assert_called_once_with("%s integration %s: %s", "example", "one", "token expires")
    engine.dispose()


def _loaded_package(model_id, collect):
    model = IntegrationModel.model_validate({
        "manifest_version": 1, "id": model_id, "version": "1.0.0", "name": model_id,
        "icon": model_id, "description": model_id, "package_api": 1,
        "default_imports": [{
            "name": "Default", "method": "GET", "path": "/default",
            "schedule": "* * * * *", "object_type": "item", "id_field": "id",
        }],
        "object_types": [{"id": "item", "name": "Items"}],
    })
    return LoadedIntegrationPackage(
        model=model,
        package=IntegrationPackage(
            id=model_id, collect=collect,
            source_identity=lambda session, instance: CollectionSourceIdentity(scope=(), credentials=()),
        ),
    )


def _instance_imports(integration_type, instance_id, *definitions):
    return [
        InstanceImportDB(
            integration_type=integration_type, instance_id=instance_id, position=position,
            state="active", revision=1, definition=definition,
        )
        for position, definition in enumerate(definitions)
    ]


def test_integration_scheduler_runs_the_active_imports_of_each_instance(monkeypatch):
    # séquentiel épinglé : sqlite:// non partagé ne supporte pas des workers parallèles
    monkeypatch.setenv("OAP_COLLECT_MAX_PARALLEL", "1")
    engine = create_engine("sqlite://")
    IntegrationDB.__table__.create(engine)
    InstanceImportDB.__table__.create(engine)
    CollectionRunDB.__table__.create(engine)
    CollectionStageDB.__table__.create(engine)
    CollectionStateDB.__table__.create(engine)
    CollectionAlertConfigDB.__table__.create(engine)
    CollectionWorkDB.__table__.create(engine)
    configured = {"name": "Configured", "method": "GET", "path": "/configured",
                  "schedule": "* * * * *", "object_type": "item", "id_field": "id"}
    with Session(engine) as session:
        for integration_type, identity in (("alpha", "a-1"), ("alpha", "a-2"), ("beta", "b-1"), ("broken", "x-1")):
            session.add(IntegrationDB(
                integration_type=integration_type, id=identity,
                name=identity, server="http://127.0.0.1:8080",
            ))
        session.add_all(_instance_imports("alpha", "a-1", configured, {
            "name": "Catalogue only", "method": "GET", "path": "/other", "schedule": "* * * * *", "id_field": "id",
        }))
        second = _instance_imports("alpha", "a-2", configured, {**configured, "name": "Suspended", "path": "/suspended"})
        second[1].state = "suspended"
        session.add_all(second)
        session.add_all(_instance_imports("beta", "b-1", {**configured, "name": "Default", "path": "/default"}))
        session.add_all(_instance_imports("broken", "x-1", {"invalid": True}))
        session.commit()

    def collect_alpha(session, *, definition, instance):
        if instance.id == "a-2":
            raise RuntimeError("source unavailable")
        return {"stored": 1}

    alpha = MagicMock(side_effect=collect_alpha)
    beta = MagicMock(return_value={"stored": 2})
    broken = MagicMock()
    packages = [
        _loaded_package("broken", broken),
        _loaded_package("alpha", alpha),
        _loaded_package("catalogue", None),
        _loaded_package("beta", beta),
    ]
    monkeypatch.setattr(integration_scheduler, "get_engine", lambda: engine)
    logs = MagicMock()
    monkeypatch.setattr(integration_scheduler, "sched_log_to_db", logs)

    integration_scheduler.sched_collect_integration_objects("collect", packages)

    broken.assert_not_called()
    assert [(call.kwargs["instance"].id, call.kwargs["definition"].path) for call in alpha.call_args_list] == [
        ("a-1", "/configured"), ("a-2", "/configured"),
    ]
    assert alpha.call_args.kwargs["instance"] == IntegrationInstance(
        id="a-2", name="a-2", server="http://127.0.0.1:8080"
    )
    assert beta.call_args.kwargs["definition"].path == "/default"
    assert sorted((call.args[0], call.args[2]) for call in logs.call_args_list) == [
        ("collect_alpha_a-1_Configured", "SUCCESS"),
        ("collect_alpha_a-2_Configured", "FAILED"),
        ("collect_beta_b-1_Default", "SUCCESS"),
    ]

    with Session(engine) as session:
        for row in session.query(InstanceImportDB).filter_by(integration_type="alpha"):
            row.state = "suspended"
        session.commit()
    alpha.reset_mock()
    integration_scheduler.sched_collect_integration_objects("collect", packages)
    alpha.assert_not_called()
    engine.dispose()


def test_scheduler_runs_models_of_one_instance_in_parallel_when_enabled(monkeypatch, tmp_path):
    import threading

    # fichier + busy-timeout : sqlite en mémoire partagée n'autorise pas deux écritures concurrentes
    engine = create_engine(
        f"sqlite:///{tmp_path}/parallel.db",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    for table in (IntegrationDB, InstanceImportDB, CollectionRunDB, CollectionStageDB,
                  CollectionStateDB, CollectionAlertConfigDB, CollectionWorkDB):
        table.__table__.create(engine)
    with Session(engine) as session:
        session.add(IntegrationDB(
            integration_type="alpha", id="a-1", name="a-1", server="http://127.0.0.1:8080",
        ))
        session.add_all(_instance_imports(
            "alpha", "a-1",
            {"name": "One", "method": "GET", "path": "/one",
             "schedule": "* * * * *", "object_type": "item", "id_field": "id"},
            {"name": "Two", "method": "GET", "path": "/two",
             "schedule": "* * * * *", "object_type": "item", "id_field": "id"},
        ))
        session.commit()

    barrier = threading.Barrier(2)

    def collect(session, *, definition, instance):
        barrier.wait(timeout=10)  # ne passe que si les deux imports tournent en même temps
        return {"stored": 1}

    loaded = _loaded_package("alpha", collect)
    monkeypatch.setattr(integration_scheduler, "get_engine", lambda: engine)
    logs = MagicMock()
    monkeypatch.setattr(integration_scheduler, "sched_log_to_db", logs)
    monkeypatch.setenv("OAP_COLLECT_MAX_PARALLEL", "2")

    integration_scheduler.sched_collect_integration_objects("collect", [loaded])

    assert logs.call_count == 2
    assert all(call.args[2] == "SUCCESS" for call in logs.call_args_list)
    engine.dispose()
