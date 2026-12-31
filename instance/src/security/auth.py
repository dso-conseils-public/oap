"""Authentification de l'unique compte administrateur (reprise d'oap-mandate).

Le compte provient des variables d'environnement OAP_ADMIN_USERNAME +
OAP_ADMIN_PASSWORD (ou OAP_ADMIN_PASSWORD_HASH, bcrypt) — en production via le
Secret Kubernetes. Sans compte configuré, l'application fonctionne en mode
anonyme seul et les routes d'administration répondent 403.
"""

from __future__ import annotations

import os
import secrets

import bcrypt
from fastapi import HTTPException, Request

from instance.src.tools.logger import get_api_logger
from instance.src.tools.session import SessionData

logger = get_api_logger()

ROLE_ADMIN = "admin"
ROLE_ANONYMOUS = "anonymous"


def _admin_username() -> str:
    return os.environ.get("OAP_ADMIN_USERNAME", "").strip()


def _admin_password() -> str:
    return os.environ.get("OAP_ADMIN_PASSWORD", "")


def _admin_password_hash() -> str:
    return os.environ.get("OAP_ADMIN_PASSWORD_HASH", "").strip()


def admin_enabled() -> bool:
    return bool(_admin_username() and (_admin_password() or _admin_password_hash()))


def check_admin_credentials(username: str, password: str) -> bool:
    name = _admin_username()
    if not name or not admin_enabled():
        return False
    username_ok = secrets.compare_digest(username.encode(), name.encode())
    password_hash = _admin_password_hash()
    if password_hash:
        try:
            password_ok = bcrypt.checkpw(password.encode(), password_hash.encode())
        except ValueError:
            logger.error("OAP_ADMIN_PASSWORD_HASH n'est pas un hash bcrypt valide (attendu : $2b$...).")
            password_ok = False
    else:
        password_ok = secrets.compare_digest(password.encode(), _admin_password().encode())
    return username_ok and password_ok


def current_session(request: Request) -> SessionData | None:
    return getattr(request.state, "session_data", None)


def get_role(request: Request) -> str:
    session = current_session(request)
    return ROLE_ADMIN if session and session.role == ROLE_ADMIN and admin_enabled() else ROLE_ANONYMOUS


def is_admin(request: Request) -> bool:
    return get_role(request) == ROLE_ADMIN


def require_admin(request: Request) -> SessionData:
    if not admin_enabled():
        raise HTTPException(
            status_code=403,
            detail="Administration désactivée : aucun compte administrateur n'est configuré "
            "(OAP_ADMIN_USERNAME + OAP_ADMIN_PASSWORD ou OAP_ADMIN_PASSWORD_HASH).",
        )
    session = current_session(request)
    if not session or session.role != ROLE_ADMIN:
        raise HTTPException(status_code=401, detail="Authentification administrateur requise.")
    return session


def actor(request: Request) -> str:
    session = current_session(request)
    who = session.username if session and session.role == ROLE_ADMIN else "anonyme"
    client = request.client.host if request.client else ""
    return f"{who}@{client}" if client else who
