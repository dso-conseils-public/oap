"""Contrat d'environnement : les variables requises par le code doivent etre
fournies par le chart (Secret genere par le hook prepare_secrets.py ou ConfigMap),
sans quoi le pod plante au demarrage sur MKS alors que tout fonctionne en local.

Liste blanche OPTIONAL : variables lues avec valeur par defaut (os.environ.get).
Driver PostgreSQL : oap -> psycopg2, mock (vcfa_mock_server) -> psycopg v3.
"""

import base64
import importlib.util
import json
import re
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CHART = ROOT / "deploy" / "helm" / "oap-stack"
HOOK = CHART / "files" / "prepare_secrets.py"

OPTIONAL = {
    "OAP_ADMIN_PASSWORD",
    "OAP_ADMIN_PASSWORD_HASH",
    "OAP_ADMIN_USERNAME",
    "OAP_COLLECT_MAX_PARALLEL",
    "OAP_COLLECTOR_PACKAGE",
    "OAP_METRICS_TOKEN",
    "OAP_VRA_OBJECTS_MOCK_COLLECT",
    "PGOPTIONS",
    "POSTGRES_ADMIN_USERNAME",
    "POSTGRES_ADMIN_PASSWORD",
}

ENV_RE = re.compile(r'os\.environ(?:\.get)?\(\s*"([A-Z_]+)"')


def _code_env_vars() -> set[str]:
    found: set[str] = set()
    for path in (ROOT / "instance").rglob("*.py"):
        found.update(ENV_RE.findall(path.read_text(encoding="utf-8")))
    return found


def _hook_secret_keys() -> set[str]:
    # Cles declarees dans REQUIRED_KEYS / MOCK_SHARED_KEYS du hook (validation seule).
    text = HOOK.read_text(encoding="utf-8")
    return set(re.findall(r'"([A-Z_]+)"', text))


def _configmap_keys() -> set[str]:
    keys: set[str] = set()
    for path in CHART.glob("templates/config*.yaml"):
        in_data = False
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.match(r"^data:", line):
                in_data = True
                continue
            if in_data:
                m = re.match(r"^  ([A-Z_]+):", line)
                if m:
                    keys.add(m.group(1))
                elif line.strip() and not line.startswith(" "):
                    in_data = False
    return keys


def test_required_env_vars_are_provided_by_the_chart() -> None:
    required = _code_env_vars() - OPTIONAL
    provided = _hook_secret_keys() | _configmap_keys()
    missing = sorted(required - provided)
    assert not missing, (
        "Variables requises par le code mais non fournies par le chart "
        f"(Secret hook ou ConfigMap) : {missing}"
    )


def test_postgres_oap_secret_keys_are_declared() -> None:
    """Le compte de connexion unique PostgreSQL vient d'un secret externe : username+password."""
    hook = HOOK.read_text(encoding="utf-8")
    assert "postgres-oap" in hook
    assert '{"username", "password"}' in hook


def test_database_url_driver_matches_installed_driver() -> None:
    # La generation des DATABASE_URL vit dans le hook pre-install du depot.
    hook = (ROOT / "scripts" / "hooks" / "pre-install" / "35-secrets.py").read_text(encoding="utf-8")
    oap_req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    mock_req = (ROOT.parent / "vcfa_mock_server" / "app" / "requirements.txt").read_text(encoding="utf-8")
    assert 'driver = "psycopg2" if kind == "oap" else "psycopg"' in hook
    assert "psycopg2-binary" in oap_req, "oap utilise postgresql+psycopg2://"
    assert "psycopg[binary]" in mock_req and "psycopg2" not in mock_req, (
        "le mock utilise postgresql+psycopg:// (psycopg v3)"
    )


POSTGRES_OAP = json.dumps({"username": "postgres", "password": "postgres"})
PREVIOUS_OAP_ENV = {"DATABASE_URL": "postgresql+psycopg2://postgres:postgres@demo-postgresql:5432/oap",
                    "secret_key": "s" * 64, "OAP_FERNET_KEY": "f" * 44}


def _run_secrets_hook(monkeypatch, stored: dict[str, str]) -> tuple[dict[str, dict[str, str]], list[dict[str, str]]]:
    """Execute 35-secrets.py avec OKMS et Kubernetes simules : (Secrets K8s ecrits, ecritures OKMS)."""
    kube: dict[str, dict[str, str]] = {}
    writes: list[dict[str, str]] = []
    config = {"release": "demo", "namespace": "oap-demo", "postgresql": {"mode": "bundled"},
              "persistence": {"okmsPath": "oap/demo/deploiement"}}

    def set_kube_secret(_namespace, name, _type, data, *_args, **_kwargs):
        kube[name] = {key: base64.b64decode(value).decode() for key, value in data.items()}

    common = types.ModuleType("oapdeploy.common")
    common.load_config = lambda: config
    common.get_oap_okms_context = lambda _config: object()
    common.get_okms_secret = lambda _context, _path: dict(stored)
    common.set_tool_kube_secret = set_kube_secret
    kube_module = types.ModuleType("outils.kube")
    kube_module.convert_to_tool_base64 = lambda value: base64.b64encode(value.encode()).decode()
    okms_module = types.ModuleType("outils.okms")
    okms_module.set_okms_secret = lambda _context, _path, data: writes.append(dict(data))
    for name, module in (("oapdeploy.common", common), ("outils", types.ModuleType("outils")),
                         ("outils.kube", kube_module), ("outils.okms", okms_module)):
        monkeypatch.setitem(sys.modules, name, module)

    hook = ROOT / "scripts" / "hooks" / "pre-install" / "35-secrets.py"
    spec = importlib.util.spec_from_file_location("hook_35_secrets", hook)
    spec.loader.exec_module(importlib.util.module_from_spec(spec))
    return kube, writes


def test_secrets_hook_creates_admin_account_once(monkeypatch) -> None:
    kube, writes = _run_secrets_hook(monkeypatch, {})
    env = json.loads(writes[0]["oap_store_env"])
    assert env["OAP_ADMIN_USERNAME"] == "admin" and len(env["OAP_ADMIN_PASSWORD"]) == 32
    assert kube["demo-oap-secrets"] == env

    kube_again, writes_again = _run_secrets_hook(monkeypatch, writes[0])
    assert writes_again == []
    assert kube_again["demo-oap-secrets"] == env


def test_secrets_hook_completes_existing_value_and_keeps_password_hash(monkeypatch) -> None:
    _, writes = _run_secrets_hook(monkeypatch, {"postgres-oap": POSTGRES_OAP,
                                                "oap_store_env": json.dumps(PREVIOUS_OAP_ENV)})
    env = json.loads(writes[0]["oap_store_env"])
    assert env == {**PREVIOUS_OAP_ENV, "OAP_ADMIN_USERNAME": "admin", "OAP_ADMIN_PASSWORD": env["OAP_ADMIN_PASSWORD"]}

    hashed = {**PREVIOUS_OAP_ENV, "OAP_ADMIN_USERNAME": "ops", "OAP_ADMIN_PASSWORD_HASH": "$2b$12$" + "h" * 53}
    kube, writes = _run_secrets_hook(monkeypatch, {"postgres-oap": POSTGRES_OAP, "oap_store_env": json.dumps(hashed)})
    assert writes == []
    assert kube["demo-oap-secrets"] == hashed


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
