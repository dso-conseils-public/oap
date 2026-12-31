import os
import re


def load_env_if_local():
    """
    Charge le fichier .env seulement si on est en environnement local.

    Détection : si session_max_age_minutes n'existe pas, on est en local
    (en Terraform/K8s, elle est pushée via configMap)
    """
    if not os.environ.get("session_max_age_minutes"):
        from dotenv import load_dotenv
        load_dotenv()

    tenant = os.environ.get("APP_TENANT")
    if tenant and not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", tenant):
        raise ValueError("APP_TENANT must be a lowercase DNS label")
    if os.environ.get("OAP_JSONB_PROTOTYPE") == "true":
        from sqlalchemy.engine import make_url

        url = make_url(os.environ["DATABASE_URL"])
        if url.get_backend_name() != "postgresql" or url.host not in {
            "127.0.0.1", "localhost", "::1",
        }:
            raise ValueError("The JSONB prototype requires local PostgreSQL")
        return
    if tenant:
        # DATABASE_URL et secret_key sont fournis directement par l'environnement
        # (variables d'env en K8s via Secret, fichier .env en local).
        if not os.environ.get("DATABASE_URL"):
            raise ValueError("DATABASE_URL is required when APP_TENANT is set")
        if not os.environ.get("secret_key"):
            raise ValueError("secret_key is required when APP_TENANT is set")
