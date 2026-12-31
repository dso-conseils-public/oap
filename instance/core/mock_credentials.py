"""Read the configured mock credentials without exposing them to the browser.

Les credentials mock sont traités comme des credentials réels :
saisis via l'interface d'administration et stockés chiffrés en base.
"""


import os


def get_mock_credentials() -> dict[str, str]:
    """Retourne les credentials mock depuis les variables d'environnement."""
    keys = ("username", "password", "refresh_token", "bearer_token")
    env_names = {
        "username": "OAP_MOCK_USERNAME",
        "password": "OAP_MOCK_PASSWORD",
        "refresh_token": "OAP_MOCK_REFRESH_TOKEN",
        "bearer_token": "OAP_MOCK_BEARER_TOKEN",
    }
    data = {}
    for key in keys:
        value = os.environ.get(env_names[key], "")
        if not value.strip():
            raise ValueError(f"Variable d'environnement {env_names[key]} requise pour le mock")
        data[key] = value
    return data
