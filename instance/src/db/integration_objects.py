"""Common JSONB storage structure for objects imported by integration packages."""

from datetime import datetime, timezone

from sqlalchemy import JSON, CheckConstraint, String, cast, func, literal_column, text, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, declared_attr, mapped_column
from sqlalchemy.sql.elements import ColumnElement


DELETION_OBSERVED_FIELD = "__oap_deleted_at"


class IntegrationObjectMixin:
    """Columns of a package object table, keyed by instance, type and source ID."""

    instance_id: Mapped[str] = mapped_column(String, primary_key=True)
    object_type: Mapped[str] = mapped_column(String, primary_key=True)
    object_id: Mapped[str] = mapped_column(String, primary_key=True)
    data: Mapped[dict] = mapped_column(JSON().with_variant(JSONB, "postgresql"), nullable=False)

    @declared_attr.directive
    def __table_args__(cls):
        table = cls.__tablename__
        return tuple(
            CheckConstraint(f"length(trim({column})) > 0", name=f"ck_{table}_{name}_nonempty")
            for column, name in (
                ("instance_id", "instance"),
                ("object_type", "object_type"),
                ("object_id", "object_id"),
            )
        )


def deleted_document(session: Session, document, observed_at: str | ColumnElement | None = None):
    if observed_at is None:
        observed_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        marked = func.jsonb_set(document, "{deleted}", func.to_jsonb(true()))
        return func.jsonb_set(marked, "{" + DELETION_OBSERVED_FIELD + "}", func.coalesce(
            func.to_jsonb(cast(observed_at, String)), literal_column("'null'::jsonb"),
        ))
    if dialect == "sqlite":
        return func.json_set(
            document, "$.deleted", func.json("true"), "$." + DELETION_OBSERVED_FIELD, observed_at,
        )
    raise RuntimeError(f"Unsupported database dialect for object storage: {dialect}")


def lock_integration_instance(
    session: Session, *, integration_type: str, instance_id: str
) -> None:
    """Prevent concurrent collections of one instance until the transaction ends."""
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:scope), hashtext(:instance))"),
            {"scope": "oap-integration-instance", "instance": f"{integration_type}:{instance_id}"},
        )


def lock_integration_import(
    session: Session, *, integration_type: str, instance_id: str, import_key: str
) -> None:
    """Serialize runs of one import only: each model of an instance collects independently."""
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:scope), hashtext(:import))"),
            {"scope": "oap-integration-import",
             "import": f"{integration_type}:{instance_id}:{import_key}"},
        )