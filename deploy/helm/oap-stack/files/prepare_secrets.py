"""Validate les Secrets Kubernetes requis par le chart (cles d'environnement
directes). Aucun secret n'est genere ni regenere ici : ils sont provisionnes
avant l'installation (hook pre-install du depot, depuis OKMS). Un secret
absent ou incomplet bloque l'installation avec un message explicite."""

import argparse
import base64
import json
import logging
import os

import requests

SERVICE_ACCOUNT = "/var/run/secrets/kubernetes.io/serviceaccount"

REQUIRED_KEYS = {
    "oap": {"DATABASE_URL", "secret_key", "OAP_FERNET_KEY"},
    "mock": {
        "DATABASE_URL", "MOCK_VRA_USERNAME", "MOCK_VRA_PASSWORD",
        "MOCK_VRA_REFRESH_TOKEN", "MOCK_VRA_BEARER_TOKEN",
        "OAP_MOCK_USERNAME", "OAP_MOCK_PASSWORD",
        "OAP_MOCK_REFRESH_TOKEN", "OAP_MOCK_BEARER_TOKEN",
    },
}
MOCK_SHARED_KEYS = (
    "OAP_MOCK_USERNAME", "OAP_MOCK_PASSWORD",
    "OAP_MOCK_REFRESH_TOKEN", "OAP_MOCK_BEARER_TOKEN",
)


class KubernetesApi:
    def __init__(self):
        with open(f"{SERVICE_ACCOUNT}/token", encoding="utf-8") as handle:
            self.token = handle.read().strip()
        self.namespace = open(f"{SERVICE_ACCOUNT}/namespace", encoding="utf-8").read().strip()
        self.host = f"https://{os.environ['KUBERNETES_SERVICE_HOST']}:{os.environ['KUBERNETES_SERVICE_PORT']}"

    def _request(self, method: str, path: str, payload=None):
        response = requests.request(
            method, f"{self.host}{path}",
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json",
                     "Content-Type": "application/json"},
            json=payload, timeout=30, verify=f"{SERVICE_ACCOUNT}/ca.crt",
        )
        return response.status_code, response.json() if response.content else None

    def get_secret(self, name: str):
        status, data = self._request("GET", f"/api/v1/namespaces/{self.namespace}/secrets/{name}")
        if status == 404:
            return None
        if status != 200:
            raise RuntimeError(f"GET secret {name}: HTTP {status}")
        return data


def required_keys(kind: str, plan: dict) -> set[str]:
    keys = set(REQUIRED_KEYS.get(kind, set()))
    if kind == "oap" and any(i.get("kind") == "mock" for i in plan["secrets"]):
        keys.update(MOCK_SHARED_KEYS)
    return keys


def validate(api: KubernetesApi, item: dict, plan: dict, log) -> None:
    name = item["name"]
    kind = item["kind"]
    secret = api.get_secret(name)
    if secret is None:
        raise RuntimeError(
            f"Secret '{name}' requis mais absent : le provisionner avant l'installation "
            "(hook pre-install du depot, depuis le secret OKMS consolide)."
        )
    present = set((secret.get("data") or {}).keys())
    missing = required_keys(kind, plan) - present
    if missing:
        raise RuntimeError(
            f"Secret '{name}' incomplet : cles manquantes {sorted(missing)}."
        )
    log.info(f"Secret {name}: present, cles valides")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log = logging.getLogger("prepare-secrets")
    plan = json.loads(os.environ["OAP_SECRET_PLAN"])
    api = KubernetesApi()

    installation = api._request("GET", f"/api/v1/namespaces/{api.namespace}/configmaps/{plan['installation']}")[1]
    if installation is not None:
        existing = installation.get("data", {})
        tenant = plan.get("tenant")
        if existing.get("tenant") not in (None, tenant):
            raise RuntimeError(f"Installation identity mismatch: existing tenant {existing.get('tenant')!r} != {tenant!r}")

    for item in plan["secrets"]:
        kind = item["kind"]
        if kind == "postgres-oap":
            secret = api.get_secret(item["name"])
            if secret is None:
                raise RuntimeError(
                    f"Secret compte PostgreSQL '{item['name']}' requis mais absent : le creer avant "
                    "l'installation avec les cles 'username' et 'password' (compte admin de la base)."
                )
            missing = {"username", "password"} - set((secret.get("data") or {}).keys())
            if missing:
                raise RuntimeError(
                    f"Secret compte PostgreSQL '{item['name']}' incomplet : cles manquantes "
                    f"{sorted(missing)} (attendu : 'username' et 'password')."
                )
            log.info(f"Secret compte PostgreSQL {item['name']}: present, cles valides")
        elif kind == "existing":
            secret = api.get_secret(item["name"])
            if secret is None:
                raise RuntimeError(f"Secret {item['name']} is required but missing")
            log.info(f"Secret {item['name']}: existing, verified")
        else:
            validate(api, item, plan, log)


if __name__ == "__main__":
    main()
