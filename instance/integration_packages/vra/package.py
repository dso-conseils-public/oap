from instance.core.integration_packages import IntegrationPackage
from instance.integration_packages.vra import credentials, instances
from instance.integration_packages.vra.collector import collect, publish_staged
from instance.integration_packages.vra.processors import apply_embedded_resources
from instance.integration_packages.vra.secrets import initialize_vra_secret_key

PACKAGE = IntegrationPackage(
    id="vra", collect=collect, publish_staged=publish_staged, instances=instances,
    full_child_coverage={"resource": "deployment", "request": "deployment"},
    apply_embedded_children=apply_embedded_resources,
    initialize=initialize_vra_secret_key,
    source_identity=credentials.collection_source_identity,
    test_saved_connection=instances.test_saved_connection,
)
