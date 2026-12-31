import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from instance import deployment
from instance.core.mock_route_policy import is_mock_credential_request
from instance.core.runtime_mode import (
    check_mock_request, is_allowed_mock_server, is_loopback_server,
)
from instance.integration_packages.vra.base_url import vra_base_url


@pytest.fixture
def locked_mock(monkeypatch):
    monkeypatch.setenv("OAP_DEPLOYMENT_MODE", "mock")
    monkeypatch.setenv("OAP_LOCKED_MOCK_URL", "http://demo-mock:8080")
    monkeypatch.delenv("OAP_JSONB_MOCK_SCHEDULERS", raising=False)
    monkeypatch.delenv("OAP_JSONB_PROTOTYPE", raising=False)


def test_locked_mock_accepts_only_its_service(locked_mock):
    assert vra_base_url("demo-mock:8080") == "http://demo-mock:8080"
    assert is_allowed_mock_server("http://demo-mock:8080")
    check_mock_request("http://demo-mock:8080/iaas/api/login")
    for url in ("http://other:8080", "http://localhost:8080", "https://demo-mock:8080",
                "http://demo-mock:8081", "http://user:pass@demo-mock:8080"):
        with pytest.raises(ValueError):
            vra_base_url(url)
        with pytest.raises(ValueError):
            check_mock_request(url + "/iaas/api/login")
        assert not is_allowed_mock_server(url)


def test_loopback_http_is_a_local_server_in_any_mode(monkeypatch):
    # mode real (ni mock ni switch de dev) : un serveur en boucle locale reste un serveur local
    monkeypatch.setenv("OAP_DEPLOYMENT_MODE", "real")
    monkeypatch.delenv("OAP_LOCKED_MOCK_URL", raising=False)
    monkeypatch.delenv("OAP_JSONB_MOCK_SCHEDULERS", raising=False)
    monkeypatch.delenv("OAP_JSONB_PROTOTYPE", raising=False)
    assert not is_allowed_mock_server("http://127.0.0.1:8080")
    for url in ("http://127.0.0.1:8080", "http://localhost:8080", "http://[::1]:8080"):
        assert is_loopback_server(url)
    for url in ("https://127.0.0.1:8080", "http://vcfa.example", "http://user:pass@127.0.0.1:8080",
                "http://127.0.0.1:8080/path", "http://127.0.0.1:99999"):
        assert not is_loopback_server(url)


def test_local_stack_launcher_runs_oap_in_real_mode_without_embedded_scheduler():
    # Garde-fou : le launcher de la stack locale ne doit pas retomber en mode mock
    # (VCFA exige HTTPS hors mock/loopback) ni faire collecter l'app embarquée en même
    # temps que les collecteurs dédiés (double collecte du même import, verrous, ticks
    # interminables -> « max number of running instances reached »).
    launch = Path(__file__).resolve().parents[2] / ".vscode" / "launch.json"
    config = json.loads(re.sub(r"//.*", "", launch.read_text(encoding="utf-8")))
    by_name = {item["name"]: item for item in config["configurations"]}
    compound = next(item for item in config["compounds"] if item["name"] == "Stack OAP locale (6 terminaux)")
    oap = by_name[compound["configurations"][1]]
    assert oap["name"] == "OAP local (real)"
    assert oap["env"]["OAP_DEPLOYMENT_MODE"] == "real"
    assert oap["env"]["OAP_COLLECTOR_MODE"] == "external"
    collectors = [by_name[name] for name in compound["configurations"] if name.startswith("Collecteur")]
    assert {c["envFile"].rsplit("/", 1)[-1] for c in collectors} == {"collector-vra.env", "collector.env"}


def test_locked_mock_target_is_required_and_cannot_include_a_path(locked_mock, monkeypatch):
    for target in ("", "http://demo-mock:8080/api", "http://demo-mock:8080?redirect=x"):
        monkeypatch.setenv("OAP_LOCKED_MOCK_URL", target)
        with pytest.raises(ValueError):
            vra_base_url("demo-mock:8080")


def test_locked_mock_integration_is_not_editable(locked_mock):
    assert is_mock_credential_request("GET", "/cred/integrations/vra")
    assert is_mock_credential_request("POST", "/cred/integrations/vra/test")
    assert not is_mock_credential_request("POST", "/cred/integrations/vra")
    assert not is_mock_credential_request("PUT", "/cred/integrations/vra/id")
    assert not is_mock_credential_request("DELETE", "/cred/integrations/vra/id")


def test_locked_mock_routes_require_an_explicit_package_policy(locked_mock):
    def policy(method, suffix):
        return method == "POST" and suffix == "/saved/test"

    packages = [
        SimpleNamespace(model=SimpleNamespace(id="example"),
                        package=SimpleNamespace(mock_credential_policy=policy)),
        SimpleNamespace(model=SimpleNamespace(id="vra"),
                        package=SimpleNamespace(mock_credential_policy=lambda method, suffix: True)),
    ]
    assert is_mock_credential_request("POST", "/cred/integrations/example/saved/test", packages)
    assert not is_mock_credential_request("GET", "/cred/integrations/example/saved/test", packages)
    assert not is_mock_credential_request("POST", "/cred/integrations/example2/saved/test", packages)
    assert not is_mock_credential_request("POST", "/cred/integrations/example/saved/test")
    assert not is_mock_credential_request("DELETE", "/cred/integrations/vra/id", packages)


def test_wait_for_database_retries_a_transient_connection_error(monkeypatch):
    attempts = 0

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, _):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OperationalError("SELECT 1", {}, OSError("database unavailable"))

    class Engine:
        def connect(self):
            return Connection()

    monkeypatch.setattr(deployment.time, "monotonic", lambda: 0)
    monkeypatch.setattr(deployment.time, "sleep", lambda _: None)

    deployment.wait_for_database(Engine(), 10)

    assert attempts == 2


def test_wait_for_database_reports_failure_at_the_deadline(monkeypatch):
    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, _):
            raise OperationalError("SELECT 1", {}, OSError("database unavailable"))

    class Engine:
        def connect(self):
            return Connection()

    monkeypatch.setattr(deployment.time, "monotonic", lambda: 0)

    with pytest.raises(RuntimeError, match="before the deadline"):
        deployment.wait_for_database(Engine(), 0)
