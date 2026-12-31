from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from requests import ConnectionError as RequestsConnectionError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from instance.core import api_call_stats
from instance.src.db.models import ApiCallStatDB, IntegrationDB
from instance.src.tools import tools


@pytest.mark.parametrize(("path", "expected"), [
    ("/deployment/api/deployments/0f9a3c1e-7b2d-4c55-9a61-3e8f2d1b4c70/requests",
     "/deployment/api/deployments/{id}/requests"),
    ("/vco/api/workflows/0f9a3c1e-7b2d-4c55-9a61-3e8f2d1b4c70/executions/8a7480d38e535a9b018e5b6c1f2a0d11",
     "/vco/api/workflows/{id}/executions/{id}"),
    ("/iaas/api/machines/c3ab3b2d4c8f4d75-7f703c5265a63d87", "/iaas/api/machines/{id}"),
    ("/catalog/api/items/abc/versions/1.0.3", "/catalog/api/items/abc/versions/{id}"),
    ("/lcm/lcops/api/v2/environments", "/lcm/lcops/api/v2/environments"),
    ("/iaas/api/login", "/iaas/api/login"),
    ("/deployment/api/deployments/dep-acme-010007/requests", "/deployment/api/deployments/{id}/requests"),
    ("/event-broker/api/subscriptions/sub_1700000000000", "/event-broker/api/subscriptions/{id}"),
    ("/vco/api/packages/com.vmware.library.vc/", "/vco/api/packages/{id}"),
    ("/vco/api/catalog/System/WorkflowToken", "/vco/api/catalog/System/WorkflowToken"),
])
def test_identifiers_are_removed_from_endpoints(path, expected):
    assert api_call_stats.endpoint_template(path) == expected


def test_rows_stored_with_an_older_template_are_merged():
    engine = create_engine("sqlite://")
    ApiCallStatDB.__table__.create(engine)
    IntegrationDB.__table__.create(engine)
    hour = datetime(2026, 1, 5, 9, tzinfo=timezone.utc)
    with Session(engine) as session:
        session.add(IntegrationDB(integration_type="vra", id="i", name="VRA", server="https://vra.example"))
        session.add_all(
            ApiCallStatDB(
                hour=hour, host="vra.example", origin="collecte", instance_id="i", import_key="request",
                method="GET", endpoint=f"/deployment/api/deployments/dep-acme-{number}/requests",
                status_class="2xx", service="deployment", calls=calls, duration_ms=10, response_bytes=100,
            )
            for number, calls in (("000001", 2), ("000002", 3))
        )
        session.commit()
        report = api_call_stats.api_call_report(session, since=hour)
        metrics = api_call_stats.prometheus_metrics(session)
    (row,) = report["endpoints"]
    assert (row["endpoint"], row["calls"], row["duration_ms"]) == ("/deployment/api/deployments/{id}/requests", 5, 20)
    assert row["integration"] == "vra/VRA"
    assert report["integrations"] == ["vra/VRA"]
    requests = [line for line in metrics.splitlines() if line.startswith("oap_integration_api_requests_total{")]
    assert requests == [
        'oap_integration_api_requests_total{integration="vra/VRA",host="vra.example",service="deployment",method="GET",'
        'endpoint="/deployment/api/deployments/{id}/requests",origin="collecte",status="2xx"} 5'
    ]


def test_report_groups_by_instance_name_not_by_host():
    engine = create_engine("sqlite://")
    ApiCallStatDB.__table__.create(engine)
    IntegrationDB.__table__.create(engine)
    hour = datetime(2026, 1, 5, 9, tzinfo=timezone.utc)
    with Session(engine) as session:
        session.add_all([
            IntegrationDB(integration_type="vra", id="i1", name="VRA", server="https://mock:8443"),
            IntegrationDB(integration_type="vcfa", id="i2", name="VCFA", server="https://mock:8443"),
        ])
        # same URL host for both instances: the label must still separate them
        session.add_all(
            ApiCallStatDB(
                hour=hour, host="mock:8443", origin="collecte", instance_id=iid, import_key="request",
                method="GET", endpoint="/deployment/api/deployments/{id}/requests",
                status_class="2xx", service="deployment", calls=calls, duration_ms=10, response_bytes=100,
            )
            for iid, calls in (("i1", 7), ("i2", 3))
        )
        session.commit()
        report = api_call_stats.api_call_report(session, since=hour)
        filtered = api_call_stats.api_call_report(session, since=hour, integration="vcfa/VCFA")
        metrics = api_call_stats.prometheus_metrics(session)
    assert {(row["integration"], row["calls"]) for row in report["endpoints"]} == {("vra/VRA", 7), ("vcfa/VCFA", 3)}
    assert report["integrations"] == ["vcfa/VCFA", "vra/VRA"]
    (row,) = filtered["endpoints"]
    assert (row["integration"], row["calls"]) == ("vcfa/VCFA", 3)
    assert {line.split("{")[1].split(",")[0] for line in metrics.splitlines()
            if line.startswith("oap_integration_api_requests_total{")} == {
        'integration="vra/VRA"', 'integration="vcfa/VCFA"'}


def test_report_falls_back_to_host_when_no_instance():
    engine = create_engine("sqlite://")
    ApiCallStatDB.__table__.create(engine)
    IntegrationDB.__table__.create(engine)
    hour = datetime(2026, 1, 5, 9, tzinfo=timezone.utc)
    with Session(engine) as session:
        session.add(ApiCallStatDB(
            hour=hour, host="vra.example:8443", origin="hors collecte", instance_id="", import_key="",
            method="GET", endpoint="/iaas/api/login", status_class="2xx", service="iaas",
            calls=1, duration_ms=5, response_bytes=10,
        ))
        session.commit()
        report = api_call_stats.api_call_report(session, since=hour)
    (row,) = report["endpoints"]
    assert row["integration"] == "vra.example:8443"
    assert report["integrations"] == []


def test_report_attributes_host_only_calls_to_the_instance_name():
    engine = create_engine("sqlite://")
    ApiCallStatDB.__table__.create(engine)
    IntegrationDB.__table__.create(engine)
    hour = datetime(2026, 1, 5, 9, tzinfo=timezone.utc)
    with Session(engine) as session:
        session.add(IntegrationDB(integration_type="vra", id="i", name="VRA", server="https://vra.example:8443"))
        session.add(ApiCallStatDB(
            hour=hour, host="vra.example:8443", origin="hors collecte", instance_id="", import_key="",
            method="GET", endpoint="/iaas/api/login", status_class="2xx", service="iaas",
            calls=1, duration_ms=5, response_bytes=10,
        ))
        session.commit()
        report = api_call_stats.api_call_report(session, since=hour)
        filtered = api_call_stats.api_call_report(session, since=hour, integration="vra/VRA")
    (row,) = report["endpoints"]
    assert row["integration"] == "vra/VRA"
    assert report["integrations"] == ["vra/VRA"]
    assert filtered["total"]["calls"] == 1


def test_network_errors_are_counted_without_query_or_credentials(isolated_api_call_recorder, monkeypatch):
    def refuse(**kwargs):
        raise RequestsConnectionError("refused")

    monkeypatch.setattr(tools, "requests", SimpleNamespace(get=refuse))
    with pytest.raises(RequestsConnectionError):
        tools.invoke_apiV3("GET", "https://user:secret@vra.example:8443/iaas/api/projects?apiVersion=2021", {})
    (key, (calls, _, size)), = isolated_api_call_recorder.take().items()
    assert key[1:] == ("vra.example:8443", "hors collecte", "", "", "GET", "/iaas/api/projects", "erreur")
    assert (calls, size) == (1, 0)


def test_counters_accumulate_and_survive_a_failed_save(isolated_api_call_recorder):
    recorder = isolated_api_call_recorder
    engine = create_engine("sqlite://")
    hour = datetime(2026, 1, 5, 9, 41, tzinfo=timezone.utc)
    recorder.record("GET", "https://vra.example/iaas/api/projects", 200, 30, 100, when=hour)
    assert api_call_stats.flush_api_calls(engine) == 0
    ApiCallStatDB.__table__.create(engine)
    IntegrationDB.__table__.create(engine)
    recorder.record("GET", "https://vra.example/iaas/api/projects", 503, 10, 5, when=hour)
    assert api_call_stats.flush_api_calls(engine) == 2
    recorder.record("GET", "https://vra.example/iaas/api/projects", 200, 20, 50, when=hour)
    assert api_call_stats.flush_api_calls(engine) == 1
    with Session(engine) as session:
        rows = {row.status_class: (row.calls, row.duration_ms, row.response_bytes)
                for row in session.scalars(select(ApiCallStatDB))}
        report = api_call_stats.api_call_report(session, since=hour)
    assert rows == {"2xx": (2, 50, 150), "5xx": (1, 10, 5)}
    assert report["total"] == {"calls": 3, "errors": 1, "duration_ms": 60, "response_bytes": 155}

