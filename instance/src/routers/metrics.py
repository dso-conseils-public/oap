"""Prometheus scrape endpoint. Token derived from the instance name by default."""

import hashlib
import hmac
import os

from fastapi import APIRouter, Header
from fastapi.responses import PlainTextResponse
from fastapi_sqlalchemy import db

from instance.core.api_call_stats import flush_api_calls, prometheus_metrics

metrics_router = APIRouter(tags=["metrics"])


def _default_token() -> str:
    """Token par défaut dérivé de APP_TENANT (instance unique par déploiement)."""
    tenant = os.environ.get("APP_TENANT", "")
    if not tenant:
        return ""
    return hashlib.sha256(f"oap-metrics:{tenant}".encode()).hexdigest()


@metrics_router.get("/metrics", include_in_schema=False)
def get_metrics(authorization: str | None = Header(None)) -> PlainTextResponse:
    token = os.environ.get("OAP_METRICS_TOKEN") or _default_token()
    if not token:
        # Returned directly: a raised 404 would be redirected to the login page.
        return PlainTextResponse("Prometheus metrics are disabled (no instance configured).\n", status_code=404)
    if not hmac.compare_digest((authorization or "").encode(), f"Bearer {token}".encode()):
        return PlainTextResponse("Unauthorized\n", status_code=401, headers={"WWW-Authenticate": "Bearer"})
    flush_api_calls(db.session.get_bind())
    return PlainTextResponse(prometheus_metrics(db.session), media_type="text/plain; version=0.0.4")
