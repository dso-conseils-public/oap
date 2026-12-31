from datetime import datetime
from sqlalchemy import (
    BigInteger, Integer, String, Boolean, DateTime, JSON, CheckConstraint, ForeignKeyConstraint, Index, text,
)
from sqlalchemy.orm import Mapped, mapped_column, declarative_base
from sqlalchemy.dialects.postgresql import JSONB

Base = declarative_base()


class AppSecretDB(Base):
    """Secrets internes à l'application, stockés en clair dans la base sauvegardée."""

    __tablename__ = "app_secrets"

    name: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(String)


class IntegrationDB(Base):
    __tablename__ = "integrations"
    __table_args__ = (
        CheckConstraint("length(trim(id)) > 0", name="ck_integrations_id_nonempty"),
        CheckConstraint("length(trim(name)) > 0", name="ck_integrations_name_nonempty"),
        Index(
            "uq_integrations_type_name",
            "integration_type", text("lower(trim(name))"),
            unique=True,
        ),
    )

    integration_type: Mapped[str] = mapped_column(String, primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    server: Mapped[str] = mapped_column(String, nullable=False)


class InstanceImportDB(Base):
    """Import d'une instance : recopié du manifeste à la création de l'instance, puis géré seul."""

    __tablename__ = "instance_imports"
    __table_args__ = (
        ForeignKeyConstraint(
            ["integration_type", "instance_id"], ["integrations.integration_type", "integrations.id"],
            ondelete="CASCADE", onupdate="CASCADE",
        ),
        CheckConstraint("state IN ('active', 'suspended')", name="ck_instance_imports_state"),
        CheckConstraint("revision > 0", name="ck_instance_imports_revision"),
        Index(
            "uq_instance_imports_manifest_ref",
            "integration_type", "instance_id", "manifest_ref",
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    integration_type: Mapped[str] = mapped_column(String, nullable=False)
    instance_id: Mapped[str] = mapped_column(String, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    # Nom de l'import dans le manifeste ; vide pour un import ajouté à la main ou depuis OpenAPI.
    manifest_ref: Mapped[str | None] = mapped_column(String)
    state: Mapped[str] = mapped_column(String, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    definition: Mapped[dict] = mapped_column(JSON().with_variant(JSONB, "postgresql"), nullable=False)


class CollectionAlertConfigDB(Base):
    __tablename__ = "collection_alert_config"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_collection_alert_config_singleton"),
        CheckConstraint("revision > 0", name="ck_collection_alert_config_revision"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    options: Mapped[dict] = mapped_column(JSON().with_variant(JSONB, "postgresql"), nullable=False)


class SchedLogsDB(Base):
    __tablename__ = "schedulerlogs"

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, index=True, autoincrement=True
    )
    scheduler_id: Mapped[str] = mapped_column(String)
    date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    duration_sec: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String)
    message: Mapped[str] = mapped_column(String)

    # convert the class to dict. if property is date the value is converted to str, else isoformat
    def as_dict(self):
        return {
            c.name: (
                getattr(self, c.name).isoformat()
                if type(getattr(self, c.name)) == datetime
                else getattr(self, c.name)
            )
            for c in self.__table__.columns
        }


class CollectionStateDB(Base):
    __tablename__ = "collection_states"
    __table_args__ = (
        ForeignKeyConstraint(
            ["integration_type", "instance_id"], ["integrations.integration_type", "integrations.id"],
            ondelete="CASCADE", onupdate="CASCADE",
        ),
    )

    integration_type: Mapped[str] = mapped_column(String, primary_key=True)
    instance_id: Mapped[str] = mapped_column(String, primary_key=True)
    import_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    contract_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    covered_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CollectionRunDB(Base):
    __tablename__ = "collection_runs"
    __table_args__ = (
        Index("ix_collection_runs_instance_started", "integration_type", "instance_id", "started_at"),
        CheckConstraint(
            "status IN ('RUNNING', 'SUCCESS', 'PARTIAL', 'FAILED', 'ABANDONED')",
            name="ck_collection_run_status",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    integration_type: Mapped[str] = mapped_column(String, nullable=False)
    instance_id: Mapped[str] = mapped_column(String, nullable=False)
    import_key: Mapped[str] = mapped_column(String(64), nullable=False)
    import_name: Mapped[str] = mapped_column(String, nullable=False)
    object_type: Mapped[str] = mapped_column(String, nullable=False)
    mode: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    window_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    window_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checkpoint_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checkpoint_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metrics: Mapped[dict] = mapped_column(JSON().with_variant(JSONB, "postgresql"), nullable=False)
    error_type: Mapped[str | None] = mapped_column(String)


class CollectionStageDB(Base):
    __tablename__ = "collection_staging"
    __table_args__ = (
        ForeignKeyConstraint(["run_id"], ["collection_runs.id"], ondelete="CASCADE"),
        Index(
            "ix_collection_staging_import",
            "integration_type", "instance_id", "import_key", "object_type", "object_id",
        ),
    )

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    integration_type: Mapped[str] = mapped_column(String, nullable=False)
    instance_id: Mapped[str] = mapped_column(String, nullable=False)
    import_key: Mapped[str] = mapped_column(String(64), nullable=False)
    object_type: Mapped[str] = mapped_column(String, primary_key=True)
    object_id: Mapped[str] = mapped_column(String, primary_key=True)
    deleted: Mapped[bool | None] = mapped_column(Boolean)
    data: Mapped[dict] = mapped_column(JSON().with_variant(JSONB, "postgresql"), nullable=False)


class CollectionWorkDB(Base):
    __tablename__ = "collection_work"
    __table_args__ = (
        ForeignKeyConstraint(
            ["integration_type", "instance_id"], ["integrations.integration_type", "integrations.id"],
            ondelete="CASCADE", onupdate="CASCADE",
        ),
    )

    integration_type: Mapped[str] = mapped_column(String, primary_key=True)
    instance_id: Mapped[str] = mapped_column(String, primary_key=True)
    import_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    object_type: Mapped[str] = mapped_column(String, primary_key=True)
    parent_type: Mapped[str] = mapped_column(String, primary_key=True)
    parent_id: Mapped[str] = mapped_column(String, primary_key=True)
    parent_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    applied_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ApiCallStatDB(Base):
    """Hourly totals of outgoing integration API calls; never payloads, queries or credentials."""

    __tablename__ = "api_call_stats"
    __table_args__ = (
        Index("ix_api_call_stats_hour", "hour"),
        CheckConstraint("calls > 0", name="ck_api_call_stats_calls"),
    )

    hour: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    host: Mapped[str] = mapped_column(String, primary_key=True)
    origin: Mapped[str] = mapped_column(String(32), primary_key=True)
    instance_id: Mapped[str] = mapped_column(String, primary_key=True)
    import_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    method: Mapped[str] = mapped_column(String(10), primary_key=True)
    endpoint: Mapped[str] = mapped_column(String, primary_key=True)
    status_class: Mapped[str] = mapped_column(String(16), primary_key=True)
    service: Mapped[str] = mapped_column(String, nullable=False)
    calls: Mapped[int] = mapped_column(BigInteger, nullable=False)
    duration_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    response_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)