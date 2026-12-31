import importlib.util
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.runtime.environment import EnvironmentContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from instance.core.integration_packages import import_integration_package_models
from instance.src.db.models import Base

import_integration_package_models()

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"

BASELINE = "1300_oap_baseline"
REVISIONS = (BASELINE, "1301_instance_imports", "1302_drop_import_configs")


def _migration(name):
    spec = importlib.util.spec_from_file_location(f"oap_migration_{name}", VERSIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def migrations(monkeypatch):
    target_file = os.environ.get("OAP_JSONB_TEST_TARGET")
    postgres_url = os.environ.get("OAP_TEST_POSTGRES_URL")
    if not target_file and not postgres_url:
        pytest.skip("An explicit local OAP target is required")
    url = make_url(postgres_url or json.loads(Path(target_file).read_text(encoding="utf-8"))["DATABASE_URL"])
    if url.host not in ("127.0.0.1", "localhost", "::1"):
        pytest.fail("The baseline test requires a local database")
    engine = create_engine(url)
    schema = "test_oap_baseline_" + uuid4().hex
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            try:
                conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
                conn.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
                operations = Operations(MigrationContext.configure(conn))
                chain = [_migration(name) for name in REVISIONS]
                for migration in chain:
                    monkeypatch.setattr(migration, "op", operations)
                yield conn, schema, chain
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


def test_migrations_create_exactly_the_model_tables(migrations):
    conn, schema, chain = migrations
    for migration in chain:
        migration.upgrade()

    inspector = inspect(conn)
    assert set(inspector.get_table_names(schema=schema)) == set(Base.metadata.tables)
    for name, table in Base.metadata.tables.items():
        assert {col["name"] for col in inspector.get_columns(name, schema=schema)} == set(table.columns.keys())

        assert inspector.get_pk_constraint(name, schema=schema)["constrained_columns"] == [
            column.name for column in table.primary_key.columns
        ]

        assert {index["name"] for index in inspector.get_indexes(name, schema=schema)} == {
            index.name for index in table.indexes
        }
    conn.execute(text("INSERT INTO integrations VALUES ('vra', 'org-1', 'dev', 'http://example')"))
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(text("INSERT INTO integrations VALUES ('vra', 'org-2', ' DEV ', 'http://example')"))
    insert_import = text(
        "INSERT INTO instance_imports (integration_type, instance_id, position, manifest_ref, state, revision,"
        " definition) VALUES ('vra', 'org-1', 0, :ref, 'active', 1, '{}')"
    )
    conn.execute(insert_import, {"ref": "Projets"})
    conn.execute(insert_import, [{"ref": None}, {"ref": None}])
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(insert_import, {"ref": "Projets"})
    conn.execute(text("DELETE FROM integrations WHERE id = 'org-1'"))
    assert conn.execute(text("SELECT count(*) FROM instance_imports")).scalar_one() == 0

    with pytest.raises(RuntimeError, match="baseline"):
        chain[0].downgrade()
    with pytest.raises(RuntimeError, match="1302"):
        chain[2].downgrade()


def _alembic_upgrade(conn, destination):
    config = Config()
    config.set_main_option("script_location", str(VERSIONS.parent))
    script = ScriptDirectory.from_config(config)
    with EnvironmentContext(
        config, script, destination_rev=destination,
        fn=lambda revision, _context: script._upgrade_revs(destination, revision),
    ) as environment:
        environment.configure(connection=conn)
        with environment.begin_transaction():
            environment.run_migrations()
    return MigrationContext.configure(conn).get_current_revision()


def test_alembic_records_each_revision_in_its_version_table(migrations):
    conn, _, _ = migrations
    assert _alembic_upgrade(conn, REVISIONS[1]) == REVISIONS[1]
    assert _alembic_upgrade(conn, "head") == REVISIONS[-1]
