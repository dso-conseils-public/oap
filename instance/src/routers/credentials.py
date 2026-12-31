from fastapi import APIRouter, Body, HTTPException, Query
from fastapi_sqlalchemy import db

from instance.core.instance_imports import copying_manifest_imports, purge_instance_data
from instance.core.integration_catalog import InstanceField
from instance.core.integration_packages import InstanceFormDefaults, LoadedIntegrationPackage


def _values(body: object, fields: list[InstanceField]) -> dict[str, str]:
    declared = {"name": False, **{field.name: field.type == "password" for field in fields}}
    if not isinstance(body, dict) or body.keys() != declared.keys():
        raise HTTPException(422, "Le formulaire ne correspond pas aux champs du package.")
    result = {}
    for key, secret in declared.items():
        value = body[key]
        if not isinstance(value, str) or not (value if secret else value.strip()):
            raise HTTPException(422, f"Champ obligatoire : {key}.")
        result[key] = value if secret else value.strip()
    return result


def credentials_router(packages: list[LoadedIntegrationPackage]) -> APIRouter:
    router = APIRouter(prefix="/cred/integrations", tags=["credential"])
    admins = {item.model.id: (item.package.instances, item.model.instance_fields)
              for item in packages if item.package.instances is not None and item.model.instance_fields is not None}
    loaded = {item.model.id: item for item in packages}

    def resolve(model_id: str):
        if model_id not in admins:
            raise HTTPException(404, "Administration indisponible pour ce modèle.")
        return admins[model_id]

    def defaults(model_id: str, instance_id: str | None = None) -> InstanceFormDefaults:
        _, fields = resolve(model_id)
        provider = loaded[model_id].package.instance_defaults
        result = provider(db.session, instance_id) if provider else InstanceFormDefaults()
        names = {field.name for field in fields}
        if (not result.values.keys() <= names or not set(result.managed_fields) <= result.values.keys()
                or any(not isinstance(value, str) for value in result.values.values())):
            raise RuntimeError(f"Valeurs initiales des instances invalides pour {model_id}.")
        return result

    def form_values(model_id: str, body: object, instance_id: str | None = None) -> dict[str, str]:
        _, fields = resolve(model_id)
        initial = defaults(model_id, instance_id)
        if isinstance(body, dict):
            body = {**body, **{key: initial.values[key] for key in initial.managed_fields}}
        return _values(body, fields)

    @router.get("/{model_id}")
    def list_instances(model_id: str):
        admin, _ = resolve(model_id)
        return admin.list_instances(db.session)

    @router.get("/{model_id}/defaults")
    def instance_defaults(model_id: str, instance_id: str | None = None):
        _, fields = resolve(model_id)
        initial = defaults(model_id, instance_id)
        secrets = {field.name for field in fields if field.type == "password"}
        return {
            "values": {key: value for key, value in initial.values.items() if key not in secrets},
            "managed_fields": initial.managed_fields,
        }

    @router.post("/{model_id}/test")
    def test_connection(model_id: str, body: object = Body(...)):
        admin, fields = resolve(model_id)
        return {"account_key": admin.test_connection(form_values(model_id, body))}

    @router.get("/{model_id}/settings")
    def get_settings(model_id: str):
        package = loaded.get(model_id)
        if package is None or package.package.settings is None:
            raise HTTPException(404, "Configuration indisponible pour ce modèle.")
        return package.package.settings.get(db.session)

    @router.put("/{model_id}/settings")
    def save_settings(model_id: str, body: dict = Body(...)):
        package = loaded.get(model_id)
        if package is None or package.package.settings is None:
            raise HTTPException(404, "Configuration indisponible pour ce modèle.")
        return package.package.settings.save(db.session, body)

    @router.post("/{model_id}/{instance_id}/test")
    def test_saved_connection(model_id: str, instance_id: str):
        package = loaded.get(model_id)
        if package is None or package.package.test_saved_connection is None:
            raise HTTPException(404, "Test d'instance enregistré indisponible pour ce modèle.")
        return {"account_key": package.package.test_saved_connection(db.session, instance_id)}

    @router.post("/{model_id}")
    def create_instance(model_id: str, body: object = Body(...)):
        admin, fields = resolve(model_id)
        values = form_values(model_id, body)
        with copying_manifest_imports(db.session, loaded[model_id].model):
            return admin.save(db.session, values, None)

    @router.put("/{model_id}/{instance_id:path}")
    def update_instance(model_id: str, instance_id: str, body: object = Body(...)):
        admin, fields = resolve(model_id)
        return admin.save(db.session, form_values(model_id, body, instance_id), instance_id)

    @router.delete("/{model_id}/{instance_id:path}")
    def delete_instance(
        model_id: str, instance_id: str,
        purge: bool = Query(False, description="Supprimer aussi les données collectées de l'instance"),
    ):
        admin, _ = resolve(model_id)
        if purge:
            purge_instance_data(db.session, model_id, instance_id)
        admin.delete(db.session, instance_id)
        if purge:
            return {"message": "Instance supprimée ; données collectées supprimées."}
        return {"message": "Instance supprimée. Données conservées."}

    return router
