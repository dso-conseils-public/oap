from unittest.mock import patch

import pytest
from sqlalchemy.engine import make_url

from instance.core.env_loader import load_env_if_local


@patch.dict("os.environ", {
    "APP_TENANT": "local",
    "DATABASE_URL": "postgresql+psycopg2://user:test@127.0.0.1:5432/oap_dev",
    "secret_key": "test-session",
    "session_max_age_minutes": "15",
}, clear=True)
def test_tenant_configuration_reads_env_directly():
    load_env_if_local()
    import os
    url = make_url(os.environ["DATABASE_URL"])
    assert (url.host, url.port, url.database) == ("127.0.0.1", 5432, "oap_dev")
    assert os.environ["secret_key"] == "test-session"


@patch.dict("os.environ", {
    "APP_TENANT": "local",
    "OAP_JSONB_PROTOTYPE": "true",
    "DATABASE_URL": "postgresql+psycopg2://user:test@127.0.0.1/oap_dev",
    "session_max_age_minutes": "15",
}, clear=True)
def test_jsonb_prototype_uses_the_explicit_local_database():
    load_env_if_local()


@patch.dict("os.environ", {
    "APP_TENANT": "local",
    "OAP_JSONB_PROTOTYPE": "true",
    "DATABASE_URL": "postgresql+psycopg2://user:test@remote.invalid/oap_dev",
    "session_max_age_minutes": "15",
}, clear=True)
def test_jsonb_prototype_rejects_a_remote_database():
    with pytest.raises(ValueError, match="local PostgreSQL"):
        load_env_if_local()


@patch.dict("os.environ", {
    "OAP_JSONB_PROTOTYPE": "true",
    "DATABASE_URL": "postgresql+psycopg2://user:test@remote.invalid/oap_dev",
    "session_max_age_minutes": "15",
}, clear=True)
def test_jsonb_prototype_rejects_remote_database_without_tenant():
    with pytest.raises(ValueError, match="local PostgreSQL"):
        load_env_if_local()
