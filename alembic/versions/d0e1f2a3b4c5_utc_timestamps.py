"""Store UTC timestamps and reconcile constraints from the original schema."""

import sqlalchemy as sa
from alembic import op

revision = "d0e1f2a3b4c5"
down_revision = "c9d0e1f2a3b4"
branch_labels = None
depends_on = None

TIMESTAMPS = {
    "admin_reset_requests": ("requested_at", "completed_at"),
    "api_tokens": ("created_at", "revoked_at"),
    "automute_logs": ("triggered_at",),
    "automute_purchases": ("created_at", "completed_at"),
    "chat_messages": ("timestamp",),
    "conversation_reads": ("last_read_at",),
    "conversations": ("created_at",),
    "course_parts": ("created_at", "updated_at"),
    "courses": ("created_at", "updated_at"),
    "direct_messages": ("created_at",),
    "donations": ("created_at", "completed_at"),
    "files": ("created_at", "updated_at"),
    "lic_access_logs": ("requested_at",),
    "lic_clients": ("created_at",),
    "lic_licenses": (
        "expires_at",
        "payment_claimed_at",
        "paid_at",
        "created_at",
        "updated_at",
    ),
    "lic_project_files": ("created_at", "updated_at"),
    "lic_projects": ("created_at",),
    "lic_security_flags": ("detected_at", "resolved_at"),
    "license_logs": ("created_at",),
    "licenses": ("activated_at", "expires_at", "created_at"),
    "password_resets": ("created_at", "expires_at"),
    "projects": ("created_at",),
    "purchases": ("created_at",),
    "services": ("created_at", "updated_at"),
    "user_profiles": ("created_at", "updated_at"),
    "users": ("created_at",),
    "vault_notes": ("indexed_at",),
    "vault_pending_writes": ("created_at",),
    "works": ("created_at", "updated_at"),
}

UNIQUE_CONSTRAINTS = (
    ("licenses", "key", "uq_licenses_key"),
    ("lic_projects", "slug", "uq_lic_projects_slug"),
    ("lic_licenses", "key_hash", "uq_lic_licenses_key_hash"),
)
LICENSE_USER_FK = "fk_licenses_user_id_users"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table, column, constraint in UNIQUE_CONSTRAINTS:
        if not any(
            row["column_names"] == [column]
            for row in inspector.get_unique_constraints(table)
        ):
            with op.batch_alter_table(table) as batch:
                batch.create_unique_constraint(constraint, [column])

    if not any(
        row["constrained_columns"] == ["user_id"] and row["referred_table"] == "users"
        for row in inspector.get_foreign_keys("licenses")
    ):
        with op.batch_alter_table("licenses") as batch:
            batch.create_foreign_key(
                LICENSE_USER_FK, "users", ["user_id"], ["id"], ondelete="SET NULL"
            )

    if bind.dialect.name == "postgresql":
        _set_timezone(True)
    elif bind.dialect.name == "sqlite":
        # A legacy database initialized by the application may lack this index.
        op.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS vault_fts USING fts5("
            "path UNINDEXED, title, body, tags, tokenize='unicode61 remove_diacritics 2')"
        )



def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if bind.dialect.name == "postgresql":
        _set_timezone(False)

    if any(
        row["name"] == LICENSE_USER_FK for row in inspector.get_foreign_keys("licenses")
    ):
        with op.batch_alter_table("licenses") as batch:
            batch.drop_constraint(LICENSE_USER_FK, type_="foreignkey")
    for table, _, constraint in UNIQUE_CONSTRAINTS:
        if any(
            row["name"] == constraint for row in inspector.get_unique_constraints(table)
        ):
            with op.batch_alter_table(table) as batch:
                batch.drop_constraint(constraint, type_="unique")


def _set_timezone(enabled: bool) -> None:
    for table, columns in TIMESTAMPS.items():
        for column in columns:
            op.alter_column(
                table,
                column,
                existing_type=sa.DateTime(timezone=not enabled),
                type_=sa.DateTime(timezone=enabled),
                postgresql_using=f"{column} AT TIME ZONE 'UTC'",
            )
