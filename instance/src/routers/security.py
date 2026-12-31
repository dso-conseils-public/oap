import time
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse

from instance.src.security.auth import (
    ROLE_ADMIN,
    admin_enabled,
    check_admin_credentials,
    get_role,
)
from instance.src.tools.logger import get_api_logger
from instance.src.tools.session import SessionData, backend, cookie, verifier


BASE_PATH = Path(__file__).resolve().parent.parent.parent  # base path is instance
AUTH_FRONTEND_PATH = BASE_PATH.parent / "frontend" / "dist" / "authentication" / "browser"


security = APIRouter(tags=["security"])
logger = get_api_logger()

# Rate-limit du login : 5 échecs par client pendant 300 s (repris d'oap-mandate).
MAX_LOGIN_FAILURES = 5
LOGIN_FAILURE_WINDOW_SECONDS = 300
_login_failures: dict[str, deque[float]] = defaultdict(deque)


def _client(request: Request) -> str:
    return request.client.host if request.client else "inconnu"


def _recent_failures(client: str) -> deque[float]:
    attempts = _login_failures[client]
    while attempts and time.monotonic() - attempts[0] > LOGIN_FAILURE_WINDOW_SECONDS:
        attempts.popleft()
    return attempts


def _validate_next_url(value: str) -> str:
    try:
        parts = urlsplit(value)
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Invalid return URL") from error
    path = unquote(parts.path)
    if (
        parts.scheme or parts.netloc or not path.startswith("/")
        or path.startswith("//") or "\\" in path
        or any(ord(char) < 32 for char in value)
        or any(ord(char) < 32 for char in path)
    ):
        raise HTTPException(status_code=400, detail="Invalid return URL")
    return value


@security.get("/auth/{resource:path}", include_in_schema=False)
def auth_frontend(resource: str):
    build_dir = AUTH_FRONTEND_PATH.resolve()
    if resource in ("", "login"):

        requested = (build_dir / "index.html").resolve()
        if not requested.is_relative_to(build_dir) or not requested.is_file():
            return PlainTextResponse("Angular authentication build not found", status_code=503)
        return FileResponse(requested, headers={"Cache-Control": "private, no-cache"})
    requested = (build_dir / resource).resolve()
    if (
        not requested.is_relative_to(build_dir)
        or requested.suffix not in (".js", ".css", ".svg")
        or not requested.is_file()
    ):
        return PlainTextResponse("Not found", status_code=404)
    return FileResponse(requested, headers={"Cache-Control": "private, no-cache"})


#########  Session handle  ##########

#   VERIFICATION
@security.get("/whoami")
async def whoami(request: Request, session_data: SessionData | None = Depends(verifier)):
    role = get_role(request)
    return {
        "role": role,
        "username": session_data.username if role == ROLE_ADMIN and session_data else None,
        "admin_enabled": admin_enabled(),
    }


#   DELETION
@security.get("/logout")
async def logout(session_id: UUID = Depends(cookie)):
    # La racine est anonyme : on renvoie vers l'application, pas vers /login.
    response = RedirectResponse(url="/app/", status_code=302)
    if session_id:
        await backend.delete(session_id)
        cookie.delete_from_response(response)
    return response


#########  Session handle end  ##########


@security.get("/login")
async def login(
    request: Request,
    error: bool = False,
    nextUrl: str = "/app/",
    session_data: SessionData | None = Depends(verifier),
):
    nextUrl = _validate_next_url(nextUrl)
    if session_data:
        return RedirectResponse("/app/", status_code=302)

    return RedirectResponse(
        f"/auth/login?error={'true' if error else 'false'}&nextUrl={quote(nextUrl, safe='')}",
        status_code=302,
    )


@security.post("/login")
async def sign_in(
    request: Request,
    username_input: str = Form(None),
    password_input: str = Form(None),
    nextUrl: str = Form("/app/"),
    session_data: SessionData | None = Depends(verifier),
):
    nextUrl = _validate_next_url(nextUrl)
    failure = RedirectResponse(
        f"/login?error=true&nextUrl={quote(nextUrl, safe='')}", status_code=303
    )

    if username_input is None or password_input is None:
        return failure

    client = _client(request)
    if not admin_enabled():
        logger.warning(
            "Tentative de connexion depuis %s alors qu'aucun compte administrateur n'est configuré.",
            client,
        )
        return failure

    attempts = _recent_failures(client)
    if len(attempts) >= MAX_LOGIN_FAILURES:
        logger.warning(
            "Trop de tentatives de connexion depuis %s : rejetées pendant %s s.",
            client, LOGIN_FAILURE_WINDOW_SECONDS,
        )
        return failure

    if not check_admin_credentials(username_input, password_input):
        attempts.append(time.monotonic())
        logger.warning("Échec de connexion administrateur depuis %s (utilisateur %r).", client, username_input)
        return failure

    attempts.clear()
    response = RedirectResponse(nextUrl, status_code=302)
    if session_data is None:
        session_id = uuid4()
        await backend.create(session_id, SessionData(username=username_input, role=ROLE_ADMIN))
        cookie.attach_to_response(response, session_id)
    logger.info("Connexion administrateur de %s depuis %s.", username_input, client)
    return response
