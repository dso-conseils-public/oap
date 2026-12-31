from sqlalchemy import CheckConstraint, ForeignKeyConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from instance.src.db.integration_objects import IntegrationObjectMixin
from instance.src.db.models import Base


class VraCredentialsDB(Base):
    __tablename__ = "vra_credentials"
    __table_args__ = (
        CheckConstraint("integration_type = 'vra'", name="ck_vra_credentials_type"),
        ForeignKeyConstraint(
            ["integration_type", "instance_id"], ["integrations.integration_type", "integrations.id"],
            ondelete="CASCADE", onupdate="CASCADE",
        ),
    )

    instance_id: Mapped[str] = mapped_column(String, primary_key=True)
    integration_type: Mapped[str] = mapped_column(String, nullable=False, default="vra")
    user_name: Mapped[str] = mapped_column(String, nullable=False)
    password: Mapped[str] = mapped_column(String, nullable=False)
    token: Mapped[str] = mapped_column(String, nullable=False)


class VraObjectDB(IntegrationObjectMixin, Base):
    __tablename__ = "vra_objects"
