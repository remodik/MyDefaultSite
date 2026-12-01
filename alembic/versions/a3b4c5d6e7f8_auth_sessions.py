"""Revoke individual sessions and hash password reset codes in place."""

from hashlib import sha256

import sqlalchemy as sa

from alembic import op

revision = "a3b4c5d6e7f8"
down_revision = "f2a3b4c5d6e7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Run this revision online to hash existing password reset codes")
    op.add_column("users", sa.Column("auth_version", sa.String(32), nullable=True))
    op.create_table(
        "revoked_sessions",
        sa.Column("digest", sa.String(64), primary_key=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_revoked_sessions_expires_at", "revoked_sessions", ["expires_at"])
    connection = op.get_bind()
    resets = sa.table("password_resets", sa.column("id"), sa.column("code"))
    query = sa.select(resets.c.id, resets.c.code).order_by(resets.c.id).limit(500)
    remaining = query
    while True:
        rows = connection.execute(remaining).all()
        if not rows:
            break
        connection.execute(
            resets.update().where(resets.c.id == sa.bindparam("row_id")).values(code=sa.bindparam("digest")),
            [
                {"row_id": row.id, "digest": "sha256:" + sha256(row.code.encode()).hexdigest()}
                for row in rows
            ],
        )
        remaining = query.where(resets.c.id > rows[-1].id)
    op.create_index("ix_password_resets_code", "password_resets", ["code"])


def downgrade() -> None:
    # Old code cannot verify digests and can no longer honour session revocations.
    op.execute("UPDATE password_resets SET used = true")
    op.drop_index("ix_password_resets_code", table_name="password_resets")
    op.drop_table("revoked_sessions")
    op.drop_column("users", "auth_version")
