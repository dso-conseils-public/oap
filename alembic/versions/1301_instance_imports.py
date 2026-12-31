"""Imports par instance : le manifeste est recopié à la création de chaque instance."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "1301_instance_imports"
down_revision = "1300_oap_baseline"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "instance_imports",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("integration_type", sa.String(), nullable=False),
        sa.Column("instance_id", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("manifest_ref", sa.String()),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column(
            "definition", sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.CheckConstraint("state IN ('active', 'suspended')", name="ck_instance_imports_state"),
        sa.CheckConstraint("revision > 0", name="ck_instance_imports_revision"),
        sa.ForeignKeyConstraint(
            ["integration_type", "instance_id"], ["integrations.integration_type", "integrations.id"],
            ondelete="CASCADE", onupdate="CASCADE",
        ),
    )
    op.create_index(
        "uq_instance_imports_manifest_ref", "instance_imports",
        ["integration_type", "instance_id", "manifest_ref"], unique=True,
    )


def downgrade():
    raise RuntimeError("La migration 1301_instance_imports ne peut pas être annulée.")
