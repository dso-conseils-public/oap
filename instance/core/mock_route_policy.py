import os
from collections.abc import Iterable
from typing import TYPE_CHECKING

from instance.core.runtime_mode import deployment_mode

if TYPE_CHECKING:
    from instance.core.integration_packages import LoadedIntegrationPackage


def is_mock_credential_request(
    method: str, path: str, packages: Iterable["LoadedIntegrationPackage"] = (),
) -> bool:
    if deployment_mode() == "mock":
        if (
            method == "GET" and path == "/cred/integrations/vra"
            or method == "POST" and path == "/cred/integrations/vra/test"
        ):
            return True
        prefix = "/cred/integrations/"
        if not path.startswith(prefix):
            return False
        model_id, separator, rest = path[len(prefix):].partition("/")
        if model_id == "vra":
            return False
        suffix = "/" + rest if separator else ""
        return any(
            loaded.model.id == model_id and loaded.package.mock_credential_policy is not None
            and loaded.package.mock_credential_policy(method, suffix)
            for loaded in packages
        )
    if os.environ.get("OAP_JSONB_MOCK_SCHEDULERS") != "true":
        return False
    if path == "/cred/integrations/vra":
        return method in {"GET", "POST"}
    if method == "POST":
        return path == "/cred/integrations/vra/test"
    return path.startswith("/cred/integrations/vra/") and method in {"PUT", "DELETE"}
