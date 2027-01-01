"""Initial schema of OAP."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "initiale"
down_revision = None
branch_labels = None
depends_on = None


def _json():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def _instance_fk():
    return sa.ForeignKeyConstraint(
        ["integration_type", "instance_id"],
        ["integrations.integration_type", "integrations.id"],
        ondelete="CASCADE", onupdate="CASCADE",
    )


def upgrade():
    op.create_table(
        "app_secrets",
        sa.Column("name", sa.String(), primary_key=True),
        sa.Column("value", sa.String(), nullable=False),
    )

    op.create_table(
        "integrations",
        sa.Column("integration_type", sa.String(), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("server", sa.String(), nullable=False),
        sa.CheckConstraint("length(trim(id)) > 0", name="ck_integrations_id_nonempty"),
        sa.CheckConstraint("length(trim(name)) > 0", name="ck_integrations_name_nonempty"),
        sa.PrimaryKeyConstraint("integration_type", "id", name="integrations_pkey"),
    )
    op.create_index(
        "uq_integrations_type_name", "integrations",
        ["integration_type", sa.text("lower(trim(name))")], unique=True,
    )

    op.create_table(
        "vra_credentials",
        sa.Column("instance_id", sa.String(), primary_key=True),
        sa.Column("integration_type", sa.String(), nullable=False),
        sa.Column("user_name", sa.String(), nullable=False),
        sa.Column("password", sa.String(), nullable=False),
        sa.Column("token", sa.String(), nullable=False),
        sa.CheckConstraint("integration_type = 'vra'", name="ck_vra_credentials_type"),
        sa.ForeignKeyConstraint(
            ["integration_type", "instance_id"], ["integrations.integration_type", "integrations.id"],
            ondelete="CASCADE", onupdate="CASCADE",
        ),
    )

    op.create_table(
        "instance_imports",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("integration_type", sa.String(), nullable=False),
        sa.Column("instance_id", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("manifest_ref", sa.String()),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("definition", _json(), nullable=False),
        sa.CheckConstraint("state IN ('active', 'suspended')", name="ck_instance_imports_state"),
        sa.CheckConstraint("revision > 0", name="ck_instance_imports_revision"),
        _instance_fk(),
    )
    op.create_index(
        "uq_instance_imports_manifest_ref", "instance_imports",
        ["integration_type", "instance_id", "manifest_ref"], unique=True,
    )

    op.create_table(
        "schedulerlogs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("scheduler_id", sa.String(), nullable=False),
        sa.Column("date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_sec", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("message", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_schedulerlogs_id"), "schedulerlogs", ["id"], unique=False)

    op.create_table(
        "vra_objects",
        sa.Column("instance_id", sa.String(), nullable=False),
        sa.Column("object_type", sa.String(), nullable=False),
        sa.Column("object_id", sa.String(), nullable=False),
        sa.Column("data", _json(), nullable=False),
        sa.CheckConstraint("length(trim(object_id)) > 0", name="ck_vra_objects_object_id_nonempty"),
        sa.CheckConstraint("length(trim(instance_id)) > 0", name="ck_vra_objects_instance_nonempty"),
        sa.CheckConstraint("length(trim(object_type)) > 0", name="ck_vra_objects_object_type_nonempty"),
        sa.PrimaryKeyConstraint("instance_id", "object_type", "object_id", name="vra_objects_pkey"),
    )

    op.create_table(
        "collection_states",
        sa.Column("integration_type", sa.String(), primary_key=True),
        sa.Column("instance_id", sa.String(), primary_key=True),
        sa.Column("import_key", sa.String(64), primary_key=True),
        sa.Column("contract_hash", sa.String(64), nullable=False),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("covered_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        _instance_fk(),
    )

    op.create_table(
        "collection_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("integration_type", sa.String(), nullable=False),
        sa.Column("instance_id", sa.String(), nullable=False),
        sa.Column("import_key", sa.String(64), nullable=False),
        sa.Column("import_name", sa.String(), nullable=False),
        sa.Column("object_type", sa.String(), nullable=False),
        sa.Column("mode", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("window_from", sa.DateTime(timezone=True)),
        sa.Column("window_to", sa.DateTime(timezone=True)),
        sa.Column("checkpoint_before", sa.DateTime(timezone=True)),
        sa.Column("checkpoint_after", sa.DateTime(timezone=True)),
        sa.Column("metrics", _json(), nullable=False),
        sa.Column("error_type", sa.String()),
        sa.CheckConstraint(
            "status IN ('RUNNING', 'SUCCESS', 'PARTIAL', 'FAILED', 'ABANDONED')",
            name="ck_collection_run_status",
        ),
    )
    op.create_index(
        "ix_collection_runs_instance_started", "collection_runs",
        ["integration_type", "instance_id", "started_at"],
    )

    op.create_table(
        "collection_work",
        sa.Column("integration_type", sa.String(), primary_key=True),
        sa.Column("instance_id", sa.String(), primary_key=True),
        sa.Column("import_key", sa.String(64), primary_key=True),
        sa.Column("object_type", sa.String(), primary_key=True),
        sa.Column("parent_type", sa.String(), primary_key=True),
        sa.Column("parent_id", sa.String(), primary_key=True),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("applied_generation", sa.Integer(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("parent_deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
        _instance_fk(),
    )

    op.create_table(
        "collection_alert_config",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("options", _json(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_collection_alert_config_singleton"),
        sa.CheckConstraint("revision > 0", name="ck_collection_alert_config_revision"),
    )

    op.create_table(
        "collection_staging",
        sa.Column("run_id", sa.String(36), sa.ForeignKey("collection_runs.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("integration_type", sa.String(), nullable=False),
        sa.Column("instance_id", sa.String(), nullable=False),
        sa.Column("import_key", sa.String(64), nullable=False),
        sa.Column("object_type", sa.String(), primary_key=True),
        sa.Column("object_id", sa.String(), primary_key=True),
        sa.Column("deleted", sa.Boolean()),
        sa.Column("data", _json(), nullable=False),
    )
    op.create_index(
        "ix_collection_staging_import", "collection_staging",
        ["integration_type", "instance_id", "import_key", "object_type", "object_id"],
    )

    op.create_table(
        "api_call_stats",
        sa.Column("hour", sa.DateTime(timezone=True), nullable=False),
        sa.Column("host", sa.String(), nullable=False),
        sa.Column("origin", sa.String(32), nullable=False),
        sa.Column("instance_id", sa.String(), nullable=False),
        sa.Column("import_key", sa.String(64), nullable=False),
        sa.Column("method", sa.String(10), nullable=False),
        sa.Column("endpoint", sa.String(), nullable=False),
        sa.Column("status_class", sa.String(16), nullable=False),
        sa.Column("service", sa.String(), nullable=False),
        sa.Column("calls", sa.BigInteger(), nullable=False),
        sa.Column("duration_ms", sa.BigInteger(), nullable=False),
        sa.Column("response_bytes", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint(
            "hour", "host", "origin", "instance_id", "import_key", "method", "endpoint", "status_class",
        ),
        sa.CheckConstraint("calls > 0", name="ck_api_call_stats_calls"),
    )
    op.create_index("ix_api_call_stats_hour", "api_call_stats", ["hour"])


def downgrade():
    raise RuntimeError("La migration initiale ne peut pas etre annulee.")
