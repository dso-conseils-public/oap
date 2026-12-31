import base64
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "oap-stack" / "files" / "prepare_secrets.py"
spec = importlib.util.spec_from_file_location("prepare_secrets", SCRIPT)
prepare_secrets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare_secrets)

OAP_KEYS = {"DATABASE_URL", "secret_key", "OAP_FERNET_KEY", "OAP_MOCK_USERNAME", "OAP_MOCK_PASSWORD",
            "OAP_MOCK_REFRESH_TOKEN", "OAP_MOCK_BEARER_TOKEN"}
MOCK_KEYS = {"DATABASE_URL", "MOCK_VRA_USERNAME", "MOCK_VRA_PASSWORD",
             "MOCK_VRA_REFRESH_TOKEN", "MOCK_VRA_BEARER_TOKEN",
             "OAP_MOCK_USERNAME", "OAP_MOCK_PASSWORD",
             "OAP_MOCK_REFRESH_TOKEN", "OAP_MOCK_BEARER_TOKEN"}


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def seed() -> dict:
    return {
        "demo-postgres-oap": {"data": {"username": b64("postgres"), "password": b64("postgres")}},
        "demo-oap-secrets": {"data": {k: b64(f"v-{k}") for k in OAP_KEYS}},
        "demo-mock-secrets": {"data": {k: b64(f"v-{k}") for k in MOCK_KEYS}},
    }


PLAN = {
    "tenant": "demo",
    "installation": "demo-installation",
    "labels": {"app.kubernetes.io/part-of": "oap-stack"},
    "secrets": [
        {"name": "demo-oap-secrets", "kind": "oap"},
        {"name": "demo-mock-secrets", "kind": "mock"},
        {"name": "demo-postgres-oap", "kind": "postgres-oap"},
    ],
}


class FakeApi:
    def __init__(self):
        self.secrets = seed()
        self.namespace = "test"

    def get_secret(self, name):
        return self.secrets.get(name)

    def _request(self, method, path):
        return 200, None


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("OAP_SECRET_PLAN", json.dumps(PLAN))
    fake = FakeApi()
    monkeypatch.setattr(prepare_secrets, "KubernetesApi", lambda: fake)
    return fake


def test_all_secrets_valid(api):
    prepare_secrets.main()


def test_oap_secret_requires_mock_keys_in_mock_mode(api):
    del api.secrets["demo-oap-secrets"]["data"]["OAP_MOCK_PASSWORD"]
    with pytest.raises(RuntimeError, match="incomplet"):
        prepare_secrets.main()


def test_mock_secret_missing_fails(api):
    del api.secrets["demo-mock-secrets"]
    with pytest.raises(RuntimeError, match="requis mais absent"):
        prepare_secrets.main()


def test_postgres_oap_secret_missing_fails(api):
    del api.secrets["demo-postgres-oap"]
    with pytest.raises(RuntimeError, match="requis mais absent"):
        prepare_secrets.main()


def test_postgres_oap_secret_incomplete_fails(api):
    del api.secrets["demo-postgres-oap"]["data"]["password"]
    with pytest.raises(RuntimeError, match="incomplet"):
        prepare_secrets.main()


def test_hook_never_generates():
    """Le hook chart ne genere plus rien : aucune valeur aleatoire, aucune creation."""
    text = SCRIPT.read_text(encoding="utf-8")
    assert "random" not in text
    assert "create_secret" not in text
    assert "replace_secret" not in text
