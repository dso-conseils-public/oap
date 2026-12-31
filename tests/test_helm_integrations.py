import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "oap-stack"
HELM = shutil.which("helm")
pytestmark = pytest.mark.skipif(HELM is None, reason="Helm is required")


def render(*arguments):
    result = subprocess.run(
        [HELM, "template", "demo", str(CHART), *arguments],
        capture_output=True, text=True, check=True,
    )
    return [document for document in yaml.safe_load_all(result.stdout) if document]


def test_helm_retains_the_database_and_identity_and_prepares_secrets_before_install_and_upgrade():
    resources = {(item["kind"], item["metadata"]["name"]): item["metadata"] for item in render()}
    for key in [("PersistentVolumeClaim", "demo-postgres-data"), ("ConfigMap", "demo-installation")]:
        assert resources[key]["annotations"] == {"helm.sh/resource-policy": "keep"}
    for kind in ("ServiceAccount", "Role", "RoleBinding", "ConfigMap", "Job"):
        hooks = resources[kind, "demo-prepare-secrets"]["annotations"]
        assert hooks["helm.sh/hook"] == "pre-install,pre-upgrade"
        assert hooks["helm.sh/hook-delete-policy"] == "before-hook-creation,hook-succeeded"
        assert all(name.startswith("helm.sh/") for name in hooks)
    assert "annotations" not in resources["Job", "demo-databases-1"]


def test_each_package_has_a_separate_collector():
    documents = render(
        "--set", "integrations.vcfa.image=vcfa:1",
        "--set", "integrations.other.image=other:1",
    )
    deployments = [item for item in documents if item["kind"] == "Deployment"]
    workers = [item for item in deployments if item["spec"]["template"]["spec"]["containers"][0]["name"] == "collector"]
    by_id = {}
    for item in workers:
        pod = item["spec"]["template"]["spec"]
        container = pod["containers"][0]
        package_id = next(env["value"] for env in container["env"] if env["name"] == "OAP_COLLECTOR_PACKAGE")
        by_id[package_id] = pod
    assert set(by_id) == {"vra", "vcfa", "other"}
    for package_id in ("vcfa", "other"):
        images = [item["image"] for item in by_id[package_id]["initContainers"]]
        assert f"{package_id}:1" in images
        assert ("other:1" if package_id == "vcfa" else "vcfa:1") not in images
    vra_inits = by_id["vra"].get("initContainers") or []
    assert not any(item["image"] in {"vcfa:1", "other:1"} for item in vra_inits)
    web = next(item for item in deployments if item["metadata"]["name"] == "demo-oap")
    assert {"vcfa:1", "other:1"} <= {item["image"] for item in web["spec"]["template"]["spec"]["initContainers"]}
    config = next(item for item in documents if item["kind"] == "ConfigMap" and item["metadata"]["name"] == "demo-oap-config")
    assert config["data"]["OAP_COLLECTOR_MODE"] == "external"
    assert config["data"]["OAP_DATABASE_STARTUP_TIMEOUT"] == "900"


def test_external_vra_package_is_rejected():
    result = subprocess.run(
        [HELM, "template", "demo", str(CHART), "--set", "integrations.vra.image=wrong:1"],
        capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "vra is built into OAP" in result.stderr


