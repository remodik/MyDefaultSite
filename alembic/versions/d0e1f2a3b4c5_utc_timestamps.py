"""Store UTC timestamps and reconcile constraints from the original schema."""

from zoneinfo import ZoneInfo

import sqlalchemy as sa

from alembic import context, op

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
    source_zone = context.get_x_argument(as_dictionary=True).get("legacy_timezone", "UTC")
    if bind.dialect.name == "sqlite" and source_zone != "UTC":
        raise RuntimeError("Normalize legacy SQLite timestamps to UTC before migration")
    ZoneInfo(source_zone)
    _validate_data(bind)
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
        _set_timezone(inspector, enabled=True, source_zone=source_zone)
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
        _set_timezone(inspector, enabled=False)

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


def _validate_data(bind) -> None:
    for table_name, column_name, _ in UNIQUE_CONSTRAINTS:
        table = sa.table(table_name, sa.column(column_name))
        value = table.c[column_name]
        duplicates = sa.select(sa.literal(1)).select_from(table).where(value.is_not(None)).group_by(value)
        duplicates = duplicates.having(sa.func.count() > 1).limit(1)
        if bind.scalar(duplicates) is not None:
            raise RuntimeError(f"Resolve duplicate values in {table_name}.{column_name} before migration")
    licenses = sa.table("licenses", sa.column("user_id"))
    users = sa.table("users", sa.column("id"))
    orphan = sa.select(sa.literal(1)).select_from(licenses).where(
        licenses.c.user_id.is_not(None), ~sa.exists().where(users.c.id == licenses.c.user_id),
    )
    if bind.scalar(orphan.limit(1)) is not None:
        raise RuntimeError("Resolve licenses.user_id references to missing users before migration")


def _set_timezone(inspector, *, enabled: bool, source_zone: str = "UTC") -> None:
    dialect = op.get_bind().dialect
    quote = dialect.identifier_preparer.quote
    zone = sa.literal(source_zone).compile(dialect=dialect, compile_kwargs={"literal_binds": True})
    timestamp_type = "TIMESTAMP WITH TIME ZONE" if enabled else "TIMESTAMP WITHOUT TIME ZONE"
    for table, columns in TIMESTAMPS.items():
        existing = {column["name"]: column["type"] for column in inspector.get_columns(table)}
        alterations = [
            f"ALTER COLUMN {quote(column)} TYPE {timestamp_type} USING {quote(column)} AT TIME ZONE {zone}"
            for column in columns if existing[column].timezone != enabled
        ]
        if alterations:
            op.execute(f"ALTER TABLE {quote(table)} " + ", ".join(alterations))
