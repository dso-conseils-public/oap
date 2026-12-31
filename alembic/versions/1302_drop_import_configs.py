"""Retrait de la configuration des imports par intégration : chaque instance a désormais sa liste.

Dérogation à « jamais de DROP » accordée par le chef de projet le 2026-12-29.
L'identifiant de révision tient dans `alembic_version.version_num` (32 caractères).
"""

from alembic import op

revision = "1302_drop_import_configs"
down_revision = "1301_instance_imports"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_table("integration_import_configs")


def downgrade():
    raise RuntimeError("La migration 1302_drop_import_configs ne peut pas être annulée.")
