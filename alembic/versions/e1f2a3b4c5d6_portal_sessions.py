"""Add client status and revocable portal sessions."""

import sqlalchemy as sa
from alembic import op

revision = "e1f2a3b4c5d6"
down_revision = "d0e1f2a3b4c5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "lic_clients", sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False)
    )
    op.add_column(
        "lic_clients",
        sa.Column("token_version", sa.String(32), server_default="0" * 32, nullable=False),
    )
    with op.batch_alter_table("lic_clients") as batch:
        batch.alter_column("token_version", existing_type=sa.String(32), server_default=None)


def downgrade() -> None:
    with op.batch_alter_table("lic_clients") as batch:
        batch.drop_column("token_version")
        batch.drop_column("is_active")
