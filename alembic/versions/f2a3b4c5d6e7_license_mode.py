"""Store the allowed delivery mode for each license."""

import sqlalchemy as sa
from alembic import op

revision = "f2a3b4c5d6e7"
down_revision = "e1f2a3b4c5d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("lic_licenses") as batch:
        batch.add_column(sa.Column("mode", sa.String(8), nullable=True))
        batch.create_check_constraint("ck_lic_licenses_mode", "mode IN ('local', 'remote')")


def downgrade() -> None:
    with op.batch_alter_table("lic_licenses") as batch:
        batch.drop_constraint("ck_lic_licenses_mode", type_="check")
        batch.drop_column("mode")
