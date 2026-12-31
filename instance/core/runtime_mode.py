"""Deployment policy, independent of the development-only JSONB switches."""

import os
from urllib.parse import urlsplit


def deployment_mode() -> str:
    mode = os.environ.get("OAP_DEPLOYMENT_MODE", "")
    if mode not in {"", "mock", "real"}:
        raise ValueError("OAP_DEPLOYMENT_MODE must be mock or real")
    if mode and any(os.environ.get(key) == "true" for key in (
        "OAP_JSONB_PROTOTYPE", "OAP_JSONB_MOCK_SCHEDULERS",
    )):
        raise ValueError("Deployment mode cannot be combined with development-only JSONB switches")
    return mode


def is_mock_mode() -> bool:
    return deployment_mode() == "mock" or os.environ.get("OAP_JSONB_MOCK_SCHEDULERS") == "true"


def collector_mode() -> str:
    mode = os.environ.get("OAP_COLLECTOR_MODE", "embedded")
    if mode not in {"embedded", "external"}:
        raise ValueError("OAP_COLLECTOR_MODE must be embedded or external")
    return mode


def _origin(url: str) -> tuple[str, str, int]:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "http" or not parsed.hostname
        or parsed.username is not None or parsed.password is not None
    ):
        raise ValueError("The locked mock requires an HTTP origin without credentials")
    return parsed.scheme, parsed.hostname, parsed.port or 80


def locked_mock_url() -> str | None:
    if deployment_mode() != "mock":
        return None
    target = os.environ.get("OAP_LOCKED_MOCK_URL", "").rstrip("/")
    _origin(target)
    parsed = urlsplit(target)
    if parsed.path or parsed.query or parsed.fragment:
        raise ValueError("OAP_LOCKED_MOCK_URL must be an HTTP origin")
    return target


def check_mock_request(url: str) -> None:
    target = locked_mock_url()
    if target is not None and _origin(url) != _origin(target):
        raise ValueError("This installation only accepts its configured mock server")


def is_allowed_mock_server(url: str) -> bool:
    if not is_mock_mode():
        return False
    parsed = urlsplit(url)
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        return False
    if locked_mock_url() is not None:
        try:
            check_mock_request(url)
        except ValueError:
            return False
        return True
    return (
        parsed.scheme in {"http", "https"}
        and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        and parsed.username is None and parsed.password is None
    )


def is_loopback_server(url: str) -> bool:
    """A loopback HTTP origin is a local development server: plain HTTP is acceptable there,
    in any deployment mode (a loopback host can never be a production endpoint)."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "http"
        and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        and parsed.username is None and parsed.password is None
        and parsed.path in {"", "/"} and not parsed.query and not parsed.fragment
        and (port is None or 1 <= port <= 65535)
    )
